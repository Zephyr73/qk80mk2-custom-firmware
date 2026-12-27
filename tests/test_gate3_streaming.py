"""Gate 3 streaming engine tests & 30+ minute virtual-time soak test."""

from __future__ import annotations

import random
import struct
import time
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw
from unicorn.arm_const import (
    UC_ARM_REG_CPSR,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_SP,
)

from emu import QK80PLCEmulator
from emu.peripherals import LCD_HEIGHT, LCD_WIDTH
from live import (
    CDCTransport,
    EmulatorTransport,
    LiveCanvas,
    OP_LZO1X,
    OP_RAW,
    OUTER_H,
    OUTER_W,
    build_inner_packet,
    crc16_ccitt_false,
    image_to_rgb565_le,
    lzo1x_compress,
)
from live.protocol import (
    CDC_ERR_FLAG,
    CDC_FILE_BUFFER,
    CDC_FILE_CANCEL,
    CDC_FILE_INFO,
    CDC_PACKET_SIZE,
)

SCRATCH = Path("scratch")
LIVE_BIN = Path("build/qk80mk2_plc_live.bin")


def _mean_abs_diff(a: Image.Image, b: Image.Image) -> float:
    diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
    hist = diff.histogram()
    total = sum((i % 256) * c for i, c in enumerate(hist))
    return total / (LCD_WIDTH * LCD_HEIGHT * 3)


def _heap_end(emu: QK80PLCEmulator) -> int:
    return struct.unpack_from("<I", emu.uc.mem_read(0x20000950, 4))[0]


def _make_ui_mockup_frame(progress: float, elapsed_label: str, *, accent=(255, 75, 62), art_shift: int = 0) -> Image.Image:
    """Create a synthetic 320x172 dark music-card UI frame (independent of local_plugins/)."""
    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (10, 11, 13))
    draw = ImageDraw.Draw(img)

    # Left 108x108 gradient artwork block with 1px border
    for y in range(108):
        r = min(255, 25 + y * 2 + art_shift) % 256
        g = min(255, 20 + y + (art_shift // 2)) % 256
        b = min(255, 45 + (108 - y)) % 256
        draw.line((16, 32 + y, 123, 32 + y), fill=(r, g, b))
    draw.rectangle((15, 31, 124, 140), outline=(59, 63, 74), width=1)
    draw.ellipse((46, 56, 94, 104), fill=(215, 195, 190))

    # Static title/artist bars
    draw.rectangle((140, 44, 290, 56), fill=(244, 246, 248))
    draw.rectangle((140, 68, 232, 76), fill=(140, 148, 164))

    # Dynamic progress bar strip (y=108..120)
    bar_x0, bar_x1 = 140, 304
    filled_x = int(bar_x0 + (bar_x1 - bar_x0) * max(0.0, min(1.0, progress)))
    for cy in (110, 114, 118):
        for cx in range(bar_x0, bar_x1, 4):
            draw.rectangle((cx, cy, cx + 1, cy + 1), fill=accent if cx <= filled_x else (68, 34, 36))
    # Dynamic timestamp area (y=130..142)
    draw.text((140, 130), elapsed_label, fill=(228, 232, 238))
    draw.text((274, 130), "03:28", fill=(228, 232, 238))
    return img


def _stock_lzo1x_decompress_in_unicorn(emu: QK80PLCEmulator, compressed: bytes, expected_len: int) -> tuple[bytes, int]:
    """Execute the real stock PLC lzo1x_decompress (0x0803FE2C) directly inside Unicorn."""
    uc = emu.uc
    src_addr = 0x20020000
    dst_addr = 0x20040000
    out_len_addr = 0x20079F00
    ret_addr = 0x09000400

    assert src_addr + len(compressed) < dst_addr
    assert dst_addr + expected_len < out_len_addr

    uc.mem_write(src_addr, compressed)
    uc.mem_write(dst_addr, b"\xAA" * (expected_len + 16))
    uc.mem_write(out_len_addr, struct.pack("<I", expected_len))
    uc.mem_write(ret_addr, b"\x00\xBF\x00\xBF")

    saved_sp = uc.reg_read(UC_ARM_REG_SP)
    uc.reg_write(UC_ARM_REG_SP, 0x2007F000)
    uc.reg_write(UC_ARM_REG_R0, src_addr)
    uc.reg_write(UC_ARM_REG_R1, len(compressed))
    uc.reg_write(UC_ARM_REG_R2, dst_addr)
    uc.reg_write(UC_ARM_REG_R3, out_len_addr)
    uc.reg_write(UC_ARM_REG_LR, ret_addr | 1)
    uc.reg_write(UC_ARM_REG_CPSR, uc.reg_read(UC_ARM_REG_CPSR) | (1 << 5))
    uc.reg_write(UC_ARM_REG_PC, 0x0803FE2D)

    uc.emu_start(0x0803FE2D, ret_addr, count=20_000_000)
    rc = uc.reg_read(UC_ARM_REG_R0)
    out_len = struct.unpack_from("<I", uc.mem_read(out_len_addr, 4))[0]
    out_bytes = bytes(uc.mem_read(dst_addr, out_len))
    uc.reg_write(UC_ARM_REG_SP, saved_sp)
    return out_bytes, rc


def _boot_live_and_enter_theme(fw_path: Path = LIVE_BIN) -> QK80PLCEmulator:
    assert fw_path.exists(), f"Missing built firmware: {fw_path} (run tools/build_uf2.py)"
    emu = QK80PLCEmulator(fw_path=fw_path)
    emu.boot()
    emu.run_ms(1200, step_ms=100, insns_per_step=300_000)
    emu.open_menu()
    emu.run_ms(300)
    emu.open_menu()
    emu.run_ms(300)
    for _ in range(4):
        emu.menu_down()
        emu.run_ms(180)
    emu.open_menu()
    emu.run_ms(600)
    assert emu.get_current_theme_id() == 5
    return emu


def test_gate3_lzo1x_bitexact_against_plc() -> None:
    """Verify pure-Python lzo1x_compress bit-for-bit against stock 0x0803FE2C AND lzo1x_validate()."""
    assert crc16_ccitt_false(b"123456789") == 0x29B1

    rng = random.Random(1337)
    # High-offset M4 test: two identical 128-byte blocks separated by > 16,384 bytes of noise
    m4_marker = bytes((i * 37) & 0xFF for i in range(128))
    m4_noise = rng.randbytes(18_000)
    m4_payload = m4_marker + m4_noise + m4_marker + rng.randbytes(64)

    ui_frame_raw = image_to_rgb565_le(_make_ui_mockup_frame(0.49, "01:42"))

    cases: list[tuple[str, bytes]] = []
    for ln in (1, 2, 3, 4, 15, 16, 17, 18, 19, 238, 239, 273, 274, 1024):
        cases.append((f"seq_{ln}", bytes(i % 251 for i in range(ln))))
    cases.extend([
        ("solid_rgb565_full", b"\x1F\xF8" * (LCD_WIDTH * LCD_HEIGHT)),
        ("pattern_4b", b"\x12\x34\x56\x78" * 1024),
        ("gradient_10k", bytes((i // 3) & 0xFF for i in range(10_000))),
        ("random_4k", rng.randbytes(4096)),
        ("checkerboard", (b"\xFF\xFF\x00\x00" * 80 + b"\x00\x00\xFF\xFF" * 80) * 86),
        ("m4_high_offset", m4_payload),
        ("ui_mockup_full", ui_frame_raw),
    ])

    # 1. Bit-exactness against stock 0x0803FE2C in Unicorn
    emu_stock = QK80PLCEmulator()
    for name, raw in cases:
        comp = lzo1x_compress(raw)
        dec, rc = _stock_lzo1x_decompress_in_unicorn(emu_stock, comp, len(raw))
        assert rc == 0, f"{name}: stock lzo1x_decompress returned rc={rc}"
        assert dec == raw, f"{name}: decompressed output mismatch (got {len(dec)} B vs {len(raw)} B)"
        if name == "ui_mockup_full":
            ratio = len(comp) / len(raw)
            print(f"ui_mockup_full LZO1X: {len(comp):,} / {len(raw):,} B ({ratio*100:.1f}%)")
            assert ratio < 0.35, f"Expected strong UI compression (<35%), got {ratio*100:.1f}%"
        if name == "solid_rgb565_full":
            assert len(comp) < 2000, f"Expected tiny solid fill, got {len(comp)} B"

    # 2. Verify live firmware's strict lzo1x_validate() + rendering accepts M2/M3/M4/UI/noise streams
    emu_live = _boot_live_and_enter_theme()
    emu_live.periph.qspi.reset_counters()
    for name, raw, w, h in [
        ("solid", b"\x1F\xF8" * (320 * 172), 320, 172),
        ("pattern_4b", b"\x00\x07\xF8\x00" * (160 * 20), 320, 20),
        ("m4_rect", m4_payload[: 320 * 60 * 2], 320, 60),
        ("ui_mockup", ui_frame_raw, 320, 172),
    ]:
        comp = lzo1x_compress(raw)
        inner = build_inner_packet(0, 0, w, h, OP_LZO1X, 1, comp)
        emu_live.send_iamt(inner, outer_w=OUTER_W, outer_h=OUTER_H, hdr_u16=len(comp))
        emu_live.run_ms(120, step_ms=60, insns_per_step=300_000)
        assert emu_live.periph.reset_requested is False, f"Reset on {name}"

    # Verify UI mockup's top-left pixel (dark bg) and right-column title bar (bright white) rendered properly
    lcd_img = emu_live.get_image()
    assert max(lcd_img.getpixel((2, 2))) < 25
    assert min(lcd_img.getpixel((180, 50))) > 230
    assert emu_live.periph.qspi.erase_count == 0
    assert emu_live.periph.qspi.program_count == 0


def test_gate3_canvas_dirty_rect_and_visual() -> None:
    """Verify LiveCanvas dirty-rect diffing, dedup, standby config, heartbeat, and clean disconnect."""
    SCRATCH.mkdir(parents=True, exist_ok=True)
    emu = _boot_live_and_enter_theme()
    emu.periph.qspi.reset_counters()
    emu.upload_overlay_events.clear()

    frame1 = _make_ui_mockup_frame(0.49, "01:42")
    frame2 = _make_ui_mockup_frame(0.51, "01:43")

    with LiveCanvas(EmulatorTransport(emu, pump_ms=150)) as canvas:
        r1 = canvas.push(frame1)
        assert r1 is not None and r1["op"] == OP_LZO1X and r1["rect"] == (0, 0, LCD_WIDTH, LCD_HEIGHT)
        assert r1["wire_bytes"] < 35_000
        img1 = emu.get_image()
        emu.save_screenshot(SCRATCH / "gate3_frame1.png")
        print(f"Frame 1: {r1}")

        # Identical frame -> skipped completely
        r_dup = canvas.push(frame1)
        assert r_dup is None and canvas.stats.frames_skipped == 1

        # Progress bar + timestamp delta -> tiny dirty rect!
        r2 = canvas.push(frame2)
        assert r2 is not None
        _x, _y, w, h = r2["rect"]
        assert w * h < LCD_WIDTH * LCD_HEIGHT * 0.25, f"Dirty rect too large: {r2['rect']}"
        assert r2["wire_bytes"] < 4_000, f"Dirty wire payload too large: {r2['wire_bytes']}"
        img2 = emu.get_image()
        emu.save_screenshot(SCRATCH / "gate3_frame2.png")
        assert _mean_abs_diff(img1, img2) > 0.01
        print(f"Frame 2: {r2}")

        canvas.set_standby("Music paused", timeout_s=5)
        canvas.heartbeat()

    # Context exit sent op=0x02 disconnect -> allow LVGL redraw to standby screen
    emu.run_ms(400, step_ms=50, insns_per_step=400_000)
    standby = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate3_standby.png")
    assert _mean_abs_diff(standby, img2) > 3.0
    assert emu.periph.qspi.erase_count == 0
    assert emu.periph.qspi.program_count == 0
    assert emu.upload_overlay_events == []


class _FakeMasterSerial:
    """Models Master v1.1.1's exact CDC 0xE0/0xE1/0xE2 IAMT relay & header-strip state machine."""

    def __init__(self, *, flow: bool = True, reject_hdr: bool = False) -> None:
        self.flow = flow
        self.reject_hdr = reject_hdr
        self.is_open = True
        self.tx_packets: list[bytes] = []
        self.rx_queue: list[bytes] = []
        self.hdr_seen = False
        self.hdr_len = 0
        self.total_size = 0
        self.forwarded_inner = bytearray()
        self.cancels = 0
        self.e1_packets: list[tuple[int, int, bytes]] = []

    def write(self, data: bytes) -> int:
        assert len(data) == CDC_PACKET_SIZE
        self.tx_packets.append(bytes(data))
        cmd = data[0]
        if cmd == CDC_FILE_INFO:
            hdr = data[1:21]
            assert hdr[:4] == b"IAMT"
            assert struct.unpack_from("<H", hdr, 4)[0] == 20
            assert struct.unpack_from("<H", hdr, 6)[0] == 20
            self.total_size = struct.unpack_from("<I", hdr, 8)[0]
            self.hdr_len = 20
            self.hdr_seen = False
            self.forwarded_inner.clear()
            self.e1_packets.clear()
            resp = bytearray(CDC_PACKET_SIZE)
            resp[0] = cmd
            resp[1:21] = hdr
            resp[21] = CDC_ERR_FLAG if self.reject_hdr else 0
            resp[22] = 1 if self.flow else 0
            self.rx_queue.append(bytes(resp))
        elif cmd == CDC_FILE_BUFFER:
            off = struct.unpack_from(">I", data, 1)[0]
            ln = data[5]
            chunk = data[6 : 6 + ln]
            self.e1_packets.append((off, ln, bytes(chunk)))
            if not self.hdr_seen:
                # Master v1.1.1 strips hdr_len (20 B) from the initial buffer transfer
                assert ln >= self.hdr_len
                self.forwarded_inner.extend(chunk[self.hdr_len :])
                self.hdr_seen = True
            else:
                self.forwarded_inner.extend(chunk)
            if self.flow:
                resp = bytearray(CDC_PACKET_SIZE)
                resp[0] = cmd
                resp[1 : 6 + ln] = data[1 : 6 + ln]
                self.rx_queue.append(bytes(resp))
        elif cmd == CDC_FILE_CANCEL:
            self.cancels += 1
        return len(data)

    def flush(self) -> None:
        pass

    def read(self, n: int) -> bytes:
        assert n == CDC_PACKET_SIZE
        if not self.rx_queue:
            return b""
        return self.rx_queue.pop(0)

    def close(self) -> None:
        self.is_open = False


def test_gate3_cdc_wire_framing() -> None:
    """Verify CDCTransport matches Master v1.1.1's exact 0xE0/0xE1/0xE2 IAMT relay rules."""
    # 1. Tiny 12-byte heartbeat packet (0x03)
    fake = _FakeMasterSerial(flow=True)
    tr = CDCTransport(ser=fake)
    hb = build_inner_packet(0, 0, 0, 0, 0x03, 7)
    tr.send_iamt(hb, hdr_u16=0)

    hdr = fake.tx_packets[0][1:21]
    assert struct.unpack_from("<H", hdr, 12)[0] == OUTER_W
    assert struct.unpack_from("<H", hdr, 14)[0] == OUTER_H
    assert struct.unpack_from("<H", hdr, 16)[0] == 0
    assert struct.unpack_from("<H", hdr, 18)[0] == 0
    assert fake.e1_packets[0][0] == 0 and fake.e1_packets[0][1] == 20
    assert fake.e1_packets[1][0] == 20 and fake.e1_packets[1][1] == len(hb)
    assert bytes(fake.forwarded_inner) == hb

    # 2. Multi-KB compressed frame with hdr_u16 == len(payload)
    payload = bytes(range(256)) * 12
    frame_inner = build_inner_packet(10, 20, 40, 30, OP_LZO1X, 42, payload)
    tr.send_iamt(frame_inner, hdr_u16=len(payload))
    hdr2 = fake.tx_packets[-len(fake.e1_packets) - 1][1:21]
    assert struct.unpack_from("<H", hdr2, 16)[0] == len(payload)
    assert fake.e1_packets[0][0] == 0 and fake.e1_packets[0][1] == 20
    assert all(ln <= 56 for _, ln, _ in fake.e1_packets)
    assert bytes(fake.forwarded_inner) == frame_inner

    # 3. Rejected header raises RuntimeError
    bad_fake = _FakeMasterSerial(reject_hdr=True)
    with pytest.raises(RuntimeError, match="rejected"):
        CDCTransport(ser=bad_fake).send_iamt(hb)

    # 4. Bad echo mid-transfer sends 0xE2 cancel
    class _BadEchoSerial(_FakeMasterSerial):
        def read(self, n: int) -> bytes:
            resp = bytearray(super().read(n))
            if resp and resp[0] == CDC_FILE_BUFFER:
                resp[1] ^= 0xFF
            return bytes(resp)

    err_fake = _BadEchoSerial(flow=True)
    with pytest.raises(RuntimeError, match="echo"):
        CDCTransport(ser=err_fake).send_iamt(hb)
    assert err_fake.cancels >= 1


def test_gate3_soak_30min_virtual_time() -> None:
    """30+ minute virtual-time continuous streaming soak test: zero leaks, safe SP, zero QSPI."""
    SCRATCH.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    emu = _boot_live_and_enter_theme()
    emu.periph.qspi.reset_counters()
    emu.upload_overlay_events.clear()

    heap_start = _heap_end(emu)
    min_sp = 0x20080000
    target_ms = 1_800_000  # 30 minutes virtual time
    start_ms = emu.periph.virtual_ms

    canvas = LiveCanvas(EmulatorTransport(emu, pump_ms=0), auto_disconnect=False)
    # Initial full frame
    first_img = _make_ui_mockup_frame(0.0, "00:00")
    canvas.push(first_img, force_full=True)
    emu.run_ms(120, step_ms=60, insns_per_step=300_000)

    # Pre-render 5 alternating full track frames & progress updates for speed
    track_arts = [
        ((255, 75, 62), 0),
        ((60, 195, 255), 40),
        ((130, 235, 110), 80),
        ((245, 175, 60), 120),
        ((200, 110, 255), 160),
    ]
    step_idx = 0
    while (emu.periph.virtual_ms - start_ms) < target_ms:
        # Advance 8 seconds in 1,000 ms WDT-friendly superloop ticks (< 10s idle timeout)
        for _ in range(8):
            emu.run_ms(1000, step_ms=1000, insns_per_step=50_000)
            sp = emu.uc.reg_read(UC_ARM_REG_SP)
            if 0x20000000 <= sp < min_sp:
                min_sp = sp
            assert emu.periph.reset_requested is False, (
                f"Unexpected reset ({emu.periph.reset_reason}) at t={emu.periph.virtual_ms} ms"
            )

        # Every 5 minutes switch track (full frame); otherwise send progress dirty-rect or heartbeat
        if step_idx > 0 and step_idx % 30 == 0:
            accent, shift = track_arts[(step_idx // 30) % len(track_arts)]
            canvas.push(_make_ui_mockup_frame(0.05, "00:10", accent=accent, art_shift=shift), force_full=True)
        elif step_idx % 3 == 0:
            canvas.heartbeat()
        else:
            accent, shift = track_arts[(step_idx // 30) % len(track_arts)]
            elapsed_s = (step_idx * 10) % 208
            lbl = f"{elapsed_s // 60:02d}:{elapsed_s % 60:02d}"
            canvas.push(_make_ui_mockup_frame(elapsed_s / 208.0, lbl, accent=accent, art_shift=shift))

        if step_idx == 60:
            canvas.set_standby("Soak active", timeout_s=20)
        step_idx += 1

    # Capture active streamed frame before disconnect
    emu.run_ms(150, step_ms=50, insns_per_step=300_000)
    active_end_img = emu.get_image()

    # Clean disconnect -> standby screen restored
    canvas.disconnect()
    emu.run_ms(400, step_ms=50, insns_per_step=400_000)
    standby_end_img = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate3_soak_end_standby.png")

    heap_end = _heap_end(emu)
    wall_s = time.monotonic() - t0
    print(
        f"Soak DONE: virtual={(emu.periph.virtual_ms - start_ms)/60000:.1f} min, "
        f"wall={wall_s:.1f}s, heap=0x{heap_start:08X}->0x{heap_end:08X}, "
        f"min_sp=0x{min_sp:08X}, stats={canvas.stats}"
    )

    assert (emu.periph.virtual_ms - start_ms) >= target_ms
    assert emu.periph.reset_requested is False
    assert emu.periph.wdt_expired is False
    assert heap_end == heap_start, f"Heap leak detected: 0x{heap_start:08X} -> 0x{heap_end:08X}"
    assert min_sp > 0x2007B000, f"Stack headroom too low: min_sp=0x{min_sp:08X}"
    assert emu.periph.qspi.erase_count == 0
    assert emu.periph.qspi.program_count == 0
    assert emu.upload_overlay_events == []
    assert _mean_abs_diff(standby_end_img, active_end_img) > 3.0

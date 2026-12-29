"""Gate 2 adversarial test suite for QK80 MK2 5th 'Live' theme custom PLC firmware."""

from __future__ import annotations

import os
import struct
from pathlib import Path

import pytest
from PIL import Image, ImageChops
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_SP

from emu import QK80PLCEmulator
from emu.machine import (
    KEY_BKSP,
    KEY_ESC,
    KEY_SCR_HOME,
    KEY_SPACE,
    build_iamt_packet,
)
from emu.peripherals import LCD_HEIGHT, LCD_WIDTH
from tools.build_uf2 import build_live_firmware

SCRATCH = Path("scratch")
LIVE_BIN = Path("build/qk80mk2_plc_live.bin")


def _rgb565_le(r: int, g: int, b: int) -> bytes:
    pix = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
    return struct.pack("<H", pix)


def _lzo1x_encode_literal(data: bytes) -> bytes:
    """Minimal spec-compliant LZO1X encoder using literal run + EOF (0x11 0x00 0x00).
    For Phase 2 testing against stock 0x0803FE2C; full match-compressing LZO1X comes in Phase 3."""
    n = len(data)
    out = bytearray()
    if n <= 238:
        out.append(17 + n)
        out.extend(data)
    else:
        # First literal chunk: 238 B (token = 255)
        out.append(0)
        rem = n - 3
        while rem > 255:
            out.append(0)
            rem -= 255
        out.append(rem)
        out.extend(data)
    # Wait: for n <= 238 with initial token > 17, first_literal_run MUST be followed by a match/EOF!
    # Cleanest universally valid LZO1X literal-only encoding (starting with t == 0 -> t+3 bytes):
    out = bytearray()
    if n < 4:
        out.append(17 + n)
        out.extend(data)
    elif n <= 18:
        out.append(n - 3)
        out.extend(data)
    else:
        out.append(0)
        rem = n - 18
        while rem > 255:
            out.append(0)
            rem -= 255
        out.append(rem)
        out.extend(data)
    # LZO1X EOF marker (M4 with offset == 0)
    out.extend(b"\x11\x00\x00")
    return bytes(out)


def _lzo1x_encode_rle_match(pattern_2b: bytes, pixel_count: int) -> bytes:
    """Encode a solid-color RGB565 span using LZO1X literals + M2/M3 back-references
    so stock 0x0803FE2C match-copying AND lzo1x_validate back-ref checking are exercised."""
    assert len(pattern_2b) == 2 and pixel_count >= 16
    raw = pattern_2b * pixel_count
    # Emit first 4 literal bytes (token 17+4 = 21 -> actually use 0x01 for 4 literal bytes: 1 + 3 = 4)
    out = bytearray()
    out.append(1)  # literal count = 1 + 3 = 4
    out.extend(raw[:4])
    rem = len(raw) - 4
    # Emit M3 match (off=2, repeat last 2 bytes) in chunks of up to 255+31+2 = 288 bytes
    # Wait: M3 token 0x20 | 0 -> extended len (len-2-31), followed by b0=(off_lo<<2)|lit_cnt, b1=off_hi.
    # For M3 offset=2: m_off = 1 + (b0>>2) + (b1<<6) = 2 -> b0>>2 = 1 -> b0 = 4, b1 = 0, lit_cnt = 0.
    while rem >= 4:
        chunk = min(rem, 250)
        if chunk <= 33:
            out.append(0x20 | (chunk - 2))
        else:
            out.append(0x20)
            ext = chunk - 2 - 31
            while ext > 255:
                out.append(0)
                ext -= 255
            out.append(ext)
        out.extend(b"\x04\x00")  # offset = 2, trailing literals = 0
        rem -= chunk
    if rem > 0:
        # Finish remaining 1..3 bytes as a trailing M4? No, emit EOF with 0 literals by trimming M3 above,
        # OR encode literal run if rem==3 (M1). Simpler: keep pixel_count so rem % 2 == 0 and chunk >= 4.
        # Handle rem == 2 via M3 with len=2? M3 min len is 3; use M2 (len=2, off=2 -> t = (0<<5)|(1<<2) = 0x44, next=0 -> off = 1 + 1 = 2, len = 2)!
        assert rem == 2
        out.extend(b"\x44\x00")
    out.extend(b"\x11\x00\x00")
    return bytes(out)


def _mean_abs_diff(a: Image.Image, b: Image.Image) -> float:
    diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
    hist = diff.histogram()
    total = sum((i % 256) * c for i, c in enumerate(hist))
    return total / (LCD_WIDTH * LCD_HEIGHT * 3)


def _heap_end(emu: QK80PLCEmulator) -> int:
    return struct.unpack_from("<I", emu.uc.mem_read(0x20000950, 4))[0]


@pytest.fixture(scope="module")
def live_fw_bytes() -> bytes:
    out_bin, _out_uf2 = build_live_firmware(verbose=True)
    return out_bin.read_bytes()


def _boot_live(fw_bytes: bytes, *, route_faults: bool = False) -> QK80PLCEmulator:
    emu = QK80PLCEmulator(fw_bytes=fw_bytes, route_faults_to_vector=route_faults)
    emu.boot()
    emu.run_ms(1200, step_ms=100, insns_per_step=300_000)
    return emu


def _select_live_theme(emu: QK80PLCEmulator, *, save_menu_shot: bool = False) -> None:
    emu.open_menu()
    emu.run_ms(300)
    emu.open_menu()
    emu.run_ms(300)
    # Default (idx 0) -> 4x Down -> Live (idx 4, theme_id=5)
    for _ in range(4):
        emu.menu_down()
        emu.run_ms(180)
    if save_menu_shot:
        emu.save_screenshot(SCRATCH / "gate2_themes_menu_live.png")
    emu.open_menu()
    emu.run_ms(600)


def test_gate2_fresh_boot_stock_default_and_wdt(live_fw_bytes: bytes) -> None:
    """Patched firmware boots into unmodified Default theme (id=1), enables WDT, clears BPR6 after 2s."""
    emu = _boot_live(live_fw_bytes)
    assert emu.get_current_theme_id() == 1, f"Expected Default theme (1), got {emu.get_current_theme_id()}"
    assert emu.periph.wdt_enabled is True, "WDT was not enabled at early boot!"
    assert emu.periph.ertc_bpr[6] == 1, f"Expected BPR6=1 before 2s healthy window, got {emu.periph.ertc_bpr[6]}"

    # Run past 2s healthy superloop window
    emu.run_ms(1200, step_ms=100, insns_per_step=300_000)
    assert emu.periph.ertc_bpr[6] == 0, f"Expected BPR6=0 after 2s healthy window, got {emu.periph.ertc_bpr[6]}"
    assert emu.periph.reset_requested is False


def test_gate2_parachute_hardfault_stackless(live_fw_bytes: bytes) -> None:
    """Intentional crash with corrupted SP enters fault_to_bootloader -> BPR5=0xF04669EF + SYSRESETREQ."""
    emu = _boot_live(live_fw_bytes, route_faults=True)
    # Corrupt SP to unaligned low SRAM to prove zero-stack HardFault handler works!
    emu.uc.reg_write(UC_ARM_REG_SP, 0x20000004)
    # Execute UDF #0 at sentinel page (0x09000200) -> triggers fault vector 3 (HardFault)
    emu.uc.mem_write(0x09000200, bytes([0x00, 0xDE, 0x00, 0xBF]))
    emu.uc.reg_write(UC_ARM_REG_PC, 0x09000201)
    emu._run_slice(100)

    assert emu.fault_vector_hits == 1
    assert emu.periph.bpr5_write_bpwen is True
    assert emu.periph.ertc_bpr[5] == 0xF04669EF
    assert emu.periph.ertc_bpr[6] == 0
    assert emu.periph.reset_requested is True
    assert emu.periph.reset_reason == "SYSRESETREQ"


def test_gate2_parachute_wdt_3_strike_bootloop(live_fw_bytes: bytes) -> None:
    """Infinite loop triggers WDT resets across 2 boots, then 3rd boot jumps straight to bootloader."""
    emu = QK80PLCEmulator(fw_bytes=live_fw_bytes, auto_handshake=False)

    # Plant an infinite loop (`b .` = 0xE7FE) executed right when superloop top is reached
    def hang_on_superloop(uc, addr, size, ud):
        uc.mem_write(0x09000300, bytes([0xFE, 0xE7]))  # b .
        uc.reg_write(UC_ARM_REG_PC, 0x09000301)

    h = emu.uc.hook_add(4, hang_on_superloop, begin=0x080170CE, end=0x080170CE)

    # Boot 1: WDT expires after ~4s, BPR6 == 1
    emu.boot()
    emu.run_ms(5000, step_ms=250, insns_per_step=50_000)
    assert emu.periph.reset_requested is True and emu.periph.reset_reason == "WDT"
    assert emu.periph.ertc_bpr[6] == 1

    # Boot 2: WDT expires after ~4s, BPR6 == 2
    emu.warm_reset()
    emu.boot()
    emu.run_ms(5000, step_ms=250, insns_per_step=50_000)
    assert emu.periph.reset_requested is True and emu.periph.reset_reason == "WDT"
    assert emu.periph.ertc_bpr[6] == 2

    # Boot 3: hook_early_boot_wdt sees strike 3 -> immediate bootloader entry BEFORE superloop!
    emu.uc.hook_del(h)
    emu.warm_reset()
    emu._run_slice(5_000_000)
    assert emu.periph.bpr5_write_bpwen is True
    assert emu.periph.ertc_bpr[5] == 0xF04669EF
    assert emu.periph.ertc_bpr[6] == 0
    assert emu.periph.reset_requested is True
    assert emu.periph.reset_reason == "SYSRESETREQ"


def test_gate2_parachute_early_rescue_key_combo(live_fw_bytes: bytes) -> None:
    """Holding Esc+Bksp+Space during first 3s of boot forces bootloader entry."""
    emu = QK80PLCEmulator(fw_bytes=live_fw_bytes)
    emu.boot()
    # Hold Esc (0,0) + Bksp (1,14) + Space (5,6)
    buf = bytearray(12)
    for row, col in (KEY_ESC, KEY_BKSP, KEY_SPACE):
        w = struct.unpack_from("<H", buf, row * 2)[0] | (1 << col)
        struct.pack_into("<H", buf, row * 2, w)
    emu.send_keys(bytes(buf))
    emu.run_ms(200)

    assert emu.periph.bpr5_write_bpwen is True
    assert emu.periph.ertc_bpr[5] == 0xF04669EF
    assert emu.periph.ertc_bpr[6] == 0
    assert emu.periph.reset_requested is True
    assert emu.periph.reset_reason == "SYSRESETREQ"


def test_gate2_live_theme_ui_persistence_and_stock_compat(live_fw_bytes: bytes) -> None:
    """5th 'Live' theme appears in menu, shows standby, persists across reboot, & stock themes/apps work."""
    SCRATCH.mkdir(parents=True, exist_ok=True)
    emu = _boot_live(live_fw_bytes)
    emu.periph.qspi.reset_counters()

    # Select Live theme via real menu clicks
    _select_live_theme(emu, save_menu_shot=True)
    assert emu.get_current_theme_id() == 5, f"Expected Live theme_id=5, got {emu.get_current_theme_id()}"
    standby_img = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate2_live_standby.png")

    heap_live = _heap_end(emu)
    print(f"Live active heap_end=0x{heap_live:08X}")
    assert heap_live < 0x20079000, f"Heap too close to custom .bss @ 0x2007A000: 0x{heap_live:08X}"

    # Wait past stock eeconfig's 4-second wear-leveling debounce flush before rebooting
    emu.run_ms(5000, step_ms=250, insns_per_step=100_000)

    # Verify warm reset persists directly into Live theme (id=5)
    emu.warm_reset(preserve_bpr=True, preserve_eeconfig=True)
    emu.boot()
    emu.run_ms(1500, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 5, f"Expected reboot persistence into theme 5, got {emu.get_current_theme_id()}"
    emu.save_screenshot(SCRATCH / "gate2_live_after_reboot.png")

    # Cycle across ALL 5 themes repeatedly (2 rounds: 5->4->3->2->1->2->3->4->5) and verify no crashes & stable heap
    visited_themes: list[int] = [emu.get_current_theme_id()]
    heaps: list[int] = []
    for _round in range(2):
        for direction in ("up", "down"):
            for _ in range(4):
                emu.open_menu(); emu.run_ms(250)
                emu.open_menu(); emu.run_ms(250)
                if direction == "up":
                    emu.menu_up()
                else:
                    emu.menu_down()
                emu.run_ms(150)
                emu.open_menu(); emu.run_ms(500)
                visited_themes.append(emu.get_current_theme_id())
                heaps.append(_heap_end(emu))
                assert emu.periph.reset_requested is False
    print("Visited themes:", visited_themes)
    print("Theme cycle heap_ends:", [hex(h) for h in heaps])
    assert set(visited_themes) == {1, 2, 3, 4, 5}, f"Expected all 5 themes visited, got {visited_themes}"
    assert max(heaps) < 0x20079000, f"Heap approached 0x2007A000: max=0x{max(heaps):08X}"

    # Verify UART 0x60 still works on patched firmware
    emu.send_ota_enter()
    assert emu.periph.ertc_bpr[5] == 0xF04669EF
    assert emu.periph.reset_requested is True and emu.periph.reset_reason == "SYSRESETREQ"


def test_gate2_live_streaming_ops_and_timeout(live_fw_bytes: bytes) -> None:
    """Test raw (0x00), LZO1X (0x01), heartbeat (0x03), timeout, custom text (0x04), disconnect (0x02)."""
    SCRATCH.mkdir(parents=True, exist_ok=True)
    emu = _boot_live(live_fw_bytes)
    _select_live_theme(emu)
    emu.periph.qspi.reset_counters()
    emu.upload_overlay_events.clear()

    standby_img = emu.get_image()

    # 1. op=0x00: full-screen raw RGB565 dark navy background (0x10, 0x20, 0x40)
    raw_bg = _rgb565_le(0x10, 0x20, 0x40) * (LCD_WIDTH * LCD_HEIGHT)
    pkt0 = build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 1, raw_bg)
    emu.send_iamt(pkt0, outer_w=LCD_WIDTH, outer_h=LCD_HEIGHT)
    emu.run_ms(120)

    # 2. op=0x01: partial LZO1X RLE dirty rect (bright cyan bar at x=20, y=40, w=280, h=40)
    cyan_rle = _lzo1x_encode_rle_match(_rgb565_le(0x00, 0xE5, 0xFF), 280 * 40)
    pkt1 = build_iamt_packet(20, 40, 280, 40, 0x01, 2, cyan_rle)
    emu.send_iamt(pkt1, outer_w=280, outer_h=40, hdr_u16=len(cyan_rle))
    emu.run_ms(120)

    # 3. op=0x00: small partial dirty rect (bright coral square at x=40, y=100, w=80, h=50)
    coral_raw = _rgb565_le(0xFF, 0x55, 0x44) * (80 * 50)
    pkt2 = build_iamt_packet(40, 100, 80, 50, 0x00, 3, coral_raw)
    emu.send_iamt(pkt2, outer_w=80, outer_h=50)
    emu.run_ms(150)

    stream_img = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate2_live_stream.png")

    # Verify exact pixels for background, LZO1X cyan rect, and raw coral rect
    bg_px = stream_img.getpixel((5, 5))
    cyan_px = stream_img.getpixel((160, 60))
    coral_px = stream_img.getpixel((80, 125))
    print(f"Live pixels: bg={bg_px} cyan(LZO1X)={cyan_px} coral(raw)={coral_px}")
    assert abs(bg_px[0] - 0x10) <= 12 and abs(bg_px[1] - 0x20) <= 12 and abs(bg_px[2] - 0x40) <= 12
    assert cyan_px[0] < 20 and cyan_px[1] > 210 and cyan_px[2] > 240
    assert coral_px[0] > 240 and 60 < coral_px[1] < 110 and 45 < coral_px[2] < 95

    # 4. op=0x03 heartbeat keeps stream alive past 5s + 5s = 10s
    emu.run_ms(6000, step_ms=500, insns_per_step=120_000)
    hb = build_iamt_packet(0, 0, 0, 0, 0x03, 4)
    emu.send_iamt(hb, outer_w=0, outer_h=0)
    emu.run_ms(6000, step_ms=500, insns_per_step=120_000)
    assert _mean_abs_diff(emu.get_image(), stream_img) < 1.0, "Heartbeat failed to keep stream alive!"

    # 5. Let 10s idle timeout elapse -> must show "Stream disconnected" standby screen
    emu.run_ms(5000, step_ms=500, insns_per_step=120_000)
    emu.run_ms(400, step_ms=50, insns_per_step=400_000)
    disc_img = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate2_live_disconnected.png")
    assert _mean_abs_diff(disc_img, stream_img) > 5.0, "Idle timeout did not restore standby screen!"

    # 6. op=0x04 custom standby text + 3s timeout, then op=0x02 explicit disconnect
    cfg_payload = struct.pack("<H", 3) + b"PC app paused"
    cfg_pkt = build_iamt_packet(0, 0, 0, 0, 0x04, 5, cfg_payload)
    emu.send_iamt(cfg_pkt, outer_w=0, outer_h=0, hdr_u16=len(cfg_payload))
    emu.run_ms(300, step_ms=50, insns_per_step=400_000)
    custom_standby_img = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate2_live_custom_standby.png")
    assert _mean_abs_diff(custom_standby_img, disc_img) > 0.2

    # Bring stream back and explicitly disconnect via op=0x02
    emu.send_iamt(pkt2, outer_w=80, outer_h=50)
    emu.run_ms(250, step_ms=50, insns_per_step=400_000)
    assert _mean_abs_diff(emu.get_image(), custom_standby_img) > 5.0, "Stream did not resume after standby!"
    emu.send_iamt(build_iamt_packet(0, 0, 0, 0, 0x02, 6), outer_w=0, outer_h=0)
    emu.run_ms(400, step_ms=50, insns_per_step=400_000)
    assert _mean_abs_diff(emu.get_image(), stream_img) > 5.0, "Explicit disconnect did not restore standby!"
    # Compare bottom status band (big 47 px seconds digit may have ticked forward)
    status_box = (0, 124, LCD_WIDTH, LCD_HEIGHT)
    assert _mean_abs_diff(emu.get_image().crop(status_box), custom_standby_img.crop(status_box)) < 1.0, (
        "Explicit disconnect did not match custom standby status!"
    )

    # Zero QSPI flash wear & zero Loading... overlay across all IAMT operations!
    assert emu.periph.qspi.erase_count == 0
    assert emu.periph.qspi.program_count == 0
    assert emu.upload_overlay_events == []


def test_gate2_stock_abkt_and_flappy_compat(live_fw_bytes: bytes) -> None:
    """Patched firmware preserves stock ABKT upload, QSPI writes, Loading..., and Flappy Bird."""
    from tests.test_gate1_stock import _build_quadrant_abkt

    emu = _boot_live(live_fw_bytes)
    emu.periph.qspi.reset_counters()
    emu.upload_overlay_events.clear()

    # Stock ABKT upload on Default theme
    emu.send_abkt(_build_quadrant_abkt())
    emu.run_ms(800, step_ms=100, insns_per_step=400_000)
    assert 1 in emu.upload_overlay_events and 0 in emu.upload_overlay_events
    assert 10 in emu.periph.qspi.erased_blocks and emu.periph.qspi.program_count > 0

    img = emu.get_image()
    tl = img.getpixel((120, 40))
    tr = img.getpixel((280, 40))
    bl = img.getpixel((40, 130))
    br = img.getpixel((280, 130))
    assert tl[0] > 200 and tl[1] < 40 and tl[2] < 40, f"ABKT TL should be Red, got {tl}"
    assert tr[1] > 200 and tr[0] < 40 and tr[2] < 40, f"ABKT TR should be Green, got {tr}"
    assert bl[2] > 200 and bl[0] < 40 and bl[1] < 40, f"ABKT BL should be Blue, got {bl}"
    assert br[0] > 200 and br[1] > 200 and br[2] < 40, f"ABKT BR should be Yellow, got {br}"

    # Stock Apps -> Flappy Bird
    emu.open_menu(); emu.run_ms(300)
    emu.menu_right(); emu.run_ms(250)
    emu.open_menu(); emu.run_ms(250)
    emu.open_menu(); emu.run_ms(500)
    fb_before = emu.get_image()
    for _ in range(3):
        emu.press_key(*KEY_SPACE, hold_ms=60, release_ms=140)
        emu.run_ms(180)
    fb_after = emu.get_image()
    assert _mean_abs_diff(fb_before, fb_after) > 0.5, "Flappy Bird did not animate on patched firmware!"
    assert emu.periph.reset_requested is False


def test_gate2_iamt_adversarial_fuzz(live_fw_bytes: bytes) -> None:
    """Fuzz IAMT with bad CRC, truncated, out-of-bounds, unknown ops, and garbage LZO1X."""
    emu = _boot_live(live_fw_bytes)
    _select_live_theme(emu)
    emu.periph.qspi.reset_counters()
    emu.upload_overlay_events.clear()

    # Valid baseline frame (green 320x172) — wait for LVGL flush and confirm green pixels
    green_raw = _rgb565_le(0x00, 0xAA, 0x00) * (LCD_WIDTH * LCD_HEIGHT)
    emu.send_iamt(build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 0, green_raw))
    emu.run_ms(250, step_ms=50, insns_per_step=300_000)
    baseline = emu.get_image()
    assert baseline.getpixel((160, 86))[1] > 150, f"Baseline not rendered green: {baseline.getpixel((160, 86))}"

    bad_cases: list[tuple[str, bytes, int]] = [
        ("bad_crc", build_iamt_packet(0, 0, 4, 4, 0x00, 1, b"\xFF" * 32, crc_override=0xBEEF), 0),
        ("truncated_hdr", b"\x01\x02\x03", 0),
        ("truncated_pay", build_iamt_packet(0, 0, 10, 10, 0x00, 2, b"\xAA" * 16), 0),
        ("zero_w", build_iamt_packet(0, 0, 0, 10, 0x00, 3, b""), 0),
        ("zero_h", build_iamt_packet(0, 0, 10, 0, 0x00, 4, b""), 0),
        ("huge_w", build_iamt_packet(0, 0, 9999, 10, 0x00, 5, b"\x00" * 64), 0),
        ("x_plus_w_oob", build_iamt_packet(300, 0, 40, 10, 0x00, 6, b"\x00" * 800), 0),
        ("y_plus_h_oob", build_iamt_packet(0, 170, 10, 10, 0x00, 7, b"\x00" * 200), 0),
        ("unknown_op_99", build_iamt_packet(0, 0, 0, 0, 0x99, 8, b"hello"), 5),
        ("lzo_random", build_iamt_packet(0, 0, 16, 16, 0x01, 9, bytes(range(64))), 64),
        ("lzo_oob_backref", build_iamt_packet(0, 0, 16, 16, 0x01, 10, b"\x01ABCD\xFF\xFF\x11\x00\x00"), 10),
        ("lzo_missing_eof", build_iamt_packet(0, 0, 4, 4, 0x01, 11, _lzo1x_encode_literal(b"\x00" * 32)[:-3]), 33),
        ("lzo_runaway_len", build_iamt_packet(0, 0, 4, 4, 0x01, 12, b"\x00\x00\x00\x00\xFF\x11\x00\x00"), 8),
        ("lzo_wrong_out_sz", build_iamt_packet(0, 0, 8, 8, 0x01, 13, _lzo1x_encode_literal(b"\x00" * 32)), 36),
        ("cfg_too_big", build_iamt_packet(0, 0, 0, 0, 0x04, 14, b"\x00" * 100), 100),
    ]
    for name, pkt, h16 in bad_cases:
        emu.send_iamt(pkt, hdr_u16=h16)
        assert emu.periph.reset_requested is False, f"Crash/reset on fuzz case {name}!"

    emu.run_ms(100)
    # Screen must be completely untouched by all garbage packets
    assert _mean_abs_diff(emu.get_image(), baseline) == 0.0
    assert emu.periph.qspi.erase_count == 0
    assert emu.periph.qspi.program_count == 0
    assert emu.upload_overlay_events == []

    # Valid frame right after fuzzing must still render cleanly
    blue_rect = _rgb565_le(0x00, 0x44, 0xFF) * (60 * 60)
    emu.send_iamt(build_iamt_packet(130, 56, 60, 60, 0x00, 15, blue_rect), outer_w=60, outer_h=60)
    emu.run_ms(100)
    px = emu.get_image().getpixel((160, 86))
    assert px[2] > 200 and px[0] < 30, f"Post-fuzz valid frame failed: {px}"


def test_gate2_1000_consecutive_iamt_updates(live_fw_bytes: bytes) -> None:
    """1,000 consecutive IAMT dirty-rect updates: 0 QSPI writes, 0 Loading..., stable heap."""
    emu = _boot_live(live_fw_bytes)
    _select_live_theme(emu)
    emu.periph.qspi.reset_counters()
    emu.upload_overlay_events.clear()
    heap_start = _heap_end(emu)

    for i in range(1000):
        x = (i * 13) % (LCD_WIDTH - 16)
        y = (i * 7) % (LCD_HEIGHT - 4)
        col = _rgb565_le((i * 5) & 0xFF, (i * 9) & 0xFF, (i * 17) & 0xFF)
        if i % 2 == 0:
            pkt = build_iamt_packet(x, y, 8, 2, 0x00, i & 0xFF, col * 16)
            emu.send_iamt(pkt, outer_w=8, outer_h=2)
        else:
            comp = _lzo1x_encode_rle_match(col, 16)
            pkt = build_iamt_packet(x, y, 8, 2, 0x01, i & 0xFF, comp)
            emu.send_iamt(pkt, outer_w=8, outer_h=2, hdr_u16=len(comp))
        if i % 100 == 99:
            emu.run_ms(20, step_ms=20, insns_per_step=100_000)

    emu.run_ms(100)
    assert emu.periph.reset_requested is False
    assert emu.periph.qspi.erase_count == 0
    assert emu.periph.qspi.program_count == 0
    assert emu.upload_overlay_events == []
    assert _heap_end(emu) == heap_start, (
        f"Heap changed during 1,000 streaming updates: 0x{heap_start:08X} -> 0x{_heap_end(emu):08X}"
    )
    assert _mean_abs_diff(emu.get_image(), Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (0, 0, 0))) > 1.0


def test_gate2_hardware_theme_button_with_abkt(live_fw_bytes: bytes) -> None:
    """Hardware theme button (KEY_SCR_HOME) cycles 1..5..1 cleanly even with ABKT in QSPI."""
    from tests.test_gate1_stock import _build_quadrant_abkt

    emu = _boot_live(live_fw_bytes, route_faults=True)
    emu.send_abkt(_build_quadrant_abkt())
    emu.run_ms(600, step_ms=100, insns_per_step=400_000)
    assert emu.get_current_theme_id() == 1

    # Press KEY_SCR_HOME 10 times: must cycle 2,3,4,5,1,2,3,4,5,1 with zero fault & safe heap
    themes: list[int] = []
    heaps: list[int] = []
    for _ in range(10):
        emu.press_key(*KEY_SCR_HOME)
        emu.run_ms(500, step_ms=100, insns_per_step=300_000)
        themes.append(emu.get_current_theme_id())
        heaps.append(_heap_end(emu))
        assert emu.fault_vector_hits == 0, f"Fault hit during SCR_HOME cycle: themes={themes}"
        assert emu.periph.reset_requested is False, f"Reset during SCR_HOME cycle: themes={themes}"

    print("SCR_HOME themes:", themes)
    print("SCR_HOME heaps :", [hex(h) for h in heaps])
    assert themes == [2, 3, 4, 5, 1, 2, 3, 4, 5, 1]
    assert max(heaps) < 0x20070000, f"Heap surged too high during SCR_HOME cycle: max=0x{max(heaps):08X}"

    # Enter Live via SCR_HOME (1 -> 2 -> 3 -> 4 -> 5), stream a valid IAMT frame, then switch straight to Default+ABKT
    for _ in range(4):
        emu.press_key(*KEY_SCR_HOME)
        emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 5

    raw_bg = _rgb565_le(0x10, 0x20, 0x40) * (LCD_WIDTH * LCD_HEIGHT)
    emu.send_iamt(build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 1, raw_bg))
    emu.run_ms(200, step_ms=50, insns_per_step=300_000)

    emu.press_key(*KEY_SCR_HOME)
    emu.run_ms(800, step_ms=100, insns_per_step=400_000)
    assert emu.get_current_theme_id() == 1
    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False
    assert _heap_end(emu) < 0x20070000, f"Heap surged leaving streamed Live -> Default+ABKT: 0x{_heap_end(emu):08X}"

    img = emu.get_image()
    tl = img.getpixel((120, 40))
    tr = img.getpixel((280, 40))
    bl = img.getpixel((40, 130))
    br = img.getpixel((280, 130))
    assert tl[0] > 200 and tl[1] < 40 and tl[2] < 40, f"ABKT TL should be Red, got {tl}"
    assert tr[1] > 200 and tr[0] < 40 and tr[2] < 40, f"ABKT TR should be Green, got {tr}"
    assert bl[2] > 200 and bl[0] < 40 and bl[1] < 40, f"ABKT BL should be Blue, got {bl}"
    assert br[0] > 200 and br[1] > 200 and br[2] < 40, f"ABKT BR should be Yellow, got {br}"


def test_gate2_menu_preserves_live_canvas_and_releases_on_switch(live_fw_bytes: bytes) -> None:
    """Opening/closing Menu keeps g_live_canvas intact (0 ms restore, no black borders);
    switching to Default+ABKT or launching Flappy Bird frees buffers synchronously."""
    from tests.test_gate1_stock import _build_quadrant_abkt

    SCRATCH.mkdir(parents=True, exist_ok=True)
    emu = _boot_live(live_fw_bytes, route_faults=True)
    emu.send_abkt(_build_quadrant_abkt())
    emu.run_ms(600, step_ms=100, insns_per_step=400_000)

    # Enter Live theme via hardware theme button (1 -> 2 -> 3 -> 4 -> 5)
    for _ in range(4):
        emu.press_key(*KEY_SCR_HOME)
        emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 5

    # Stream full 320x172 teal/magenta frame (RGB565 safe distinctive color: #18A0C8)
    raw_bg = _rgb565_le(0x18, 0xA0, 0xC8) * (LCD_WIDTH * LCD_HEIGHT)
    emu.send_iamt(build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 1, raw_bg))
    emu.run_ms(200, step_ms=50, insns_per_step=300_000)
    base_img = emu.get_image()
    tl0 = base_img.getpixel((4, 4))
    assert tl0[2] > 170 and tl0[1] > 130 and tl0[0] < 40, f"Initial Live bg wrong: {tl0}"

    # 1. Open Menu (Fn+Enter) and close Menu (Fn+Bksp) 5x WITHOUT resending full frame
    heaps: list[int] = []
    for i in range(5):
        emu.open_menu()
        emu.run_ms(300, step_ms=100, insns_per_step=300_000)
        menu_img = emu.get_image()
        assert _mean_abs_diff(menu_img, base_img) > 5.0, f"Menu did not open on cycle {i}"

        emu.menu_back()
        emu.run_ms(300, step_ms=100, insns_per_step=300_000)
        restored = emu.get_image()
        if i == 0:
            emu.save_screenshot(SCRATCH / "gate2_menu_restored_live.png")

        for pt in ((4, 4), (315, 4), (4, 167), (315, 167), (160, 86)):
            px = restored.getpixel(pt)
            assert px[2] > 170 and px[1] > 130 and px[0] < 40, (
                f"Cycle {i} pixel {pt} lost after Menu close (black border bug!): {px}"
            )

        # Send a small partial dirty rect in center -> both rect AND outer borders must look right
        rect_w, rect_h = 40, 20
        raw_patch = _rgb565_le(0xE8, 0x30, 0x30) * (rect_w * rect_h)
        emu.send_iamt(build_iamt_packet(140, 76, rect_w, rect_h, 0x00, 2 + i, raw_patch))
        emu.run_ms(200, step_ms=50, insns_per_step=300_000)
        patched = emu.get_image()
        center = patched.getpixel((160, 86))
        corner = patched.getpixel((4, 4))
        assert center[0] > 200 and center[1] < 70, f"Dirty rect failed on cycle {i}: {center}"
        assert corner[2] > 170 and corner[1] > 130 and corner[0] < 40, f"Border lost after dirty rect: {corner}"

        # Restore full teal background for next cycle's border check
        emu.send_iamt(build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 20 + i, raw_bg))
        emu.run_ms(200, step_ms=50, insns_per_step=300_000)

        h = _heap_end(emu)
        heaps.append(h)
        assert emu.fault_vector_hits == 0
        assert emu.periph.reset_requested is False
        assert h < 0x20070000, f"Heap grew across Menu cycle {i}: 0x{h:08X}"

    print("Menu open/close heaps:", [hex(h) for h in heaps])
    assert max(heaps) - min(heaps) <= 0x200, f"Heap churn/leak across Menu cycles: {[hex(h) for h in heaps]}"

    # 2. Live -> Menu -> Themes -> Default (with ABKT in QSPI!) must free buffers BEFORE Default loads ABKT
    emu.open_menu()
    emu.run_ms(300, step_ms=100, insns_per_step=300_000)
    emu.open_menu()  # Enter Themes submenu (starts at idx 0 = Default when Live entered via SCR_HOME)
    emu.run_ms(300, step_ms=100, insns_per_step=300_000)
    emu.open_menu()  # Confirm Default
    emu.run_ms(800, step_ms=100, insns_per_step=400_000)

    assert emu.get_current_theme_id() == 1, f"Expected Default (1), got {emu.get_current_theme_id()}"
    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False
    assert _heap_end(emu) < 0x20070000, f"Heap surged on Menu Live->Default+ABKT: 0x{_heap_end(emu):08X}"
    img = emu.get_image()
    assert img.getpixel((120, 40))[0] > 200 and img.getpixel((120, 40))[1] < 40
    assert img.getpixel((280, 40))[1] > 200 and img.getpixel((280, 40))[0] < 40
    assert img.getpixel((40, 130))[2] > 200 and img.getpixel((40, 130))[0] < 40
    assert img.getpixel((280, 130))[0] > 200 and img.getpixel((280, 130))[1] > 200

    # 3. Switch back to Live -> stream -> Menu -> Apps -> Flappy Bird -> exit cleanly back to Live standby
    for _ in range(4):
        emu.press_key(*KEY_SCR_HOME)
        emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 5
    emu.send_iamt(build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 30, raw_bg))
    emu.run_ms(200, step_ms=50, insns_per_step=300_000)

    emu.open_menu()
    emu.run_ms(300, step_ms=100, insns_per_step=300_000)
    emu.menu_right()  # Move to Apps icon
    emu.run_ms(300, step_ms=100, insns_per_step=300_000)
    emu.open_menu()   # Enter Apps submenu
    emu.run_ms(300, step_ms=100, insns_per_step=300_000)
    emu.open_menu()   # Launch Flappy Bird (item 0)
    emu.run_ms(500, step_ms=100, insns_per_step=300_000)

    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False
    assert _heap_end(emu) < 0x20070000, f"Heap surged on Live->Flappy Bird: 0x{_heap_end(emu):08X}"

    # Exit Flappy Bird -> back to Live standby (buffers were freed cleanly on app launch)
    emu.menu_back()
    emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    emu.menu_back()
    emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    emu.menu_back()
    emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 5
    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False
    # Corners must now be pure black standby background (NOT old teal frame)
    standby_px = emu.get_image().getpixel((4, 4))
    assert standby_px == (0, 0, 0), f"Expected clean black standby after Flappy Bird exit, got {standby_px}"

    # 4. Timeout while Menu is open: stream -> open Menu -> wait 11 s -> close Menu -> clean standby clock
    emu.send_iamt(build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 40, raw_bg))
    emu.run_ms(200, step_ms=50, insns_per_step=300_000)
    emu.open_menu()
    emu.run_ms(300, step_ms=100, insns_per_step=300_000)
    emu.run_ms(11_000, step_ms=1000, insns_per_step=300_000)
    emu.menu_back()
    emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    expired_px = emu.get_image().getpixel((4, 4))
    assert expired_px == (0, 0, 0), f"Expected standby after Menu timeout, got {expired_px}"
    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False


def test_gate2_version_metadata_embedded_and_synced(live_fw_bytes: bytes) -> None:
    """VERSION.json, pyproject.toml, and embedded .rodata firmware tag must stay in sync."""
    import json
    import tomllib

    vinfo = json.loads(Path("VERSION.json").read_text(encoding="utf-8"))
    stock_ver = vinfo["stock_firmware"]["version"]
    patch_ver = vinfo["patch_version"]
    full_ver = vinfo["full_version"]

    assert full_ver == f"v{stock_ver}-live.{patch_ver}"
    assert vinfo["release_uf2"] == f"qk80mk2_plc_{full_ver}.uf2"

    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == f"{patch_ver}+plc{stock_ver}"

    tag = f"QK80MK2_LIVE_FW={full_ver}\0".encode("ascii")
    assert tag in live_fw_bytes, f"Embedded firmware version tag not found: {tag!r}"


def _assert_image_monochrome(img: Image.Image, *, tol: int = 10, label: str = "") -> None:
    rgb = img.convert("RGB")
    raw = rgb.tobytes()
    worst = 0
    worst_px = (0, 0, 0)
    for i in range(0, len(raw), 3):
        r, g, b = raw[i], raw[i + 1], raw[i + 2]
        spread = max(abs(r - g), abs(g - b), abs(r - b))
        if spread > worst:
            worst = spread
            worst_px = (r, g, b)
    assert worst <= tol, f"Non-monochrome pixel in {label}: {worst_px} (spread={worst} > {tol})"


def test_gate2_live_monochrome_greyscale_menu_palette(live_fw_bytes: bytes) -> None:
    """Live applies neutral monochrome greyscale palette across Boot, Menu, and SCR_HOME;
    stock themes 1..4 retain their exact stock color palettes."""
    SCRATCH.mkdir(parents=True, exist_ok=True)
    emu = _boot_live(live_fw_bytes, route_faults=True)

    # Stock Default (1) palette (BGR bytes)
    assert bytes(emu.uc.mem_read(0x2001E014, 3)) == bytes([0xF5, 0xEB, 0xE8])
    assert bytes(emu.uc.mem_read(0x2001E018, 3)) == bytes([0xBA, 0x73, 0x75])
    assert bytes(emu.uc.mem_read(0x2001E01C, 3)) == bytes([0xEE, 0xD5, 0xD2])

    # Cycle Code (2), Meow (3), Eva (4) and verify stock palettes remain intact
    expected_stock_bg = {
        2: bytes([0x2A, 0x24, 0x20]),
        3: bytes([0xF3, 0xF0, 0xF9]),
        4: bytes([0x13, 0x06, 0x0A]),
    }
    for tid in (2, 3, 4):
        emu.press_key(*KEY_SCR_HOME)
        emu.run_ms(400, step_ms=100, insns_per_step=300_000)
        assert emu.get_current_theme_id() == tid
        assert bytes(emu.uc.mem_read(0x2001E014, 3)) == expected_stock_bg[tid]

    # Switch to Live (5) via SCR_HOME -> must apply monochrome greyscale (#101010 / #E7E7E7 / #383838)
    emu.press_key(*KEY_SCR_HOME)
    emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 5
    assert bytes(emu.uc.mem_read(0x2001E014, 3)) == bytes([0x10, 0x10, 0x10])
    assert bytes(emu.uc.mem_read(0x2001E018, 3)) == bytes([0xE7, 0xE7, 0xE7])
    assert bytes(emu.uc.mem_read(0x2001E01C, 3)) == bytes([0x38, 0x38, 0x38])

    # Standby screen must also be monochrome greyscale
    standby = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate2_live_mono_standby.png")
    _assert_image_monochrome(standby, tol=10, label="Live standby")

    # Open Menu -> verify monochrome greyscale rendered pixels & save screenshot
    emu.open_menu()
    emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    menu_img = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate2_live_mono_menu.png")
    _assert_image_monochrome(menu_img, tol=10, label="Live main menu")

    # Open Themes submenu -> verify monochrome greyscale rendered pixels & save screenshot
    emu.open_menu()
    emu.run_ms(400, step_ms=100, insns_per_step=300_000)
    themes_img = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate2_live_mono_themes.png")
    _assert_image_monochrome(themes_img, tol=10, label="Live Themes submenu")

    # Close menu, re-select Live via Menu (persists to eeconfig), wait past 4s debounce,
    # then warm reset -> boot caller (0x08031252) applies monochrome greyscale!
    emu.menu_back(); emu.run_ms(300)
    emu.menu_back(); emu.run_ms(300)
    emu.press_key(*KEY_SCR_HOME); emu.run_ms(300)  # -> Default (1)
    _select_live_theme(emu)  # -> Live (5) via Menu (persists across reboot, matching stock v1.1.1)
    emu.run_ms(5000, step_ms=250, insns_per_step=150_000)
    emu.warm_reset(preserve_bpr=True, preserve_eeconfig=True)
    emu.boot()
    emu.run_ms(1200, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 5
    assert bytes(emu.uc.mem_read(0x2001E014, 3)) == bytes([0x10, 0x10, 0x10])
    assert bytes(emu.uc.mem_read(0x2001E018, 3)) == bytes([0xE7, 0xE7, 0xE7])
    assert bytes(emu.uc.mem_read(0x2001E01C, 3)) == bytes([0x38, 0x38, 0x38])

    # Switch back to Default via Menu (Themes starts on active Live idx 4 -> 4x Up -> Default idx 0)
    emu.open_menu(); emu.run_ms(300)
    emu.open_menu(); emu.run_ms(300)
    for _ in range(4):
        emu.menu_up(); emu.run_ms(180)
    emu.open_menu(); emu.run_ms(500)
    assert emu.get_current_theme_id() == 1
    assert bytes(emu.uc.mem_read(0x2001E014, 3)) == bytes([0xF5, 0xEB, 0xE8])
    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False


def test_gate2_live_c0_c1_nonblocking_streaming_and_7x7_compat(live_fw_bytes: bytes) -> None:
    """Non-blocking 0xC0/0xC1 (UART 0x57/0x58/0x59, rows=49, fps=0x80) supports all IAMT ops,
    survives adversarial fuzzing, writes 0 bytes to QSPI, and leaves stock 7x7 matrix untouched."""
    emu = _boot_live(live_fw_bytes, route_faults=True)
    _select_live_theme(emu)
    emu.periph.qspi.reset_counters()
    emu.upload_overlay_events.clear()

    # 1. op=0x00 full-screen raw dark navy
    raw_bg = _rgb565_le(0x10, 0x20, 0x40) * (LCD_WIDTH * LCD_HEIGHT)
    emu.send_iamt_c0(build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 1, raw_bg))
    emu.run_ms(120)

    # 2. op=0x01 partial LZO1X cyan bar
    cyan_rle = _lzo1x_encode_rle_match(_rgb565_le(0x00, 0xE5, 0xFF), 280 * 40)
    emu.send_iamt_c0(
        build_iamt_packet(20, 40, 280, 40, 0x01, 2, cyan_rle),
        hdr_u16=len(cyan_rle),
    )
    emu.run_ms(120)

    stream_img = emu.get_image()
    bg_px = stream_img.getpixel((5, 5))
    cyan_px = stream_img.getpixel((160, 60))
    assert abs(bg_px[0] - 0x10) <= 12 and abs(bg_px[1] - 0x20) <= 12 and abs(bg_px[2] - 0x40) <= 12
    assert cyan_px[0] < 20 and cyan_px[1] > 210 and cyan_px[2] > 240

    # 3. op=0x03 heartbeat keeps stream alive
    emu.run_ms(6000, step_ms=500, insns_per_step=120_000)
    emu.send_iamt_c0(build_iamt_packet(0, 0, 0, 0, 0x03, 3))
    emu.run_ms(6000, step_ms=500, insns_per_step=120_000)
    assert _mean_abs_diff(emu.get_image(), stream_img) < 1.0

    # 4. Fuzz 0x57/0x58/0x59: bad magic, bad CRC, oversize total_size, bad sub_off, truncated
    # (a) bad magic in 0x58 block 0
    bad_hdr = struct.pack("<4sHHIHHHH", b"NOPE", 20, 20, 32, 320, 173, 0, 0) + b"\x00" * 127
    emu.send_uart(0x57, struct.pack("<HBBB", 1, 0x80, 49, 1))
    emu.pump_uart_fast()
    emu.send_uart(0x58, struct.pack("<HB", 0, 0) + bad_hdr[:64])
    emu.pump_uart_fast()
    emu.send_uart(0x59, b"")
    emu.pump_uart_fast()

    # (b) bad CRC inside valid outer IAMT header
    emu.send_iamt_c0(build_iamt_packet(0, 0, 16, 16, 0x00, 4, b"\xFF" * 512, crc_override=0x1234))

    # (c) oversize total in 0x57 (frames=10, cols=200 -> 294,000 B > staging)
    emu.send_uart(0x57, struct.pack("<HBBB", 10, 0x80, 49, 200))
    emu.pump_uart_fast()
    emu.send_uart(0x58, struct.pack("<HB", 0, 0) + b"\x00" * 64)
    emu.pump_uart_fast()
    emu.send_uart(0x59, b"")
    emu.pump_uart_fast()

    # (d) invalid sub_off (e.g. 99)
    emu.send_uart(0x57, struct.pack("<HBBB", 1, 0x80, 49, 1))
    emu.pump_uart_fast()
    emu.send_uart(0x58, struct.pack("<HB", 0, 99) + b"\x00" * 64)
    emu.pump_uart_fast()
    emu.send_uart(0x59, b"")
    emu.pump_uart_fast()

    # (e) truncated (missing 0x58 blocks before 0x59)
    emu.send_uart(0x57, struct.pack("<HBBB", 1, 0x80, 49, 2))
    emu.pump_uart_fast()
    emu.send_uart(0x59, b"")
    emu.pump_uart_fast()

    emu.run_ms(120)
    assert _mean_abs_diff(emu.get_image(), stream_img) == 0.0
    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False

    # 5. op=0x04 custom standby text + timeout, then op=0x02 disconnect
    cfg_payload = struct.pack("<H", 3) + b"Non-blocking OK"
    emu.send_iamt_c0(build_iamt_packet(0, 0, 0, 0, 0x04, 5, cfg_payload), hdr_u16=len(cfg_payload))
    emu.send_iamt_c0(build_iamt_packet(0, 0, 0, 0, 0x02, 6))
    emu.run_ms(250, step_ms=50, insns_per_step=300_000)
    assert emu.get_image().getpixel((5, 5)) == (0, 0, 0)
    assert emu.periph.qspi.erase_count == 0
    assert emu.periph.qspi.program_count == 0
    assert emu.upload_overlay_events == []

    # 6. Stock 7x7 dot matrix (rows=7, cols=7, fps=10) still routes cleanly to stock handler
    tx_before = len(emu.periph.uart_tx_frames)
    emu.send_uart(0x57, struct.pack("<HBBB", 1, 10, 7, 7))
    emu.pump_uart_fast()
    emu.run_ms(100)
    for off, sz in ((0, 64), (64, 64), (128, 19)):
        emu.send_uart(0x58, struct.pack("<HB", 0, off) + b"\x20" * sz + b"\x00" * (64 - sz))
        emu.pump_uart_fast()
    emu.send_uart(0x59, b"")
    emu.pump_uart_fast()
    emu.run_ms(100)
    acked = {cmd for cmd, _ in emu.periph.uart_tx_frames[tx_before:]}
    assert 0x57 in acked
    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False


def test_gate2_edge_cases_lifecycle_and_partial_invalidate(live_fw_bytes: bytes) -> None:
    """Hardening checks: expired menu canvas is not resurrected, abandoned 0x50/0x57 transfers
    reset cleanly on theme switch, ABKT on Live is safe, and partial invalidation preserves borders."""
    from tests.test_gate1_stock import _build_quadrant_abkt

    emu = _boot_live(live_fw_bytes, route_faults=True)
    emu.send_abkt(_build_quadrant_abkt())
    emu.run_ms(600, step_ms=100, insns_per_step=400_000)

    # Enter Live (5) via SCR_HOME
    for _ in range(4):
        emu.press_key(*KEY_SCR_HOME)
        emu.run_ms(350, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 5

    # (a) Stream full teal frame -> open Menu -> expire (> 10 s) -> close Menu -> MUST show black standby
    teal_raw = _rgb565_le(0x18, 0xA0, 0xC8) * (LCD_WIDTH * LCD_HEIGHT)
    emu.send_iamt_c0(build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 1, teal_raw))
    emu.run_ms(150)
    assert emu.get_image().getpixel((4, 4))[2] > 170
    emu.open_menu()
    emu.run_ms(300)
    emu.run_ms(10_500, step_ms=500, insns_per_step=200_000)
    emu.menu_back()
    emu.run_ms(300)
    assert emu.get_image().getpixel((4, 4)) == (0, 0, 0), "Expired stream was resurrected after Menu close!"

    # (b) Mid-transfer 0x50 abandoned by switching away via SCR_HOME + stray 0x52/0x53
    emu.send_uart(0x50, struct.pack("<BHHHH", 0x80, 0, 0, 320, 173))
    emu.pump_uart_fast()
    emu.send_uart(0x52, struct.pack("<HH", 0, 0) + b"\x00" * 64)
    emu.pump_uart_fast()
    emu.press_key(*KEY_SCR_HOME)  # -> Default+ABKT (frees staging & resets proto)
    emu.run_ms(500)
    assert emu.get_current_theme_id() == 1
    emu.send_uart(0x52, struct.pack("<HH", 0, 1) + b"\x00" * 64)
    emu.pump_uart_fast()
    emu.send_uart(0x53, b"")
    emu.pump_uart_fast()
    emu.run_ms(150)
    assert emu.fault_vector_hits == 0 and emu.periph.reset_requested is False
    assert emu.get_image().getpixel((120, 40))[0] > 200  # ABKT TL red intact

    # Back to Live -> abandoned 0x57/0x58 -> switch away -> stray 0x58/0x59
    for _ in range(4):
        emu.press_key(*KEY_SCR_HOME)
        emu.run_ms(350)
    assert emu.get_current_theme_id() == 5
    emu.send_uart(0x57, struct.pack("<HBBB", 1, 0x80, 49, 4))
    emu.pump_uart_fast()
    emu.send_uart(0x58, struct.pack("<HB", 0, 0) + b"\x00" * 64)
    emu.pump_uart_fast()
    emu.press_key(*KEY_SCR_HOME)
    emu.run_ms(500)
    assert emu.get_current_theme_id() == 1
    emu.send_uart(0x58, struct.pack("<HB", 0, 64) + b"\x00" * 64)
    emu.pump_uart_fast()
    emu.send_uart(0x59, b"")
    emu.pump_uart_fast()
    emu.run_ms(150)
    assert emu.fault_vector_hits == 0 and emu.periph.reset_requested is False

    # (c) Stock ABKT uploaded while actively on Live -> no fault / safe heap
    for _ in range(4):
        emu.press_key(*KEY_SCR_HOME)
        emu.run_ms(350)
    assert emu.get_current_theme_id() == 5
    emu.send_abkt(_build_quadrant_abkt())
    emu.run_ms(300)
    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False
    assert _heap_end(emu) < 0x20070000

    # (d) Partial-rect invalidation updates only dirty region cleanly with flat heap
    navy = _rgb565_le(0x10, 0x20, 0x40) * (LCD_WIDTH * LCD_HEIGHT)
    emu.send_iamt_c0(build_iamt_packet(0, 0, LCD_WIDTH, LCD_HEIGHT, 0x00, 10, navy))
    emu.run_ms(150)
    heap_before = _heap_end(emu)

    red_patch = _rgb565_le(0xF0, 0x20, 0x20) * (40 * 20)
    emu.send_iamt_c0(build_iamt_packet(140, 76, 40, 20, 0x00, 11, red_patch))
    emu.run_ms(150)
    out = emu.get_image()
    center = out.getpixel((160, 86))
    corner = out.getpixel((5, 5))
    assert center[0] > 210 and center[1] < 50
    assert abs(corner[0] - 0x10) <= 12 and abs(corner[1] - 0x20) <= 12 and abs(corner[2] - 0x40) <= 12
    assert _heap_end(emu) == heap_before
    assert emu.fault_vector_hits == 0
    assert emu.periph.reset_requested is False

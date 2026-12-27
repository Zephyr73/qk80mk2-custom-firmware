"""Gate 1 calibration suite against unmodified stock QK80 MK2 PLC v1.1.1."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from emu import QK80PLCEmulator, SafetyTrapError
from emu.machine import KEY_SPACE
from emu.peripherals import LCD_HEIGHT, LCD_WIDTH

SCRATCH = Path("scratch")


def _rgb888_to_rgb565_le(r: int, g: int, b: int) -> bytes:
    pix = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
    return struct.pack("<H", pix)


def _build_quadrant_abkt() -> bytes:
    """Build a 320x172 ABKT static image with pure Red/Green/Blue/Yellow quadrants."""
    pixels = bytearray()
    for y in range(LCD_HEIGHT):
        for x in range(LCD_WIDTH):
            if y < LCD_HEIGHT // 2:
                rgb = (255, 0, 0) if x < LCD_WIDTH // 2 else (0, 255, 0)
            else:
                rgb = (0, 0, 255) if x < LCD_WIDTH // 2 else (255, 255, 0)
            pixels.extend(_rgb888_to_rgb565_le(*rgb))
    total_size = 20 + len(pixels)
    hdr = struct.pack("<4sHHIHHHH", b"ABKT", 20, 20, total_size, LCD_WIDTH, LCD_HEIGHT, 0, 1)
    return hdr + bytes(pixels)


def _is_non_blank(img: Image.Image) -> bool:
    extrema = img.convert("RGB").getextrema()
    return any(hi > lo for lo, hi in extrema)


def _mean_abs_diff(a: Image.Image, b: Image.Image) -> float:
    diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
    hist = diff.histogram()
    total = sum((i % 256) * c for i, c in enumerate(hist))
    return total / (LCD_WIDTH * LCD_HEIGHT * 3)


def _boot_to_default() -> QK80PLCEmulator:
    emu = QK80PLCEmulator()
    emu.boot()
    emu.run_ms(1200, step_ms=100, insns_per_step=300_000)
    return emu


def test_gate1_four_stock_themes() -> None:
    """All 4 stock themes (Default, Code, Meow, Eva) switch & render distinctly."""
    emu = _boot_to_default()
    SCRATCH.mkdir(parents=True, exist_ok=True)

    # Confirm UART 0x20 handshake ACK was emitted by real firmware
    assert any(cmd == 0x20 for cmd, _ in emu.periph.uart_tx_frames), (
        f"Expected UART 0x20 ACK, got {emu.periph.uart_tx_frames}"
    )

    shots: dict[str, Image.Image] = {}
    shots["default"] = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate1_theme_default.png")
    theme_ids = {"default": emu.get_current_theme_id()}

    # The Themes submenu remembers the currently active theme index, so 1x Down
    # advances Default -> Code -> Meow -> Eva.
    for name in ["code", "meow", "eva"]:
        emu.open_menu()
        emu.run_ms(300)
        emu.open_menu()
        emu.run_ms(300)
        emu.menu_down()
        emu.run_ms(200)
        emu.open_menu()
        emu.run_ms(700)
        shots[name] = emu.get_image()
        theme_ids[name] = emu.get_current_theme_id()
        emu.save_screenshot(SCRATCH / f"gate1_theme_{name}.png")

    print("Theme IDs:", theme_ids)
    assert len(set(theme_ids.values())) == 4, f"Expected 4 distinct theme IDs, got {theme_ids}"
    for name, img in shots.items():
        assert _is_non_blank(img), f"Theme {name} rendered blank"

    names = list(shots.keys())
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            d = _mean_abs_diff(shots[names[i]], shots[names[j]])
            assert d > 5.0, f"Themes {names[i]} and {names[j]} look too similar (diff={d:.2f})"


def test_gate1_menu_and_flappy_bird() -> None:
    """Menu opens via UART 0x2A, launches Flappy Bird, and responds to input."""
    emu = _boot_to_default()
    SCRATCH.mkdir(parents=True, exist_ok=True)

    # Open main menu
    emu.open_menu()
    emu.run_ms(350)
    menu_img = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate1_menu.png")
    assert _is_non_blank(menu_img)

    # Move right to APP icon -> enter submenu -> enter Flappy Bird (item 0)
    emu.menu_right()
    emu.run_ms(300)
    emu.open_menu()
    emu.run_ms(300)
    emu.save_screenshot(SCRATCH / "gate1_apps_menu.png")
    emu.open_menu()
    emu.run_ms(500)
    fb_before = emu.get_image()

    # Flap / jump and advance time
    for _ in range(3):
        emu.press_key(*KEY_SPACE, hold_ms=60, release_ms=140)
        emu.run_ms(180)
    fb_after = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate1_flappy.png")

    assert _is_non_blank(fb_after)
    assert _mean_abs_diff(menu_img, fb_after) > 5.0, "Flappy Bird did not replace menu"
    assert _mean_abs_diff(fb_before, fb_after) > 0.5, "Flappy Bird screen did not animate/respond"


def test_gate1_abkt_upload_and_qspi() -> None:
    """ABKT upload shows Loading..., writes virtual QSPI block 10/11, and renders RGB565."""
    emu = _boot_to_default()
    SCRATCH.mkdir(parents=True, exist_ok=True)
    emu.periph.qspi.reset_counters()
    emu.upload_overlay_events.clear()

    abkt = _build_quadrant_abkt()

    # Upload first half to verify Loading... overlay mid-upload
    emu.send_abkt(abkt, stop_mid_upload=True)
    loading_img = emu.get_image()
    emu.save_screenshot(SCRATCH / "gate1_abkt_loading.png")
    assert 1 in emu.upload_overlay_events, f"Expected show Loading... (1), got {emu.upload_overlay_events}"

    # Finish full upload cleanly on a fresh emulator
    emu2 = _boot_to_default()
    emu2.periph.qspi.reset_counters()
    emu2.upload_overlay_events.clear()
    emu2.send_abkt(abkt)
    emu2.run_ms(800, step_ms=100, insns_per_step=400_000)
    result_img = emu2.get_image()
    emu2.save_screenshot(SCRATCH / "gate1_abkt_result.png")

    print(
        f"QSPI: erases={emu2.periph.qspi.erase_count} blocks={emu2.periph.qspi.erased_blocks} "
        f"programs={emu2.periph.qspi.program_count} overlay={emu2.upload_overlay_events}"
    )
    assert 1 in emu2.upload_overlay_events and 0 in emu2.upload_overlay_events
    assert emu2.periph.qspi.erase_count > 0
    assert emu2.periph.qspi.program_count > 0
    assert 10 in emu2.periph.qspi.erased_blocks

    # Verify uploaded ABKT quadrant colors (Red, Green, Blue, Yellow)
    # Sample TL at (120, 40) to avoid the top-left 12:34 clock pill overlay.
    tl = result_img.getpixel((120, 40))
    tr = result_img.getpixel((280, 40))
    bl = result_img.getpixel((40, 130))
    br = result_img.getpixel((280, 130))
    print(f"Quadrant RGB samples: TL={tl} TR={tr} BL={bl} BR={br}")
    # Also verify left edge has NO wrap (x=2, y=130 must be Blue, not Yellow)
    bl_edge = result_img.getpixel((2, 130))
    assert bl_edge[2] > 200 and bl_edge[0] < 40 and bl_edge[1] < 40, f"Left edge wrapped: {bl_edge}"
    assert tl[0] > 200 and tl[1] < 40 and tl[2] < 40, f"Top-left should be Red, got {tl}"
    assert tr[1] > 200 and tr[0] < 40 and tr[2] < 40, f"Top-right should be Green, got {tr}"
    assert bl[2] > 200 and bl[0] < 40 and bl[1] < 40, f"Bottom-left should be Blue, got {bl}"
    assert br[0] > 200 and br[1] > 200 and br[2] < 40, f"Bottom-right should be Yellow, got {br}"


def test_gate1_uart_0x60_bootloader_entry() -> None:
    """UART 0x60 unlocks PWC, writes ERTC->BPR5 = 0xF04669EF, and calls SYSRESETREQ."""
    emu = _boot_to_default()
    emu.send_ota_enter()

    assert emu.periph.bpr5_write_bpwen is True, "PWC->CTRL bit 8 (BPWEN) was not set before BPR5 write"
    assert emu.periph.ertc_bpr[5] == 0xF04669EF, (
        f"Expected BPR5=0xF04669EF, got 0x{emu.periph.ertc_bpr[5]:08X}"
    )
    assert emu.periph.reset_requested is True, "SCB->AIRCR SYSRESETREQ was not triggered"
    assert emu.periph.reset_reason == "SYSRESETREQ"


def test_gate1_hard_memory_safety_traps() -> None:
    """Writes to bootloader (0x08000000), Option Bytes (0x1FFFC000), or unguarded eeconfig trap."""
    # Inject a tiny Thumb snippet at free flash (0x080FE000) in a test emulator?
    # Better: test MemoryMap callbacks + FLASH controller erase/program traps directly
    # AND test an actual CPU STR instruction trap via Unicorn!
    for target, label in [
        (0x08000000, "bootloader"),
        (0x1FFFC000, "option bytes"),
        (0x080FE800, "unguarded eeconfig"),
    ]:
        emu = QK80PLCEmulator()
        # Write tiny Thumb-2 snippet: STR R0, [R1] at 0x09000100 (RX sentinel page)
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1
        emu.uc.mem_write(0x09000100, bytes([0x08, 0x60, 0x00, 0xBF]))  # str r0, [r1]; nop
        emu.uc.reg_write(UC_ARM_REG_R0, 0xDEADBEEF)
        emu.uc.reg_write(UC_ARM_REG_R1, target)
        from unicorn import UcError
        with pytest.raises(SafetyTrapError, match="Attempted|Unexpected"):
            try:
                emu.uc.emu_start(0x09000101, 0x09000104, count=10)
            except UcError as exc:
                if emu.mem.trap_error is not None:
                    raise emu.mem.trap_error from exc
                raise
            if emu.mem.trap_error is not None:
                raise emu.mem.trap_error
        assert emu.mem.trap_error is not None, f"Expected SafetyTrapError for {label} write"

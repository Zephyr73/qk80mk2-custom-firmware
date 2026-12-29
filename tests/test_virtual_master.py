"""Tests for VirtualMaster (nRF52840) bridge, TCP CDC streaming, and HW telemetry."""

from __future__ import annotations

import queue
import struct
import threading
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from emu.machine import KEY_BKSP, KEY_ENTER, KEY_SCR_HOME, QK80PLCEmulator
from emu.viewer import _EmulatorWorker
from emu.virtual_master import (
    CDC_FILE_CANCEL,
    CDC_FILE_INFO,
    CDC_MATRIX_INFO,
    CDC_PACKET_SIZE,
    CDCRequest,
    TCPCDCServer,
    VirtualMaster,
)
from live.canvas import LiveCanvas
from live.protocol import LCD_HEIGHT, LCD_WIDTH, OUTER_H, OUTER_W, build_iamt_file
from live.transport import CDCTransport
from tools.build_uf2 import build_live_firmware

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def live_fw_bytes() -> bytes:
    bin_path = ROOT / "build" / "qk80mk2_plc_live.bin"
    if not bin_path.exists():
        bin_path, _ = build_live_firmware(verbose=False)
    return bin_path.read_bytes()


def _boot_live_and_enter_theme(fw_bytes: bytes) -> QK80PLCEmulator:
    emu = QK80PLCEmulator(fw_bytes=fw_bytes)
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


def _matrix_for_key(row: int, col: int) -> bytes:
    buf = bytearray(12)
    struct.pack_into("<H", buf, row * 2, 1 << col)
    return bytes(buf)


def _make_test_frame() -> Image.Image:
    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (12, 18, 28))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 159, LCD_HEIGHT - 1), fill=(255, 64, 48))
    draw.rectangle((160, 0, 319, LCD_HEIGHT - 1), fill=(32, 180, 255))
    return img


def test_virtual_master_tcp_cdc_iamt_streaming(live_fw_bytes: bytes) -> None:
    """LiveCanvas streams over TCP socket:// into VirtualMaster -> Unicorn LCD with 0 QSPI writes."""
    emu = _boot_live_and_enter_theme(live_fw_bytes)
    emu.periph.qspi.reset_counters()
    master = VirtualMaster(emu, strict_master_lock=True)

    cdc_q: queue.Queue[CDCRequest] = queue.Queue()
    stop_evt = threading.Event()

    def worker() -> None:
        while not stop_evt.is_set():
            try:
                req = cdc_q.get(timeout=0.01)
                req.response = master.handle_cdc_packet(req.packet)
                req.done.set()
            except queue.Empty:
                emu.run_ms(20, step_ms=20, insns_per_step=200_000)

    wt = threading.Thread(target=worker, daemon=True)
    wt.start()
    srv = TCPCDCServer(cdc_q.put, host="127.0.0.1", port=0)
    srv.start()
    try:
        transport = CDCTransport(port=f"socket://127.0.0.1:{srv.port}", timeout=5.0)
        canvas = LiveCanvas(transport, auto_disconnect=False)
        frame = _make_test_frame()
        flushes_before = emu.periph.lcd.flush_count
        info = canvas.push(frame, force_full=True)
        assert info is not None
        deadline = time.monotonic() + 3.0
        while (master.frames_completed < 1 or emu.periph.lcd.flush_count == flushes_before) and time.monotonic() < deadline:
            time.sleep(0.02)
        # Allow 1 more idle LVGL pass if a 1 Hz clock tick occurred before commit finished
        deadline = time.monotonic() + 2.0
        while emu.get_image().getpixel((40, 86))[0] <= 200 and time.monotonic() < deadline:
            time.sleep(0.02)
        out_img = emu.get_image()
        left_px = out_img.getpixel((40, 86))
        right_px = out_img.getpixel((260, 86))
        assert left_px[0] > 200 and left_px[2] < 80, f"Unexpected left pixel: {left_px}"
        assert right_px[2] > 200 and right_px[0] < 80, f"Unexpected right pixel: {right_px}"
        assert emu.periph.qspi.erase_count == 0
        assert emu.periph.qspi.program_count == 0
        assert master.frames_completed == 1
        assert master.upload_in_progress is False

        # Clean disconnect returns to pure-black standby
        flushes_before = emu.periph.lcd.flush_count
        canvas.disconnect()
        deadline = time.monotonic() + 3.0
        while emu.periph.lcd.flush_count == flushes_before and time.monotonic() < deadline:
            time.sleep(0.02)
        transport.close()
        assert master.frames_completed == 2
        standby_img = emu.get_image()
        assert standby_img.getpixel((40, 86)) == (0, 0, 0)
        assert standby_img.getpixel((260, 86)) == (0, 0, 0)
    finally:
        srv.stop()
        stop_evt.set()
        wt.join(timeout=2.0)


def test_virtual_master_strict_lock_reproduces_key_drop(live_fw_bytes: bytes) -> None:
    """0xE0 sets 0x2000D4A5 upload lock; quick press+release during transfer is dropped."""
    emu = QK80PLCEmulator(fw_bytes=live_fw_bytes)
    emu.boot()
    emu.run_ms(800, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 1

    master = VirtualMaster(emu, strict_master_lock=True)
    iamt_hdr = build_iamt_file(b"\x00" * 12, outer_w=OUTER_W, outer_h=OUTER_H)[:20]
    pkt_e0 = bytearray(CDC_PACKET_SIZE)
    pkt_e0[0] = CDC_FILE_INFO
    pkt_e0[1:21] = iamt_hdr
    resp = master.handle_cdc_packet(bytes(pkt_e0))
    assert resp[21] == 0
    assert master.upload_in_progress is True

    # Press + release KEY_SCR_HOME while locked -> press gets overwritten by release
    master.set_matrix(_matrix_for_key(*KEY_SCR_HOME))
    emu.run_ms(40)
    master.set_matrix(b"\x00" * 12)
    emu.run_ms(40)
    assert master.dropped_keys >= 1
    assert emu.get_current_theme_id() == 1

    # Cancel transfer (0xE2) clears lock; next key press switches theme immediately
    pkt_e2 = bytes([CDC_FILE_CANCEL]) + b"\x00" * (CDC_PACKET_SIZE - 1)
    master.handle_cdc_packet(pkt_e2)
    assert master.upload_in_progress is False

    master.set_matrix(_matrix_for_key(*KEY_SCR_HOME))
    emu.run_ms(60)
    master.set_matrix(b"\x00" * 12)
    emu.run_ms(120)
    assert emu.get_current_theme_id() == 2


def test_virtual_master_c0_c1_does_not_lock_keys(live_fw_bytes: bytes) -> None:
    """0xC0/0xC1 never sets 0x2000D4A5; keys are delivered immediately with 0 drops."""
    emu = QK80PLCEmulator(fw_bytes=live_fw_bytes)
    emu.boot()
    emu.run_ms(800, step_ms=100, insns_per_step=300_000)
    assert emu.get_current_theme_id() == 1

    master = VirtualMaster(emu, strict_master_lock=True)
    pkt_c0 = bytearray(CDC_PACKET_SIZE)
    pkt_c0[0] = CDC_MATRIX_INFO
    pkt_c0[1] = 1   # frames
    pkt_c0[2] = 10  # fps
    pkt_c0[3] = 49  # rows (non-7x7)
    pkt_c0[4] = 1   # cols
    resp = master.handle_cdc_packet(bytes(pkt_c0))
    assert resp[5] == 0
    assert master.upload_in_progress is False

    master.set_matrix(_matrix_for_key(*KEY_SCR_HOME))
    emu.run_ms(60)
    master.set_matrix(b"\x00" * 12)
    emu.run_ms(120)
    assert master.dropped_keys == 0
    assert emu.get_current_theme_id() == 2


def test_peripherals_wdt_rate_and_realism_opt_in(live_fw_bytes: bytes) -> None:
    """Default hw_timing_realism is False; WDT reload telemetry reflects ~4 Hz; realism adds stall ms."""
    emu = QK80PLCEmulator(fw_bytes=live_fw_bytes)
    assert emu.periph.hw_timing_realism is False
    emu.boot()
    emu.run_ms(1500, step_ms=50, insns_per_step=200_000)

    rate = emu.periph.wdt_reloads_per_sec()
    assert emu.periph.wdt_enabled is True
    assert 2.0 <= rate <= 10.0, f"Expected ~4 Hz WDT reload rate, got {rate}/s"
    assert emu.periph.wdt_stall_ms_total == 0

    # Opt in to hardware timing realism and confirm WDT/SPI2 stall accounting activates
    emu.periph.hw_timing_realism = True
    t0 = emu.periph.virtual_ms
    for _ in range(10):
        emu.periph._wdt_write(emu.uc, 0x00, 4, 0xAAAA, None)
    assert emu.periph.wdt_stall_ms_total >= 1
    assert emu.periph.virtual_ms >= t0 + 1
    assert emu.periph.reset_requested is False


def test_worker_nonblocking_taps_and_bounded_backlog(live_fw_bytes: bytes) -> None:
    """Rapid button spam is capped at maxlen=2 and stops immediately; menu open/close is snappy."""
    fw_path = ROOT / "build" / "qk80mk2_plc_live.bin"
    assert fw_path.exists()
    worker = _EmulatorWorker(fw_path=fw_path)
    worker.start()
    try:
        # Wait until booted onto Default theme (1) with initial flush
        deadline = time.monotonic() + 5.0
        snap, _ = worker.get_state()
        while (snap.theme_id != 1 or snap.flush_count == 0) and time.monotonic() < deadline:
            time.sleep(0.02)
            snap, _ = worker.get_state()
        assert snap.theme_id == 1
        assert snap.flush_count > 0

        # Flood 20 theme taps in a tight loop (< 1 ms)
        t_start = time.perf_counter()
        for _ in range(20):
            worker.enqueue_tap("key_tap", KEY_SCR_HOME)
        assert len(worker._tap_q) <= 2

        # Wait briefly for in-flight + at most 2 queued taps to finish (should settle fast)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            with worker._lock:
                idle = not worker._tap_q
            if idle and not worker._active_phases and worker._phase_end_ms is None:
                break
            time.sleep(0.02)
        elapsed_spam = time.perf_counter() - t_start
        assert elapsed_spam <= 1.0, f"Bounded tap burst took too long: {elapsed_spam:.3f}s"

        # Allow the PLC to process the final key release (UART 0x2A) before snapshotting
        time.sleep(0.06)
        snap_after, _ = worker.get_state()
        advanced = (snap_after.theme_id - 1) % 5
        assert 1 <= advanced <= 3, f"Expected 1..3 theme steps from bounded queue, got {advanced} (theme={snap_after.theme_id})"

        # Verify zero replay backlog: theme must NOT change over the next 250 ms
        time.sleep(0.25)
        snap_settled, _ = worker.get_state()
        assert snap_settled.theme_id == snap_after.theme_id, (
            f"Backlog kept replaying theme changes: {snap_after.theme_id} -> {snap_settled.theme_id}"
        )

        # Verify Fn+Enter (open menu) and Fn+Bksp (close menu) stay snappy and update LCD
        flushes_before = snap_settled.flush_count
        t_menu = time.perf_counter()
        worker.enqueue_tap("fn_tap", KEY_ENTER)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            snap_open, _ = worker.get_state()
            if snap_open.flush_count > flushes_before and not worker._active_phases and worker._phase_end_ms is None:
                break
            time.sleep(0.02)
        assert snap_open.flush_count > flushes_before

        flushes_open = snap_open.flush_count
        worker.enqueue_tap("fn_tap", KEY_BKSP)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            snap_close, _ = worker.get_state()
            if snap_close.flush_count > flushes_open and not worker._active_phases and worker._phase_end_ms is None:
                break
            time.sleep(0.02)
        assert snap_close.flush_count > flushes_open
        assert (time.perf_counter() - t_menu) <= 1.0
    finally:
        worker.stop()


def test_virtual_master_tcp_cdc_c0_nonblocking_streaming_with_keys(live_fw_bytes: bytes) -> None:
    """CDCTransport(channel='c0') streams over TCP without setting 0x2000D4A5 -> 0 dropped keys."""
    emu = _boot_live_and_enter_theme(live_fw_bytes)
    emu.periph.qspi.reset_counters()
    master = VirtualMaster(emu, strict_master_lock=True)

    cdc_q: queue.Queue[CDCRequest] = queue.Queue()
    stop_evt = threading.Event()
    key_lock_states: list[bool] = []

    def worker() -> None:
        while not stop_evt.is_set():
            try:
                req = cdc_q.get(timeout=0.01)
                req.response = master.handle_cdc_packet(req.packet)
                if req.packet[0] in (0xC0, 0xC1):
                    key_lock_states.append(master.upload_in_progress)
                req.done.set()
            except queue.Empty:
                emu.periph.advance_ms(16)
                emu.step_superloop(1, max_insns=600_000)

    wt = threading.Thread(target=worker, daemon=True)
    wt.start()
    srv = TCPCDCServer(cdc_q.put, host="127.0.0.1", port=0)
    srv.start()
    try:
        transport = CDCTransport(port=f"socket://127.0.0.1:{srv.port}", timeout=5.0, channel="c0")
        canvas = LiveCanvas(transport, auto_disconnect=False)
        frame = _make_test_frame()
        flushes_before = emu.periph.lcd.flush_count
        info = canvas.push(frame, force_full=True)
        assert info is not None
        deadline = time.monotonic() + 3.0
        while (master.frames_completed < 1 or emu.periph.lcd.flush_count == flushes_before) and time.monotonic() < deadline:
            time.sleep(0.02)
        # Allow 1 more idle LVGL pass if a 1 Hz clock tick occurred before commit finished
        deadline = time.monotonic() + 2.0
        while emu.get_image().getpixel((40, 86))[0] <= 200 and time.monotonic() < deadline:
            time.sleep(0.02)

        assert key_lock_states and not any(key_lock_states), "0xC0/0xC1 unexpectedly set Master upload lock!"
        assert master.upload_in_progress is False
        assert master.dropped_keys == 0
        assert emu.periph.qspi.erase_count == 0
        assert emu.periph.qspi.program_count == 0

        out_img = emu.get_image()
        left_px = out_img.getpixel((40, 86))
        right_px = out_img.getpixel((260, 86))
        assert left_px[0] > 200 and left_px[2] < 80, f"Unexpected left pixel: {left_px}"
        assert right_px[2] > 200 and right_px[0] < 80, f"Unexpected right pixel: {right_px}"

        # Key press immediately during an open 0xC0 session delivers with 0 drops and switches theme!
        pkt_c0 = bytearray(CDC_PACKET_SIZE)
        pkt_c0[0] = CDC_MATRIX_INFO
        pkt_c0[1] = 1
        pkt_c0[2] = 0x80
        pkt_c0[3] = 49
        pkt_c0[4] = 1
        req = CDCRequest(packet=bytes(pkt_c0))
        cdc_q.put(req)
        assert req.done.wait(timeout=2.0)
        assert req.response[5] == 0
        assert master.upload_in_progress is False

        stop_evt.set()
        wt.join(timeout=2.0)
        master.set_matrix(_matrix_for_key(*KEY_SCR_HOME))
        emu.run_ms(50)
        master.set_matrix(b"\x00" * 12)
        emu.run_ms(120)
        assert master.dropped_keys == 0
        assert emu.get_current_theme_id() == 1
        transport.close()
    finally:
        srv.stop()
        stop_evt.set()
        wt.join(timeout=2.0)

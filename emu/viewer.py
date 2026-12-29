"""Interactive 1:1 QK80 MK2 PLC VM / Console Emulator GUI with Virtual Master bridge.

Usage:
    python -m emu.viewer [fw_path] [--scale 2|3] [--port 5142] [--no-tcp]
"""

from __future__ import annotations

import argparse
import queue
import struct
import threading
import time
import tkinter as tk
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, ttk

from PIL import Image, ImageDraw, ImageTk

from live.canvas import LiveCanvas
from live.protocol import (
    C0_LIVE_FPS,
    C0_LIVE_ROWS,
    CDC_CHUNK,
    CDC_ERR_FLAG,
    CDC_FILE_BUFFER,
    CDC_FILE_CANCEL,
    CDC_FILE_INFO,
    CDC_MATRIX_BUFFER,
    CDC_MATRIX_CHUNK,
    CDC_MATRIX_INFO,
    CDC_PACKET_SIZE,
    LCD_HEIGHT,
    LCD_WIDTH,
    OUTER_H,
    OUTER_W,
    build_iamt_file,
    compute_c0_dims,
    image_to_rgb565_le,
)

from .machine import (
    KEY_BKSP,
    KEY_DOWN,
    KEY_ENTER,
    KEY_ESC,
    KEY_FN,
    KEY_LEFT,
    KEY_RIGHT,
    KEY_SCR_HOME,
    KEY_SPACE,
    KEY_UP,
    QK80PLCEmulator,
)
from .memory import SafetyTrapError, load_plc_firmware_file, resolve_stock_plc_bytes
from .virtual_master import CDCRequest, SerialCDCBridge, TCPCDCServer, VirtualMaster

THEME_NAMES: dict[int, str] = {
    0: "Default (0)",
    1: "Default",
    2: "Code",
    3: "Meow",
    4: "Eva",
    5: "Live",
}

HEAP_CEILING = 0x2007A000
HEAP_FLOOR_DEFAULT = 0x2001EAA0
OTA_BOOTLOADER_MAGIC = 0xF04669EF

_DEMO_TRACKS = [
    ("Neon Drift", "Synthwave FM", (255, 78, 66), (26, 16, 28)),
    ("Midnight Bus", "Lo-Fi Collective", (68, 198, 255), (14, 24, 34)),
    ("Glass Forest", "Ambient Trio", (124, 232, 118), (16, 28, 20)),
    ("Amber Signal", "Analog Echo", (248, 182, 64), (30, 22, 14)),
]


def _default_fw_path() -> Path | None:
    for cand in (
        Path("build/qk80mk2_plc_live.uf2"),
        Path("build/qk80mk2_plc_live.bin"),
    ):
        if cand.exists():
            return cand
    return None


def _make_matrix_bytes(keys: list[tuple[int, int]]) -> bytes:
    buf = bytearray(12)
    for row, col in keys:
        word = struct.unpack_from("<H", buf, row * 2)[0]
        word |= 1 << col
        struct.pack_into("<H", buf, row * 2, word)
    return bytes(buf)


def _make_demo_frame(track_idx: int, progress: float, elapsed_s: int) -> Image.Image:
    title, artist, accent, bg = _DEMO_TRACKS[track_idx % len(_DEMO_TRACKS)]
    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), bg)
    draw = ImageDraw.Draw(img)

    # Album art square
    draw.rectangle((14, 18, 118, 122), fill=(bg[0] + 18, bg[1] + 18, bg[2] + 22), outline=accent, width=2)
    pulse = int(8 * abs((progress * 4.0) % 2.0 - 1.0))
    draw.ellipse((32 + pulse, 36 + pulse, 100 - pulse, 104 - pulse), fill=accent)
    draw.ellipse((58, 62, 74, 78), fill=bg)

    # Track text
    draw.text((134, 32), title, fill=(244, 246, 248))
    draw.text((134, 54), artist, fill=(168, 178, 190))
    draw.text((134, 86), "DEMO STREAM (0xE0/0xE1)", fill=accent)
    draw.text((134, 104), f"Track #{track_idx % len(_DEMO_TRACKS) + 1} | {elapsed_s // 60:02d}:{elapsed_s % 60:02d}", fill=(140, 148, 160))

    # Progress bar (moving dirty rect)
    bx1, by1, bx2, by2 = 14, 142, 306, 152
    draw.rectangle((bx1, by1, bx2, by2), fill=(46, 52, 62))
    fill_x = bx1 + int((bx2 - bx1) * max(0.0, min(1.0, progress)))
    if fill_x > bx1:
        draw.rectangle((bx1, by1, fill_x, by2), fill=accent)
    return img


def _make_sample_abkt() -> bytes:
    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (22, 34, 58))
    draw = ImageDraw.Draw(img)
    for x in range(0, LCD_WIDTH, 16):
        c = (30 + (x // 2) % 180, 90 + (x // 3) % 120, 210)
        draw.rectangle((x, 0, x + 15, LCD_HEIGHT - 1), fill=c)
    draw.rectangle((40, 48, 280, 124), fill=(16, 20, 28), outline=(240, 244, 250), width=2)
    draw.text((76, 72), "QK80 MK2 ABKT TEST IMAGE", fill=(244, 246, 248))
    draw.text((104, 94), "320x172 RGB565 QSPI", fill=(120, 210, 255))
    pixels = image_to_rgb565_le(img)
    hdr = struct.pack("<4sHHIHHHH", b"ABKT", 20, 20, 20 + len(pixels), LCD_WIDTH, LCD_HEIGHT, 1, 0)
    return hdr + pixels


def _render_overlay(title: str, subtitle: str, detail: str, accent: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (14, 16, 20))
    draw = ImageDraw.Draw(img)
    draw.rectangle((8, 8, LCD_WIDTH - 9, LCD_HEIGHT - 9), outline=accent, width=2)
    draw.text((24, 38), title, fill=accent)
    draw.text((24, 72), subtitle, fill=(235, 238, 244))
    draw.text((24, 108), detail, fill=(150, 158, 170))
    return img


class _DirectVirtualMasterTransport:
    """Feeds exact 64-byte CDC 0xE0/0xE1 or non-blocking 0xC0/0xC1 packets through VirtualMaster."""

    def __init__(self, master: VirtualMaster, *, channel: str = "c0") -> None:
        self.master = master
        self.channel = channel

    def _call(self, cmd: int, args: bytes) -> bytes:
        pkt = bytearray(CDC_PACKET_SIZE)
        pkt[0] = cmd & 0xFF
        pkt[1 : 1 + len(args)] = args
        return self.master.handle_cdc_packet(bytes(pkt))

    def send_iamt(self, inner: bytes, *, hdr_u16: int = 0) -> None:
        data = build_iamt_file(inner, hdr_u16=hdr_u16, outer_w=OUTER_W, outer_h=OUTER_H)
        if self.channel == "c0":
            frames, fps, rows, cols, padded_len = compute_c0_dims(len(data))
            if fps != C0_LIVE_FPS or rows != C0_LIVE_ROWS:
                raise AssertionError("Unexpected 0xC0 constants")
            padded = data.ljust(padded_len, b"\x00")
            resp = self._call(CDC_MATRIX_INFO, bytes([frames, fps, rows, cols]))
            if resp[5] == CDC_ERR_FLAG:
                raise RuntimeError("Demo 0xC0 rejected by VirtualMaster")
            for off in range(0, padded_len, CDC_MATRIX_CHUNK):
                chunk = padded[off : off + CDC_MATRIX_CHUNK]
                args = struct.pack(">I", off) + bytes([len(chunk)]) + chunk
                self._call(CDC_MATRIX_BUFFER, args)
            return

        hdr = data[:20]
        resp = self._call(CDC_FILE_INFO, hdr)
        if resp[21] == CDC_ERR_FLAG:
            raise RuntimeError("Demo 0xE0 rejected by VirtualMaster")
        # Isolate 20-byte outer header (Master v1.1.1 quirk)
        first_args = struct.pack(">I", 0) + bytes([len(hdr)]) + hdr
        self._call(CDC_FILE_BUFFER, first_args)
        for off in range(20, len(data), CDC_CHUNK):
            chunk = data[off : off + CDC_CHUNK]
            args = struct.pack(">I", off) + bytes([len(chunk)]) + chunk
            self._call(CDC_FILE_BUFFER, args)

    def close(self) -> None:
        if self.channel == "e0":
            self._call(CDC_FILE_CANCEL, b"")


@dataclass
class TelemetrySnapshot:
    fw_label: str = "Loading..."
    fw_path: str = "(stock)"
    virtual_ms: int = 0
    flush_count: int = 0
    theme_id: int = 0
    heap_end: int = HEAP_FLOOR_DEFAULT
    min_sp: int = 0x20080000
    wdt_enabled: bool = False
    wdt_rate: float = 0.0
    wdt_total: int = 0
    wdt_stall_ms: int = 0
    bpr5: int = 0
    bpr6: int = 0
    qspi_erases: int = 0
    qspi_programs: int = 0
    rx_ring_count: int = 0
    rx_drops: int = 0
    master_locked: bool = False
    dropped_keys: int = 0
    active_channel: str = "idle"
    cdc_rx: int = 0
    cdc_tx: int = 0
    stream_bytes: int = 0
    frames_completed: int = 0
    paused: bool = False
    bootloader_mode: bool = False
    trap_error: str | None = None
    wdt_hang: bool = False
    demo_streaming: bool = False
    strict_lock: bool = True
    hw_timing: bool = False


class _EmulatorWorker(threading.Thread):
    """Single-threaded owner of QK80PLCEmulator + VirtualMaster."""

    FRAME_PERIOD_S = 0.016
    TICK_MS = 16

    def __init__(self, fw_path: Path | None = None) -> None:
        super().__init__(name="qk80-emu-worker", daemon=True)
        self._fw_path = fw_path
        self._cmd_q: queue.Queue[tuple[str, object]] = queue.Queue()
        self._cdc_q: queue.Queue[CDCRequest] = queue.Queue()
        self._stop_evt = threading.Event()
        self._wake_evt = threading.Event()
        self._lock = threading.Lock()
        self._logs: deque[tuple[str, str]] = deque(maxlen=400)

        # Non-blocking key phase sequencer (bounded interactive queue + cancellable macro queue)
        self._tap_q: deque[tuple[str, tuple[int, int]]] = deque(maxlen=2)
        self._macro_q: deque[tuple[str, tuple[int, int]]] = deque()
        self._macro_name: str | None = None
        self._macro_finishing: str | None = None
        self._active_phases: deque[tuple[bytes, int]] = deque()
        self._phase_end_ms: int | None = None

        self._paused = False
        self._bootloader_mode = False
        self._trap_error: str | None = None
        self._demo_streaming = False
        self._demo_channel = "c0"
        self._demo_next_t = 0.0
        self._demo_step = 0
        self._demo_canvas: LiveCanvas | None = None
        self._strict_lock = True
        self._hw_timing = False

        self._last_flush = -1
        self._latest_img: Image.Image | None = None
        self._snapshot = TelemetrySnapshot()
        self.emu: QK80PLCEmulator | None = None
        self.master: VirtualMaster | None = None

    def log(self, level: str, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        with self._lock:
            self._logs.append((level, f"[{ts}] {msg}"))

    def drain_logs(self) -> list[tuple[str, str]]:
        with self._lock:
            items = list(self._logs)
            self._logs.clear()
            return items

    def enqueue_tap(self, kind: str, key: tuple[int, int]) -> None:
        with self._lock:
            if self._macro_q or self._macro_name is not None or self._macro_finishing is not None:
                self._macro_q.clear()
                self._macro_name = None
                self._macro_finishing = None
            self._tap_q.append((kind, key))
        self._wake_evt.set()

    def _clear_input_pipeline(self, *, release_matrix: bool = False) -> None:
        with self._lock:
            self._tap_q.clear()
            self._macro_q.clear()
            self._macro_name = None
            self._macro_finishing = None
        self._active_phases.clear()
        self._phase_end_ms = None
        if release_matrix and self.master is not None:
            self.master.set_matrix(b"\x00" * 12)

    def post(self, cmd: str, arg: object = None) -> None:
        self._cmd_q.put((cmd, arg))
        self._wake_evt.set()

    def submit_cdc(self, req: CDCRequest) -> None:
        self._cdc_q.put(req)
        self._wake_evt.set()

    def get_state(self) -> tuple[TelemetrySnapshot, Image.Image | None]:
        with self._lock:
            img = self._latest_img
            self._latest_img = None
            return self._snapshot, img

    def stop(self) -> None:
        self._stop_evt.set()
        self._cmd_q.put(("stop", None))
        self._wake_evt.set()
        if self.is_alive():
            self.join(timeout=2.0)

    def _init_machine(self, fw_path: Path | None) -> None:
        self._fw_path = fw_path
        if fw_path is not None:
            fw_bytes = load_plc_firmware_file(fw_path)
            path_label = str(fw_path)
        else:
            fw_bytes = resolve_stock_plc_bytes()
            path_label = "(stock v1.1.1)"

        self.emu = QK80PLCEmulator(fw_bytes=fw_bytes, route_faults_to_vector=True)
        self.emu.periph.hw_timing_realism = self._hw_timing
        self.master = VirtualMaster(
            self.emu,
            strict_master_lock=self._strict_lock,
            on_log=self.log,
        )
        self._bootloader_mode = False
        self._trap_error = None
        self._demo_canvas = None
        self._last_flush = -1
        self._boot_machine()
        self.log("info", f"Loaded {self.emu.get_firmware_label()} from {path_label}")

    def _boot_machine(self, *, rescue_keys: bool = False) -> None:
        assert self.emu is not None and self.master is not None
        self._bootloader_mode = False
        self._trap_error = None
        self.master.reset_state()
        try:
            if rescue_keys:
                buf = _make_matrix_bytes([KEY_ESC, KEY_BKSP, KEY_SPACE])
                self.emu.uc.mem_write(0x20001218, buf)
                self.emu.boot(max_insns=50_000_000)
                self.emu.uc.mem_write(0x20001218, buf)
                self.emu.run_ms(120, step_ms=30, insns_per_step=250_000)
            else:
                self.emu.boot(max_insns=50_000_000)
        except SafetyTrapError as exc:
            self._handle_trap(exc)
        except Exception as exc:
            self._trap_error = str(exc)
            self.log("error", f"Boot error: {exc}")
        self._check_reset()

    def _handle_trap(self, exc: SafetyTrapError) -> None:
        self._clear_input_pipeline(release_matrix=False)
        self._trap_error = str(exc)
        self._paused = True
        self.log("error", f"SAFETY TRAP: {exc}")
        self._set_overlay(
            "SAFETY TRAP TRIGGERED",
            str(exc)[:42],
            "CPU halted. Click Cold Boot or Load FW.",
            (255, 86, 86),
        )

    def _set_overlay(self, title: str, subtitle: str, detail: str, accent: tuple[int, int, int]) -> None:
        img = _render_overlay(title, subtitle, detail, accent)
        with self._lock:
            self._latest_img = img

    def _check_reset(self) -> None:
        emu = self.emu
        if emu is None or not emu.periph.reset_requested:
            return
        reason = emu.periph.reset_reason or "RESET"
        bpr5 = emu.periph.ertc_bpr[5]
        bpr6 = emu.periph.ertc_bpr[6]
        self.log("warn", f"MCU RESET ({reason}) | BPR5=0x{bpr5:08X} | BPR6={bpr6}")

        if bpr5 == OTA_BOOTLOADER_MAGIC:
            self._clear_input_pipeline(release_matrix=False)
            self._bootloader_mode = True
            self._demo_streaming = False
            self._demo_canvas = None
            if self.master is not None:
                self.master.reset_state()
            self.log("info", "Entered vendor OTA bootloader mode (BPR5 == 0xF04669EF)")
            self._set_overlay(
                "OTA BOOTLOADER MODE",
                f"Entered via {reason} (BPR5=0x{bpr5:08X})",
                "BPR6={0} | Click Cold Boot or Load FW...".format(bpr6),
                (90, 220, 140),
            )
            return

        if reason == "WDT":
            self.log("warn", f"Auto-rebooting after WDT reset (BPR6={bpr6} preserved)")
            emu.warm_reset(preserve_bpr=True, preserve_eeconfig=True)
            self._boot_machine()

    def _step_key_sequencer(self) -> None:
        if self.emu is None or self.master is None:
            return
        if self._phase_end_ms is not None and self.emu.periph.virtual_ms >= self._phase_end_ms:
            self._phase_end_ms = None
        if self._phase_end_ms is not None:
            return

        if not self._active_phases:
            finished_name: str | None = None
            nxt: tuple[str, tuple[int, int]] | None = None
            with self._lock:
                if self._tap_q:
                    nxt = self._tap_q.popleft()
                elif self._macro_q:
                    nxt = self._macro_q.popleft()
                    if not self._macro_q and self._macro_name is not None:
                        self._macro_finishing = self._macro_name
                        self._macro_name = None
                elif self._macro_finishing is not None:
                    finished_name = self._macro_finishing
                    self._macro_finishing = None
            if finished_name is not None:
                self.log("info", f"{finished_name} finished (theme={self.emu.get_current_theme_id()})")
            if nxt is not None:
                kind, key = nxt
                if kind == "key_tap":
                    self._active_phases.extend((
                        (_make_matrix_bytes([key]), 24),
                        (b"\x00" * 12, 24),
                    ))
                elif kind == "fn_tap":
                    self._active_phases.extend((
                        (_make_matrix_bytes([KEY_FN]), 20),
                        (_make_matrix_bytes([KEY_FN, key]), 24),
                        (_make_matrix_bytes([KEY_FN]), 20),
                        (b"\x00" * 12, 24),
                    ))

        if self._active_phases:
            mat, dur_ms = self._active_phases.popleft()
            self.master.set_matrix(mat)
            self._phase_end_ms = self.emu.periph.virtual_ms + dur_ms

    def _run_demo_tick(self) -> None:
        if not self._demo_streaming or self._paused or self._bootloader_mode or self._trap_error:
            return
        now = time.monotonic()
        if now < self._demo_next_t:
            return
        self._demo_next_t = now + 0.18
        assert self.master is not None and self.emu is not None
        if self._demo_canvas is None:
            self._demo_canvas = LiveCanvas(
                _DirectVirtualMasterTransport(self.master, channel=self._demo_channel),
                auto_disconnect=False,
            )
        track_idx = self._demo_step // 24
        progress = (self._demo_step % 24) / 23.0
        img = _make_demo_frame(track_idx, progress, self._demo_step)
        try:
            self._demo_canvas.push(img, force_full=(self._demo_step % 24 == 0))
        except Exception as exc:
            self.log("warn", f"Demo stream error: {exc}")
            self._demo_streaming = False
        self._demo_step += 1
        self._check_reset()

    def _publish_snapshot(self) -> None:
        emu = self.emu
        master = self.master
        if emu is None or master is None:
            return
        new_img: Image.Image | None = None
        if not self._bootloader_mode and not self._trap_error:
            if emu.periph.lcd.flush_count != self._last_flush:
                self._last_flush = emu.periph.lcd.flush_count
                new_img = emu.get_image()
        snap = TelemetrySnapshot(
            fw_label=emu.get_firmware_label(),
            fw_path=str(self._fw_path) if self._fw_path else "(stock v1.1.1)",
            virtual_ms=emu.periph.virtual_ms,
            flush_count=emu.periph.lcd.flush_count,
            theme_id=emu.get_current_theme_id(),
            heap_end=emu.get_heap_end(),
            min_sp=emu.min_sp,
            wdt_enabled=emu.periph.wdt_enabled,
            wdt_rate=emu.periph.wdt_reloads_per_sec(),
            wdt_total=emu.periph.wdt_reload_count,
            wdt_stall_ms=emu.periph.wdt_stall_ms_total,
            bpr5=emu.periph.ertc_bpr[5],
            bpr6=emu.periph.ertc_bpr[6],
            qspi_erases=emu.periph.qspi.erase_count,
            qspi_programs=emu.periph.qspi.program_count,
            rx_ring_count=emu.get_rx_ring_count(),
            rx_drops=emu.uart_rx_drops,
            master_locked=master.upload_in_progress,
            dropped_keys=master.dropped_keys,
            active_channel=master.active_channel,
            cdc_rx=master.cdc_rx_packets,
            cdc_tx=master.cdc_tx_packets,
            stream_bytes=master.stream_bytes,
            frames_completed=master.frames_completed,
            paused=self._paused,
            bootloader_mode=self._bootloader_mode,
            trap_error=self._trap_error,
            wdt_hang=emu.wdt_hang_injected,
            demo_streaming=self._demo_streaming,
            strict_lock=master.strict_master_lock,
            hw_timing=emu.periph.hw_timing_realism,
        )
        with self._lock:
            self._snapshot = snap
            if new_img is not None:
                self._latest_img = new_img

    def _drain_cdc(self) -> bool:
        handled = False
        while True:
            try:
                req = self._cdc_q.get_nowait()
            except queue.Empty:
                break
            handled = True
            if self.master is not None and not self._bootloader_mode and not self._trap_error:
                try:
                    req.response = self.master.handle_cdc_packet(req.packet)
                    self._check_reset()
                except SafetyTrapError as exc:
                    self._handle_trap(exc)
                    out = bytearray(req.packet[:CDC_PACKET_SIZE]).ljust(CDC_PACKET_SIZE, b"\x00")
                    out[21] = CDC_ERR_FLAG
                    req.response = bytes(out)
                except Exception as exc:
                    self.log("error", f"CDC error: {exc}")
                    out = bytearray(req.packet[:CDC_PACKET_SIZE]).ljust(CDC_PACKET_SIZE, b"\x00")
                    out[21] = CDC_ERR_FLAG
                    req.response = bytes(out)
            else:
                out = bytearray(req.packet[:CDC_PACKET_SIZE]).ljust(CDC_PACKET_SIZE, b"\x00")
                out[21] = CDC_ERR_FLAG
                req.response = bytes(out)
            req.done.set()
        return handled

    def _handle_cmd(self, cmd: str, arg: object) -> bool:
        if cmd == "stop":
            return False
        assert self.emu is not None and self.master is not None
        try:
            if cmd == "load_fw":
                self._clear_input_pipeline(release_matrix=False)
                self._init_machine(Path(str(arg)))
            elif cmd == "reload_fw":
                self._clear_input_pipeline(release_matrix=False)
                self._init_machine(self._fw_path)
            elif cmd == "warm_reset":
                self._clear_input_pipeline(release_matrix=False)
                self.emu.warm_reset(preserve_bpr=True, preserve_eeconfig=True)
                self._boot_machine()
                self.log("info", "Warm reset complete")
            elif cmd == "cold_reset":
                self._clear_input_pipeline(release_matrix=False)
                self.emu.cold_reset(preserve_eeconfig=True, preserve_qspi=True)
                self._boot_machine()
                self.log("info", "Cold boot complete (BPR cleared, eeconfig/QSPI kept)")
            elif cmd == "factory_wipe":
                self._clear_input_pipeline(release_matrix=False)
                self.emu.cold_reset(preserve_eeconfig=False, preserve_qspi=False)
                self._boot_machine()
                self.log("info", "Factory wipe complete (eeconfig + QSPI + BPR cleared)")
            elif cmd == "set_paused":
                self._paused = bool(arg)
                if self._paused:
                    self._clear_input_pipeline(release_matrix=True)
                self.log("info", "Paused" if self._paused else "Resumed")
            elif cmd == "key_tap":
                if not self._bootloader_mode and not self._trap_error:
                    self.enqueue_tap("key_tap", arg)  # type: ignore[arg-type]
            elif cmd == "fn_tap":
                if not self._bootloader_mode and not self._trap_error:
                    self.enqueue_tap("fn_tap", arg)  # type: ignore[arg-type]
            elif cmd == "rescue_boot":
                self._clear_input_pipeline(release_matrix=False)
                self.emu.cold_reset(preserve_eeconfig=True, preserve_qspi=True)
                self._boot_machine(rescue_keys=True)
                self.log("info", "Triggered early rescue combo (Esc + Bksp + Space)")
            elif cmd == "spam_themes":
                if not self._bootloader_mode and not self._trap_error:
                    if self._macro_q or self._macro_name is not None or self._macro_finishing is not None:
                        self._clear_input_pipeline(release_matrix=True)
                        self.log("info", "Cancelled running macro")
                    else:
                        with self._lock:
                            self._macro_q.clear()
                            self._macro_q.extend(("key_tap", KEY_SCR_HOME) for _ in range(10))
                            self._macro_name = "Spam Theme x10"
                            self._macro_finishing = None
                        self.log("info", "Stress test: spamming Theme x10 (click again or press key to cancel)")
            elif cmd == "spam_menu":
                if not self._bootloader_mode and not self._trap_error:
                    if self._macro_q or self._macro_name is not None or self._macro_finishing is not None:
                        self._clear_input_pipeline(release_matrix=True)
                        self.log("info", "Cancelled running macro")
                    else:
                        with self._lock:
                            self._macro_q.clear()
                            for _ in range(10):
                                self._macro_q.append(("fn_tap", KEY_ENTER))
                                self._macro_q.append(("fn_tap", KEY_BKSP))
                            self._macro_name = "Spam Menu x10"
                            self._macro_finishing = None
                        self.log("info", "Stress test: spamming Menu/Back x10 (click again or press key to cancel)")
            elif cmd == "upload_abkt":
                if not self._bootloader_mode and not self._trap_error:
                    self.log("info", "Uploading 320x172 sample ABKT image to QSPI...")
                    self.emu.send_abkt(_make_sample_abkt())
                    self.log("info", f"ABKT upload done (QSPI E={self.emu.periph.qspi.erase_count} P={self.emu.periph.qspi.program_count})")
            elif cmd == "inject_hardfault":
                if not self._bootloader_mode and not self._trap_error:
                    self.log("warn", "Injecting HardFault (vector slot 3)...")
                    self.emu.trigger_hardfault(slot=3)
                    self._check_reset()
            elif cmd == "toggle_wdt_hang":
                self.emu.wdt_hang_injected = not self.emu.wdt_hang_injected
                self.log(
                    "warn",
                    f"WDT hang {'ENABLED (superloop frozen — wait 4s)' if self.emu.wdt_hang_injected else 'cleared'}",
                )
            elif cmd == "toggle_demo_stream":
                self._demo_streaming = not self._demo_streaming
                self._demo_canvas = None
                self._demo_next_t = 0.0
                if not self._demo_streaming and self._demo_channel == "e0" and self.master is not None:
                    self.master.handle_cdc_packet(bytes([CDC_FILE_CANCEL]) + b"\x00" * (CDC_PACKET_SIZE - 1))
                ch_label = "0xC0/0xC1 non-blocking" if self._demo_channel == "c0" else "0xE0/0xE1 legacy"
                self.log("info", f"Demo stream {'STARTED (' + ch_label + ')' if self._demo_streaming else 'STOPPED'}")
            elif cmd == "set_demo_channel":
                self._demo_channel = "c0" if bool(arg) else "e0"
                self._demo_canvas = None
                ch_label = "0xC0/0xC1 (No Lock)" if self._demo_channel == "c0" else "0xE0/0xE1 (Legacy Lock)"
                self.log("info", f"Demo stream channel: {ch_label}")
            elif cmd == "set_strict_lock":
                self._strict_lock = bool(arg)
                self.master.strict_master_lock = self._strict_lock
                self.log("info", f"Strict Master v1.1.1 lock (0x2000D4A5): {'ON' if self._strict_lock else 'OFF'}")
            elif cmd == "set_hw_timing":
                self._hw_timing = bool(arg)
                self.emu.periph.hw_timing_realism = self._hw_timing
                self.log("info", f"HW timing realism (WDT 125us / SPI2 ~18ms): {'ON' if self._hw_timing else 'OFF'}")
            elif cmd == "save_screenshot":
                p = Path(str(arg))
                self.emu.save_screenshot(p)
                self.log("info", f"Saved screenshot to {p}")
        except SafetyTrapError as exc:
            self._handle_trap(exc)
        except Exception as exc:
            self.log("error", f"Command '{cmd}' error: {exc}")
        return True

    def run(self) -> None:
        self._init_machine(self._fw_path)
        self._publish_snapshot()
        last_pub = time.monotonic()

        while not self._stop_evt.is_set():
            tick_start = time.monotonic()
            self._wake_evt.clear()
            did_work = self._drain_cdc()

            # Drain all queued UI commands (checking CDC priority between items)
            while True:
                try:
                    cmd, arg = self._cmd_q.get_nowait()
                except queue.Empty:
                    break
                if not self._handle_cmd(cmd, arg):
                    return
                did_work = True
                self._drain_cdc()

            active = (
                not self._paused
                and not self._bootloader_mode
                and not self._trap_error
                and self.emu is not None
            )
            if active and self.emu is not None:
                try:
                    self._step_key_sequencer()
                    self._run_demo_tick()
                    if self.emu.wdt_hang_injected:
                        self.emu.periph.advance_ms(self.TICK_MS)
                    else:
                        self.emu.periph.advance_ms(self.TICK_MS)
                        self.emu.step_superloop(1, max_insns=800_000)
                    self._check_reset()
                except SafetyTrapError as exc:
                    self._handle_trap(exc)
                except Exception as exc:
                    self._trap_error = str(exc)
                    self.log("error", f"Runtime error: {exc}")

            now = time.monotonic()
            flushed = self.emu is not None and self.emu.periph.lcd.flush_count != self._last_flush
            if flushed or did_work or (now - last_pub) >= 0.032:
                self._publish_snapshot()
                last_pub = now

            if self._cdc_q.empty() and self._cmd_q.empty():
                if not active:
                    self._wake_evt.wait(timeout=0.05)
                else:
                    rem = self.FRAME_PERIOD_S - (time.monotonic() - tick_start)
                    if rem > 0.001:
                        self._wake_evt.wait(timeout=rem)


class EmulatorViewer:
    """Dark-mode VM / console emulator GUI for QK80 MK2 PLC firmware."""

    BG = "#16181d"
    PANEL = "#1f232b"
    PANEL_ALT = "#262b35"
    FG = "#e6e9ef"
    MUTED = "#9aa3b2"
    GREEN = "#4ade80"
    RED = "#f87171"
    AMBER = "#fbbf24"
    BLUE = "#60a5fa"

    def __init__(
        self,
        fw_path: str | Path | None = None,
        scale: int = 3,
        tcp_port: int = 5142,
        *,
        start_tcp: bool = True,
    ) -> None:
        self.scale = max(1, min(4, scale))
        self.tcp_port = tcp_port

        if fw_path is not None:
            resolved_fw: Path | None = Path(fw_path)
        else:
            resolved_fw = _default_fw_path()

        self.worker = _EmulatorWorker(fw_path=resolved_fw)
        self.tcp_server = TCPCDCServer(
            self.worker.submit_cdc,
            host="127.0.0.1",
            port=tcp_port,
            on_log=self.worker.log,
        )
        self.com_bridge: SerialCDCBridge | None = None

        self.root = tk.Tk()
        self.root.title("QK80 MK2 PLC Emulator VM (AT32F435 + Virtual Master)")
        self.root.configure(bg=self.BG)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._photo: ImageTk.PhotoImage | None = None
        self._last_img: Image.Image | None = None
        self._held_keycodes: set[int] = set()
        self._com_display_to_dev: dict[str, str] = {}
        self._last_heap_state: tuple[int, int, int] | None = None
        self._pause_var = tk.StringVar(value="Pause")
        self._tcp_btn_var = tk.StringVar(value="Start TCP")
        self._tcp_status_var = tk.StringVar(value=f"Stopped (127.0.0.1:{tcp_port})")
        self._com_btn_var = tk.StringVar(value="Attach")
        self._strict_var = tk.BooleanVar(value=True)
        self._realism_var = tk.BooleanVar(value=False)
        self._demo_c0_var = tk.BooleanVar(value=True)
        self._scale_var = tk.StringVar(value=f"{self.scale}×")

        self._build_ui()
        self._bind_keys()

        self.worker.start()
        if start_tcp:
            self._start_tcp()
        self._poll_ui()

    def _build_ui(self) -> None:
        # Top toolbar
        tb = tk.Frame(self.root, bg=self.PANEL, pady=6, padx=8)
        tb.pack(fill=tk.X)

        def tb_btn(text: str, cmd) -> tk.Button:
            b = tk.Button(
                tb,
                text=text,
                command=cmd,
                bg=self.PANEL_ALT,
                fg=self.FG,
                activebackground="#343b49",
                activeforeground=self.FG,
                relief=tk.FLAT,
                padx=8,
                pady=3,
            )
            b.pack(side=tk.LEFT, padx=2)
            return b

        tb_btn("Load FW...", self._choose_fw)
        tb_btn("Reload", lambda: self.worker.post("reload_fw"))
        tb_btn("Warm Reset", lambda: self.worker.post("warm_reset"))
        tb_btn("Cold Boot", lambda: self.worker.post("cold_reset"))
        tb_btn("Factory Wipe", lambda: self.worker.post("factory_wipe"))
        tk.Button(
            tb,
            textvariable=self._pause_var,
            command=self._toggle_pause,
            bg=self.PANEL_ALT,
            fg=self.FG,
            relief=tk.FLAT,
            padx=8,
            pady=3,
        ).pack(side=tk.LEFT, padx=2)
        tk.Label(tb, text="Scale:", bg=self.PANEL, fg=self.MUTED).pack(side=tk.LEFT, padx=(8, 2))
        scale_box = ttk.Combobox(tb, textvariable=self._scale_var, values=("2×", "3×"), width=4, state="readonly")
        scale_box.pack(side=tk.LEFT)
        scale_box.bind("<<ComboboxSelected>>", self._on_scale_change)
        tb_btn("Screenshot", self._save_screenshot)

        # Main split layout
        body = tk.Frame(self.root, bg=self.BG, padx=10, pady=10)
        body.pack(fill=tk.BOTH, expand=True)

        left = tk.Frame(body, bg=self.BG)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 10))

        right = tk.Frame(body, bg=self.BG, width=380)
        right.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

        # LCD viewport
        lcd_frame = tk.Frame(left, bg="#0b0d10", bd=2, relief=tk.SUNKEN)
        lcd_frame.pack(pady=(0, 8))
        self.canvas_lbl = tk.Label(lcd_frame, bg="black", bd=0)
        self.canvas_lbl.pack()

        # Hardware Keys
        keys_box = tk.LabelFrame(left, text="Hardware Keys (via Virtual Master 0x2A)", bg=self.PANEL, fg=self.MUTED, padx=6, pady=6)
        keys_box.pack(fill=tk.X, pady=(0, 6))
        row1 = tk.Frame(keys_box, bg=self.PANEL)
        row1.pack(fill=tk.X, pady=2)
        for text, fn in (
            ("Theme (T)", lambda: self.worker.enqueue_tap("key_tap", KEY_SCR_HOME)),
            ("Menu (Enter)", lambda: self.worker.enqueue_tap("fn_tap", KEY_ENTER)),
            ("Back (Esc)", lambda: self.worker.enqueue_tap("fn_tap", KEY_BKSP)),
            ("Space", lambda: self.worker.enqueue_tap("key_tap", KEY_SPACE)),
            ("Rescue Boot", lambda: self.worker.post("rescue_boot")),
        ):
            tk.Button(row1, text=text, command=fn, bg=self.PANEL_ALT, fg=self.FG, relief=tk.FLAT, padx=7, pady=3).pack(side=tk.LEFT, padx=2)
        row2 = tk.Frame(keys_box, bg=self.PANEL)
        row2.pack(fill=tk.X, pady=2)
        for text, fn in (
            ("◀ Left", lambda: self.worker.enqueue_tap("fn_tap", KEY_LEFT)),
            ("▲ Up", lambda: self.worker.enqueue_tap("fn_tap", KEY_UP)),
            ("▼ Down", lambda: self.worker.enqueue_tap("fn_tap", KEY_DOWN)),
            ("▶ Right", lambda: self.worker.enqueue_tap("fn_tap", KEY_RIGHT)),
        ):
            tk.Button(row2, text=text, command=fn, bg=self.PANEL_ALT, fg=self.FG, relief=tk.FLAT, width=10, pady=3).pack(side=tk.LEFT, padx=2)

        # Stress Tests & Faults
        stress_box = tk.LabelFrame(left, text="Stress Tests & Fault Injection", bg=self.PANEL, fg=self.MUTED, padx=6, pady=6)
        stress_box.pack(fill=tk.X, pady=(0, 6))
        sr1 = tk.Frame(stress_box, bg=self.PANEL)
        sr1.pack(fill=tk.X, pady=2)
        for text, cmd in (
            ("Spam Theme ×10", "spam_themes"),
            ("Spam Menu ×10", "spam_menu"),
            ("Upload ABKT", "upload_abkt"),
            ("Demo Stream", "toggle_demo_stream"),
        ):
            tk.Button(sr1, text=text, command=lambda c=cmd: self.worker.post(c), bg=self.PANEL_ALT, fg=self.FG, relief=tk.FLAT, padx=7, pady=3).pack(side=tk.LEFT, padx=2)
        sr2 = tk.Frame(stress_box, bg=self.PANEL)
        sr2.pack(fill=tk.X, pady=2)
        tk.Button(sr2, text="Inject HardFault", command=lambda: self.worker.post("inject_hardfault"), bg="#4a2024", fg=self.RED, relief=tk.FLAT, padx=8, pady=3).pack(side=tk.LEFT, padx=2)
        tk.Button(sr2, text="Trigger WDT Hang", command=lambda: self.worker.post("toggle_wdt_hang"), bg="#4a3818", fg=self.AMBER, relief=tk.FLAT, padx=8, pady=3).pack(side=tk.LEFT, padx=2)

        # Plugin Stream Bridge
        bridge_box = tk.LabelFrame(left, text="Plugin Stream Bridge (Virtual Master CDC)", bg=self.PANEL, fg=self.MUTED, padx=6, pady=6)
        bridge_box.pack(fill=tk.X)

        tcp_row = tk.Frame(bridge_box, bg=self.PANEL)
        tcp_row.pack(fill=tk.X, pady=2)
        tk.Button(tcp_row, textvariable=self._tcp_btn_var, command=self._toggle_tcp, bg=self.PANEL_ALT, fg=self.FG, relief=tk.FLAT, width=10).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(tcp_row, text="Copy URL", command=self._copy_tcp_url, bg=self.PANEL_ALT, fg=self.BLUE, relief=tk.FLAT, width=9).pack(side=tk.LEFT, padx=(0, 6))
        tk.Label(tcp_row, textvariable=self._tcp_status_var, bg=self.PANEL, fg=self.FG, font=("Consolas", 9)).pack(side=tk.LEFT)

        com_row = tk.Frame(bridge_box, bg=self.PANEL)
        com_row.pack(fill=tk.X, pady=2)
        tk.Label(com_row, text="COM:", bg=self.PANEL, fg=self.MUTED).pack(side=tk.LEFT, padx=(0, 4))
        self.com_combo = ttk.Combobox(com_row, width=26, state="readonly")
        self.com_combo.pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(com_row, text="Refresh", command=self._refresh_com_ports, bg=self.PANEL_ALT, fg=self.FG, relief=tk.FLAT, padx=6).pack(side=tk.LEFT, padx=2)
        tk.Button(com_row, textvariable=self._com_btn_var, command=self._toggle_com, bg=self.PANEL_ALT, fg=self.FG, relief=tk.FLAT, width=8).pack(side=tk.LEFT, padx=2)
        self._refresh_com_ports()

        chk_row = tk.Frame(bridge_box, bg=self.PANEL)
        chk_row.pack(fill=tk.X, pady=(4, 0))
        tk.Checkbutton(
            chk_row,
            text="Strict Master v1.1.1 Lock (0x2000D4A5)",
            variable=self._strict_var,
            command=lambda: self.worker.post("set_strict_lock", self._strict_var.get()),
            bg=self.PANEL,
            fg=self.FG,
            selectcolor=self.PANEL_ALT,
            activebackground=self.PANEL,
            activeforeground=self.FG,
        ).pack(side=tk.LEFT, padx=(0, 10))
        tk.Checkbutton(
            chk_row,
            text="HW Timing Realism (WDT/SPI2)",
            variable=self._realism_var,
            command=lambda: self.worker.post("set_hw_timing", self._realism_var.get()),
            bg=self.PANEL,
            fg=self.FG,
            selectcolor=self.PANEL_ALT,
            activebackground=self.PANEL,
            activeforeground=self.FG,
        ).pack(side=tk.LEFT, padx=(0, 10))
        chk_row2 = tk.Frame(bridge_box, bg=self.PANEL)
        chk_row2.pack(fill=tk.X, pady=(2, 0))
        tk.Checkbutton(
            chk_row2,
            text="Demo via 0xC0/0xC1 (Non-Blocking, No Key Lock)",
            variable=self._demo_c0_var,
            command=lambda: self.worker.post("set_demo_channel", self._demo_c0_var.get()),
            bg=self.PANEL,
            fg=self.FG,
            selectcolor=self.PANEL_ALT,
            activebackground=self.PANEL,
            activeforeground=self.FG,
        ).pack(side=tk.LEFT)

        # Right Pane: Telemetry
        tel_box = tk.LabelFrame(right, text="MCU Telemetry", bg=self.PANEL, fg=self.MUTED, padx=8, pady=6)
        tel_box.pack(fill=tk.X, pady=(0, 6))

        self._fw_lbl = tk.Label(tel_box, text="FW: ...", bg=self.PANEL, fg=self.BLUE, font=("Consolas", 10, "bold"), anchor="w")
        self._fw_lbl.pack(fill=tk.X)
        self._theme_lbl = tk.Label(tel_box, text="Theme: ...", bg=self.PANEL, fg=self.FG, font=("Consolas", 9), anchor="w")
        self._theme_lbl.pack(fill=tk.X)
        self._time_lbl = tk.Label(tel_box, text="t=0 ms | flushes=0", bg=self.PANEL, fg=self.MUTED, font=("Consolas", 9), anchor="w")
        self._time_lbl.pack(fill=tk.X, pady=(0, 4))

        # Heap bar
        tk.Label(tel_box, text="SRAM Heap (ceiling 0x2007A000)", bg=self.PANEL, fg=self.MUTED, font=("Consolas", 8), anchor="w").pack(fill=tk.X)
        self._heap_canvas = tk.Canvas(tel_box, height=16, bg="#111318", highlightthickness=0)
        self._heap_canvas.pack(fill=tk.X, pady=(2, 2))
        self._heap_lbl = tk.Label(tel_box, text="heap=0x0 | min_sp=0x20080000", bg=self.PANEL, fg=self.FG, font=("Consolas", 9), anchor="w")
        self._heap_lbl.pack(fill=tk.X, pady=(0, 4))

        # WDT & Parachutes
        self._wdt_lbl = tk.Label(tel_box, text="WDT: OFF | 0.0/s | BPR5=0x0 BPR6=0", bg=self.PANEL, fg=self.FG, font=("Consolas", 9), anchor="w")
        self._wdt_lbl.pack(fill=tk.X)

        # Master & Bus Health
        self._lock_lbl = tk.Label(tel_box, text="Master 0x2000D4A5: IDLE", bg=self.PANEL, fg=self.GREEN, font=("Consolas", 9, "bold"), anchor="w")
        self._lock_lbl.pack(fill=tk.X, pady=(4, 0))
        self._drop_lbl = tk.Label(tel_box, text="Dropped Keys: 0 | RX Drops: 0", bg=self.PANEL, fg=self.FG, font=("Consolas", 9), anchor="w")
        self._drop_lbl.pack(fill=tk.X)
        self._qspi_lbl = tk.Label(tel_box, text="QSPI E=0 P=0 | ch=idle", bg=self.PANEL, fg=self.FG, font=("Consolas", 9), anchor="w")
        self._qspi_lbl.pack(fill=tk.X)
        self._cdc_lbl = tk.Label(tel_box, text="CDC RX=0 TX=0 | frames=0 | 0 B", bg=self.PANEL, fg=self.MUTED, font=("Consolas", 9), anchor="w")
        self._cdc_lbl.pack(fill=tk.X)

        # Event Log
        log_box = tk.LabelFrame(right, text="Event Log", bg=self.PANEL, fg=self.MUTED, padx=6, pady=6)
        log_box.pack(fill=tk.BOTH, expand=True)
        log_hdr = tk.Frame(log_box, bg=self.PANEL)
        log_hdr.pack(fill=tk.X, pady=(0, 3))
        tk.Button(log_hdr, text="Clear", command=self._clear_log, bg=self.PANEL_ALT, fg=self.FG, relief=tk.FLAT, padx=6, pady=1).pack(side=tk.RIGHT)

        log_inner = tk.Frame(log_box, bg=self.PANEL)
        log_inner.pack(fill=tk.BOTH, expand=True)
        self._log_text = tk.Text(
            log_inner,
            height=16,
            width=46,
            bg="#111318",
            fg=self.FG,
            font=("Consolas", 8),
            relief=tk.FLAT,
            state=tk.DISABLED,
            wrap=tk.WORD,
        )
        sb = tk.Scrollbar(log_inner, command=self._log_text.yview)
        self._log_text.configure(yscrollcommand=sb.set)
        self._log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self._log_text.tag_configure("warn", foreground=self.AMBER)
        self._log_text.tag_configure("error", foreground=self.RED)
        self._log_text.tag_configure("info", foreground="#c9d1d9")

    _KEY_BINDINGS: dict[str, tuple[str, tuple[int, int]]] = {
        "Left": ("fn_tap", KEY_LEFT),
        "Right": ("fn_tap", KEY_RIGHT),
        "Up": ("fn_tap", KEY_UP),
        "Down": ("fn_tap", KEY_DOWN),
        "Return": ("fn_tap", KEY_ENTER),
        "m": ("fn_tap", KEY_ENTER),
        "M": ("fn_tap", KEY_ENTER),
        "Escape": ("fn_tap", KEY_BKSP),
        "BackSpace": ("fn_tap", KEY_BKSP),
        "space": ("key_tap", KEY_SPACE),
        "t": ("key_tap", KEY_SCR_HOME),
        "T": ("key_tap", KEY_SCR_HOME),
    }

    def _bind_keys(self) -> None:
        self.root.bind("<KeyPress>", self._on_key_press)
        self.root.bind("<KeyRelease>", self._on_key_release)
        self.root.bind("<FocusOut>", self._on_focus_out)

    def _on_key_press(self, event: tk.Event) -> None:
        if isinstance(event.widget, ttk.Combobox):
            return
        kc = getattr(event, "keycode", None)
        if kc is not None and kc in self._held_keycodes:
            return
        action = self._KEY_BINDINGS.get(event.keysym)
        if action is None:
            return
        if kc is not None:
            self._held_keycodes.add(kc)
        kind, key = action
        self.worker.enqueue_tap(kind, key)

    def _on_key_release(self, event: tk.Event) -> None:
        kc = getattr(event, "keycode", None)
        if kc is not None:
            self._held_keycodes.discard(kc)

    def _on_focus_out(self, _event: tk.Event) -> None:
        self._held_keycodes.clear()

    def _choose_fw(self) -> None:
        p = filedialog.askopenfilename(
            title="Select QK80 MK2 PLC Firmware (.uf2 or .bin)",
            filetypes=[("PLC Firmware", "*.uf2 *.bin"), ("All Files", "*.*")],
        )
        if p:
            self.worker.post("load_fw", p)

    def _toggle_pause(self) -> None:
        snap, _ = self.worker.get_state()
        new_state = not snap.paused
        self.worker.post("set_paused", new_state)
        self._pause_var.set("Resume" if new_state else "Pause")

    def _on_scale_change(self, _evt=None) -> None:
        self.scale = 2 if self._scale_var.get().startswith("2") else 3
        if self._last_img is not None:
            self._render_image(self._last_img)

    def _save_screenshot(self) -> None:
        snap, _ = self.worker.get_state()
        out = Path("scratch") / f"viewer_{snap.virtual_ms}ms.png"
        self.worker.post("save_screenshot", str(out))

    def _start_tcp(self) -> None:
        try:
            self.tcp_server.start()
            self._tcp_btn_var.set("Stop TCP")
            self._tcp_status_var.set(f"Listening 127.0.0.1:{self.tcp_server.port}")
        except OSError as exc:
            self.worker.log("error", f"Failed to start TCP server: {exc}")
            self._tcp_status_var.set(f"Error: {exc}")

    def _toggle_tcp(self) -> None:
        if self.tcp_server.running:
            self.tcp_server.stop()
            self._tcp_btn_var.set("Start TCP")
            self._tcp_status_var.set(f"Stopped (127.0.0.1:{self.tcp_port})")
        else:
            self._start_tcp()

    def _copy_tcp_url(self) -> None:
        url = f"socket://127.0.0.1:{self.tcp_server.port}"
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self.worker.log("info", f"Copied {url} to clipboard")

    def _refresh_com_ports(self) -> None:
        details = SerialCDCBridge.list_com_port_details()
        self._com_display_to_dev.clear()
        labels: list[str] = []
        auto_select = ""
        for dev, desc, hwid in details:
            clean_desc = desc.replace(f"({dev})", "").strip()
            if "514B:4D02" in hwid.upper():
                label = f"{dev} — {clean_desc} [Real QK80]" if clean_desc else f"{dev} [Real QK80]"
            else:
                label = f"{dev} — {clean_desc}" if clean_desc else dev
            self._com_display_to_dev[label] = dev
            labels.append(label)
            meta = f"{desc} {hwid}".lower()
            if not auto_select and any(tok in meta for tok in ("com0com", "virtual", "cnca", "cncb")):
                auto_select = label
        self.com_combo["values"] = labels
        self.com_combo.set(auto_select)

    def _toggle_com(self) -> None:
        if self.com_bridge is not None and self.com_bridge.running:
            self.com_bridge.stop()
            self.com_bridge = None
            self._com_btn_var.set("Attach")
            return
        sel = self.com_combo.get().strip()
        if not sel:
            self.worker.log(
                "warn",
                f"No virtual COM port selected. Use TCP socket://127.0.0.1:{self.tcp_server.port} or install a com0com pair.",
            )
            return
        port = self._com_display_to_dev.get(sel, sel)
        bridge = SerialCDCBridge(self.worker.submit_cdc, port, on_log=self.worker.log)
        try:
            bridge.start()
            self.com_bridge = bridge
            self._com_btn_var.set("Detach")
        except Exception as exc:
            self.worker.log(
                "error",
                f"COM attach failed ({port}): {exc} — use TCP socket://127.0.0.1:{self.tcp_server.port} or a com0com virtual pair.",
            )

    def _clear_log(self) -> None:
        self._log_text.configure(state=tk.NORMAL)
        self._log_text.delete("1.0", tk.END)
        self._log_text.configure(state=tk.DISABLED)

    def _render_image(self, img: Image.Image) -> None:
        self._last_img = img
        scaled = img.resize((LCD_WIDTH * self.scale, LCD_HEIGHT * self.scale), Image.Resampling.NEAREST)
        self._photo = ImageTk.PhotoImage(scaled)
        self.canvas_lbl.configure(image=self._photo)

    def _update_heap_bar(self, heap_end: int, min_sp: int) -> None:
        w = max(100, self._heap_canvas.winfo_width())
        state = (heap_end, min_sp, w)
        if state == self._last_heap_state:
            return
        self._last_heap_state = state
        used = max(0, heap_end - HEAP_FLOOR_DEFAULT)
        total = max(1, HEAP_CEILING - HEAP_FLOOR_DEFAULT)
        free_kb = max(0, HEAP_CEILING - heap_end) / 1024.0
        frac = min(1.0, used / total)
        self._heap_canvas.delete("all")
        color = self.GREEN if frac < 0.72 else (self.AMBER if frac < 0.88 else self.RED)
        self._heap_canvas.create_rectangle(0, 0, int(w * frac), 16, fill=color, width=0)
        self._heap_lbl.configure(
            text=f"heap=0x{heap_end:08X} ({free_kb:.1f} KB free) | min_sp=0x{min_sp:08X}",
            fg=self.RED if heap_end >= HEAP_CEILING or min_sp < HEAP_CEILING else self.FG,
        )

    def _poll_ui(self) -> None:
        snap, img = self.worker.get_state()
        if img is not None:
            self._render_image(img)

        self._fw_lbl.configure(text=f"FW: {snap.fw_label}")
        tname = THEME_NAMES.get(snap.theme_id, f"Unknown ({snap.theme_id})")
        state_tag = " [BOOTLOADER]" if snap.bootloader_mode else (" [PAUSED]" if snap.paused else "")
        self._theme_lbl.configure(text=f"Theme: {snap.theme_id} ({tname}){state_tag}")
        self._time_lbl.configure(
            text=f"t={snap.virtual_ms} ms | flushes={snap.flush_count} | ring={snap.rx_ring_count}"
        )
        self._update_heap_bar(snap.heap_end, snap.min_sp)

        wdt_color = self.RED if snap.wdt_rate > 50.0 else (self.GREEN if snap.wdt_enabled else self.MUTED)
        self._wdt_lbl.configure(
            text=f"WDT: {'ON' if snap.wdt_enabled else 'OFF'} | {snap.wdt_rate:.0f}/s (n={snap.wdt_total}) | BPR5=0x{snap.bpr5:X} BPR6={snap.bpr6}",
            fg=wdt_color,
        )

        self._lock_lbl.configure(
            text=f"Master 0x2000D4A5: {'LOCKED' if snap.master_locked else 'IDLE'} ({snap.active_channel})",
            fg=self.RED if snap.master_locked else self.GREEN,
        )
        self._drop_lbl.configure(
            text=f"Dropped Keys: {snap.dropped_keys} | RX Drops: {snap.rx_drops}",
            fg=self.RED if (snap.dropped_keys > 0 or snap.rx_drops > 0) else self.FG,
        )
        qspi_bad = (snap.theme_id == 5 and (snap.qspi_erases > 0 or snap.qspi_programs > 0))
        self._qspi_lbl.configure(
            text=f"QSPI E={snap.qspi_erases} P={snap.qspi_programs} | WDT stall={snap.wdt_stall_ms} ms",
            fg=self.RED if qspi_bad else self.FG,
        )
        self._cdc_lbl.configure(
            text=f"CDC RX={snap.cdc_rx} TX={snap.cdc_tx} | frames={snap.frames_completed} | {snap.stream_bytes:,} B"
        )
        self._pause_var.set("Resume" if snap.paused else "Pause")

        if self.tcp_server.running:
            if self.tcp_server.client_addr:
                ca = self.tcp_server.client_addr
                self._tcp_status_var.set(f"Client {ca[0]}:{ca[1]} | rx={snap.cdc_rx}")
            else:
                self._tcp_status_var.set(f"Listening 127.0.0.1:{self.tcp_server.port}")

        for level, msg in self.worker.drain_logs():
            self._log_text.configure(state=tk.NORMAL)
            self._log_text.insert(tk.END, msg + "\n", level)
            self._log_text.see(tk.END)
            self._log_text.configure(state=tk.DISABLED)

        self.root.after(16, self._poll_ui)

    def _on_close(self) -> None:
        if self.com_bridge is not None:
            self.com_bridge.stop()
        self.tcp_server.stop()
        self.worker.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    ap = argparse.ArgumentParser(description="QK80 MK2 PLC VM / Console Emulator GUI")
    ap.add_argument("fw_path", nargs="?", default=None, help="Path to PLC .uf2 or .bin firmware")
    ap.add_argument("--scale", type=int, default=3, choices=(1, 2, 3, 4), help="LCD scale factor (default: 3)")
    ap.add_argument("--port", type=int, default=5142, help="TCP CDC bridge port (default: 5142)")
    ap.add_argument("--no-tcp", action="store_true", help="Do not auto-start the TCP CDC bridge")
    args = ap.parse_args()
    EmulatorViewer(
        fw_path=args.fw_path,
        scale=args.scale,
        tcp_port=args.port,
        start_tcp=not args.no_tcp,
    ).run()


if __name__ == "__main__":
    main()

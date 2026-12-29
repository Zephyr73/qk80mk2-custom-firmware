"""1:1 Virtual Master (nRF52840) USB CDC <-> PLC UART bridge with TCP & COM servers.

Faithfully models stock QK80 MK2 Master v1.1.1's:
  - 0xE0 / 0xE1 / 0xE2 screen file relay (UART 0x50..0x54) INCLUDING the
    0x2000D4A5 upload-lock flag that blocks UART 0x2A key delivery while busy.
  - 0xC0 / 0xC1 matrix relay (UART 0x57..0x59) which does NOT set 0x2000D4A5.
  - Single-slot debounced key matrix overwrite buffer (0x2000DA3E).
"""

from __future__ import annotations

import queue
import socket
import struct
import threading
from dataclasses import dataclass, field
from typing import Callable

from .machine import QK80PLCEmulator

CDC_PACKET_SIZE = 64

CDC_MATRIX_INFO = 0xC0
CDC_MATRIX_BUFFER = 0xC1
CDC_FILE_INFO = 0xE0
CDC_FILE_BUFFER = 0xE1
CDC_FILE_CANCEL = 0xE2
CDC_ERR_FLAG = 0xEE

MAGIC_TO_TYPE: dict[bytes, int] = {
    b"ANIM": 1,
    b"ABKG": 3,
    b"ANPS": 4,
    b"ANIT": 5,
    b"ABKT": 6,
    b"ANPT": 7,
    b"IAMT": 0x80,
    b"IAFT": 0x81,
}


def _s8(v: int) -> int:
    v &= 0xFF
    return v - 256 if v >= 128 else v


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


@dataclass
class CDCRequest:
    packet: bytes
    done: threading.Event = field(default_factory=threading.Event)
    response: bytes = b"\x00" * CDC_PACKET_SIZE


@dataclass
class _E0Session:
    type_id: int
    magic: bytes
    hdr_size: int
    total_size: int
    outer_w: int
    outer_h: int
    hdr_u16: int
    bytes_sent: int = 0
    buf: bytearray = field(default_factory=bytearray)

    @property
    def frame_bytes(self) -> int:
        return max(1, self.outer_w * self.outer_h * 2)


@dataclass
class _C0Session:
    frames: int
    fps: int
    rows: int
    cols: int
    total_bytes: int
    sent: int = 0
    frame_idx: int = 0
    buf: bytearray = field(default_factory=bytearray)


class VirtualMaster:
    """Models stock nRF52840 Master v1.1.1's CDC/UART protocol & key-lock behavior."""

    def __init__(
        self,
        emu: QK80PLCEmulator,
        *,
        strict_master_lock: bool = True,
        on_log: Callable[[str, str], None] | None = None,
    ) -> None:
        self.emu = emu
        self.strict_master_lock = strict_master_lock
        self.on_log = on_log

        # Master RAM 0x2000D4A5: upload_in_progress lock flag
        self.upload_in_progress: bool = False
        # Master RAM 0x2000DA3E: single overwrite matrix slot + dirty flag
        self.matrix_buf = bytearray(12)
        self.matrix_dirty: bool = False

        # Active transfer state
        self._e0: _E0Session | None = None
        self._c0: _C0Session | None = None

        # Telemetry
        self.dropped_keys: int = 0
        self.cdc_rx_packets: int = 0
        self.cdc_tx_packets: int = 0
        self.stream_bytes: int = 0
        self.frames_completed: int = 0
        self.active_channel: str = "idle"

    def _log(self, level: str, msg: str) -> None:
        if self.on_log is not None:
            self.on_log(level, msg)

    def reset_state(self, *, clear_stats: bool = False) -> None:
        self.upload_in_progress = False
        self.matrix_buf[:] = b"\x00" * 12
        self.matrix_dirty = False
        self._e0 = None
        self._c0 = None
        self.active_channel = "idle"
        if clear_stats:
            self.dropped_keys = 0
            self.cdc_rx_packets = 0
            self.cdc_tx_packets = 0
            self.stream_bytes = 0
            self.frames_completed = 0

    def _pump_for_ack(self, expected_cmd: int, *, max_slices: int = 24, insns_per_slice: int = 60_000) -> bool:
        tx_before = len(self.emu.periph.uart_tx_frames)
        self.emu.pump_uart_fast(max_passes=8)
        for _ in range(max_slices):
            if self.emu.periph.reset_requested:
                return False
            if any(cmd == expected_cmd for cmd, _ in self.emu.periph.uart_tx_frames[tx_before:]):
                return True
            self.emu.step_superloop(1, max_insns=max(insns_per_slice, 400_000))
        return False

    def set_matrix(self, matrix_12b: bytes) -> None:
        """Update Master's 12-byte debounced key matrix and relay via UART 0x2A if unlocked."""
        if len(matrix_12b) != 12:
            raise ValueError(f"Expected 12-byte matrix, got {len(matrix_12b)}")
        if self.strict_master_lock and self.upload_in_progress:
            # Matches Master 0x0003A59C (single overwrite slot) + 0x0002CE54 (skip 0x2A while locked)
            if self.matrix_dirty and any(self.matrix_buf) and matrix_12b != self.matrix_buf:
                self.dropped_keys += 1
                self._log(
                    "warn",
                    "Key press dropped/overwritten — Master 0x2000D4A5 upload lock active (0xE0/0xE1)",
                )
            self.matrix_buf[:] = matrix_12b
            self.matrix_dirty = True
            return

        self.matrix_buf[:] = matrix_12b
        self.matrix_dirty = False
        self.emu.send_keys(bytes(self.matrix_buf))
        self.emu.pump_uart_fast()

    def flush_pending_matrix(self) -> None:
        """Flush a deferred UART 0x2A matrix update once Master's lock clears (or on 0xC0/0xC1)."""
        if not self.matrix_dirty:
            return
        if self.strict_master_lock and self.upload_in_progress:
            return
        self.matrix_dirty = False
        self.emu.send_keys(bytes(self.matrix_buf))
        self.emu.pump_uart_fast()

    def handle_cdc_packet(self, pkt: bytes) -> bytes:
        """Process a single 64-byte USB CDC command packet and return the 64-byte response."""
        raw = bytes(pkt[:CDC_PACKET_SIZE]).ljust(CDC_PACKET_SIZE, b"\x00")
        self.cdc_rx_packets += 1
        cmd = raw[0]

        if cmd == CDC_FILE_INFO:
            resp = self._handle_e0(raw)
        elif cmd == CDC_FILE_BUFFER:
            resp = self._handle_e1(raw)
        elif cmd == CDC_FILE_CANCEL:
            resp = self._handle_e2(raw)
        elif cmd == CDC_MATRIX_INFO:
            resp = self._handle_c0(raw)
        elif cmd == CDC_MATRIX_BUFFER:
            resp = self._handle_c1(raw)
        else:
            out = bytearray(raw)
            out[21] = CDC_ERR_FLAG
            resp = bytes(out)

        self.cdc_tx_packets += 1
        return resp

    def _handle_e0(self, pkt: bytes) -> bytes:
        out = bytearray(pkt)
        hdr = pkt[1:21]
        magic = hdr[0:4]
        version_hdr = struct.unpack_from("<H", hdr, 4)[0]
        hdr_size = struct.unpack_from("<H", hdr, 6)[0]
        total_size = struct.unpack_from("<I", hdr, 8)[0]
        outer_w = struct.unpack_from("<H", hdr, 12)[0]
        outer_h = struct.unpack_from("<H", hdr, 14)[0]
        hdr_u16 = struct.unpack_from("<H", hdr, 16)[0]

        type_id = MAGIC_TO_TYPE.get(magic)
        if version_hdr != 20 or type_id is None:
            self._log("warn", f"0xE0 rejected: magic={magic!r}, version_hdr={version_hdr}")
            out[21] = CDC_ERR_FLAG
            return bytes(out)

        if outer_w == 0 or outer_h == 0:
            self._log("error", "Master udiv hazard: outer_w/outer_h == 0!")
            out[21] = CDC_ERR_FLAG
            return bytes(out)

        self._e0 = _E0Session(
            type_id=type_id,
            magic=magic,
            hdr_size=hdr_size or 20,
            total_size=total_size,
            outer_w=outer_w,
            outer_h=outer_h,
            hdr_u16=hdr_u16,
        )
        self.upload_in_progress = True
        magic_str = magic.decode("ascii", errors="replace")
        self.active_channel = f"0xE0/{magic_str}"

        if type_id in (0x80, 0x81):
            p50 = struct.pack("<BHHHH", type_id, hdr_u16 & 0xFFFF, 0, outer_w & 0xFFFF, outer_h & 0xFFFF)
        else:
            p50 = struct.pack("<BBBHHH", type_id, 0, 0, (hdr_u16 or 1) & 0xFFFF, outer_w & 0xFFFF, outer_h & 0xFFFF)

        self.emu.send_uart(0x50, p50)
        self._pump_for_ack(0x50, max_slices=16, insns_per_slice=60_000)

        out[21] = 0
        out[22] = 1  # flow control enabled
        return bytes(out)

    def _flush_e0_buf(self, sess: _E0Session, send_len: int) -> None:
        chunk_all = bytes(sess.buf[:send_len])
        del sess.buf[:send_len]
        frame_bytes = sess.frame_bytes
        pos = 0
        while pos < len(chunk_all):
            part = chunk_all[pos : pos + 64]
            data_off = max(0, sess.bytes_sent - sess.hdr_size)
            frame_idx = data_off // frame_bytes
            chunk_idx = (data_off % frame_bytes) // 64
            p52 = struct.pack("<HH", frame_idx & 0xFFFF, chunk_idx & 0xFFFF) + part
            self.emu.send_uart(0x52, p52)
            self._pump_for_ack(0x52, max_slices=10, insns_per_slice=50_000)
            n = len(part)
            pos += n
            sess.bytes_sent += n
            self.stream_bytes += n

    def _handle_e1(self, pkt: bytes) -> bytes:
        out = bytearray(pkt)
        sess = self._e0
        if sess is None:
            out[21] = CDC_ERR_FLAG
            return bytes(out)

        offset = struct.unpack_from(">I", pkt, 1)[0]
        chunk_len = min(pkt[5], 56)
        chunk = pkt[6 : 6 + chunk_len]
        sess.buf.extend(chunk)

        # Model Master v1.1.1 header stripping (0x0002C9BE..0x0002C9DE)
        if sess.bytes_sent < sess.hdr_size and len(sess.buf) >= sess.hdr_size:
            del sess.buf[: sess.hdr_size]
            sess.bytes_sent = sess.hdr_size

        is_eof = (offset + chunk_len) >= sess.total_size

        if sess.bytes_sent >= sess.hdr_size:
            while len(sess.buf) >= 512:
                self._flush_e0_buf(sess, 512)
            if is_eof and sess.buf:
                self._flush_e0_buf(sess, len(sess.buf))

        if is_eof:
            self.emu.send_uart(0x53, b"")
            self._pump_for_ack(0x53, max_slices=30, insns_per_slice=200_000)
            if not self.emu.periph.reset_requested:
                # Allow LVGL to process the invalidated area immediately
                self.emu.periph.advance_ms(16)
                self.emu.step_superloop(1, max_insns=800_000)
            self._e0 = None
            self.upload_in_progress = False
            self.active_channel = "idle"
            self.frames_completed += 1
            self.flush_pending_matrix()

        return bytes(out)

    def _handle_e2(self, pkt: bytes) -> bytes:
        if self._e0 is not None or self.upload_in_progress:
            self.emu.send_uart(0x54, b"")
            self._pump_for_ack(0x54, max_slices=10, insns_per_slice=50_000)
            self._e0 = None
            self.upload_in_progress = False
            self.active_channel = "idle"
            self.flush_pending_matrix()
        return bytes(pkt)

    def _handle_c0(self, pkt: bytes) -> bytes:
        out = bytearray(pkt)
        frames = pkt[1]
        fps = pkt[2]
        rows = pkt[3]
        cols = pkt[4]
        total_bytes = _s8(frames) * _s8(rows) * (cols & 0xFF) * 3
        if total_bytes <= 0:
            self._log("warn", f"0xC0 rejected: invalid dimensions ({frames}, {fps}, {rows}, {cols})")
            out[5] = CDC_ERR_FLAG
            return bytes(out)

        # Intentionally does NOT set upload_in_progress (0x2000D4A5 stays 0!)
        self._c0 = _C0Session(
            frames=frames,
            fps=fps,
            rows=rows,
            cols=cols,
            total_bytes=total_bytes,
        )
        self.active_channel = "0xC0/Matrix"
        p57 = struct.pack("<HBBB", frames & 0xFFFF, fps & 0xFF, rows & 0xFF, cols & 0xFF)
        self.emu.send_uart(0x57, p57)
        self._pump_for_ack(0x57, max_slices=12, insns_per_slice=50_000)
        out[5] = 0
        out[6] = 1  # flow control enabled (virtual master echoes every 0xC1 packet)
        return bytes(out)

    def _handle_c1(self, pkt: bytes) -> bytes:
        sess = self._c0
        if sess is None:
            return bytes(pkt)
        chunk_len = min(pkt[5], 58)
        sess.buf.extend(pkt[6 : 6 + chunk_len])

        while len(sess.buf) >= 147:
            block = bytes(sess.buf[:147])
            del sess.buf[:147]
            for off, sz in ((0, 64), (64, 64), (128, 19)):
                part = block[off : off + sz].ljust(64, b"\x00")
                p58 = struct.pack("<HB", sess.frame_idx & 0xFFFF, off & 0xFF) + part
                self.emu.send_uart(0x58, p58)
                self._pump_for_ack(0x58, max_slices=10, insns_per_slice=50_000)
            sess.frame_idx += 1
            sess.sent += 147
            self.stream_bytes += 147
            self.flush_pending_matrix()

            if sess.sent >= sess.total_bytes:
                self.emu.send_uart(0x59, b"")
                self._pump_for_ack(0x59, max_slices=16, insns_per_slice=100_000)
                if not self.emu.periph.reset_requested:
                    self.emu.periph.advance_ms(16)
                    self.emu.step_superloop(1, max_insns=800_000)
                self._c0 = None
                self.active_channel = "idle"
                self.frames_completed += 1
                break

        return bytes(pkt)


class TCPCDCServer:
    """TCP listener exposing VirtualMaster as a 64-byte CDC stream (`socket://host:port`)."""

    def __init__(
        self,
        submit_fn: Callable[[CDCRequest], None],
        *,
        host: str = "127.0.0.1",
        port: int = 5142,
        on_log: Callable[[str, str], None] | None = None,
    ) -> None:
        self._submit = submit_fn
        self.host = host
        self._requested_port = port
        self.port = port
        self._on_log = on_log
        self._stop_evt = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self.client_addr: tuple[str, int] | None = None
        self.running = False

    def _log(self, level: str, msg: str) -> None:
        if self._on_log is not None:
            self._on_log(level, msg)

    def start(self) -> None:
        if self.running:
            return
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.host, self._requested_port))
        srv.listen(1)
        srv.settimeout(0.25)
        self._sock = srv
        self.port = srv.getsockname()[1]
        self._stop_evt.clear()
        self.running = True
        self._thread = threading.Thread(target=self._serve, name="qk80-tcp-cdc", daemon=True)
        self._thread.start()
        self._log("info", f"TCP CDC listening on socket://{self.host}:{self.port}")

    def stop(self) -> None:
        self._stop_evt.set()
        self.running = False
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)
        self._thread = None
        self.client_addr = None

    def _dispatch(self, pkt: bytes) -> bytes | None:
        req = CDCRequest(packet=pkt)
        self._submit(req)
        if not req.done.wait(timeout=5.0):
            return None
        return req.response

    def _serve(self) -> None:
        srv = self._sock
        while srv is not None and not self._stop_evt.is_set():
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            self.client_addr = addr
            self._log("info", f"TCP client connected: {addr[0]}:{addr[1]}")
            conn.settimeout(0.5)
            in_transfer = False
            try:
                while not self._stop_evt.is_set():
                    try:
                        pkt = _recv_exact(conn, CDC_PACKET_SIZE)
                    except socket.timeout:
                        continue
                    if pkt is None:
                        break
                    if pkt[0] == CDC_FILE_INFO:
                        in_transfer = True
                    elif pkt[0] == CDC_FILE_CANCEL:
                        in_transfer = False
                    resp = self._dispatch(pkt)
                    if resp is None:
                        break
                    conn.sendall(resp)
            except OSError as exc:
                self._log("warn", f"TCP client error: {exc}")
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
                self.client_addr = None
                if in_transfer and not self._stop_evt.is_set():
                    cancel = bytes([CDC_FILE_CANCEL]) + b"\x00" * (CDC_PACKET_SIZE - 1)
                    self._dispatch(cancel)
                self._log("info", "TCP client disconnected")


class SerialCDCBridge:
    """Bridges a real or virtual COM port (e.g. com0com) to VirtualMaster."""

    def __init__(
        self,
        submit_fn: Callable[[CDCRequest], None],
        port: str,
        *,
        baudrate: int = 115200,
        on_log: Callable[[str, str], None] | None = None,
    ) -> None:
        self._submit = submit_fn
        self.port = port
        self.baudrate = baudrate
        self._on_log = on_log
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._ser = None
        self.running = False

    def _log(self, level: str, msg: str) -> None:
        if self._on_log is not None:
            self._on_log(level, msg)

    @staticmethod
    def list_com_ports() -> list[str]:
        try:
            from serial.tools import list_ports

            return [p.device for p in list_ports.comports()]
        except Exception:
            return []

    @staticmethod
    def list_com_port_details() -> list[tuple[str, str, str]]:
        try:
            from serial.tools import list_ports

            return [(p.device, p.description or "", p.hwid or "") for p in list_ports.comports()]
        except Exception:
            return []

    def start(self) -> None:
        if self.running:
            return
        import serial

        self._ser = serial.Serial(self.port, self.baudrate, timeout=0.1, write_timeout=1.0)
        self._stop_evt.clear()
        self.running = True
        self._thread = threading.Thread(target=self._run, name=f"qk80-com-{self.port}", daemon=True)
        self._thread.start()
        self._log("info", f"COM bridge attached to {self.port} ({self.baudrate} 8N1)")

    def stop(self) -> None:
        self._stop_evt.set()
        self.running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)
        self._thread = None
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None

    def _run(self) -> None:
        ser = self._ser
        buf = bytearray()
        try:
            while ser is not None and not self._stop_evt.is_set():
                chunk = ser.read(CDC_PACKET_SIZE - len(buf))
                if not chunk:
                    continue
                buf.extend(chunk)
                if len(buf) < CDC_PACKET_SIZE:
                    continue
                pkt = bytes(buf[:CDC_PACKET_SIZE])
                del buf[:CDC_PACKET_SIZE]
                req = CDCRequest(packet=pkt)
                self._submit(req)
                if req.done.wait(timeout=5.0):
                    ser.write(req.response)
                    ser.flush()
        except Exception as exc:
            self._log("warn", f"COM bridge error on {self.port}: {exc}")
        finally:
            self.running = False
            self._log("info", f"COM bridge detached from {self.port}")

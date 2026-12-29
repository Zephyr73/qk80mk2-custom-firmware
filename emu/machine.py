"""High-level Unicorn AT32F435 emulator driver for QK80 MK2 PLC firmware."""

from __future__ import annotations

import struct
from collections import deque
from pathlib import Path

from PIL import Image
from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_CODE,
    UC_MODE_MCLASS,
    UC_MODE_THUMB,
    Uc,
    UcError,
)
from unicorn.arm_const import (
    UC_ARM_REG_CPSR,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R12,
    UC_ARM_REG_SP,
)

from .memory import (
    APP_FLASH_BASE,
    MemoryMap,
    SafetyTrapError,
    load_plc_firmware_file,
    resolve_stock_plc_bytes,
)
from .peripherals import LCD_HEIGHT, LCD_WIDTH, Peripherals

# Verified stock v1.1.1 addresses
ADDR_SUPERLOOP_TOP = 0x080170CE
ADDR_USART3_ISR = 0x080439C8
ADDR_DMA2_CH6_DTCNT = 0x40026470
ADDR_DMA2_RX_BUF = 0x2001E2B8
ADDR_USART3_STS = 0x40004800
ADDR_LCD_SET_WINDOW = 0x080438C8
ADDR_LCD_FLUSH = 0x0804375C
ADDR_DELAY_MS = 0x080414AC
ADDR_I2C_READ_RTC = 0x0801A780
ADDR_I2C_WRITE_RTC = 0x0801A894
ADDR_I2C_LED_FLUSH = 0x0801887C
ADDR_I2C_LED_INIT = 0x08018A3C
ADDR_UART_SEND_ACK = 0x080409EE
ADDR_UART_SEND_DMA = 0x0803D300
ADDR_TRACE_LOG = 0x080114AA
ADDR_RTC_GET_MS = 0x080195E4

# Verified QK80 MK2 6x16 matrix coordinates (from Master v1.1.1 default keymap)
KEY_ESC = (0, 0)
KEY_ENTER = (3, 13)
KEY_SCR_HOME = (3, 14)   # 0x7E0F
KEY_SCR_MENU = (3, 15)   # 0x7E16
KEY_UP = (4, 14)
KEY_RIGHT = (4, 15)
KEY_SPACE = (5, 6)
KEY_FN = (5, 13)         # MO(1) = 0x5221
KEY_LEFT = (5, 14)
KEY_DOWN = (5, 15)
KEY_BKSP = (1, 14)
KEY_DEL = (1, 15)

# Sentinel return address for injected ISR calls (dedicated RX page, outside ARMv7-M XN region)
ISR_RETURN_PAGE = 0x09000000
ISR_RETURN_SENTINEL = 0x09000000


def _to_bcd(v: int) -> int:
    return ((v // 10) << 4) | (v % 10)


def crc16_ccitt_false(data: bytes) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF)."""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def build_iamt_packet(
    x: int,
    y: int,
    w: int,
    h: int,
    op: int,
    seq: int,
    payload: bytes = b"",
    *,
    crc_override: int | None = None,
) -> bytes:
    """Build a 12-byte inner IAMT header + payload with CRC-16/CCITT-FALSE."""
    hdr10 = struct.pack("<HHHHBB", x & 0xFFFF, y & 0xFFFF, w & 0xFFFF, h & 0xFFFF, op & 0xFF, seq & 0xFF)
    crc = crc16_ccitt_false(hdr10 + payload) if crc_override is None else (crc_override & 0xFFFF)
    return hdr10 + struct.pack("<H", crc) + payload


class QK80PLCEmulator:
    """Emulates the QK80 MK2 AT32F435 PLC firmware inside Unicorn."""

    def __init__(
        self,
        fw_bytes: bytes | None = None,
        fw_path: Path | str | None = None,
        *,
        auto_handshake: bool = True,
        on_flush=None,
        route_faults_to_vector: bool = False,
    ) -> None:
        if fw_bytes is None:
            if fw_path is None:
                fw_bytes = resolve_stock_plc_bytes()
            else:
                fw_bytes = load_plc_firmware_file(fw_path)
        self.fw_bytes = fw_bytes

        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.mem = MemoryMap(self.uc, fw_bytes)
        self.periph = Peripherals(self.uc, self.mem)
        self.periph.lcd.on_flush = on_flush
        # Dedicated RX page for ISR return sentinel (keeps bootloader RO/NX & free flash clean)
        from unicorn import UC_PROT_EXEC, UC_PROT_READ
        self.uc.mem_map(ISR_RETURN_PAGE, 0x1000, UC_PROT_READ | UC_PROT_EXEC)
        self.uc.mem_write(ISR_RETURN_PAGE, b"\x00\xBF" * 2048)  # Thumb NOPs

        self._rx_queue: deque[bytes] = deque()
        self._in_isr = False
        self._saved_ctx: tuple[int, ...] | None = None
        self._booted = False
        self._stop_on_superloop = False
        self._superloop_target_passes: int = 0
        self._auto_handshake = auto_handshake
        self.route_faults_to_vector = route_faults_to_vector
        self.fault_vector_hits = 0

        # Track upload overlay state & trace logs
        self.upload_overlay_events: list[int] = []
        self.trace_logs: list[str] = []

        # Hardware telemetry & fault injection
        self.min_sp: int = 0x20080000
        self.uart_rx_drops: int = 0
        self.wdt_hang_injected: bool = False

        self._install_hooks()
        self._reset_cpu()

    def _reset_cpu(self) -> None:
        sp = struct.unpack_from("<I", self.fw_bytes, 0)[0]
        reset_vec = struct.unpack_from("<I", self.fw_bytes, 4)[0]
        self.uc.reg_write(UC_ARM_REG_SP, sp)
        self.uc.reg_write(UC_ARM_REG_LR, 0xFFFFFFFF)
        self.uc.reg_write(UC_ARM_REG_PC, reset_vec)
        # Ensure Thumb mode bit is set in CPSR
        cpsr = self.uc.reg_read(UC_ARM_REG_CPSR)
        self.uc.reg_write(UC_ARM_REG_CPSR, cpsr | (1 << 5))

    def _install_hooks(self) -> None:
        uc = self.uc
        uc.hook_add(UC_HOOK_CODE, self._on_lcd_set_window, begin=ADDR_LCD_SET_WINDOW, end=ADDR_LCD_SET_WINDOW)
        uc.hook_add(UC_HOOK_CODE, self._on_lcd_flush, begin=ADDR_LCD_FLUSH, end=ADDR_LCD_FLUSH)
        uc.hook_add(UC_HOOK_CODE, self._on_delay_ms, begin=ADDR_DELAY_MS, end=ADDR_DELAY_MS)
        uc.hook_add(UC_HOOK_CODE, self._on_superloop, begin=ADDR_SUPERLOOP_TOP, end=ADDR_SUPERLOOP_TOP)
        uc.hook_add(UC_HOOK_CODE, self._on_isr_return, begin=ISR_RETURN_SENTINEL, end=ISR_RETURN_SENTINEL)
        uc.hook_add(UC_HOOK_CODE, self._on_i2c_read_rtc, begin=ADDR_I2C_READ_RTC, end=ADDR_I2C_READ_RTC)
        uc.hook_add(UC_HOOK_CODE, self._on_i2c_noop, begin=ADDR_I2C_WRITE_RTC, end=ADDR_I2C_WRITE_RTC)
        uc.hook_add(UC_HOOK_CODE, self._on_i2c_noop, begin=ADDR_I2C_LED_FLUSH, end=ADDR_I2C_LED_FLUSH)
        uc.hook_add(UC_HOOK_CODE, self._on_i2c_noop, begin=ADDR_I2C_LED_INIT, end=ADDR_I2C_LED_INIT)
        uc.hook_add(UC_HOOK_CODE, self._on_upload_overlay, begin=0x0801039C, end=0x0801039C)
        uc.hook_add(UC_HOOK_CODE, self._on_rtc_get_ms, begin=ADDR_RTC_GET_MS, end=ADDR_RTC_GET_MS)
        uc.hook_add(UC_HOOK_CODE, self._on_uart_send_dma, begin=ADDR_UART_SEND_DMA, end=ADDR_UART_SEND_DMA)

    def _on_rtc_get_ms(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        # Fast monotonic virtual ms (avoids mktime() looping 55 years and int32 signed overflow)
        uc.reg_write(UC_ARM_REG_R0, self.periph.virtual_ms & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def _on_uart_send_dma(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        ptr = uc.reg_read(UC_ARM_REG_R0)
        length = uc.reg_read(UC_ARM_REG_R1) & 0xFFFF
        if 0 < length <= 0xA0 and 0x20000000 <= ptr and ptr + length <= 0x20080000:
            raw = bytes(uc.mem_read(ptr, length))
            self.periph.capture_uart_tx(raw)
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def _on_lcd_set_window(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        x1 = uc.reg_read(UC_ARM_REG_R0)
        y1 = uc.reg_read(UC_ARM_REG_R1)
        x2 = uc.reg_read(UC_ARM_REG_R2)
        y2 = uc.reg_read(UC_ARM_REG_R3)
        self.periph.lcd.set_window(x1, y1, x2, y2)
        # Skip hardware SPI2 transaction and return to caller
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def _on_lcd_flush(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        buf_ptr = uc.reg_read(UC_ARM_REG_R0)
        byte_len = uc.reg_read(UC_ARM_REG_R1)
        if 0x20000000 <= buf_ptr and buf_ptr + byte_len <= 0x20080000 and byte_len > 0:
            raw = bytes(uc.mem_read(buf_ptr, byte_len))
            self.periph.lcd.flush(raw)
            if self.periph.hw_timing_realism:
                self.periph.advance_ms(max(1, (byte_len * 18) // 110080))
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def _on_delay_ms(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        ms = uc.reg_read(UC_ARM_REG_R0) & 0xFFFF
        if ms > 0:
            self.periph.advance_ms(ms)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def _on_i2c_read_rtc(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        out_ptr = uc.reg_read(UC_ARM_REG_R0)
        dt, _ = self.periph._current_datetime()
        # Verified from 0x0801A69C: binary calendar struct (sec, min, hr, day, wday, mon 1..12, u16 year)
        uc.mem_write(
            out_ptr,
            struct.pack(
                "<BBBBBBH",
                dt.second,
                dt.minute,
                dt.hour,
                dt.day,
                dt.weekday() % 7,
                dt.month,
                dt.year,
            ),
        )
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def _on_i2c_noop(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def _on_upload_overlay(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        show = uc.reg_read(UC_ARM_REG_R0) & 0xFF
        self.upload_overlay_events.append(show)

    def _on_superloop(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        self._booted = True
        sp = uc.reg_read(UC_ARM_REG_SP)
        if 0x20000000 <= sp < self.min_sp:
            self.min_sp = sp
        if self.wdt_hang_injected:
            uc.emu_stop()
            return
        if self._superloop_target_passes > 0:
            if not self._in_isr and self._rx_queue:
                frame = self._rx_queue.popleft()
                self._inject_usart3_frame(uc, frame)
                return
            self._superloop_target_passes -= 1
            if self._superloop_target_passes == 0:
                uc.emu_stop()
            return
        if self._stop_on_superloop:
            self._stop_on_superloop = False
            uc.emu_stop()
            return
        if not self._in_isr and self._rx_queue:
            frame = self._rx_queue.popleft()
            self._inject_usart3_frame(uc, frame)

    def _inject_usart3_frame(self, uc: Uc, frame: bytes) -> None:
        if len(frame) > 0xA0:
            raise ValueError(f"UART frame too large ({len(frame)} > 160)")
        ring_w = uc.mem_read(0x20002400, 1)[0]
        ring_r = uc.mem_read(0x20002401, 1)[0]
        if ((ring_w + 1) & 3) == ring_r:
            self.uart_rx_drops += 1
        self._in_isr = True
        # Save volatile ARM context
        self._saved_ctx = (
            uc.reg_read(UC_ARM_REG_R0),
            uc.reg_read(UC_ARM_REG_R1),
            uc.reg_read(UC_ARM_REG_R2),
            uc.reg_read(UC_ARM_REG_R3),
            uc.reg_read(UC_ARM_REG_R12),
            uc.reg_read(UC_ARM_REG_LR),
            uc.reg_read(UC_ARM_REG_PC),
            uc.reg_read(UC_ARM_REG_CPSR),
        )
        # Load packet into DMA2_CH6 RX buffer and set DTCNT & USART3->STS IDLE
        uc.mem_write(ADDR_DMA2_RX_BUF, frame)
        self.periph.regs["dma2"][0x70] = 0xA0 - len(frame)
        self.periph.regs["dma2"][0x6C] = 0x01
        self.periph.regs["usart3"][0x00] = 0x10  # IDLEF
        self.periph.regs["usart3"][0x0C] = 0x10  # IDLEIE
        uc.reg_write(UC_ARM_REG_LR, ISR_RETURN_SENTINEL | 1)
        uc.reg_write(UC_ARM_REG_PC, ADDR_USART3_ISR | 1)

    def _on_isr_return(self, uc: Uc, addr: int, size: int, ud: object) -> None:
        if not self._in_isr or self._saved_ctx is None:
            return
        r0, r1, r2, r3, r12, lr, pc, cpsr = self._saved_ctx
        self._saved_ctx = None
        self._in_isr = False
        uc.reg_write(UC_ARM_REG_R0, r0)
        uc.reg_write(UC_ARM_REG_R1, r1)
        uc.reg_write(UC_ARM_REG_R2, r2)
        uc.reg_write(UC_ARM_REG_R3, r3)
        uc.reg_write(UC_ARM_REG_R12, r12)
        uc.reg_write(UC_ARM_REG_LR, lr)
        uc.reg_write(UC_ARM_REG_CPSR, cpsr)
        uc.reg_write(UC_ARM_REG_PC, pc | 1)

    def _run_slice(self, count: int) -> None:
        pc = self.uc.reg_read(UC_ARM_REG_PC)
        try:
            self.uc.emu_start(pc | 1, 0xFFFFFFFE, count=count)
        except UcError as exc:
            if self.mem.trap_error is not None:
                raise self.mem.trap_error from exc
            if self.periph.reset_requested:
                return
            if self.route_faults_to_vector and self.fault_vector_hits == 0:
                self.trigger_hardfault()
                return
            bad_pc = self.uc.reg_read(UC_ARM_REG_PC)
            raise RuntimeError(
                f"Unicorn error at PC=0x{bad_pc:08X}: {exc} "
                f"(unmapped={self.mem.unmapped_accesses[-5:]})"
            ) from exc
        if self.mem.trap_error is not None:
            raise self.mem.trap_error

    def trigger_hardfault(self, *, slot: int = 3, max_insns: int = 10_000) -> None:
        """Vector directly to core fault handler slot (3=HardFault..6=UsageFault)."""
        self.fault_vector_hits += 1
        vec = struct.unpack_from("<I", self.fw_bytes, slot * 4)[0]
        self.uc.reg_write(UC_ARM_REG_PC, vec | 1)
        try:
            self.uc.emu_start(vec | 1, 0xFFFFFFFE, count=max_insns)
        except UcError as exc:
            if self.mem.trap_error is not None:
                raise self.mem.trap_error from exc
            if self.periph.reset_requested:
                return
            raise

    def warm_reset(self, *, preserve_bpr: bool = True, preserve_eeconfig: bool = True) -> None:
        """Perform a Cortex-M4 system reset preserving ERTC BPR registers & eeconfig flash."""
        bpr_saved = list(self.periph.ertc_bpr) if preserve_bpr else [0] * 20
        ee_saved = bytes(self.uc.mem_read(0x080FE800, 0x1800)) if preserve_eeconfig else (b"\xFF" * 0x1800)
        qspi_pages = self.periph.qspi.pages

        # Clear SRAM and reset volatile state
        self.uc.mem_write(0x20000000, b"\x00" * 0x80000)
        self.uc.mem_write(0x080FE800, ee_saved)
        self.periph.ertc_bpr = bpr_saved
        self.periph.bpr5_write_bpwen = None
        self.periph.bpr_writes.clear()
        for reg_dict in self.periph.regs.values():
            reg_dict.clear()
        self.periph.flash_ctrl = 0
        self.periph.flash_addr = 0
        self.periph.flash_ctrl2 = 0
        self.periph.flash_addr2 = 0
        self.periph.wdt_enabled = False
        self.periph.wdt_unlocked = False
        self.periph.wdt_div = 0
        self.periph.wdt_rld = 0xFFF
        self.periph.wdt_expired = False
        self.periph.wdt_deadline_ms = 0
        self.periph.wdt_reload_count = 0
        self.periph.wdt_reload_timestamps.clear()
        self.periph._wdt_stall_us = 0
        self.periph.wdt_stall_ms_total = 0
        self.periph.i2c2_addr = 0
        self.periph.i2c2_tx.clear()
        self.periph.i2c2_rx.clear()
        self.periph.i2c2_rx_pos = 0
        self.periph.reset_requested = False
        self.periph.reset_reason = ""
        self.periph.aircr_value = 0
        self.periph.uart_tx_buf.clear()
        self.periph.uart_tx_frames.clear()
        self.periph.uart_tx_raw.clear()
        self.periph.qspi.pages = qspi_pages
        self.periph.lcd.fb[:] = b"\x00" * len(self.periph.lcd.fb)
        self.periph.lcd.x1 = 0
        self.periph.lcd.y1 = 0
        self.periph.lcd.x2 = LCD_WIDTH - 1
        self.periph.lcd.y2 = LCD_HEIGHT - 1
        self.periph.lcd.flush_count = 0
        self.periph.virtual_ms = 0
        self.mem.trap_error = None
        self.mem.eeconfig_program_enabled = False
        self._rx_queue.clear()
        self._in_isr = False
        self._saved_ctx = None
        self._booted = False
        self._stop_on_superloop = False
        self._superloop_target_passes = 0
        self.fault_vector_hits = 0
        self.upload_overlay_events.clear()
        self.min_sp = 0x20080000
        self.uart_rx_drops = 0
        self.wdt_hang_injected = False
        self._reset_cpu()

    def cold_reset(self, *, preserve_eeconfig: bool = True, preserve_qspi: bool = True) -> None:
        """Perform a cold power-on reset (clears ERTC BPR registers)."""
        if not preserve_qspi:
            self.periph.qspi.pages.clear()
            self.periph.qspi.reset_counters()
        self.warm_reset(preserve_bpr=False, preserve_eeconfig=preserve_eeconfig)

    def get_heap_end(self) -> int:
        return struct.unpack("<I", self.uc.mem_read(0x20000950, 4))[0]

    def get_rx_ring_count(self) -> int:
        ring_w = self.uc.mem_read(0x20002400, 1)[0]
        ring_r = self.uc.mem_read(0x20002401, 1)[0]
        return (ring_w - ring_r) & 3

    def get_firmware_label(self) -> str:
        import hashlib
        import re

        m = re.search(rb"QK80MK2_LIVE_FW=([^\x00]+)", self.fw_bytes)
        if m:
            return m.group(1).decode("ascii", errors="replace")
        if hashlib.sha256(self.fw_bytes).hexdigest() == "bd0ab7aeedc7f74854a36e0fa722d2bcaef15400787c9b9e3664b11d8f97a603":
            return "Stock v1.1.1"
        return "Custom / Unversioned"

    def send_iamt(
        self,
        inner: bytes,
        *,
        outer_w: int = 320,
        outer_h: int = 173,
        hdr_u16: int = 0,
        frame_idx: int = 0,
        send_commit: bool = True,
    ) -> None:
        """Send an IAMT (type=0x80) SRAM-only packet via stock Master's 0x50 -> 0x52 -> 0x53 flow."""
        p50 = struct.pack("<BHHHH", 0x80, hdr_u16 & 0xFFFF, 0, outer_w & 0xFFFF, outer_h & 0xFFFF)
        self.send_uart(0x50, p50)
        self.pump_uart(insns_per_frame=60_000)

        total_chunks = (len(inner) + 63) // 64
        for i in range(total_chunks):
            chunk = inner[i * 64:(i + 1) * 64]
            p52 = struct.pack("<HH", frame_idx & 0xFFFF, i & 0xFFFF) + chunk
            self.send_uart(0x52, p52)
            self.pump_uart(insns_per_frame=50_000)

        if send_commit:
            tx_before = len(self.periph.uart_tx_frames)
            self.send_uart(0x53, b"")
            self.pump_uart(insns_per_frame=200_000)
            for _ in range(30):
                if self.periph.reset_requested:
                    break
                if any(cmd == 0x53 for cmd, _ in self.periph.uart_tx_frames[tx_before:]):
                    break
                self._run_slice(200_000)

    def send_iamt_c0(
        self,
        inner: bytes,
        *,
        outer_w: int = 320,
        outer_h: int = 173,
        hdr_u16: int = 0,
        send_commit: bool = True,
    ) -> None:
        """Send an IAMT packet over Master v1.1.1's non-blocking 0x57 -> 0x58 -> 0x59 UART flow."""
        from live.protocol import build_iamt_file, compute_c0_dims

        data = build_iamt_file(inner, hdr_u16=hdr_u16, outer_w=outer_w, outer_h=outer_h)
        frames, fps, rows, cols, padded_len = compute_c0_dims(len(data))
        padded = data.ljust(padded_len, b"\x00")

        p57 = struct.pack("<HBBB", frames & 0xFFFF, fps & 0xFF, rows & 0xFF, cols & 0xFF)
        self.send_uart(0x57, p57)
        self.pump_uart_fast(max_passes=12)

        num_blocks = padded_len // 147
        for b in range(num_blocks):
            block = padded[b * 147 : (b + 1) * 147]
            for off, sz in ((0, 64), (64, 64), (128, 19)):
                part = block[off : off + sz].ljust(64, b"\x00")
                p58 = struct.pack("<HB", b & 0xFFFF, off & 0xFF) + part
                self.send_uart(0x58, p58)
                self.pump_uart_fast(max_passes=10)

        if send_commit:
            tx_before = len(self.periph.uart_tx_frames)
            self.send_uart(0x59, b"")
            self.pump_uart_fast(max_passes=12)
            for _ in range(20):
                if self.periph.reset_requested:
                    break
                if any(cmd == 0x59 for cmd, _ in self.periph.uart_tx_frames[tx_before:]):
                    break
                self.step_superloop(1, max_insns=600_000)

    def boot(self, max_insns: int = 50_000_000) -> None:
        """Boot firmware until it reaches the main superloop."""
        self._stop_on_superloop = True
        self._run_slice(max_insns)
        if not self._booted:
            pc = self.uc.reg_read(UC_ARM_REG_PC)
            raise RuntimeError(f"Firmware did not reach superloop (stuck at PC=0x{pc:08X})")
        if self._auto_handshake:
            # On warm resets (ERTC->BPR0 == 0x1234), wait until PLC UART-ready flag
            # (0x200011F2) is set before sending the 0x20 handshake & 0x25 status sync.
            for _ in range(10):
                if self.uc.mem_read(0x200011F2, 1)[0] != 0:
                    break
                self.run_ms(50, step_ms=25, insns_per_step=150_000)
            self.send_uart(0x20, b"")
            self.pump_uart(insns_per_frame=100_000)
            self.run_ms(100, step_ms=50, insns_per_step=200_000)
            self.send_uart(0x25, bytes([0, 100, 0, 0, 0]))  # USB mode, 100% bat, no charge, no locks, Win
            self.pump_uart(insns_per_frame=100_000)
            self.run_ms(250, step_ms=50, insns_per_step=250_000)

    def run_ms(self, ms: int, *, step_ms: int = 10, insns_per_step: int = 300_000) -> None:
        """Advance virtual time by ``ms`` while pumping the superloop."""
        if ms <= 0:
            self._run_slice(insns_per_step)
            return
        remaining = ms
        while remaining > 0 and not self.periph.reset_requested:
            chunk = min(step_ms, remaining)
            self.periph.advance_ms(chunk)
            if self.periph.reset_requested:
                break
            self._run_slice(insns_per_step)
            remaining -= chunk

    def step_superloop(self, passes: int = 1, *, max_insns: int = 800_000) -> None:
        """Execute ``passes`` full superloop iterations in a single Unicorn run."""
        if passes <= 0 or self.periph.reset_requested or self.wdt_hang_injected:
            return
        at_top = (self.uc.reg_read(UC_ARM_REG_PC) & ~1) == ADDR_SUPERLOOP_TOP
        self._superloop_target_passes = passes + (1 if at_top else 0)
        try:
            self._run_slice(max_insns)
        finally:
            self._superloop_target_passes = 0

    def pump_uart_fast(self, *, max_passes: int = 12, max_insns_per_pass: int = 400_000) -> None:
        """Drain queued UART frames using single-pass superloop stepping."""
        for _ in range(max_passes):
            if self.periph.reset_requested:
                break
            ring_w = self.uc.mem_read(0x20002400, 1)[0]
            ring_r = self.uc.mem_read(0x20002401, 1)[0]
            if not self._rx_queue and ring_w == ring_r:
                break
            self.step_superloop(1, max_insns=max_insns_per_pass)

    def pump_uart(self, *, insns_per_frame: int = 80_000) -> None:
        """Run until all queued Master->PLC UART frames have been processed by the ring."""
        guard = len(self._rx_queue) * 4 + 40
        while not self.periph.reset_requested and guard > 0:
            ring_w = self.uc.mem_read(0x20002400, 1)[0]
            ring_r = self.uc.mem_read(0x20002401, 1)[0]
            if not self._rx_queue and ring_w == ring_r:
                break
            self._run_slice(insns_per_frame)
            guard -= 1

    def send_uart(self, cmd: int, payload: bytes = b"") -> None:
        """Queue a framed Master->PLC UART packet: [0x02, cmd, len, payload...]."""
        frame = bytes([0x02, cmd & 0xFF, len(payload) & 0xFF]) + payload
        self._rx_queue.append(frame)

    def send_keys(self, matrix_12bytes: bytes) -> None:
        assert len(matrix_12bytes) == 12
        self.send_uart(0x2A, matrix_12bytes)

    def press_key(self, row: int, col: int, hold_ms: int = 80, release_ms: int = 80) -> None:
        """Send a press + release for a single matrix (row, col) key."""
        self.press_combo([(row, col)], hold_ms=hold_ms, release_ms=release_ms)

    def press_combo(
        self,
        keys: list[tuple[int, int]],
        hold_ms: int = 80,
        release_ms: int = 80,
    ) -> None:
        """Send a simultaneous press + release for one or more (row, col) keys."""
        buf = bytearray(12)
        for row, col in keys:
            word = struct.unpack_from("<H", buf, row * 2)[0]
            word |= 1 << col
            struct.pack_into("<H", buf, row * 2, word)
        self.send_keys(bytes(buf))
        self.run_ms(hold_ms)
        self.send_keys(b"\x00" * 12)
        self.run_ms(release_ms)

    def fn_tap(self, key: tuple[int, int], hold_ms: int = 80, release_ms: int = 150) -> None:
        """Hold Fn (MO(1)) first, tap ``key`` (Layer 1), then release Fn."""
        buf_fn = bytearray(12)
        struct.pack_into("<H", buf_fn, KEY_FN[0] * 2, 1 << KEY_FN[1])
        buf_both = bytearray(buf_fn)
        w = struct.unpack_from("<H", buf_both, key[0] * 2)[0]
        struct.pack_into("<H", buf_both, key[0] * 2, w | (1 << key[1]))
        self.send_keys(bytes(buf_fn))
        self.run_ms(60)
        self.send_keys(bytes(buf_both))
        self.run_ms(hold_ms)
        self.send_keys(bytes(buf_fn))
        self.run_ms(60)
        self.send_keys(b"\x00" * 12)
        self.run_ms(release_ms)

    def open_menu(self) -> None:
        """Open/confirm in the on-screen menu via Fn+Enter (0x7E10)."""
        self.fn_tap(KEY_ENTER)

    def menu_back(self) -> None:
        """Go back/exit the on-screen menu via Fn+Backspace (0x7E11)."""
        self.fn_tap(KEY_BKSP)

    def menu_up(self) -> None:
        self.fn_tap(KEY_UP)

    def menu_down(self) -> None:
        self.fn_tap(KEY_DOWN)

    def menu_left(self) -> None:
        self.fn_tap(KEY_LEFT)

    def menu_right(self) -> None:
        self.fn_tap(KEY_RIGHT)

    def next_theme(self) -> None:
        self.fn_tap(KEY_SPACE)

    def send_abkt(self, abkt_bytes: bytes, *, stop_mid_upload: bool = False) -> None:
        """Upload an ABKT static image via UART 0x50 -> 0x51 -> 0x52 -> 0x53."""
        if len(abkt_bytes) < 20 or abkt_bytes[:4] != b"ABKT":
            raise ValueError("Expected valid ABKT bytes (magic 'ABKT', >= 20 bytes)")
        hdr = abkt_bytes[:20]
        w = struct.unpack_from("<H", hdr, 12)[0]
        h = struct.unpack_from("<H", hdr, 14)[0]
        frame_count = struct.unpack_from("<H", hdr, 18)[0] or 1
        pixels = abkt_bytes[20:]
        total_chunks = (len(pixels) + 63) // 64
        # Match PLC 0x0801794C..0x0801798C & loader 0x0804015E..0x08040190:
        #   payload[0]    = type (6 = ABKT)
        #   payload[1..2] = 0
        #   payload[3..4] = frame_count (u16 LE = 1)
        #   payload[5..6] = width (320)
        #   payload[7..8] = height (172)
        # For static ABKT (type=6), Master sends 0x50 -> 0x52 (pixels from offset 0) -> 0x53.
        # (0x51 is only for ANIM/ANIT/ANPS/ANPT header/duration metadata.)
        p50 = struct.pack("<BBBHHH", 6, 0, 0, frame_count, w, h)
        self.send_uart(0x50, p50)
        self.pump_uart()
        # 0x52: 64-byte pixel chunks (r4[3..4] = frame_idx, r4[5..6] = chunk_idx, r4[7..70] = 64 B)
        # Note: PLC USART3 RX ring has 3 usable slots (mod 4), so pump each chunk cleanly
        # to guarantee zero dropped packets.
        mid_idx = total_chunks // 2
        for i in range(total_chunks):
            chunk = pixels[i * 64:(i + 1) * 64].ljust(64, b"\x00")
            p52 = struct.pack("<HH", 0, i) + chunk
            self.send_uart(0x52, p52)
            self.pump_uart(insns_per_frame=60_000)
            if stop_mid_upload and i == mid_idx:
                self.run_ms(60)
                return
        # 0x53: commit
        self.send_uart(0x53, b"")
        self.pump_uart()
        self.run_ms(250)

    def send_ota_enter(self) -> None:
        """Send UART 0x60 to enter PLC OTA bootloader."""
        self.send_uart(0x60, b"")
        self.run_ms(50)

    def get_image(self) -> Image.Image:
        """Return current 320x172 LCD framebuffer as a PIL RGB Image."""
        return Image.frombytes(
            "RGB",
            (LCD_WIDTH, LCD_HEIGHT),
            self.periph.lcd.to_rgb_bytes(),
        )

    def save_screenshot(self, path: Path | str) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.get_image().save(p)
        return p

    def get_current_theme_id(self) -> int:
        return self.uc.mem_read(0x2001E017, 1)[0]

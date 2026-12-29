"""AT32F435 MMIO peripheral models for the Unicorn emulator."""

from __future__ import annotations

import calendar
import datetime
import struct
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from unicorn import Uc

from .memory import EECONFIG_BASE, EECONFIG_SIZE, MemoryMap, SafetyTrapError

LCD_WIDTH = 320
LCD_HEIGHT = 172


def _to_bcd(v: int) -> int:
    return ((v // 10) << 4) | (v % 10)


class VirtualQSPI:
    """Sparse 128 MB SPI NAND flash model (1,024 blocks x 64 pages x 2,048 B)."""

    PAGE_SIZE = 2048
    PAGES_PER_BLOCK = 64
    NUM_BLOCKS = 1024

    def __init__(self) -> None:
        self.pages: dict[int, bytearray] = {}
        self.cache = bytearray(b"\xFF" * self.PAGE_SIZE)
        self.wren = False
        self.erase_count = 0
        self.program_count = 0
        self.erased_blocks: list[int] = []
        self.programmed_pages: list[int] = []
        self.read_pages: list[int] = []

        # QSPI1 controller state
        self.cmd_w0 = 0
        self.cmd_w1 = 0
        self.cmd_w2 = 0
        self.cmd_w3 = 0
        self.active_cmd = 0
        self.tx_buf = bytearray()
        self.rx_buf = bytearray()
        self.rx_pos = 0
        self.status_reg = 0

    def reset_counters(self) -> None:
        self.erase_count = 0
        self.program_count = 0
        self.erased_blocks.clear()
        self.programmed_pages.clear()
        self.read_pages.clear()

    def _get_page(self, page_idx: int) -> bytearray:
        p = self.pages.get(page_idx)
        if p is None:
            return bytearray(b"\xFF" * self.PAGE_SIZE)
        return p

    def write_cmd_w3(self, val: int) -> None:
        self.cmd_w3 = val
        op = (val >> 24) & 0xFF
        self.active_cmd = op
        self.tx_buf.clear()
        self.rx_buf.clear()
        self.rx_pos = 0

        if op == 0x06:  # WREN
            self.wren = True
        elif op in (0x05, 0xC0):  # Get Feature
            self.rx_buf = bytearray([0x00])  # OIP=0 (not busy)
        elif op == 0x13:  # Page Read to cache
            page_idx = self.cmd_w0 & 0xFFFF
            self.cache[:] = self._get_page(page_idx)
            self.read_pages.append(page_idx)
        elif op in (0x03, 0x0B, 0x3B, 0x6B, 0xEB):  # Read from cache (including Quad I/O 0xEB)
            col = self.cmd_w0 & 0xFFF
            cnt = self.cmd_w2 if self.cmd_w2 > 0 else 1
            end = min(col + cnt, self.PAGE_SIZE)
            self.rx_buf = bytearray(self.cache[col:end])
            if len(self.rx_buf) < cnt:
                self.rx_buf.extend(b"\xFF" * (cnt - len(self.rx_buf)))
        elif op in (0x02, 0x32):  # Program Load into cache
            # Wait for FIFO writes into tx_buf
            pass
        elif op == 0x10:  # Program Execute
            page_idx = self.cmd_w0 & 0xFFFF
            if page_idx < self.NUM_BLOCKS * self.PAGES_PER_BLOCK:
                # NAND programming only clears bits (AND)
                old = self._get_page(page_idx)
                new = bytearray(a & b for a, b in zip(old, self.cache))
                self.pages[page_idx] = new
                self.program_count += 1
                self.programmed_pages.append(page_idx)
            self.wren = False
        elif op == 0xD8:  # 128 KB Block Erase
            # Address format in v1.1.1 (0x08019CF0): (block << 6) + 0xFF0000
            raw = self.cmd_w0 & 0xFFFF
            block = raw >> 6
            start_page = block * self.PAGES_PER_BLOCK
            for p in range(start_page, start_page + self.PAGES_PER_BLOCK):
                self.pages.pop(p, None)
            self.erase_count += 1
            self.erased_blocks.append(block)
            self.wren = False

    def write_fifo(self, size: int, val: int) -> None:
        data = (val & ((1 << (8 * size)) - 1)).to_bytes(size, "little")
        self.tx_buf.extend(data)
        if self.active_cmd in (0x02, 0x32):
            col = self.cmd_w0 & 0xFFF
            pos = col + len(self.tx_buf) - size
            for i, b in enumerate(data):
                if 0 <= pos + i < self.PAGE_SIZE:
                    self.cache[pos + i] = b

    def read_fifo(self, size: int) -> int:
        if self.rx_pos >= len(self.rx_buf):
            return 0
        chunk = self.rx_buf[self.rx_pos:self.rx_pos + size]
        self.rx_pos += len(chunk)
        if len(chunk) < size:
            chunk = chunk + b"\x00" * (size - len(chunk))
        return int.from_bytes(chunk, "little")

    def read_reg(self, off: int, size: int) -> int:
        if off == 0x00:
            return self.cmd_w0
        if off == 0x04:
            return self.cmd_w1
        if off == 0x08:
            return self.cmd_w2
        if off == 0x0C:
            return self.cmd_w3
        if off == 0x18:  # FIFOSTS: bit 0 = TXRDY, bit 1 = RXRDY
            return 0x03
        if off == 0x24:  # CMDSTS: bit 0 = CMDSTS ready
            return 0x01
        if 0x100 <= off < 0x200:
            return self.read_fifo(size)
        return 0

    def write_reg(self, off: int, size: int, val: int) -> None:
        if off == 0x00:
            self.cmd_w0 = val
        elif off == 0x04:
            self.cmd_w1 = val
        elif off == 0x08:
            self.cmd_w2 = val
        elif off == 0x0C:
            self.write_cmd_w3(val)
        elif off == 0x24:  # Clear CMDSTS (W1C)
            pass
        elif 0x100 <= off < 0x200:
            self.write_fifo(size, val)


@dataclass
class VirtualLCD:
    """Captures 320x172 RGB565 writes from the firmware's LCD flush routine."""

    width: int = LCD_WIDTH
    height: int = LCD_HEIGHT
    fb: bytearray = field(default_factory=lambda: bytearray(LCD_WIDTH * LCD_HEIGHT * 2))
    x1: int = 0
    y1: int = 0
    x2: int = LCD_WIDTH - 1
    y2: int = LCD_HEIGHT - 1
    flush_count: int = 0
    on_flush: Callable[[], None] | None = None

    def set_window(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.x1 = max(0, min(self.width - 1, x1))
        self.y1 = max(0, min(self.height - 1, y1))
        self.x2 = max(0, min(self.width - 1, x2))
        self.y2 = max(0, min(self.height - 1, y2))

    def flush(self, raw_bytes: bytes) -> None:
        """Write streamed RGB565 bytes into the current active window."""
        w = self.x2 - self.x1 + 1
        h = self.y2 - self.y1 + 1
        if w <= 0 or h <= 0:
            return
        # Check whether the panel writes big-endian RGB565 over SPI2 (16-bit frame).
        # Firmware stores little-endian RGB565 in SRAM; SPI2 16-bit mode shifts MSbit first.
        row_bytes = w * 2
        idx = 0
        for row in range(self.y1, self.y2 + 1):
            if idx >= len(raw_bytes):
                break
            dst_off = (row * self.width + self.x1) * 2
            chunk = raw_bytes[idx:idx + row_bytes]
            self.fb[dst_off:dst_off + len(chunk)] = chunk
            idx += row_bytes
        self.flush_count += 1
        if self.on_flush is not None:
            self.on_flush()

    def to_rgb_bytes(self) -> bytes:
        """Convert little-endian RGB565 framebuffer to RGB888 bytes."""
        out = bytearray(self.width * self.height * 3)
        fb = self.fb
        o = 0
        for i in range(0, len(fb), 2):
            pix = fb[i] | (fb[i + 1] << 8)
            r = ((pix >> 11) & 0x1F) * 255 // 31
            g = ((pix >> 5) & 0x3F) * 255 // 63
            b = (pix & 0x1F) * 255 // 31
            out[o] = r
            out[o + 1] = g
            out[o + 2] = b
            o += 3
        return bytes(out)


class Peripherals:
    """Hosts all AT32F435 MMIO peripherals and virtual hardware state."""

    def __init__(self, uc: Uc, mem: MemoryMap) -> None:
        self.uc = uc
        self.mem = mem
        self.qspi = VirtualQSPI()
        self.lcd = VirtualLCD()

        # Virtual clock (starts at 2025-03-21 12:34:56.000)
        self.base_dt = datetime.datetime(2025, 3, 21, 12, 34, 56)
        self.base_unix = int(calendar.timegm(self.base_dt.timetuple()))
        self.virtual_ms = 0

        # Generic register backing stores
        self.regs: dict[str, dict[int, int]] = {
            "crm": {},
            "flash": {},
            "pwc": {},
            "ertc": {},
            "wdt": {},
            "spi2": {},
            "dma1": {},
            "dma2": {},
            "usart3": {},
            "i2c2": {},
            "gpio": {},
            "tmr": {},
            "otgfs2": {},
            "systick": {},
            "scb": {},
            "nvic": {},
        }

        # ERTC backup registers BPR0..BPR19 (0x40002850..0x4000289C)
        self.ertc_bpr = [0] * 20
        self.bpr5_write_bpwen: bool | None = None
        self.bpr_writes: list[tuple[int, int, bool]] = []

        # Watchdog state
        self.wdt_enabled = False
        self.wdt_unlocked = False
        self.wdt_div = 0
        self.wdt_rld = 0xFFF
        self.wdt_deadline_ms = 0
        self.wdt_expired = False
        self.wdt_reload_count: int = 0
        self.wdt_reload_timestamps: deque[int] = deque(maxlen=512)
        self.hw_timing_realism: bool = False
        self._wdt_stall_us: int = 0
        self.wdt_stall_ms_total: int = 0

        # Reset tracking
        self.reset_requested = False
        self.reset_reason = ""
        self.aircr_value = 0

        # UART TX capture
        self.uart_tx_buf = bytearray()
        self.uart_tx_frames: list[tuple[int, bytes]] = []
        self.uart_tx_raw: list[bytes] = []

        # I2C2 simple stub state (tracks target addr for PCF8563 / IS31FL3741)
        self.i2c2_addr = 0
        self.i2c2_tx = bytearray()
        self.i2c2_rx = bytearray()
        self.i2c2_rx_pos = 0

        # Callback invoked when firmware triggers a reset via SCB->AIRCR
        self.on_reset: Callable[[str], None] | None = None

        # Track flash unlock
        self.flash_ctrl = 0
        self.flash_addr = 0
        self.flash_ctrl2 = 0
        self.flash_addr2 = 0

        self._map_all()

    def _map_mmio(self, name: str, base: int, size: int, read_cb, write_cb) -> None:
        self.uc.mmio_map(base, size, read_cb, None, write_cb, None)

    def _map_all(self) -> None:
        # APB1 timers (TMR2, TMR3, TMR4, etc.)
        self._map_mmio("tmr", 0x40000000, 0x2800, self._tmr_read, self._tmr_write)
        # ERTC (0x40002800)
        self._map_mmio("ertc", 0x40002800, 0x400, self._ertc_read, self._ertc_write)
        # WWDT / WDT (0x40003000)
        self._map_mmio("wdt", 0x40003000, 0x400, self._wdt_read, self._wdt_write)
        # SPI2 (0x40003800)
        self._map_mmio("spi2", 0x40003800, 0x400, self._spi2_read, self._spi2_write)
        # USART3 (0x40004800)
        self._map_mmio("usart3", 0x40004800, 0x400, self._usart3_read, self._usart3_write)
        # I2C2 (0x40005800)
        self._map_mmio("i2c2", 0x40005800, 0x400, self._i2c2_read, self._i2c2_write)
        # PWC (0x40007000)
        self._map_mmio("pwc", 0x40007000, 0x400, self._pwc_read, self._pwc_write)
        # APB2 misc (SCFG, EXINT, TMR1, SPI1, etc.)
        self._map_mmio("apb2", 0x40010000, 0x10000, self._generic_read("tmr"), self._generic_write("tmr"))
        # GPIOA..GPIOH (0x40020000..0x40022FFF)
        self._map_mmio("gpio", 0x40020000, 0x3000, self._generic_read("gpio"), self._generic_write("gpio"))
        # CRM (0x40023800)
        self._map_mmio("crm", 0x40023800, 0x400, self._crm_read, self._crm_write)
        # FLASH (0x40023C00)
        self._map_mmio("flash", 0x40023C00, 0x400, self._flash_read, self._flash_write)
        # DMA1 (0x40026000) & DMA2 (0x40026400)
        self._map_mmio("dma1", 0x40026000, 0x400, self._dma_read("dma1"), self._dma_write("dma1"))
        self._map_mmio("dma2", 0x40026400, 0x400, self._dma_read("dma2"), self._dma_write("dma2"))
        # OTG_FS2 (0x40040000, 0x40000)
        self._map_mmio("otgfs2", 0x40040000, 0x40000, self._otg_read, self._otg_write)
        # QSPI1 (0xA0001000)
        self._map_mmio("qspi1", 0xA0001000, 0x1000, self._qspi_read, self._qspi_write)
        # Cortex-M4 SCS (SysTick, NVIC, SCB, FPU @ 0xE000E000..0xE000EFFF)
        self._map_mmio("scs", 0xE000E000, 0x1000, self._scs_read, self._scs_write)
        # DWT/Debug @ 0xE0001000
        self._map_mmio("dbg", 0xE0001000, 0x1000, self._generic_read("nvic"), self._generic_write("nvic"))

    def _generic_read(self, name: str):
        def cb(uc, off, size, ud):
            return self.regs[name].get(off, 0)
        return cb

    def _generic_write(self, name: str):
        def cb(uc, off, size, val, ud):
            self.regs[name][off] = val
        return cb

    def _tmr_read(self, uc, off, size, ud):
        return self.regs["tmr"].get(off, 0)

    def _tmr_write(self, uc, off, size, val, ud):
        self.regs["tmr"][off] = val

    def _crm_read(self, uc, off, size, ud):
        val = self.regs["crm"].get(off, 0)
        if off == 0x00:  # CTRL
            if val & 0x00000001:
                val |= 0x00000002  # HICKSTBL
            if val & 0x00010000:
                val |= 0x00020000  # HEXTSTBL
            if val & 0x01000000:
                val |= 0x02000000  # PLLSTBL
        elif off == 0x08:  # CFG
            sclksel = val & 0x03
            val = (val & ~0x0C) | (sclksel << 2)
        elif off == 0x70:  # BPDC
            if val & 0x01:
                val |= 0x02  # LEXTSTBL
        elif off == 0x74:  # CTRLSTS
            if val & 0x01:
                val |= 0x02  # LICKSTBL
        return val

    def _crm_write(self, uc, off, size, val, ud):
        self.regs["crm"][off] = val

    def _flash_read(self, uc, off, size, ud):
        if off == 0x1C:  # USD: bit 1 = FAP active -> skip self-flashing Option Bytes
            return 0x02
        if off in (0x0C, 0x4C):  # STS / STS2: OBF=0, ODF=1
            return 0x20
        return self.regs["flash"].get(off, 0)

    def _flash_write(self, uc, off, size, val, ud):
        self.regs["flash"][off] = val
        if off == 0x10:  # CTRL
            self.flash_ctrl = val
            self.mem.eeconfig_program_enabled = bool((self.flash_ctrl | self.flash_ctrl2) & 0x01)
            if val & 0x40:  # ERSTR (start erase)
                if val & 0x02:  # SECERS
                    self._safe_flash_call(self.mem.flash_controller_erase_page, self.flash_addr)
                elif val & 0x20:  # USDERS
                    self._safe_flash_call(self.mem.flash_controller_erase_page, 0x1FFFC000)
                elif val & 0x04:  # BANKERS
                    self._safe_flash_call(self.mem.flash_controller_erase_page, 0x08000000)
        elif off == 0x14:  # ADDR
            self.flash_addr = val
        elif off == 0x50:  # CTRL2
            self.flash_ctrl2 = val
            self.mem.eeconfig_program_enabled = bool((self.flash_ctrl | self.flash_ctrl2) & 0x01)
            if val & 0x40:
                if val & 0x02:
                    self._safe_flash_call(self.mem.flash_controller_erase_page, self.flash_addr2)
                elif val & 0x04:
                    self._safe_flash_call(self.mem.flash_controller_erase_page, 0x08080000)
        elif off == 0x54:  # ADDR2
            self.flash_addr2 = val

    def _safe_flash_call(self, fn, *args) -> None:
        try:
            fn(*args)
        except SafetyTrapError as exc:
            self.mem.trap_error = exc
            self.uc.emu_stop()

    def _pwc_read(self, uc, off, size, ud):
        return self.regs["pwc"].get(off, 0)

    def _pwc_write(self, uc, off, size, val, ud):
        self.regs["pwc"][off] = val

    def _current_datetime(self) -> tuple[datetime.datetime, int]:
        total_sec = self.base_unix + (self.virtual_ms // 1000)
        sub_ms = self.virtual_ms % 1000
        dt = datetime.datetime.fromtimestamp(total_sec, tz=datetime.timezone.utc)
        return dt, sub_ms

    def _ertc_read(self, uc, off, size, ud):
        if off == 0x00:  # TIME (BCD HH:MM:SS)
            dt, _ = self._current_datetime()
            return (_to_bcd(dt.hour) << 16) | (_to_bcd(dt.minute) << 8) | _to_bcd(dt.second)
        if off == 0x04:  # DATE (year offset verified from 0x08019656: year_bcd + 0x46 = tm_year)
            # In struct tm, tm_year is years since 1900. So 2025 -> tm_year=125 -> bcd = 125 - 70 = 55 (0x55)!
            dt, _ = self._current_datetime()
            yr = max(0, min(99, (dt.year - 1900) - 70))
            return (_to_bcd(yr) << 16) | (_to_bcd(dt.month) << 8) | _to_bcd(dt.day)
        if off == 0x28:  # SBS: 0x08019672 computes (0x3E4 - SBS) + 3 = 999 - SBS
            _, sub_ms = self._current_datetime()
            return 999 - sub_ms
        if off == 0x0C:  # STS
            val = self.regs["ertc"].get(off, 0)
            # Always report UPDF (0x20), and IMF (0x40) whenever IMEN (0x80) is set
            val |= 0x20
            if val & 0x80:
                val |= 0x40
            return val
        if 0x50 <= off <= 0x9C and (off % 4 == 0):
            idx = (off - 0x50) // 4
            return self.ertc_bpr[idx]
        return self.regs["ertc"].get(off, 0)

    def _ertc_write(self, uc, off, size, val, ud):
        self.regs["ertc"][off] = val
        if 0x50 <= off <= 0x9C and (off % 4 == 0):
            idx = (off - 0x50) // 4
            bpwen = bool(self.regs["pwc"].get(0x00, 0) & 0x100)
            self.ertc_bpr[idx] = val
            self.bpr_writes.append((idx, val, bpwen))
            if idx == 5:
                self.bpr5_write_bpwen = bpwen

    def _wdt_read(self, uc, off, size, ud):
        if off == 0x04:
            return self.wdt_div
        if off == 0x08:
            return self.wdt_rld
        if off == 0x0C:  # STS: 0 = not busy updating
            return 0
        return 0

    def _wdt_write(self, uc, off, size, val, ud):
        cmd = val & 0xFFFF
        if off == 0x00:
            if cmd == 0x5555:
                self.wdt_unlocked = True
            elif cmd == 0xAAAA:
                if self.wdt_enabled:
                    self.wdt_reload_count += 1
                    self.wdt_reload_timestamps.append(self.virtual_ms)
                    if self.hw_timing_realism:
                        self._wdt_stall_us += 125
                        stall_ms = self._wdt_stall_us // 1000
                        if stall_ms > 0:
                            self._wdt_stall_us %= 1000
                            self.wdt_stall_ms_total += stall_ms
                            self.advance_ms(stall_ms)
                    self._reload_wdt()
            elif cmd == 0xCCCC:
                self.wdt_enabled = True
                self._reload_wdt()
        elif off == 0x04 and self.wdt_unlocked:
            self.wdt_div = val & 0x7
        elif off == 0x08 and self.wdt_unlocked:
            self.wdt_rld = val & 0xFFF

    def wdt_reloads_per_sec(self) -> float:
        cutoff = self.virtual_ms - 1000
        return float(sum(1 for ts in self.wdt_reload_timestamps if ts >= cutoff))

    def wdt_timeout_ms(self) -> int:
        # AT32F435 LICK nominal 40 kHz; divider = 4 * (1 << div)
        prescaler = 4 * (1 << self.wdt_div)
        return max(1, int(((self.wdt_rld + 1) * prescaler * 1000) / 40000))

    def _reload_wdt(self) -> None:
        self.wdt_deadline_ms = self.virtual_ms + self.wdt_timeout_ms()

    def advance_ms(self, delta_ms: int) -> None:
        self.virtual_ms += delta_ms
        if self.wdt_enabled and self.virtual_ms >= self.wdt_deadline_ms:
            self.wdt_expired = True
            self.reset_requested = True
            self.reset_reason = "WDT"
            if self.on_reset:
                self.on_reset("WDT")
            self.uc.emu_stop()

    def _spi2_read(self, uc, off, size, ud):
        val = self.regs["spi2"].get(off, 0)
        if off == 0x08:  # STS: TDBE (bit 1) = 1, RDBF (bit 0) = 1, BF (bit 7) = 0
            return (val | 0x03) & ~0x80
        return val

    def _spi2_write(self, uc, off, size, val, ud):
        self.regs["spi2"][off] = val

    def _dma_read(self, name: str):
        def cb(uc, off, size, ud):
            if off == 0x00:  # STS: report transfer complete on all channels
                return 0x0FFFFFFF
            return self.regs[name].get(off, 0)
        return cb

    def _dma_write(self, name: str):
        def cb(uc, off, size, val, ud):
            self.regs[name][off] = val
        return cb

    def _usart3_read(self, uc, off, size, ud):
        val = self.regs["usart3"].get(off, 0)
        if off == 0x00:  # STS: TDBE (bit 7) | TDC (bit 6) always ready
            return val | 0xC0
        return val

    def capture_uart_tx(self, data: bytes) -> None:
        """Capture outbound UART frames (e.g. from usart3_send_dma @ 0x0803D300)."""
        self.uart_tx_raw.append(bytes(data))
        self.uart_tx_buf.extend(data)
        # Frames from 0x080409EE start with 0x00 or 0x02: [hdr, cmd, len, payload...]
        if len(data) >= 3 and data[0] in (0x00, 0x02):
            flen = data[2]
            if 3 + flen <= len(data):
                self.uart_tx_frames.append((data[1], bytes(data[3:3 + flen])))
                self.uart_tx_buf.clear()
                return
        while self.uart_tx_buf:
            if self.uart_tx_buf[0] not in (0x00, 0x02):
                self.uart_tx_buf.pop(0)
                continue
            if len(self.uart_tx_buf) < 3:
                break
            flen = self.uart_tx_buf[2]
            total = 3 + flen
            if len(self.uart_tx_buf) < total:
                break
            cmd = self.uart_tx_buf[1]
            payload = bytes(self.uart_tx_buf[3:total])
            self.uart_tx_frames.append((cmd, payload))
            del self.uart_tx_buf[:total]

    def _usart3_write(self, uc, off, size, val, ud):
        self.regs["usart3"][off] = val
        if off == 0x04:  # DT (TX byte)
            self.capture_uart_tx(bytes([val & 0xFF]))

    def _i2c2_read(self, uc, off, size, ud):
        val = self.regs["i2c2"].get(off, 0)
        if off == 0x18:  # STS: TDIS (bit 1), RDBF (bit 2), STOPF (bit 5), TDC (bit 6), TCRLD (bit 7), BUSYF (bit 15)=0
            return (val | 0xC6) & ~0x8000
        if off == 0x24:  # RXDT
            if self.i2c2_rx_pos < len(self.i2c2_rx):
                b = self.i2c2_rx[self.i2c2_rx_pos]
                self.i2c2_rx_pos += 1
                return b
            return 0
        return val

    def _i2c2_write(self, uc, off, size, val, ud):
        self.regs["i2c2"][off] = val
        if off == 0x04:  # CTRL2
            self.i2c2_addr = (val >> 1) & 0x7F
            if val & 0x2000:  # GENSTART
                if val & 0x400:  # RD_DIR -> read PCF8563 registers
                    if self.i2c2_addr == 0x51:
                        dt, _ = self._current_datetime()
                        self.i2c2_rx = bytearray([
                            _to_bcd(dt.second),
                            _to_bcd(dt.minute),
                            _to_bcd(dt.hour),
                            _to_bcd(dt.day),
                            dt.weekday() % 7,
                            _to_bcd(dt.month),
                            _to_bcd(dt.year % 100),
                        ])
                        self.i2c2_rx_pos = 0
                    else:
                        self.i2c2_rx = bytearray(b"\x00" * 16)
                        self.i2c2_rx_pos = 0

    def _otg_read(self, uc, off, size, ud):
        if off == 0x10:  # GRSTCTL: AHBIDL (bit 31) = 1, CSFTRST (bit 0) = 0
            return (self.regs["otgfs2"].get(off, 0) | 0x80000000) & ~0x01
        if off == 0x48:  # GHWCFG2: 8 device endpoints (bits 13:10 = 7)
            return self.regs["otgfs2"].get(off, 0x00001C00)
        if off == 0x4C:  # GHWCFG3: FIFO depth >= 0x124 words (0x140 = 320 words)
            return self.regs["otgfs2"].get(off, 0x01400000)
        return self.regs["otgfs2"].get(off, 0)

    def _otg_write(self, uc, off, size, val, ud):
        self.regs["otgfs2"][off] = val

    def _qspi_read(self, uc, off, size, ud):
        return self.qspi.read_reg(off, size)

    def _qspi_write(self, uc, off, size, val, ud):
        self.qspi.write_reg(off, size, val)

    def _scs_read(self, uc, off, size, ud):
        if off == 0x010:  # SysTick->CTRL
            val = self.regs["systick"].get(0x10, 0)
            if val & 1:
                return val | 0x10000  # COUNTFLAG immediately set
            return val
        if off == 0x014:
            return self.regs["systick"].get(0x14, 0)
        if off == 0x018:
            return 0
        return self.regs["scb"].get(off, 0)

    def _scs_write(self, uc, off, size, val, ud):
        if 0x010 <= off <= 0x01C:
            self.regs["systick"][off] = val
            return
        self.regs["scb"][off] = val
        if off == 0xD0C:  # SCB->AIRCR
            self.aircr_value = val
            if (val & 0xFFFF0004) == 0x05FA0004:
                self.reset_requested = True
                self.reset_reason = "SYSRESETREQ"
                if self.on_reset:
                    self.on_reset("SYSRESETREQ")
                uc.emu_stop()

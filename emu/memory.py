"""Memory map and hard safety write traps for the AT32F435 emulator."""

from __future__ import annotations

import os
import struct
from pathlib import Path
from unicorn import (
    UC_HOOK_MEM_READ_UNMAPPED,
    UC_HOOK_MEM_WRITE,
    UC_HOOK_MEM_WRITE_PROT,
    UC_HOOK_MEM_WRITE_UNMAPPED,
    UC_PROT_ALL,
    UC_PROT_EXEC,
    UC_PROT_READ,
    UC_PROT_WRITE,
    Uc,
)

# AT32F435 memory map
BOOTLOADER_BASE = 0x08000000
BOOTLOADER_SIZE = 0x8000  # 32 KB (0x08000000..0x08007FFF)

APP_FLASH_BASE = 0x08008000
APP_FLASH_END = 0x080FE800  # exclusive
APP_FLASH_SIZE = APP_FLASH_END - APP_FLASH_BASE  # 0xF6800 (1,009,664 B)

EECONFIG_BASE = 0x080FE800
EECONFIG_SIZE = 0x1800  # 3 x 2 KB = 6 KB (0x080FE800..0x080FFFFF)

FLASH_TOTAL_BASE = BOOTLOADER_BASE
FLASH_TOTAL_SIZE = 0x100000  # 1 MB

OPTION_BYTES_BASE = 0x1FFFC000
OPTION_BYTES_SIZE = 0x1000  # 4 KB

SRAM_BASE = 0x20000000
SRAM_SIZE = 0x80000  # 512 KB (0x20000000..0x2007FFFF)

PLC_UF2_FAMILY_ID = 0x514B4D50
UF2_MAGIC_START0 = 0x0A324655
UF2_MAGIC_START1 = 0x9E5D5157
UF2_MAGIC_END = 0x0AB16F30
UF2_FLAG_FAMILYID_PRESENT = 0x00002000

REPO_ROOT = Path(__file__).resolve().parent.parent


def unpack_uf2_to_bin(
    uf2_bytes: bytes,
    *,
    expected_base: int = APP_FLASH_BASE,
    expected_family: int = PLC_UF2_FAMILY_ID,
) -> bytes:
    """Extract a contiguous raw application binary from a standard Microsoft UF2 file."""
    if len(uf2_bytes) == 0 or len(uf2_bytes) % 512 != 0:
        raise ValueError(f"Invalid UF2 length: {len(uf2_bytes)} (must be non-empty multiple of 512)")

    num_blocks = len(uf2_bytes) // 512
    chunks: dict[int, bytes] = {}
    min_addr: int | None = None
    max_end = 0

    for i in range(num_blocks):
        blk = uf2_bytes[i * 512 : (i + 1) * 512]
        m0, m1, flags, addr, psz, _bno, _nblk, fid = struct.unpack_from("<IIIIIIII", blk, 0)
        mend = struct.unpack_from("<I", blk, 508)[0]
        if m0 != UF2_MAGIC_START0 or m1 != UF2_MAGIC_START1 or mend != UF2_MAGIC_END:
            raise ValueError(f"UF2 block {i} has invalid magic values")
        if (flags & UF2_FLAG_FAMILYID_PRESENT) and fid != expected_family:
            raise ValueError(
                f"UF2 block {i} has unexpected familyID 0x{fid:08X} (expected 0x{expected_family:08X})"
            )
        if psz == 0 or psz > 476:
            raise ValueError(f"UF2 block {i} has invalid payloadSize {psz}")
        chunks[addr] = blk[32 : 32 + psz]
        if min_addr is None or addr < min_addr:
            min_addr = addr
        if addr + psz > max_end:
            max_end = addr + psz

    if min_addr != expected_base:
        raise ValueError(
            f"UF2 base address mismatch: 0x{min_addr or 0:08X} (expected 0x{expected_base:08X})"
        )

    out = bytearray(b"\xFF" * (max_end - expected_base))
    for addr, payload in chunks.items():
        off = addr - expected_base
        out[off : off + len(payload)] = payload
    return bytes(out)


def load_plc_firmware_file(path: Path | str) -> bytes:
    """Load PLC firmware bytes from either a raw .bin or a standard .uf2 file."""
    p = Path(path)
    raw = p.read_bytes()
    if p.suffix.lower() == ".uf2" or (len(raw) >= 8 and raw[:4] == b"UF2\n"):
        return unpack_uf2_to_bin(raw)
    return raw


def find_stock_plc_path(explicit_path: Path | str | None = None) -> Path:
    """Locate the official stock QK80 MK2 v1.1.1 PLC .bin or .uf2 file portably."""
    if explicit_path is not None:
        p = Path(explicit_path)
        if not p.exists():
            raise FileNotFoundError(f"Specified stock PLC firmware not found: {p}")
        return p

    env_path = os.environ.get("QK80_STOCK_PLC")
    if env_path:
        p = Path(env_path)
        if not p.exists():
            raise FileNotFoundError(f"QK80_STOCK_PLC points to a missing file: {p}")
        return p

    search_dirs = (
        REPO_ROOT / "firmware",
        REPO_ROOT.parent / "Keyboard" / "firmware",
    )
    patterns = (
        "*plc*v1.1.1*.bin",
        "*plc*v1.1.1*.uf2",
        "*plc*.bin",
        "*plc*.uf2",
    )
    for d in search_dirs:
        if not d.is_dir():
            continue
        for pat in patterns:
            matches = sorted(d.glob(pat))
            if matches:
                return matches[0]

    raise FileNotFoundError(
        "Could not locate the stock QK80 MK2 v1.1.1 PLC firmware (.uf2 or .bin).\n"
        "Download the official qk80mk2_plc_v1.1.1*.uf2 from Qwertykeys and place it in:\n"
        f"  {REPO_ROOT / 'firmware'}\n"
        "Or pass --stock <path> / set the QK80_STOCK_PLC environment variable."
    )


def resolve_stock_plc_bytes(explicit_path: Path | str | None = None) -> bytes:
    """Locate and return raw application bytes for the stock QK80 MK2 v1.1.1 PLC image."""
    return load_plc_firmware_file(find_stock_plc_path(explicit_path))


class SafetyTrapError(RuntimeError):
    """Raised when firmware attempts a forbidden write to protected flash/USD."""


class MemoryMap:
    """Sets up AT32F435 flash/USD/SRAM regions and enforces hard write traps."""

    def __init__(self, uc: Uc, fw_bytes: bytes, *, allow_eeconfig_direct: bool = False) -> None:
        self.uc = uc
        self.allow_eeconfig_direct = allow_eeconfig_direct
        self.eeconfig_program_enabled = False
        self.eeconfig_writes: list[tuple[int, int]] = []
        self.trap_error: SafetyTrapError | None = None
        self.unmapped_accesses: list[tuple[str, int, int, int]] = []

        if len(fw_bytes) > APP_FLASH_SIZE:
            raise SafetyTrapError(
                f"Firmware image size 0x{len(fw_bytes):X} exceeds hard limit 0x{APP_FLASH_SIZE:X}"
            )

        # 0x08000000..0x08007FFF: Bootloader (RO, trapped)
        uc.mem_map(BOOTLOADER_BASE, BOOTLOADER_SIZE, UC_PROT_READ)
        uc.mem_write(BOOTLOADER_BASE, b"\xFF" * BOOTLOADER_SIZE)

        # Map 0x08008000..0x080FDFFF as RX (0xF6000 is 4KB-aligned)
        uc.mem_map(APP_FLASH_BASE, 0xF6000, UC_PROT_READ | UC_PROT_EXEC)
        uc.mem_write(APP_FLASH_BASE, b"\xFF" * 0xF6000)
        # Map 0x080FE000..0x080FFFFF as RWX so hardware-unlocked FLASH->CTRL2 writes
        # to eeconfig (0x080FE800..0x080FFFFF) work; 0x080FE000..0x080FE7FF is still
        # hard-trapped in _on_flash_write!
        uc.mem_map(0x080FE000, 0x2000, UC_PROT_ALL)
        uc.mem_write(0x080FE000, b"\xFF" * 0x2000)
        uc.mem_write(APP_FLASH_BASE, fw_bytes)

        # 0x1FFFC000..0x1FFFCFFF: Option Bytes / USD (RO, trapped)
        # FAP (0x1FFFC000) = 0xFF (enabled), EOPB0 (0x1FFFC010) = 0x00 (512 KB SRAM)
        uc.mem_map(OPTION_BYTES_BASE, OPTION_BYTES_SIZE, UC_PROT_READ)
        usd = bytearray(b"\xFF" * OPTION_BYTES_SIZE)
        usd[0x00] = 0xFF  # FAP enabled
        usd[0x10] = 0x00  # EOPB0 = 512 KB SRAM
        uc.mem_write(OPTION_BYTES_BASE, bytes(usd))

        # 0x1FFFF000..0x1FFFFFFF: System memory / UID / Flash size (RO)
        uc.mem_map(0x1FFFF000, 0x1000, UC_PROT_READ)
        sysmem = bytearray(0x1000)
        import struct
        struct.pack_into("<H", sysmem, 0x7E0, 1024)  # 1024 KB internal flash
        struct.pack_into("<III", sysmem, 0x7E8, 0x514B3830, 0x4D4B3200, 0x00001110)  # 96-bit UID
        uc.mem_write(0x1FFFF000, bytes(sysmem))

        # 0x20000000..0x2007FFFF: 512 KB SRAM (RWX disabled -> RW)
        uc.mem_map(SRAM_BASE, SRAM_SIZE, UC_PROT_READ | UC_PROT_WRITE)

        # Trap any write to protected regions
        uc.hook_add(UC_HOOK_MEM_WRITE_PROT, self._on_write_prot)
        uc.hook_add(
            UC_HOOK_MEM_WRITE,
            self._on_flash_write,
            begin=BOOTLOADER_BASE,
            end=FLASH_TOTAL_BASE + FLASH_TOTAL_SIZE - 1,
        )
        uc.hook_add(
            UC_HOOK_MEM_WRITE,
            self._on_usd_write,
            begin=OPTION_BYTES_BASE,
            end=OPTION_BYTES_BASE + OPTION_BYTES_SIZE - 1,
        )
        uc.hook_add(
            UC_HOOK_MEM_READ_UNMAPPED | UC_HOOK_MEM_WRITE_UNMAPPED,
            self._on_unmapped,
        )

    def _trigger_trap(self, msg: str) -> bool:
        from unicorn.arm_const import UC_ARM_REG_PC
        pc = self.uc.reg_read(UC_ARM_REG_PC)
        self.trap_error = SafetyTrapError(f"{msg} (PC=0x{pc:08X})")
        self.uc.emu_stop()
        return False

    def _on_write_prot(self, uc: Uc, access: int, address: int, size: int, value: int, user_data: object) -> bool:
        if BOOTLOADER_BASE <= address < BOOTLOADER_BASE + BOOTLOADER_SIZE:
            return self._trigger_trap(
                f"Attempted write to protected bootloader 0x{address:08X} (size={size}, val=0x{value:X})"
            )
        if OPTION_BYTES_BASE <= address < OPTION_BYTES_BASE + OPTION_BYTES_SIZE:
            return self._trigger_trap(
                f"Attempted write to Option Bytes 0x{address:08X} (size={size}, val=0x{value:X})"
            )
        if APP_FLASH_BASE <= address < APP_FLASH_END:
            return self._trigger_trap(
                f"Attempted direct write to app flash 0x{address:08X} (size={size}, val=0x{value:X})"
            )
        if EECONFIG_BASE <= address < EECONFIG_BASE + EECONFIG_SIZE:
            return self._trigger_trap(
                f"Unexpected direct write to eeconfig 0x{address:08X} (size={size}, val=0x{value:X})"
            )
        return self._trigger_trap(
            f"Write to protected memory 0x{address:08X} (size={size}, val=0x{value:X})"
        )

    def _on_flash_write(self, uc: Uc, access: int, address: int, size: int, value: int, user_data: object) -> None:
        if BOOTLOADER_BASE <= address < BOOTLOADER_BASE + BOOTLOADER_SIZE:
            self._trigger_trap(
                f"Attempted write to protected bootloader 0x{address:08X} (size={size}, val=0x{value:X})"
            )
        elif APP_FLASH_BASE <= address < APP_FLASH_END:
            self._trigger_trap(
                f"Attempted direct write to app flash 0x{address:08X} (size={size}, val=0x{value:X})"
            )
        elif EECONFIG_BASE <= address < EECONFIG_BASE + EECONFIG_SIZE:
            if self.allow_eeconfig_direct or self.eeconfig_program_enabled:
                self.eeconfig_writes.append((address, value))
            else:
                self._trigger_trap(
                    f"Unexpected direct write to eeconfig 0x{address:08X} (size={size}, val=0x{value:X})"
                )

    def _on_usd_write(self, uc: Uc, access: int, address: int, size: int, value: int, user_data: object) -> None:
        self._trigger_trap(
            f"Attempted write to Option Bytes 0x{address:08X} (size={size}, val=0x{value:X})"
        )

    def _on_unmapped(self, uc: Uc, access: int, address: int, size: int, value: int, user_data: object) -> bool:
        from unicorn.arm_const import UC_ARM_REG_PC
        pc = uc.reg_read(UC_ARM_REG_PC)
        kind = "W" if access == UC_HOOK_MEM_WRITE_UNMAPPED else "R"
        self.unmapped_accesses.append((kind, address, size, pc))
        return False

    def flash_controller_program(self, addr: int, size: int, value: int) -> None:
        """Called by FLASH peripheral MMIO handler for controller-driven writes."""
        if BOOTLOADER_BASE <= addr < BOOTLOADER_BASE + BOOTLOADER_SIZE:
            raise SafetyTrapError(f"FLASH controller write to bootloader 0x{addr:08X}")
        if OPTION_BYTES_BASE <= addr < OPTION_BYTES_BASE + OPTION_BYTES_SIZE:
            raise SafetyTrapError(f"FLASH controller write to Option Bytes 0x{addr:08X}")
        if APP_FLASH_BASE <= addr < APP_FLASH_END:
            raise SafetyTrapError(f"FLASH controller write to app flash 0x{addr:08X}")
        if EECONFIG_BASE <= addr < EECONFIG_BASE + EECONFIG_SIZE:
            data = (value & ((1 << (8 * size)) - 1)).to_bytes(size, "little")
            # Flash programming only clears bits (AND)
            old = bytes(self.uc.mem_read(addr, size))
            new = bytes(a & b for a, b in zip(old, data))
            self.uc.mem_write(addr, new)
            self.eeconfig_writes.append((addr, value))
            return
        raise SafetyTrapError(f"FLASH controller write to unexpected address 0x{addr:08X}")

    def flash_controller_erase_page(self, addr: int) -> None:
        """Called by FLASH peripheral MMIO handler for 2 KB sector erases."""
        page_addr = addr & ~0x7FF
        if BOOTLOADER_BASE <= page_addr < BOOTLOADER_BASE + BOOTLOADER_SIZE:
            raise SafetyTrapError(f"FLASH controller erase of bootloader page 0x{page_addr:08X}")
        if OPTION_BYTES_BASE <= page_addr < OPTION_BYTES_BASE + OPTION_BYTES_SIZE:
            raise SafetyTrapError(f"FLASH controller erase of Option Bytes 0x{page_addr:08X}")
        if APP_FLASH_BASE <= page_addr < APP_FLASH_END:
            raise SafetyTrapError(f"FLASH controller erase of app flash page 0x{page_addr:08X}")
        if EECONFIG_BASE <= page_addr < EECONFIG_BASE + EECONFIG_SIZE:
            self.uc.mem_write(page_addr, b"\xFF" * 0x800)
            self.eeconfig_writes.append((page_addr, -1))
            return
        raise SafetyTrapError(f"FLASH controller erase of unexpected address 0x{page_addr:08X}")

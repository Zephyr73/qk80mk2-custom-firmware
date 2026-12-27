"""Build, patch, audit, and pack custom QK80 MK2 AT32F435 PLC firmware into UF2.

Usage:
    python tools/build_uf2.py                 # Build & audit 5th "Live" theme UF2
    python tools/build_uf2.py --smoke-1byte   # Build & audit 1-byte Phase 4 smoke-test UF2
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

# Constants verified from QK80 MK2 v1.1.1
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from emu.memory import resolve_stock_plc_bytes  # noqa: E402

APP_FLASH_BASE = 0x08008000
CUSTOM_FLASH_BASE = 0x080B6800
HARD_MAX_IMAGE_SIZE = 0xF6800  # 1,009,664 B (leaves 3x2KB eeconfig @ 0x080FE800 intact)

UF2_MAGIC_START0 = 0x0A324655
UF2_MAGIC_START1 = 0x9E5D5157
UF2_MAGIC_END = 0x0AB16F30
UF2_FLAG_FAMILYID_PRESENT = 0x00002000
PLC_FAMILY_ID = 0x514B4D50
UF2_PAYLOAD_SIZE = 256

FW_SRC = ROOT / "firmware_src"
BUILD_DIR = ROOT / "build"

# Explicit stock patch whitelist (exact address, expected stock bytes, description)
EXPECTED_STOCK_BYTES: dict[int, tuple[bytes, str]] = {
    0x0800800C: (bytes.fromhex("5f0b0408750b0408770b0408790b0408"), "fault vectors 3..6 -> fault_to_bootloader"),
    0x08016DE6: (bytes.fromhex("02f000fb"), "bl 0x080193EA -> bl hook_early_boot_wdt"),
    0x08047BA0: (bytes.fromhex("93d00308"), "superloop cb 0x0803D093 -> hook_superloop_tick"),
    0x08017934: (bytes.fromhex("a3f15002"), "sub.w r2,r3,#0x50 -> b.w hook_uart_5x_trampoline"),
    0x0803128C: (bytes.fromhex("04"), "Themes menu count 4 -> 5"),
    0x080312A0: (bytes.fromhex("04"), "Themes menu clamp cmp 4 -> 5"),
    0x080312A4: (bytes.fromhex("04"), "Themes menu clamp movhs 4 -> 5"),
    0x080312F8: (bytes.fromhex("fff7f0fb"), "bl 0x08030ADC -> bl hook_themes_menu_finish"),
    0x08030C4C: (bytes.fromhex("e9f76efe"), "bl 0x0801A92C -> bl hook_theme_create_obj"),
    0x08030922: (bytes.fromhex("faf763f8"), "bl 0x0802A9EC -> bl hook_menu_set_theme"),
    0x08030A94: (bytes.fromhex("fff792ff"), "bl 0x080309BC -> bl hook_app_create"),
    0x0802AADC: (bytes.fromhex("1a70"), "keep current_theme_id (5) in wxa_set_theme_palette default branch"),
    0x080317D6: (bytes.fromhex("04"), "Hardware theme button max 4 -> 5"),
}


def find_toolchain() -> dict[str, Path]:
    """Locate arm-none-eabi-{gcc,objcopy,nm,objdump} on PATH or standard install dirs."""
    names = ("gcc", "objcopy", "nm", "objdump")
    found: dict[str, Path] = {}
    search_dirs: list[Path] = []

    for pat in (
        r"C:\Program Files\Arm\GNU Toolchain*\*\bin",
        r"C:\Program Files (x86)\Arm GNU Toolchain*\bin",
        r"C:\Program Files\Arm GNU Toolchain*\bin",
    ):
        for m in sorted(glob.glob(pat), reverse=True):
            search_dirs.append(Path(m))

    for name in names:
        exe = f"arm-none-eabi-{name}"
        on_path = shutil.which(exe)
        if on_path:
            found[name] = Path(on_path)
            continue
        for d in search_dirs:
            cand = d / f"{exe}.exe"
            if cand.exists():
                found[name] = cand
                break
        if name not in found:
            raise FileNotFoundError(f"Could not locate {exe}. Install Arm.GnuArmEmbeddedToolchain.")
    return found


def encode_thumb_branch(src_addr: int, dst_addr: int, *, link: bool) -> bytes:
    """Encode 32-bit Thumb-2 BL (link=True) or B.W (link=False)."""
    dst_even = dst_addr & ~1
    offset = dst_even - (src_addr + 4)
    if offset % 2 != 0:
        raise ValueError(f"Unaligned branch target 0x{dst_addr:08X}")
    if not (-(1 << 24) <= offset < (1 << 24)):
        raise ValueError(f"Branch out of +/-16MB range: 0x{src_addr:08X} -> 0x{dst_addr:08X} (off={offset})")

    S = (offset >> 24) & 1
    I1 = (offset >> 23) & 1
    I2 = (offset >> 22) & 1
    imm10 = (offset >> 12) & 0x3FF
    imm11 = (offset >> 1) & 0x7FF
    J1 = (~I1 ^ S) & 1
    J2 = (~I2 ^ S) & 1

    hw1 = 0xF000 | (S << 10) | imm10
    if link:
        hw2 = 0xD000 | (J1 << 13) | (J2 << 11) | imm11
    else:
        hw2 = 0x9000 | (J1 << 13) | (J2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def pack_uf2(bin_bytes: bytes, base_addr: int = APP_FLASH_BASE, family_id: int = PLC_FAMILY_ID) -> bytes:
    """Pack raw binary into standard Microsoft UF2 format (256-byte payload blocks)."""
    total_blocks = (len(bin_bytes) + UF2_PAYLOAD_SIZE - 1) // UF2_PAYLOAD_SIZE
    out = bytearray()
    for block_no in range(total_blocks):
        chunk = bin_bytes[block_no * UF2_PAYLOAD_SIZE:(block_no + 1) * UF2_PAYLOAD_SIZE]
        target_addr = base_addr + block_no * UF2_PAYLOAD_SIZE
        hdr = struct.pack(
            "<IIIIIIII",
            UF2_MAGIC_START0,
            UF2_MAGIC_START1,
            UF2_FLAG_FAMILYID_PRESENT,
            target_addr,
            UF2_PAYLOAD_SIZE,
            block_no,
            total_blocks,
            family_id,
        )
        data = chunk.ljust(476, b"\x00")
        out.extend(hdr)
        out.extend(data)
        out.extend(struct.pack("<I", UF2_MAGIC_END))
    return bytes(out)


def unpack_and_verify_uf2(uf2_bytes: bytes, expected_bin: bytes, base_addr: int = APP_FLASH_BASE) -> None:
    """Round-trip unpack UF2 and assert exact byte-for-byte equality with expected_bin."""
    if len(uf2_bytes) % 512 != 0:
        raise AssertionError(f"UF2 length {len(uf2_bytes)} not multiple of 512")
    num_blocks = len(uf2_bytes) // 512
    rebuilt = bytearray()
    for i in range(num_blocks):
        blk = uf2_bytes[i * 512:(i + 1) * 512]
        m0, m1, flags, addr, psz, bno, nblk, fid = struct.unpack_from("<IIIIIIII", blk, 0)
        mend = struct.unpack_from("<I", blk, 508)[0]
        assert m0 == UF2_MAGIC_START0, f"Block {i} bad magic0"
        assert m1 == UF2_MAGIC_START1, f"Block {i} bad magic1"
        assert mend == UF2_MAGIC_END, f"Block {i} bad magicEnd"
        assert flags == UF2_FLAG_FAMILYID_PRESENT, f"Block {i} bad flags"
        assert fid == PLC_FAMILY_ID, f"Block {i} bad familyID 0x{fid:08X}"
        assert bno == i and nblk == num_blocks, f"Block {i} bad sequence {bno}/{nblk}"
        assert addr == base_addr + i * UF2_PAYLOAD_SIZE, f"Block {i} bad addr 0x{addr:08X}"
        assert psz == UF2_PAYLOAD_SIZE, f"Block {i} bad payloadSize {psz}"
        rebuilt.extend(blk[32:32 + psz])

    trimmed = bytes(rebuilt[:len(expected_bin)])
    assert trimmed == expected_bin, "UF2 round-trip mismatch!"
    trailing = rebuilt[len(expected_bin):]
    assert all(b == 0 for b in trailing), "Non-zero trailing padding in UF2!"


def compile_custom_payload(tc: dict[str, Path]) -> tuple[bytes, dict[str, int]]:
    """Compile firmware_src/*.c into a raw binary linked at 0x080B6800 + return symbol map."""
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    elf_path = BUILD_DIR / "live_ext.elf"
    bin_path = BUILD_DIR / "live_ext.bin"
    map_path = BUILD_DIR / "live_ext.map"
    c_files = sorted(FW_SRC.glob("*.c"))
    if not c_files:
        raise FileNotFoundError(f"No .c files found in {FW_SRC}")

    cmd = [
        str(tc["gcc"]),
        "-mcpu=cortex-m4",
        "-mthumb",
        "-Os",
        "-ffunction-sections",
        "-fdata-sections",
        "-fno-common",
        "-nostdlib",
        "-nostartfiles",
        "-Wall",
        "-Wextra",
        "-Werror",
        f"-T{FW_SRC / 'linker.ld'}",
        "-Wl,--gc-sections",
        "-Wl,-u,fault_to_bootloader",
        "-Wl,-u,hook_early_boot_wdt",
        "-Wl,-u,hook_superloop_tick",
        "-Wl,-u,hook_uart_5x_trampoline",
        "-Wl,-u,hook_themes_menu_finish",
        "-Wl,-u,hook_theme_create_obj",
        "-Wl,-u,hook_menu_set_theme",
        "-Wl,-u,hook_app_create",
        f"-Wl,-Map={map_path}",
        *[str(f) for f in c_files],
        "-o",
        str(elf_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print("STDOUT:", res.stdout)
        print("STDERR:", res.stderr)
        raise RuntimeError(f"GCC build failed (exit {res.returncode})")

    subprocess.run([str(tc["objcopy"]), "-O", "binary", str(elf_path), str(bin_path)], check=True)
    nm_out = subprocess.check_output([str(tc["nm"]), str(elf_path)], text=True)
    syms: dict[str, int] = {}
    for line in nm_out.splitlines():
        parts = line.split()
        if len(parts) == 3:
            syms[parts[2]] = int(parts[0], 16)

    payload = bin_path.read_bytes()
    return payload, syms


def audit_diff(
    stock: bytes,
    patched: bytes,
    allowed_ranges: list[tuple[int, int, str]],
) -> list[tuple[int, bytes, bytes]]:
    """Verify every single changed byte lies within allowed_ranges or >= 0x080B6800."""
    assert len(patched) <= HARD_MAX_IMAGE_SIZE, (
        f"Patched size 0x{len(patched):X} exceeds hard limit 0x{HARD_MAX_IMAGE_SIZE:X}!"
    )
    allowed_mask = bytearray(len(stock))
    for addr, length, _desc in allowed_ranges:
        off = addr - APP_FLASH_BASE
        for k in range(length):
            allowed_mask[off + k] = 1

    diffs: list[tuple[int, bytes, bytes]] = []
    i = 0
    while i < len(stock):
        if patched[i] != stock[i]:
            start = i
            while i < len(stock) and patched[i] != stock[i]:
                if not allowed_mask[i]:
                    raise AssertionError(
                        f"UNAUTHORIZED BYTE CHANGE at 0x{APP_FLASH_BASE + i:08X}: "
                        f"stock=0x{stock[i]:02X} patched=0x{patched[i]:02X}"
                    )
                i += 1
            diffs.append((APP_FLASH_BASE + start, stock[start:i], patched[start:i]))
        else:
            i += 1
    return diffs


def build_live_firmware(*, stock_path: Path | str | None = None, verbose: bool = True) -> tuple[Path, Path]:
    tc = find_toolchain()
    stock = resolve_stock_plc_bytes(stock_path)
    payload, syms = compile_custom_payload(tc)

    required_syms = [
        "fault_to_bootloader",
        "hook_early_boot_wdt",
        "hook_superloop_tick",
        "hook_uart_5x_trampoline",
        "hook_themes_menu_finish",
        "hook_theme_create_obj",
        "hook_menu_set_theme",
        "hook_app_create",
        "wxa_live_page_class",
        "__custom_bss_start",
        "__custom_bss_end",
    ]
    for s in required_syms:
        if s not in syms:
            raise KeyError(f"Missing required symbol in ELF: {s}")

    # Verify stock bytes match expectations before patching
    for addr, (expected, desc) in EXPECTED_STOCK_BYTES.items():
        off = addr - APP_FLASH_BASE
        actual = stock[off:off + len(expected)]
        if actual != expected:
            raise AssertionError(
                f"Stock mismatch at 0x{addr:08X} ({desc}): expected {expected.hex()}, got {actual.hex()}"
            )

    # Assemble full patched image (stock padded with 0xFF up to CUSTOM_FLASH_BASE + payload)
    ext_off = CUSTOM_FLASH_BASE - APP_FLASH_BASE
    assert len(stock) <= ext_off, f"Stock ends past 0x{CUSTOM_FLASH_BASE:08X}!"
    total_len = ext_off + len(payload)
    assert total_len <= HARD_MAX_IMAGE_SIZE, f"Total size 0x{total_len:X} > 0x{HARD_MAX_IMAGE_SIZE:X}!"

    patched = bytearray(stock)
    patched.extend(b"\xFF" * (ext_off - len(stock)))
    patched.extend(payload)

    def write_patch(addr: int, data: bytes) -> None:
        o = addr - APP_FLASH_BASE
        patched[o:o + len(data)] = data

    # Thumb bit 1 sanity check on all function pointers / vectors
    f_fault = syms["fault_to_bootloader"] | 1
    f_tick = syms["hook_superloop_tick"] | 1
    assert (f_fault & 1) == 1 and (f_tick & 1) == 1

    write_patch(0x0800800C, struct.pack("<IIII", f_fault, f_fault, f_fault, f_fault))
    write_patch(0x08016DE6, encode_thumb_branch(0x08016DE6, syms["hook_early_boot_wdt"], link=True))
    write_patch(0x08047BA0, struct.pack("<I", f_tick))
    write_patch(0x08017934, encode_thumb_branch(0x08017934, syms["hook_uart_5x_trampoline"], link=False))
    write_patch(0x0803128C, bytes([5]))
    write_patch(0x080312A0, bytes([5]))
    write_patch(0x080312A4, bytes([5]))
    write_patch(0x080312F8, encode_thumb_branch(0x080312F8, syms["hook_themes_menu_finish"], link=True))
    write_patch(0x08030C4C, encode_thumb_branch(0x08030C4C, syms["hook_theme_create_obj"], link=True))
    write_patch(0x08030922, encode_thumb_branch(0x08030922, syms["hook_menu_set_theme"], link=True))
    write_patch(0x08030A94, encode_thumb_branch(0x08030A94, syms["hook_app_create"], link=True))
    write_patch(0x0802AADC, bytes.fromhex("00bf"))  # nop: preserve current_theme_id == 5
    write_patch(0x080317D6, bytes([5]))  # hardware theme button cycles 1..5 -> 1

    allowed_ranges = [(addr, len(exp), desc) for addr, (exp, desc) in EXPECTED_STOCK_BYTES.items()]
    diffs = audit_diff(stock, bytes(patched), allowed_ranges)

    # Verify Thumb bit on patched vector/pointer slots
    for vaddr in (0x0800800C, 0x08008010, 0x08008014, 0x08008018, 0x08047BA0):
        val = struct.unpack_from("<I", patched, vaddr - APP_FLASH_BASE)[0]
        assert (val & 1) == 1, f"Missing Thumb bit on pointer at 0x{vaddr:08X}: 0x{val:08X}"

    out_bin = BUILD_DIR / "qk80mk2_plc_live.bin"
    out_uf2 = BUILD_DIR / "qk80mk2_plc_live.uf2"
    out_bin.write_bytes(bytes(patched))
    uf2_bytes = pack_uf2(bytes(patched))
    unpack_and_verify_uf2(uf2_bytes, bytes(patched))
    out_uf2.write_bytes(uf2_bytes)

    if verbose:
        bss_sz = syms["__custom_bss_end"] - syms["__custom_bss_start"]
        print("=== QK80 MK2 Live Theme PLC Build & Audit Report ===")
        print(f"  Stock base image : {len(stock):,} B (0x{len(stock):X})")
        print(f"  Custom extension : {len(payload):,} B @ 0x{CUSTOM_FLASH_BASE:08X}..0x{CUSTOM_FLASH_BASE + len(payload) - 1:08X}")
        print(f"  Static .bss      : {bss_sz:,} B @ 0x{syms['__custom_bss_start']:08X}..0x{syms['__custom_bss_end']:08X}")
        print(f"  Total image size : {len(patched):,} B (0x{len(patched):X}) / limit 0x{HARD_MAX_IMAGE_SIZE:X} ({len(patched)*100/HARD_MAX_IMAGE_SIZE:.1f}%)")
        print(f"  UF2 blocks       : {len(uf2_bytes) // 512:,} ({len(uf2_bytes):,} B), round-trip OK")
        print(f"  Whitelisted diffs: {sum(len(old) for _, old, _ in diffs)} changed bytes across {len(diffs)} contiguous ranges:")
        for addr, old, new in diffs:
            print(f"    0x{addr:08X} ({len(old):2d} B): {old.hex()} -> {new.hex()}")
        print(f"  Key symbols      :")
        for s in required_syms:
            print(f"    {s:26s} = 0x{syms[s]:08X}")
        print(f"  Outputs          : {out_bin}, {out_uf2}")

    return out_bin, out_uf2


def build_smoke_1byte(*, stock_path: Path | str | None = None, verbose: bool = True) -> tuple[Path, Path]:
    """Build Phase 4 1-byte smoke-test UF2: 'Flappy Bird' -> 'Flappy Birb' @ 0x08049480."""
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    stock = resolve_stock_plc_bytes(stock_path)
    str_addr = 0x08049480
    off = str_addr - APP_FLASH_BASE
    assert stock[off:off + 11] == b"Flappy Bird", f"Unexpected string at 0x{str_addr:08X}"

    patched = bytearray(stock)
    patch_addr = str_addr + 10  # 'd' -> 'b'
    patched[off + 10] = ord("b")
    diffs = audit_diff(stock, bytes(patched), [(patch_addr, 1, "Flappy Bird -> Flappy Birb")])
    assert len(diffs) == 1 and diffs[0] == (patch_addr, b"d", b"b")

    out_bin = BUILD_DIR / "qk80mk2_plc_smoke_1byte.bin"
    out_uf2 = BUILD_DIR / "qk80mk2_plc_smoke_1byte.uf2"
    out_bin.write_bytes(bytes(patched))
    uf2_bytes = pack_uf2(bytes(patched))
    unpack_and_verify_uf2(uf2_bytes, bytes(patched))
    out_uf2.write_bytes(uf2_bytes)

    if verbose:
        print("=== QK80 MK2 1-Byte Smoke Test Build & Audit Report ===")
        print(f"  Diff   : 0x{patch_addr:08X}: 'd' (0x64) -> 'b' (0x62)")
        print(f"  Size   : {len(patched):,} B (0x{len(patched):X})")
        print(f"  UF2    : {out_uf2} ({len(uf2_bytes) // 512:,} blocks, round-trip OK)")

    return out_bin, out_uf2


def main() -> None:
    ap = argparse.ArgumentParser(description="Build & audit custom QK80 MK2 PLC UF2")
    ap.add_argument("--smoke-1byte", action="store_true", help="Build 1-byte Phase 4 smoke-test UF2")
    ap.add_argument(
        "--stock",
        type=Path,
        default=None,
        help="Path to official stock QK80 MK2 v1.1.1 PLC .uf2 or .bin (defaults to firmware/ or $QK80_STOCK_PLC)",
    )
    args = ap.parse_args()
    if args.smoke_1byte:
        build_smoke_1byte(stock_path=args.stock)
    else:
        build_live_firmware(stock_path=args.stock)


if __name__ == "__main__":
    main()

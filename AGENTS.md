# AGENTS.md — QK80 MK2 Live Display Custom Firmware

Machine-actionable specification for AI coding agents modifying, auditing, or debugging this **firmware-only** repository.

## 1. Repository Scope
- **This repository is firmware, Unicorn emulator, and Gate 1–3 verification tests only** (`firmware_src/`, `tools/build_uf2.py`, `emu/`, `tests/`, `docs/DEVELOPMENT.md`, `docs/PROTOCOL.md`, plus `live/` kept solely as the canonical protocol reference for Gate 3 tests).
- **Do NOT add plugins, GUI apps, or plugin-specific dependencies (e.g. `winrt-*`) here.** All plugins and plugin authoring guides live in the companion repository:
  - `https://github.com/Zephyr73/qk80mk2-plugins`
- License: **PolyForm Noncommercial License 1.0.0** (`Required Notice: Copyright (c) 2025-2026 Zephyr73`).
- Never commit personal absolute paths or secrets.

## 2. Non-Negotiable Hardware Safety Rules
- **Master MCU (`nRF52840`) stays 100% stock.** All changes target only the PLC `AT32F435` firmware (`v1.1.1` base).
- **Never touch:**
  - Bootloader: `0x08000000..0x08007FFF`
  - Option Bytes / USD (FAP): `0x1FFFC000`
  - Wear-leveled `eeconfig`: `0x080FE800..0x080FFFFF`
- **Hard flash image size limit:** `<= 0xF6800` (`1,009,664 B`).
- **Never commit** `*.uf2`, `*.bin`, `*.elf`, `*.hex`, `*.map`, `firmware/`, `build/`, `.venv/`, or `scratch/` — the single explicit exception is the curated release image `releases/qk80mk2_plc_live.uf2` (with `releases/SHA256SUMS.txt`), which must only be updated after passing both `tools/build_uf2.py` and the full 19-test Gate 1–3 suite.
- **Strict binary diff whitelist:** every modified byte below `0x080B6800` must remain explicitly whitelisted and verified against stock `v1.1.1` in `tools/build_uf2.py` (currently **36 bytes** across 15 ranges).
- **Keep `SIZEOF(.data) == 0`:** custom static state lives strictly in `.bss` (`0x2007A000`, zeroed by `hook_early_boot_wdt()`).
- **Preserve all 3 rescue parachutes** in `firmware_src/rescue.c`:
  1. Stackless `fault_to_bootloader()` on `HardFault`/`MemManage`/`BusFault`/`UsageFault`.
  2. 4 s Independent Watchdog (`WDT`) + 3-strike boot-loop counter (`ERTC->BPR6`).
  3. Early rescue key combo (`Esc + Backspace + Space` during the first 3 s of boot).
- **Preserve synchronous teardown:** keep `wxa_live_page_on_pause` registered at `[obj + 0x2C]` so `g_live_staging` and `g_live_canvas` free in LIFO order *before* the next theme allocates (avoids `Live → Default+ABKT` heap collision past `0x2007FCE0`).
- **Preserve strict LZO1X validation:** never invoke stock `lzo1x_decompress` (`0x0803FE2C`) without running `lzo1x_validate()` first, and always enforce the partial-rect staging budget `align4(12 + comp_len) + w*h*2 <= 114,688`.
- **Keep `UART 0x60` and stock themes `1..4` untouched.**

## 3. Key Files
- `firmware_src/linker.ld` — `live_ext` at `0x080B6800` (288 KB), `.bss` at `0x2007A000` (4 KB), `ASSERT(SIZEOF(.data) == 0)`.
- `firmware_src/stock_syms.h` — verified `v1.1.1` ROM/RAM symbols (`lv_color_make` is 24-bit BGR!).
- `firmware_src/rescue.c` — fault parachute, `WDT`, `BPR6` strike counter, rescue chord, superloop tick.
- `firmware_src/live_proto.c` — UART `0x50..0x54` hook for `type == 0x80` (`IAMT`), table CRC-16, `lzo1x_validate()`, opcodes `0x00..0x04`.
- `firmware_src/live_page.c` — `wxa_live_page_class`, pure-black big-clock screensaver (`STOCK_FONT_47` + `STOCK_FONT_16`), synchronous `on_pause`, theme menu/button hooks.
- `tools/build_uf2.py` — compiler driver, 36-byte patch auditor, UF2 packer, `--smoke-1byte` generator.
- `emu/` — Unicorn AT32F435 emulator, QSPI/LCD/WDT/ERTC stubs, tkinter viewer (`python -m emu.viewer`).
- `tests/` — Gate 1 (stock calibration), Gate 2 (Live firmware, parachutes, fuzz, theme button w/ ABKT), Gate 3 (bit-exact LZO1X + 30-min soak).
- `docs/DEVELOPMENT.md` — architecture, memory map, patch table, rescue parachutes.
- `docs/PROTOCOL.md` — canonical `IAMT` wire protocol spec.

## 4. Build, Emulate & Verify Commands
*(Shell note on Windows: PowerShell 5.1 does not support `&&` — use `;`.)*
```powershell
# Build & audit patched UF2
.venv\Scripts\python.exe tools/build_uf2.py

# Interactive emulator viewer
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin

# Targeted fast sanity check (Gate 1-3)
.venv\Scripts\python.exe -m pytest -k "uart_0x60 or fresh_boot or cdc_wire_framing" -v

# Full 19-test Gate 1-3 regression + soak suite (~9 min)
.venv\Scripts\python.exe -m pytest -v -s
```
Any firmware change under `firmware_src/` or `tools/build_uf2.py` must pass both `tools/build_uf2.py` (0 unexpected stock diffs) and the full `pytest -v -s` suite before flashing to hardware.

*(Note: on Windows with Unicorn 2.1.4, a harmless `faulthandler` trace may print during process teardown while pytest still exits `0`.)*

# QK80 MK2 — Live Display Custom Firmware

Custom **5th `"Live"` theme** firmware for the **QK80 MK2** keyboard's LCD microcontroller (Artery `AT32F435`), paired with a full Unicorn Cortex-M4 emulator and automated Gate 1–3 safety/regression test suite.

> **Firmware only — no plugins are included in this repository.** This firmware turns `"Live"` into a generic **320×172 RGB565 SRAM display receiver** over USB — like an AIO cooler screen. For ready-made plugins, the standalone Python plugin SDK/runner, and complete plugin authoring & debugging docs, visit the companion repository:
>
> **[QK80 MK2 Live Display Plugins (`qk80mk2-plugins`)](https://github.com/Zephyr73/qk80mk2-plugins)**

---

## Features

- **5th theme: `Themes → Live`** — all 4 stock themes (`Default`, `Code`, `Meow`, `Eva`), `Flappy Bird`, `Custom Animation`, 7×7 dot matrix, and official OTA updates remain untouched.
- **Hardware theme button integration** — cycles cleanly through `Default → Code → Meow → Eva → Live → Default`.
- **Zero flash wear** — live frames (`IAMT`, `type=0x80`) stream strictly into **SRAM** (`110 KB` active canvas + `112 KB` staging buffer), with **0 QSPI NAND erases/writes** and **0 `"Loading..."` overlays**.
- **Pure-black big-clock screensaver** — when no PC app is connected (or after an idle timeout), `"Live"` shows a crisp 47 px `HH:MM:SS` clock on pure `#000000` black with small muted status text at the bottom (customizable via `op=0x04`).
- **Fast on stock USB** — Master (`nRF52840`) stays **100% stock forever**. LZO1X compression + dirty-rect diffing deliver full album-art frames in **~220–560 ms** and partial UI updates in **~15–32 ms** over the existing USB CDC port (`VID 0x514B / PID 0x4D02`).
- **Defense-in-depth safety** — stackless fault-to-bootloader handler (`HardFault`/`MemManage`/`BusFault`/`UsageFault`), 4 s hardware watchdog (`WDT`), 3-strike boot-loop counter (`ERTC->BPR6`), and early rescue key combo (`Esc + Bksp + Space` during the first 3 s of boot).
- **100% reversible** — official stock `v1.1.1` (or newer) `.uf2` images flash back cleanly anytime via `cfg.qwertykeys.com`.

> [!WARNING]
> **Flash at your own risk.** Although this firmware is verified across 19 automated emulator tests and tested on real hardware with multiple rescue parachutes, the AT32F435 bootloader is protected by hardware Flash Access Protection (FAP). **Never** disable FAP via SWD (triggers an automatic 1 MB mass-erase destroying the bootloader). Always use a direct rear motherboard USB port when flashing and never unplug mid-update.

---

## Quick Install (Prebuilt Firmware)

If you just want to flash and use the `"Live"` theme without installing a compiler:

1. Grab [`releases/qk80mk2_plc_live.uf2`](releases/qk80mk2_plc_live.uf2) (checksum in [`releases/SHA256SUMS.txt`](releases/SHA256SUMS.txt)):
   ```text
   SHA-256: 92908fdcb818d0990012c6856ac9ec0befe07d2db9ec3a0915f2c233376c85c2
   ```
   Verify locally if desired (PowerShell):
   ```powershell
   Get-FileHash releases\qk80mk2_plc_live.uf2 -Algorithm SHA256
   ```
2. Flash `releases/qk80mk2_plc_live.uf2` via `cfg.qwertykeys.com` (direct rear USB port, do not unplug mid-update).
3. On the keyboard, open **Themes → Live** (or press the hardware theme-switching button until you see the big-clock screensaver).
4. Close `cfg.qwertykeys.com` (it holds the USB CDC serial port) and stream a plugin from the companion **[`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins)** repository.

### Reverting to Official Firmware
Flash the official QK80 MK2 PLC `v1.1.1` (or newer) `.uf2` via `cfg.qwertykeys.com`. Master MCU, bootloader, Option Bytes, `eeconfig`, and QSPI media are completely unaffected — even if `Live` (`theme_id = 5`) was selected when reverting, stock firmware automatically falls back to `Default`.

---

## Build From Source

### 1. Prerequisites
- **Python 3.12** and [uv](https://docs.astral.sh/uv/) (recommended) or `pip`
- **Arm GNU Embedded Toolchain** (`arm-none-eabi-gcc`, `objcopy`, `nm`, `objdump`) on `PATH` or installed in the default `C:\Program Files\Arm\GNU Toolchain...` location
  - Windows: `winget install Arm.GnuArmEmbeddedToolchain` (or MSYS2 `mingw-w64-ucrt-x86_64-arm-none-eabi-gcc`)
  - macOS: `brew install arm-none-eabi-gcc`
  - Linux: `sudo apt install gcc-arm-none-eabi`
- Your own copy of the official stock **QK80 MK2 PLC `v1.1.1`** firmware (`.uf2` or `.bin`) from Qwertykeys — unmodified stock binaries are **not** included in this repository.

### 2. Set up the environment
```powershell
git clone https://github.com/Zephyr73/qk80mk2-custom-firmware.git
cd qk80mk2-custom-firmware
uv sync --extra all
```
*(Or with plain `pip`: `python -m venv .venv` and `.venv\Scripts\pip install -e ".[all]"`.)*

### 3. Supply stock PLC `v1.1.1` & build
Drop the official `qk80mk2_plc_v1.1.1_*.uf2` (or `.bin`) into `firmware/` (gitignored), then run:
```powershell
.venv\Scripts\python.exe tools/build_uf2.py
```
You can also pass `--stock path\to\stock.uf2` or set the `QK80_STOCK_PLC` environment variable.

The builder compiles `firmware_src/`, verifies every single modified byte in stock `v1.1.1` against an explicit **36-byte whitelist**, checks the `<= 0xF6800` flash size limit (protecting the 3 × 2 KB `eeconfig` pages at `0x080FE800`), validates UF2 round-trip integrity, and outputs reproducible images matching [`releases/SHA256SUMS.txt`](releases/SHA256SUMS.txt):
- `build/qk80mk2_plc_live.bin`
- `build/qk80mk2_plc_live.uf2`

### 4. Optional 1-byte smoke test (recommended on new setups)
Build a harmless 1-byte edit (`"Flappy Bird"` → `"Flappy Birb"`):
```powershell
.venv\Scripts\python.exe tools/build_uf2.py --smoke-1byte
```
Flash `build/qk80mk2_plc_smoke_1byte.uf2` via `cfg.qwertykeys.com` → verify `"Flappy Birb"` in **Apps** → flash stock `v1.1.1` back to prove clean round-trip recovery before flashing `qk80mk2_plc_live.uf2`.

---

## Plugins & Companion Software

This repository is strictly for **building, testing, and debugging the firmware**. All plugins, the standalone streaming SDK, and plugin development docs live in the separate plugins repository:

- **[`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins)** — ready-made plugins (including the Windows SMTC Music Player and minimal starter plugin), `LivePlugin` host runner, plugin authoring guide, plugin debugging guide, and plugin-focused AI coding agent guides.
- **[docs/PROTOCOL.md](docs/PROTOCOL.md)** — canonical firmware-side `IAMT` wire protocol specification (for anyone writing a custom client in Rust, C#, TypeScript, Go, or C++).

---

## Emulator & Test Suite

Test firmware changes with **zero physical hardware risk** using the built-in Unicorn AT32F435 emulator:

```powershell
# Interactive 320×172 tkinter preview (stock v1.1.1 or custom Live firmware)
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin

# Run all 19 automated Gate 1–3 tests (stock calibration, parachutes, fuzzing, LZO1X, 30-min soak)
.venv\Scripts\python.exe -m pytest -v -s
```

Viewer shortcuts: `Enter`/`m` (Menu/Confirm), `Esc` (Back), Arrow keys (Navigate), `Space` (Flappy Bird jump), plus on-screen buttons for **Next Theme** and **Screenshot**.

---

## Documentation & AI Agent Guides

- **[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)** — Firmware memory map, all 36 whitelisted stock patch bytes, rescue parachutes, heap management, and Unicorn emulator debugging guide.
- **[docs/PROTOCOL.md](docs/PROTOCOL.md)** — Canonical `IAMT` wire protocol specification implemented by `firmware_src/live_proto.c`.
- **AI coding agent instructions** (firmware-only):
  - [AGENTS.md](AGENTS.md) — Universal firmware spec (Antigravity, Codex, Cursor, Windsurf, Amp, Jules, etc.)
  - [CLAUDE.md](CLAUDE.md) — Claude Code entrypoint
  - [.github/copilot-instructions.md](.github/copilot-instructions.md) — GitHub Copilot entrypoint

---

## Repository Layout

```text
releases/          Prebuilt qk80mk2_plc_live.uf2 ready to flash + SHA256SUMS.txt
firmware_src/      C/Thumb-2 custom PLC extension linked at 0x080B6800 (4 files + linker.ld)
tools/build_uf2.py Compiles, audits 36-byte stock patch whitelist, and packs Microsoft UF2
emu/               Unicorn AT32F435 emulator, QSPI/LCD/WDT/ERTC stubs, tkinter viewer
live/              Minimal IAMT protocol reference implementation used by Gate 3 tests
tests/             Automated Gate 1–3 regression, fuzz, and 30-min soak suites (19 tests)
docs/              DEVELOPMENT.md and PROTOCOL.md
```

---

## License & Attribution

Licensed under the **[PolyForm Noncommercial License 1.0.0](LICENSE)**.

- You **may** use, fork, modify, and redistribute this project for **noncommercial purposes** (personal projects, hobby use, research, education, open-source community tools).
- You **must** keep attribution (`Required Notice: Copyright (c) 2025-2026 Zephyr73`) and a link/copy of the license with any distributed copy or derivative.
- Commercial / for-profit use is **not** permitted without separate permission from the author.

Unmodified official QK80 MK2 stock firmware binaries are **not** included separately in this repository and remain the property of Qwertykeys. The prebuilt `releases/qk80mk2_plc_live.uf2` image is provided for convenience alongside the full build-from-source toolchain.

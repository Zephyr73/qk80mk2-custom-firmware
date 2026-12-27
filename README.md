# QK80 MK2 — Live Display Custom Firmware

Custom **5th `"Live"` theme** firmware for the **QK80 MK2** keyboard's LCD microcontroller (Artery `AT32F435`), paired with a full Unicorn Cortex-M4 emulator, automated safety/regression test suite, and a lightweight Python live-streaming SDK.

> **One flash, endless plugins.** This firmware turns the `"Live"` theme into a generic **320×172 RGB565 live display receiver** over USB — like an AIO cooler screen. Build music players, Steam game trackers, weather widgets, volume mixers, system monitors, or Tamagotchis in any language (Python, Rust, C#, Electron, Tauri, Go) without ever reflashing the keyboard again.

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

## Quick Start: Build & Flash Firmware

### 1. Prerequisites
- **Python 3.12** and [uv](https://docs.astral.sh/uv/) (recommended) or `pip`
- **Arm GNU Embedded Toolchain** (`arm-none-eabi-gcc`, `objcopy`, `nm`, `objdump`) on `PATH` or installed in the default `C:\Program Files\Arm\GNU Toolchain...` location
  - Windows: `winget install Arm.GnuArmEmbeddedToolchain` (or MSYS2 `mingw-w64-ucrt-x86_64-arm-none-eabi-gcc`)
  - macOS: `brew install arm-none-eabi-gcc`
  - Linux: `sudo apt install gcc-arm-none-eabi`
- Your own copy of the official stock **QK80 MK2 PLC `v1.1.1`** firmware (`.uf2` or `.bin`) from Qwertykeys — vendor binaries are **not** included in this repository.

### 2. Set up the environment
```powershell
git clone <your-repo-url>
cd <repo-dir>
uv sync --extra all
```
*(Or with plain `pip`: `python -m venv .venv` and `.venv\Scripts\pip install -e ".[all]"`.)*

### 3. Supply stock PLC `v1.1.1` & build
Drop the official `qk80mk2_plc_v1.1.1_*.uf2` (or `.bin`) into `firmware/` (gitignored), then run:
```powershell
.venv\Scripts\python.exe tools/build_uf2.py
```
You can also pass `--stock path\to\stock.uf2` or set the `QK80_STOCK_PLC` environment variable.

The builder compiles `firmware_src/`, verifies every single modified byte in stock `v1.1.1` against an explicit **36-byte whitelist**, checks the `<= 0xF6800` flash size limit (protecting the 3 × 2 KB `eeconfig` pages at `0x080FE800`), validates UF2 round-trip integrity, and outputs:
- `build/qk80mk2_plc_live.bin`
- `build/qk80mk2_plc_live.uf2`

### 4. Flash (recommended: 1-byte smoke test first on new setups)
1. Optional sanity check — build a harmless 1-byte edit (`"Flappy Bird"` → `"Flappy Birb"`):
   ```powershell
   .venv\Scripts\python.exe tools/build_uf2.py --smoke-1byte
   ```
   Flash `build/qk80mk2_plc_smoke_1byte.uf2` via `cfg.qwertykeys.com` → verify `"Flappy Birb"` in **Apps** → flash stock `v1.1.1` back to prove clean round-trip recovery.
2. Flash `build/qk80mk2_plc_live.uf2` via `cfg.qwertykeys.com` (direct USB port, do not unplug).
3. On the keyboard: open **Themes → Live** (or press the hardware theme-switching button until you see the big clock screensaver).
4. Close `cfg.qwertykeys.com` (it holds the USB CDC serial port) and test streaming:
   ```powershell
   .venv\Scripts\python.exe examples/hello_live.py --usb --seconds 15
   ```

### Reverting to Official Firmware
Flash the official QK80 MK2 PLC `v1.1.1` (or newer) `.uf2` via `cfg.qwertykeys.com`. Master MCU, bootloader, Option Bytes, `eeconfig`, and QSPI media are completely unaffected — even if `Live` (`theme_id = 5`) was selected when reverting, stock firmware automatically falls back to `Default`.

---

## Building Plugins (Python & Other Languages)

This repository is the **firmware + streaming SDK entrypoint**. Put your full desktop GUI, plugin host, and widgets in a separate project!

### Minimal Python example
```python
from PIL import Image, ImageDraw
from live import CDCTransport, LiveCanvas

img = Image.new("RGB", (320, 172), (10, 11, 13))
ImageDraw.Draw(img).text((24, 72), "HELLO QK80 MK2", fill=(255, 255, 255))

with CDCTransport() as transport:          # auto-detects VID 0x514B / PID 0x4D02
    with LiveCanvas(transport) as canvas:  # auto-sends op=0x02 disconnect on exit
        canvas.set_standby("App paused", timeout_s=10)
        canvas.push(img)
```

Try the included reference script (supports `--save`, `--emu`, and `--usb`):
```powershell
.venv\Scripts\python.exe examples/hello_live.py --emu --save scratch/hello.png
.venv\Scripts\python.exe examples/hello_live.py --usb --seconds 0
```

### Complete guides
- **[docs/PLUGIN_GUIDE.md](docs/PLUGIN_GUIDE.md)** — Full Python SDK reference + **language-agnostic `IAMT` wire protocol spec** (exact USB CDC `0xE0`/`0xE1`/`0xE2` framing, Master `v1.1.1` quirks, CRC-16, LZO1X grammar, opcodes `0x00..0x04`, performance tips, troubleshooting).
- **[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)** — Firmware memory map, all 36 whitelisted stock patch bytes, rescue parachutes, heap management, and Unicorn emulator debugging guide.
- **AI coding agent guides** (for building plugins or editing firmware with AI harnesses):
  - [AGENTS.md](AGENTS.md) — Universal spec (Antigravity, Codex, Cursor, Windsurf, Amp, Jules, etc.)
  - [CLAUDE.md](CLAUDE.md) — Claude Code entrypoint
  - [.github/copilot-instructions.md](.github/copilot-instructions.md) — GitHub Copilot entrypoint

---

## Emulator & Test Suite

Test firmware changes and plugins with **zero physical hardware risk** using the built-in Unicorn AT32F435 emulator:

```powershell
# Interactive 320×172 tkinter preview (stock v1.1.1 or custom Live firmware)
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin

# Run all 19 automated Gate 1–3 tests (stock calibration, parachutes, fuzzing, LZO1X, 30-min soak)
.venv\Scripts\python.exe -m pytest -v -s
```

Viewer shortcuts: `Enter`/`m` (Menu/Confirm), `Esc` (Back), Arrow keys (Navigate), `Space` (Flappy Bird jump), plus on-screen buttons for **Next Theme** and **Screenshot**.

---

## Repository Layout

```text
firmware_src/      C/Thumb-2 custom PLC extension linked at 0x080B6800 (4 files + linker.ld)
tools/build_uf2.py Compiles, audits 36-byte stock patch whitelist, and packs Microsoft UF2
live/              Pure-Python streaming SDK (LiveCanvas, LZO1X encoder, CDC/Emulator transports)
emu/               Unicorn AT32F435 emulator, QSPI/LCD/WDT/ERTC stubs, tkinter viewer
examples/          Minimal tracked reference plugin (hello_live.py)
tests/             Automated Gate 1–3 regression, fuzz, and 30-min soak suites (19 tests)
docs/              PLUGIN_GUIDE.md and DEVELOPMENT.md
```

---

## License & Attribution

Licensed under the **[PolyForm Noncommercial License 1.0.0](LICENSE)**.

- You **may** use, fork, modify, and redistribute this project for **noncommercial purposes** (personal projects, hobby use, research, education, open-source community tools).
- You **must** keep attribution (`Required Notice: Copyright (c) 2025-2026 Zephyr73`) and a link/copy of the license with any distributed copy or derivative.
- Commercial / for-profit use is **not** permitted without separate permission from the author.

Official QK80 MK2 stock firmware binaries are **not** included in this repository and remain the property of Qwertykeys.

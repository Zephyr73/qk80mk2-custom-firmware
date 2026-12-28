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
> **Flash at your own risk.** Although this firmware is verified across 21 automated emulator tests and tested on real hardware with multiple rescue parachutes, the AT32F435 bootloader is protected by hardware Flash Access Protection (FAP). **Never** disable FAP via SWD (triggers an automatic 1 MB mass-erase destroying the bootloader). Always use a direct rear motherboard USB port when flashing and never unplug mid-update.

---

## Quick Install (Prebuilt Firmware)

If you just want to flash and use the `"Live"` theme without installing a compiler:

1. Download **`qk80mk2_plc_v1.1.1-live.1.1.1.uf2`** and `SHA256SUMS.txt` from **[GitHub Releases](https://github.com/Zephyr73/qk80mk2-custom-firmware/releases/latest)** (current version **`v1.1.1-live.1.1.1`** — stock PLC `v1.1.1` + custom patch `live.1.1.1`; see [`CHANGELOG.md`](CHANGELOG.md)).
   Verify the downloaded `.uf2` against the `SHA256SUMS.txt` attached to the release (CI builds on Linux `gcc-arm-none-eabi`, so hashes from local builds with a different GCC version may differ), or inspect the embedded version tag inside any `.uf2`/`.bin`:
   ```powershell
   Get-FileHash qk80mk2_plc_v1.1.1-live.1.1.1.uf2 -Algorithm SHA256
   .venv\Scripts\python.exe tools/build_uf2.py --inspect qk80mk2_plc_v1.1.1-live.1.1.1.uf2
   ```
2. Flash `qk80mk2_plc_v1.1.1-live.1.1.1.uf2` via `cfg.qwertykeys.com` (direct rear USB port, do not unplug mid-update).
3. On the keyboard, open **Themes → Live** (or press the hardware theme-switching button until you see the big-clock screensaver).
4. Close `cfg.qwertykeys.com` (it holds the USB CDC serial port) and stream a plugin from the companion **[`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins)** repository.

### Reverting to Official Firmware
Flash the official QK80 MK2 PLC `v1.1.1` (or newer) `.uf2` via `cfg.qwertykeys.com`. Master MCU, bootloader, Option Bytes, `eeconfig`, and QSPI media are completely unaffected — even if `Live` (`theme_id = 5`) was selected when reverting, stock firmware automatically falls back to `Default`.

### Troubleshooting & Recovery
- **Plugin can't connect / port busy:** Close `cfg.qwertykeys.com` (and any other serial monitor) and make sure the keyboard is connected over **wired USB** (not 2.4 GHz or Bluetooth).
- **Screen stuck or boot-looping:** Hold **`Esc + Backspace + Space`** while plugging in the keyboard (during the first 3 s of boot) to jump straight into the vendor OTA bootloader, then re-flash stock `v1.1.1` via `cfg.qwertykeys.com`. After 3 failed boots within 2 s, the 3-strike watchdog parachute also enters the bootloader automatically.
- **Stuck on `"Waiting for PC stream..."`:** Switch the keyboard to **Themes → Live** and start a plugin from **[`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins)**.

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

The builder compiles `firmware_src/`, verifies every single modified byte in stock `v1.1.1` against an explicit **43-byte whitelist**, checks the `<= 0xF6800` flash size limit (protecting the 3 × 2 KB `eeconfig` pages at `0x080FE800`), validates UF2 round-trip integrity, and outputs reproducible images:
- `build/qk80mk2_plc_live.bin`
- `build/qk80mk2_plc_live.uf2`
- `build/qk80mk2_plc_v1.1.1-live.1.1.1.uf2`

Useful developer flags:
```powershell
.venv\Scripts\python.exe tools/build_uf2.py --compile-only   # Compile/check firmware_src/ without stock binary
.venv\Scripts\python.exe tools/build_uf2.py --release        # Stage versioned UF2 + SHA256SUMS.txt into local gitignored releases/
.venv\Scripts\python.exe tools/build_uf2.py --inspect <path> # Read embedded version tag & hashes from any .uf2/.bin
.venv\Scripts\python.exe tools/build_uf2.py --version        # Print VERSION.json metadata
```

### 4. Optional 1-byte smoke test (recommended on new setups)
Build a harmless 1-byte edit (`"Flappy Bird"` → `"Flappy Birb"`):
```powershell
.venv\Scripts\python.exe tools/build_uf2.py --smoke-1byte
```
Flash `build/qk80mk2_plc_smoke_1byte.uf2` via `cfg.qwertykeys.com` → verify `"Flappy Birb"` in **Apps** → flash stock `v1.1.1` back to prove clean round-trip recovery before flashing `qk80mk2_plc_live.uf2`.

---

## Plugins & Companion Software

This repository is strictly for **building, testing, and debugging the firmware**. All plugins, the portable native host app, the Python SDK, and plugin development docs live in the companion repositories:

- **[`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins)** — Portable native Rust app (`qk80-app.exe` + `qk80.exe` CLI with system tray), GitHub Marketplace, `qk80_sdk`, and 8 ready-made plugins (`hello`, `music`, `steam`, `weather`, `volume`, `ticker`, `pet`, `telemetry`). **All plugins should target the `"Live"` theme** (zero flash wear, zero bricking risk).
- **[`qk80mk2`](https://github.com/Zephyr73/qk80mk2)** — Stock USB CDC/HID SDK & CLI, `PROTOCOL.md`, and `FIRMWARE.md` (complete dual-MCU reverse-engineering reference).
- **[docs/PROTOCOL.md](docs/PROTOCOL.md)** — Canonical firmware-side `IAMT` wire protocol specification (for writing custom clients in Rust, C#, TypeScript, Go, or C++).
- **[docs/CUSTOM_THEMES_AND_APPS.md](docs/CUSTOM_THEMES_AND_APPS.md)** — Advanced, risk-gated guide for developers who want to create a **new on-device Theme or App** directly inside the AT32F435 PLC firmware.

---

## Emulator & Test Suite

Test firmware changes with **zero physical hardware risk** using the built-in Unicorn AT32F435 emulator:

```powershell
# Interactive 320×172 tkinter preview (stock v1.1.1 or custom Live firmware)
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin

# Run all 21 automated Gate 1–3 tests (stock calibration, parachutes, Menu preservation, versioning, fuzzing, LZO1X, 30-min soak)
.venv\Scripts\python.exe -m pytest -v -s
```

Viewer shortcuts: `Enter`/`m` (Menu/Confirm), `Esc` (Back), Arrow keys (Navigate), `Space` (Flappy Bird jump), plus on-screen buttons for **Next Theme** and **Screenshot**.

---

## Documentation & AI Agent Guides

- **[CHANGELOG.md](CHANGELOG.md)** — Dual-version scheme (`v<stock>-live.<major>.<minor>.<patch>`) and full release patch notes (`VERSION.json` is the single source of truth).
- **[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)** — Firmware memory map, all 43 whitelisted stock patch bytes, rescue parachutes, heap management, lessons learned, and Unicorn emulator debugging guide.
- **[docs/PROTOCOL.md](docs/PROTOCOL.md)** — Canonical `IAMT` wire protocol specification implemented by `firmware_src/live_proto.c`.
- **[docs/CUSTOM_THEMES_AND_APPS.md](docs/CUSTOM_THEMES_AND_APPS.md)** — Safety-gated guide for building a new custom on-device Theme or App (for advanced developers who accept hardware risk; regular plugins should always target `"Live"`).
- **[CONTRIBUTING.md](CONTRIBUTING.md)** — Safe firmware PR workflow, emulator gates, and release artifact policy.
- **AI coding agent instructions** (firmware-only):
  - [AGENTS.md](AGENTS.md) — Universal firmware spec (Antigravity, Codex, Cursor, Windsurf, Amp, Jules, etc.)
  - [CLAUDE.md](CLAUDE.md) — Claude Code entrypoint
  - [.github/copilot-instructions.md](.github/copilot-instructions.md) — GitHub Copilot entrypoint

---

## Repository Layout

```text
.github/workflows/ CI checks (compile + emulator gates) & automated GitHub Releases publishing
VERSION.json       Single source of truth for source stock version + custom patch version
CHANGELOG.md       Versioning scheme & patch notes
firmware_src/      C/Thumb-2 custom PLC extension linked at 0x080B6800 (4 files + linker.ld)
tools/build_uf2.py Compiles, audits 43-byte stock patch whitelist, inspects version tags, stages releases/, and packs UF2
emu/               Unicorn AT32F435 emulator, QSPI/LCD/WDT/ERTC stubs, tkinter viewer
live/              Minimal IAMT protocol reference implementation used by Gate 3 tests
tests/             Automated Gate 1–3 regression, fuzz, and 30-min soak suites (21 tests)
docs/              DEVELOPMENT.md, PROTOCOL.md, and CUSTOM_THEMES_AND_APPS.md
```

---

## License & Attribution

Licensed under the **[MIT License](LICENSE)** (`Copyright (c) 2025-2026 Zephyr73`).

- You are free to use, fork, modify, distribute, and build on this project for any purpose (personal or commercial), provided you keep the copyright and license notice for attribution.
- **Third-Party Notice:** **Zero firmware binaries are committed to git** — neither unmodified official QK80 MK2 stock firmware binaries (Master `nRF52840` and PLC `AT32F435`, which remain the property of Qwertykeys) nor prebuilt custom images are stored in the repository tree. Official patched UF2 images are built and verified by CI/CD and published exclusively on **[GitHub Releases](https://github.com/Zephyr73/qk80mk2-custom-firmware/releases)** alongside the full build-from-source toolchain (local builds require supplying your own copy of stock PLC firmware `v1.1.1`).

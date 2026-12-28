# Contributing to `qk80mk2-custom-firmware`

This repository contains the **AT32F435 PLC `"Live"` custom firmware**, its **Unicorn Cortex-M4 emulator**, and the **Gate 1–3 regression/fuzz/soak test suite**.

## Companion Repositories (Keep Scope Clean)

| Repository | Scope |
|---|---|
| **`qk80mk2-custom-firmware`** *(this repo)* | `firmware_src/`, `tools/build_uf2.py`, `emu/`, `tests/`, `docs/DEVELOPMENT.md`, `docs/PROTOCOL.md`, `docs/CUSTOM_THEMES_AND_APPS.md` |
| **[`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins)** | Portable native Rust app (`qk80-app`/`qk80`), `qk80_sdk`, Marketplace, and **all plugins** (targeting `"Live"`) |
| **[`qk80mk2`](https://github.com/Zephyr73/qk80mk2)** | Stock USB CDC/HID SDK & CLI, `PROTOCOL.md`, and `FIRMWARE.md` |

- **Do NOT add plugins, GUI apps, or `winrt-*` dependencies here.**
- **Do NOT commit vendor or generated `.uf2`/`.bin`/`.elf`/`.hex`/`.map` artifacts, `firmware/`, `build/`, `releases/`, `scratch/`, secrets, or personal absolute paths.** Official release binaries are built and published strictly via GitHub Actions to the **GitHub Releases** sidebar.

---

## 1. Development Setup

1. Install **Arm GNU Embedded Toolchain** (`arm-none-eabi-gcc`, `objcopy`, `nm`, `objdump`).
2. Install Python 3.12 + dependencies:
   ```powershell
   git clone https://github.com/Zephyr73/qk80mk2-custom-firmware.git
   cd qk80mk2-custom-firmware
   uv sync --extra all
   ```
3. Place your own copy of official stock **QK80 MK2 PLC `v1.1.1`** (`.uf2` or `.bin`) into `firmware/` (gitignored), or set `$env:QK80_STOCK_PLC`.

---

## 2. Building & Testing Safely

```powershell
# Compile firmware_src/, verify 43-byte stock patch whitelist, and pack UF2
.venv\Scripts\python.exe tools/build_uf2.py

# Print firmware version, stage local gitignored releases/, or inspect any .uf2/.bin
.venv\Scripts\python.exe tools/build_uf2.py --version
.venv\Scripts\python.exe tools/build_uf2.py --compile-only
.venv\Scripts\python.exe tools/build_uf2.py --release
.venv\Scripts\python.exe tools/build_uf2.py --inspect releases/qk80mk2_plc_v1.1.1-live.1.1.1.uf2

# Interactive 320x172 Unicorn preview
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin

# Fast targeted Gate 1-3 check
.venv\Scripts\python.exe -m pytest -k "uart_0x60 or fresh_boot or cdc_wire_framing" -v

# Full 21-test Gate 1-3 regression, fuzz & 30-min soak suite (~11 min)
.venv\Scripts\python.exe -m pytest -v -s
```

*(Note: on Windows with Unicorn 2.1.4, a harmless `faulthandler` trace may print on exit while pytest still exits `0`.)*

If you are experimenting with a **new on-device Theme or App**, read **[docs/CUSTOM_THEMES_AND_APPS.md](docs/CUSTOM_THEMES_AND_APPS.md)** first and understand the hardware risks. For regular user-facing features, build a plugin targeting `"Live"` in [`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins) instead.

---

## 3. CI/CD & Cutting a GitHub Release

- **Git history stays 100% binary-free:** `releases/` is gitignored so local developer builds (`tools/build_uf2.py --release`) land in `releases/` without polluting git.
- **CI (`.github/workflows/ci.yml`):** runs on every PR and push to `master` — installs `arm-none-eabi-gcc`, validates `VERSION.json` + `CHANGELOG.md`, runs `--compile-only` and protocol framing tests, and (when `STOCK_PLC_V111_URL` is available) builds the patched UF2 and runs fast Gate 1–3 emulator tests (`-k "not soak_30min"`).
- **Required GitHub Actions secret (maintainer setup):**
  - `STOCK_PLC_V111_URL` — direct download URL for the official QK80 MK2 PLC `v1.1.1` `.bin` or `.uf2` (verified against the exact SHA-256 in `VERSION.json`).
  - `STOCK_PLC_AUTH_HEADER` *(optional)* — HTTP auth header (e.g. `Authorization: token ...`) if the URL requires authentication.
- **Cutting a release (automated on `master` push — no manual `git tag` needed):**
  1. Run `.venv\Scripts\python.exe tools/build_uf2.py --bump <patch|minor|major>` (updates `VERSION.json` and `pyproject.toml` together) and add the matching `## [<full_version>] - YYYY-MM-DD` section to `CHANGELOG.md`.
  2. Verify locally: `tools/build_uf2.py --release`, full 21-test `pytest -v -s`, physical hardware test, and clean revert to stock `v1.1.1`.
  3. Commit and push to `master`. Because `VERSION.json` changed, `.github/workflows/release.yml` triggers automatically, builds & audits the UF2, runs **all 21 Gate 1–3 tests (including the 30-min soak)**, extracts patch notes from `CHANGELOG.md`, creates the `<full_version>` tag, and publishes `qk80mk2_plc_v*.uf2` + `SHA256SUMS.txt` to **GitHub Releases**.
  4. Docs/CI/test-only commits leave `VERSION.json` untouched so only `ci.yml` runs.

---

## 4. Safe-Merge PR Checklist

- [ ] Changes stay strictly within firmware / emulator / test / doc scope
- [ ] Master (`nRF52840`) remains 100% stock; bootloader (`0x08000000..0x08007FFF`), Option Bytes (`0x1FFFC000`), and `eeconfig` (`0x080FE800..0x080FFFFF`) untouched
- [ ] Any new byte modified below `0x080B6800` is explicitly added to `EXPECTED_STOCK_BYTES` in `tools/build_uf2.py` with justification
- [ ] `SIZEOF(.data) == 0`, total image `<= 0xF6800`, synchronous `[obj + 0x2C]` `on_pause`, `lzo1x_validate()`, and all 3 rescue parachutes preserved
- [ ] `tools/build_uf2.py` and full Gate 1–3 `pytest -v -s` pass (with new tests covering any changed behavior)
- [ ] No personal absolute paths, secrets, or uncommitted build/stock binaries included
- [ ] Compatible with the **[MIT License](LICENSE)** (`Copyright (c) 2025-2026 Zephyr73`)

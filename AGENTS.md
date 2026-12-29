# AGENTS.md — QK80 MK2 Live Display Custom Firmware

Machine-actionable specification for AI coding agents modifying, auditing, or debugging this **firmware-only** repository.

## 1. Repository Scope
- **This repository is firmware, Unicorn emulator, and Gate 1–3 verification tests only** (`firmware_src/`, `tools/build_uf2.py`, `emu/`, `tests/`, `docs/DEVELOPMENT.md`, `docs/PROTOCOL.md`, `docs/CUSTOM_THEMES_AND_APPS.md`, plus `live/` kept solely as the canonical protocol reference for Gate 3 tests).
- **Do NOT add plugins, GUI apps, or plugin-specific dependencies (e.g. `winrt-*`) here.** **All plugins must target the `"Live"` theme** in the companion repository:
  - `https://github.com/Zephyr73/qk80mk2-plugins` — portable native app, `qk80_sdk`, Marketplace, and plugins.
  - `https://github.com/Zephyr73/qk80mk2` — stock USB SDK, `PROTOCOL.md`, and complete dual-MCU `FIRMWARE.md`.
- For advanced developers willing to risk modifying firmware directly (custom on-device Theme or App), follow `docs/CUSTOM_THEMES_AND_APPS.md`.
- License: **MIT License** (`Copyright (c) 2025-2026 Zephyr73`).
- Never commit personal absolute paths or secrets.

## 2. Non-Negotiable Hardware Safety Rules
- **Master MCU (`nRF52840`) stays 100% stock.** All changes target only the PLC `AT32F435` firmware (`v1.1.1` base).
- **Never touch:**
  - Bootloader: `0x08000000..0x08007FFF`
  - Option Bytes / USD (FAP): `0x1FFFC000`
  - Wear-leveled `eeconfig`: `0x080FE800..0x080FFFFF`
- **Hard flash image size limit:** `<= 0xF6800` (`1,009,664 B`).
- **Never commit** `*.uf2`, `*.bin`, `*.elf`, `*.hex`, `*.map`, `firmware/`, `build/`, `releases/`, `.venv/`, or `scratch/`. Local developer release artifacts go in gitignored `releases/` (`tools/build_uf2.py --release`); official release binaries are built, verified (all 21 Gate 1–3 tests), and published exclusively to GitHub Releases via `.github/workflows/release.yml`.
- **Strict binary diff whitelist:** every modified byte below `0x080B6800` must remain explicitly whitelisted and verified against stock `v1.1.1` in `tools/build_uf2.py` (currently **44 bytes** across 17 ranges).
- **Keep `SIZEOF(.data) == 0`:** custom static state lives strictly in `.bss` (`0x2007A000`, zeroed by `hook_early_boot_wdt()`).
- **Preserve all 3 rescue parachutes** in `firmware_src/rescue.c`:
  1. Stackless `fault_to_bootloader()` on `HardFault`/`MemManage`/`BusFault`/`UsageFault`.
  2. 4 s Independent Watchdog (`WDT`, fed at **4 Hz / `>= 250 ms`**) + 3-strike boot-loop counter (`ERTC->BPR6`).
  3. Early rescue key combo (`Esc + Backspace + Space` during the first 3 s of boot).
- **Preserve synchronous teardown:** keep `wxa_live_page_on_pause` registered at `[obj + 0x2C]` so `g_live_staging` and `g_live_canvas` free in LIFO order *before* the next theme allocates (avoids `Live → Default+ABKT` heap collision past `0x2007FCE0`).
- **Preserve strict LZO1X validation:** never invoke stock `lzo1x_decompress` (`0x0803FE2C`) without running `lzo1x_validate()` first, and always enforce the partial-rect staging budget `align4(12 + comp_len) + w*h*2 <= 114,688`.
- **Keep `UART 0x60`, stock `7×7` dot matrix (`0x57..0x59` when `rows != 49 || fps != 0x80`), and stock themes `1..4` untouched.**

## 3. Key Files
- `firmware_src/linker.ld` — `live_ext` at `0x080B6800` (288 KB), `.bss` at `0x2007A000` (4 KB), `ASSERT(SIZEOF(.data) == 0)`.
- `firmware_src/stock_syms.h` — verified `v1.1.1` ROM/RAM symbols (`lv_color_make` is 24-bit BGR!).
- `firmware_src/rescue.c` — fault parachute, `WDT`, `BPR6` strike counter, rescue chord, superloop tick.
- `firmware_src/live_proto.c` — UART `0x50..0x54` (`type == 0x80`) + non-blocking `0x57..0x59` (`rows == 49 && fps == 0x80`) hook for `IAMT`, table CRC-16, `lzo1x_validate()`, partial-rect `lv_obj_invalidate_area()` (`0x0801BECC`), opcodes `0x00..0x04`.
- `firmware_src/live_page.c` — `wxa_live_page_class`, pure-black big-clock screensaver (`STOCK_FONT_47` + `STOCK_FONT_16`, neutral monochrome greyscale), monochrome greyscale menu palette hook at `0x0802A9EC`, synchronous `on_pause`, theme menu/button hooks.
- `tools/build_uf2.py` — compiler driver, 44-byte patch auditor, UF2 packer, `--smoke-1byte` generator.
- `emu/` — Unicorn AT32F435 emulator, QSPI/LCD/WDT/ERTC stubs, tkinter viewer (`python -m emu.viewer`).
- `tests/` — Gate 1 (stock calibration), Gate 2 (Live firmware, parachutes, fuzz, theme button w/ ABKT), Gate 3 (bit-exact LZO1X + 30-min soak).
- `docs/DEVELOPMENT.md` — architecture, memory map, patch table, rescue parachutes, lessons learned.
- `docs/PROTOCOL.md` — canonical `IAMT` wire protocol spec.
- `docs/CUSTOM_THEMES_AND_APPS.md` — risk-gated, address-verified guide for adding a custom on-device Theme or App.
- `CONTRIBUTING.md` — safe PR workflow, emulator gates, and release artifact policy.

## 4. Lessons Learned: What Works & What Doesn't
- **BGR vs RGB565:** `lv_color_make(r,g,b)` is **24-bit BGR** (`{b,g,r}`) for LVGL styles/rects, while framebuffer `0x20002940` is **16-bit LE RGB565**.
- **Deferred delete trap:** `0x0801BCD8` is `lv_obj_del_async()`; freeing 224 KB in `dtor` collides with `Default+ABKT` heap up to `0x2007FCE0`. Keep synchronous `wxa_live_page_on_pause` at `[obj + 0x2C]` and check `target[0x30] == 0` in `event_cb`.
- **Master `v1.1.1` quirks:** For legacy `0xE0`/`0xE1`, send `outer_w=320, outer_h=173` (avoids hardware `udiv` reset) and isolate the 20-byte outer header in the first `0xE1` packet (`off=0, len=20`). Better yet, use non-blocking `0xC0`/`0xC1` (`frames in 1..127, fps=0x80, rows=49, cols in 1..255`), which never sets Master RAM `0x2000D4A5` so `Fn+` shortcuts and `UART 0x2A` keys never lock up while streaming.
- **Unchecked `lzo1x_decompress` (`0x0803FE2C`):** Always run `lzo1x_validate()` first (exact `0x11 0x00 0x00` EOF + bounds check) and enforce `align4(12 + comp_len) + w*h*2 <= 114,688` for partial rects.
- **Custom app boot-loop hazard:** Stock `0x080309BC` saves `BIRD`/`ANIM` index in `eeconfig` bits `[8:5]` (`0x080309FA`) for auto-relaunch at boot (`0x0803126A`); leave bits `[8:5]` at `0` for custom apps.
- **FAP lock:** Never disable AT32F435 FAP via SWD (mass-erases all 1 MB including bootloader).
- **Keep `WDT_CMD = 0xAAAA` time-throttled:** Writing `WDT_CMD` (`0x40003000`) every superloop pass triggers AT32F435 `APB1`→`LICK` (~40 kHz) sync stalls that lag menus/keys on hardware (invisible in Unicorn). Always throttle by elapsed ms (`>= 250 ms` / 4 Hz, immediate feed on first pass), never by a pass-count divider (fails redraw-heavy steps in the 30-min soak test).
- **Emulator notes:** `USART3` RX ring has only 3 usable slots (`mod 4`); `eeconfig` flushes after a 4 s debounce; Unicorn 2.1.4 on Windows prints a harmless `faulthandler` trace on teardown.

## 5. Build, Emulate & Verify Commands
*(Shell note on Windows: PowerShell 5.1 does not support `&&` — use `;`.)*
```powershell
# Build & audit patched UF2
.venv\Scripts\python.exe tools/build_uf2.py

# Interactive emulator viewer
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin

# Targeted fast sanity check (Gate 1-3)
.venv\Scripts\python.exe -m pytest -k "uart_0x60 or fresh_boot or cdc_wire_framing" -v

# Full 21-test Gate 1-3 regression + soak suite (~11 min)
.venv\Scripts\python.exe -m pytest -v -s
```
Any firmware change under `firmware_src/` or `tools/build_uf2.py` must pass both `tools/build_uf2.py` (0 unexpected stock diffs) and the full `pytest -v -s` suite before flashing to hardware.

*(Note: on Windows with Unicorn 2.1.4, a harmless `faulthandler` trace may print during process teardown while pytest still exits `0`.)*

## 6. Automated Versioning & Release Policy (AI Harness Contract)
The AI agent manages dual versioning (`v<stock>-live.<major>.<minor>.<patch>`) and changelog entries automatically — **do NOT ask the user to manually create or push git tags.**

- **Always check current version first:** `.venv\Scripts\python.exe tools/build_uf2.py --version` (reads `VERSION.json`).
- **When committing/pushing changes that modify the built firmware** (`firmware_src/`, patch table/linker/UF2 logic in `tools/build_uf2.py`, or rebasing onto a new stock PLC version):
  1. Choose the SemVer bump on `patch_version`:
     - `patch` — bugfix, safety tightening, or internal cleanup
     - `minor` — backward-compatible new firmware feature or behavior change
     - `major` — breaking change to the `IAMT` wire protocol or host contract
  2. Run `.venv\Scripts\python.exe tools/build_uf2.py --bump <patch|minor|major>` (updates `VERSION.json` and `pyproject.toml` in lockstep).
  3. Add a matching `## [<full_version>] - YYYY-MM-DD` section at the top of `CHANGELOG.md` (Added / Changed / Fixed / Technical Details / Verification) and verify extraction with `tools/build_uf2.py --release-notes`.
  4. Verify locally with `tools/build_uf2.py --release` and `pytest -v -s` (all 21 Gate 1–3 tests).
  5. Commit and push to `origin master`. Pushing the bumped `VERSION.json` to `master` automatically triggers `.github/workflows/release.yml`, which downloads stock `v1.1.1`, builds & audits the UF2, runs all 21 Gate 1–3 tests, creates the matching git tag, and publishes the GitHub Release with `CHANGELOG.md` notes + `SHA256SUMS.txt`.
- **When committing docs-only, CI-only, or emulator/test-only changes** that do **not** change the built firmware binary: do **NOT** bump `VERSION.json` (only `ci.yml` will run; no spurious firmware release is created).

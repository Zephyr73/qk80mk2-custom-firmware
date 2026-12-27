# GitHub Copilot Instructions — QK80 MK2 Live Display Firmware

Follow **[AGENTS.md](../AGENTS.md)** as the primary specification.

## Essential Rules
- This repository is **firmware-only** (`firmware_src/`, `tools/build_uf2.py`, `emu/`, `tests/`, `docs/DEVELOPMENT.md`, `docs/PROTOCOL.md`, `docs/CUSTOM_THEMES_AND_APPS.md`, plus `live/` solely for Gate 3 protocol tests). Do **not** add plugins or GUI apps here — all plugins target `"Live"` in [`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins). Stock SDK & `FIRMWARE.md` live in [`qk80mk2`](https://github.com/Zephyr73/qk80mk2).
- Master (`nRF52840`) stays 100% stock. Max PLC image size is `0xF6800` (`1,009,664 B`).
- Never write bootloader (`0x08000000..0x08007FFF`), Option Bytes (`0x1FFFC000`), or `eeconfig` (`0x080FE800..0x080FFFFF`).
- Never commit `*.uf2`, `*.bin`, `*.elf`, `*.hex`, `*.map`, `firmware/`, `build/`, `releases/`, or `scratch/`. Official release UF2s and `SHA256SUMS.txt` are built, verified across all 21 Gate 1–3 tests, and published exclusively to GitHub Releases via `.github/workflows/release.yml`.
- Keep `SIZEOF(.data) == 0`, keep `wxa_live_page_on_pause` synchronous (`[obj + 0x2C]`), keep `lzo1x_validate()` before stock `0x0803FE2C`, keep `lv_color_make` BGR, and preserve all 3 rescue parachutes.
- Wire protocol invariants live in [`docs/PROTOCOL.md`](../docs/PROTOCOL.md); advanced custom Theme/App guide lives in [`docs/CUSTOM_THEMES_AND_APPS.md`](../docs/CUSTOM_THEMES_AND_APPS.md).
- **Automated versioning & releases:** For firmware changes (`firmware_src/` or patch logic), run `tools/build_uf2.py --bump <patch|minor|major>`, update `CHANGELOG.md`, verify, and push to `master` — `.github/workflows/release.yml` auto-tags and publishes to GitHub Releases whenever `VERSION.json` bumps (skip bumping for docs/CI/test-only commits).
- License: **MIT License** (`Copyright (c) 2025-2026 Zephyr73`).
- Verify firmware changes with `.venv\Scripts\python.exe tools/build_uf2.py` and `.venv\Scripts\python.exe -m pytest -v -s`.

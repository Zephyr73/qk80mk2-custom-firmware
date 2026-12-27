# CLAUDE.md

See **[AGENTS.md](AGENTS.md)** for the full machine-actionable specification for this **firmware-only** repository.

## Quick Pointers
- **Modifying / debugging firmware:** Read [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md). Keep Master (`nRF52840`) 100% stock, respect `<= 0xF6800` PLC size limit, never touch bootloader (`0x08000000..0x08007FFF`), Option Bytes (`0x1FFFC000`), or `eeconfig` (`0x080FE800..0x080FFFFF`), keep `SIZEOF(.data) == 0`, preserve synchronous `wxa_live_page_on_pause` (`[obj + 0x2C]`), and preserve all 3 rescue parachutes.
- **`IAMT` wire protocol spec:** Read [`docs/PROTOCOL.md`](docs/PROTOCOL.md).
- **Custom on-device Themes / Apps (high risk):** Read [`docs/CUSTOM_THEMES_AND_APPS.md`](docs/CUSTOM_THEMES_AND_APPS.md).
- **Plugins / host software:** Do **not** add plugins here. **All plugins target `"Live"`** in [`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins). Stock USB SDK & `FIRMWARE.md` live in [`qk80mk2`](https://github.com/Zephyr73/qk80mk2).
- **Automated versioning & releases:** When pushing firmware changes (`firmware_src/` or patch logic), bump version via `tools/build_uf2.py --bump <patch|minor|major>`, add the matching `## [<full_version>]` section in `CHANGELOG.md`, verify, and push to `master` — `.github/workflows/release.yml` automatically tags and publishes the GitHub Release when `VERSION.json` changes (no manual `git tag` needed). Do **not** bump `VERSION.json` for docs/CI/test-only commits.
- **License:** MIT (`Copyright (c) 2025-2026 Zephyr73`). **Contributing:** [`CONTRIBUTING.md`](CONTRIBUTING.md).

## Key Commands
```powershell
.venv\Scripts\python.exe tools/build_uf2.py
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin
.venv\Scripts\python.exe -m pytest -v -s
```
*(Shell note on Windows: PowerShell 5.1 does not support `&&`.)*

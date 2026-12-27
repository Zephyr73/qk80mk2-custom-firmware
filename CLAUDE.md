# CLAUDE.md

See **[AGENTS.md](AGENTS.md)** for the full machine-actionable specification for this **firmware-only** repository.

## Quick Pointers
- **Modifying / debugging firmware:** Read [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md). Keep Master (`nRF52840`) 100% stock, respect `<= 0xF6800` PLC size limit, never touch bootloader (`0x08000000..0x08007FFF`), Option Bytes (`0x1FFFC000`), or `eeconfig` (`0x080FE800..0x080FFFFF`), keep `SIZEOF(.data) == 0`, preserve synchronous `wxa_live_page_on_pause` (`[obj + 0x2C]`), and preserve all 3 rescue parachutes.
- **`IAMT` wire protocol spec:** Read [`docs/PROTOCOL.md`](docs/PROTOCOL.md).
- **Plugins / host software:** Do **not** add plugins here. Use the companion repo [`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins).

## Key Commands
```powershell
.venv\Scripts\python.exe tools/build_uf2.py
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin
.venv\Scripts\python.exe -m pytest -v -s
```
*(Shell note on Windows: PowerShell 5.1 does not support `&&`.)*

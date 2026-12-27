# CLAUDE.md

See **[AGENTS.md](AGENTS.md)** for the full machine-actionable specification covering both plugin development and firmware modification.

## Quick Pointers
- **Building a plugin / host app:** Read [`docs/PLUGIN_GUIDE.md`](docs/PLUGIN_GUIDE.md) and copy [`examples/hello_live.py`](examples/hello_live.py) or import [`live/`](live/__init__.py) (`LiveCanvas`, `CDCTransport`, `EmulatorTransport`). Never change `outer_w=320, outer_h=173` (Master `v1.1.1` divides by `w*h*2`) and always isolate the 20-byte outer header in the first `0xE1` packet.
- **Modifying / debugging firmware:** Read [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md). Keep Master stock, respect `<= 0xF6800` PLC size limit, never modify bootloader (`0x08000000..0x08007FFF`), Option Bytes (`0x1FFFC000`), or `eeconfig` (`0x080FE800..0x080FFFFF`), and preserve synchronous `wxa_live_page_on_pause` + all 3 rescue parachutes.

## Key Commands
```powershell
.venv\Scripts\python.exe tools/build_uf2.py
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin
.venv\Scripts\python.exe -m pytest -v -s
```
*(Shell note on Windows: PowerShell 5.1 does not support `&&`.)*

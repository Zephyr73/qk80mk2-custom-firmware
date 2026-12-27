# GitHub Copilot Instructions — QK80 MK2 Live Display Firmware

Follow **[AGENTS.md](../AGENTS.md)** as the primary specification.

## Essential Rules
- This repository is **firmware-only** (`firmware_src/`, `tools/build_uf2.py`, `emu/`, `tests/`, `docs/DEVELOPMENT.md`, `docs/PROTOCOL.md`, plus `live/` solely for Gate 3 protocol tests). Do **not** add plugins or GUI apps here — those live in [`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins).
- Master (`nRF52840`) stays 100% stock. Max PLC image size is `0xF6800` (`1,009,664 B`).
- Never write bootloader (`0x08000000..0x08007FFF`), Option Bytes (`0x1FFFC000`), or `eeconfig` (`0x080FE800..0x080FFFFF`).
- Never commit `*.uf2`, `*.bin`, `*.elf`, `*.hex`, `*.map`, `firmware/`, `build/`, or `scratch/` (the only curated exception is `releases/qk80mk2_plc_live.uf2` + `releases/SHA256SUMS.txt`, updated only after passing `tools/build_uf2.py` and the full 19-test Gate 1–3 suite).
- Keep `SIZEOF(.data) == 0`, keep `wxa_live_page_on_pause` synchronous (`[obj + 0x2C]`), keep `lzo1x_validate()` before stock `0x0803FE2C`, and preserve all 3 rescue parachutes.
- Wire protocol invariants live in [`docs/PROTOCOL.md`](../docs/PROTOCOL.md).
- Verify firmware changes with `.venv\Scripts\python.exe tools/build_uf2.py` and `.venv\Scripts\python.exe -m pytest -v -s`.

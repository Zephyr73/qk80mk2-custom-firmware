# GitHub Copilot Instructions — QK80 MK2 Live Display Firmware

Follow **[AGENTS.md](../AGENTS.md)** as the primary specification.

## Essential Rules
- **For plugins / host apps** (details in [`docs/PLUGIN_GUIDE.md`](../docs/PLUGIN_GUIDE.md), example in [`examples/hello_live.py`](../examples/hello_live.py)):
  - Target USB CDC `VID 0x514B / PID 0x4D02` (`115200 8N1`, 64-byte zero-padded packets).
  - Outer 20-byte `IAMT` header: `magic="IAMT"`, `hdr[4:6]=20`, `hdr[6:8]=20`, `outer_w=320`, `outer_h=173` (**never 0** — Master divides by `w*h*2`), `hdr[16:18]=hdr_u16`, `hdr[18:20]=0`.
  - Send the first `0xE1` packet as **header-only** (`off=0, len=20`), then `inner` from `off=20` in `<= 56`-byte chunks (`BE32` offset).
  - Inner 12-byte header: `<HHHHBBH` (`x, y, w, h, op, seq, crc16`), CRC-16/CCITT-FALSE over `[0..9] + payload`.
  - Opcodes: `0x00` raw RGB565 LE, `0x01` strict LZO1X (exact `0x11 0x00 0x00` EOF), `0x02` disconnect, `0x03` heartbeat, `0x04` standby config.
  - Staging buffer is `114,688 B`: for partial `op=0x01` rects (`w < 320`), enforce `align4(12 + comp_len) + w*h*2 <= 114,688`.
- **For firmware changes** (details in [`docs/DEVELOPMENT.md`](../docs/DEVELOPMENT.md)):
  - Master (`nRF52840`) stays 100% stock. Max PLC image size is `0xF6800` (`1,009,664 B`).
  - Never write bootloader (`0x08000000..0x08007FFF`), Option Bytes (`0x1FFFC000`), or `eeconfig` (`0x080FE800..0x080FFFFF`).
  - Never commit `*.uf2`, `*.bin`, `*.elf`, `*.hex`, `*.map`, `firmware/`, `build/`, or `scratch/`.
  - Keep `wxa_live_page_on_pause` synchronous (`[obj + 0x2C]`) and preserve all 3 rescue parachutes.
  - Verify with `.venv\Scripts\python.exe tools/build_uf2.py` and `.venv\Scripts\python.exe -m pytest -v -s`.

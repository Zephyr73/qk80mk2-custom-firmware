# AGENTS.md — AI Coding Agent Instructions

This repository contains the **QK80 MK2 `"Live"` theme custom PLC firmware** (`AT32F435`), Unicorn emulator, and Python streaming SDK (`live/`).

Read only the section matching your task.

---

## A. Building Plugins or Host Apps (Most Common)

You do **not** need to modify or reflash the firmware. The `"Live"` theme is a generic 320×172 RGB565 framebuffer server over USB CDC.

### Canonical references
- Full SDK & language-agnostic wire spec: [`docs/PLUGIN_GUIDE.md`](docs/PLUGIN_GUIDE.md)
- Working minimal example: [`examples/hello_live.py`](examples/hello_live.py)
- Python SDK package: [`live/`](live/__init__.py) (`LiveCanvas`, `CDCTransport`, `EmulatorTransport`, `lzo1x_compress`)

### Non-negotiable protocol invariants (do NOT violate)
1. **Target device:** `VID 0x514B`, `PID 0x4D02`, USB CDC serial (`115200 8N1`, 64-byte zero-padded packets). Close `cfg.qwertykeys.com` before opening the port.
2. **Outer 20-byte `IAMT` header (`<4sHHIHHHH`):**
   - `magic = b"IAMT"`, `hdr[4:6] = 20`, `hdr[6:8] = 20`, `total_size = 20 + len(inner)`
   - **`outer_w = 320`, `outer_h = 173` — NEVER `0`** (stock Master `v1.1.1` executes `udiv` by `w * h * 2`).
   - `hdr[16:18] = comp_len` (for `op=0x01`) or `len(payload)` (for `op=0x04`), else `0`.
   - `hdr[18:20] = 0`.
3. **CRITICAL `0xE1` quirk:** Always send the **first `0xE1` packet** with **only the 20-byte outer header** (`off=0, len=20`), then send `inner` starting at `off=20` in chunks `<= 56` bytes (`offset` is **BE32**). Respect `resp[22]` flow-control echo and send `0xE2` on abort.
4. **Inner 12-byte header (`<HHHHBBH`):** `(x, y, w, h, op, seq, crc16)` — CRC-16/CCITT-FALSE (poly `0x1021`, init `0xFFFF`, check `"123456789" -> 0x29B1`) over bytes `[0..9] + payload`.
5. **Opcodes:** `0x00` raw RGB565 LE, `0x01` strict LZO1X (must end with exact `0x11 0x00 0x00` and exact `w*h*2` output), `0x02` disconnect (shows big-clock screensaver), `0x03` heartbeat, `0x04` standby config (`u16_le timeout_s` `1..3600` + ASCII `<= 62 B`).
6. **Staging buffer limit:** `114,688 B` (`112 KB`). For partial `op=0x01` rects (`w < 320`), enforce `align4(12 + comp_len) + w*h*2 <= 114,688` (otherwise widen to `x=0, w=320` or use `op=0x00`).
7. **Pixel format:** 320×172 row-major little-endian RGB565 with truncation (`r>>3`, `g>>2`, `b>>3`).
8. **Hygiene:** Diff dirty rects, send `op=0x03` every `~4 s` when idle/paused (default timeout is `10 s`), send `op=0x02` on exit, cap animation at `4–15 FPS` so Master typing latency stays unaffected.
9. **Test with zero hardware first** via `EmulatorTransport(emu)` before opening USB.

### Python plugin boilerplate
```python
from live import CDCTransport, LiveCanvas

with CDCTransport() as transport:
    with LiveCanvas(transport) as canvas:
        canvas.set_standby("Plugin paused", timeout_s=10)
        canvas.push(pil_image_320x172)
```

---

## B. Modifying or Debugging Firmware

Read [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) first.

### Hard safety rules (NEVER violate)
1. **Master MCU (`nRF52840`) stays 100% stock.** Never generate or flash Master patches.
2. **Never write `0x08000000..0x08007FFF` (bootloader), `0x1FFFC000` (Option Bytes/FAP), or `0x080FE800..0x080FFFFF` (`eeconfig`).** Never recommend disabling FAP via SWD (triggers automatic 1 MB mass-erase destroying the bootloader).
3. **Hard PLC image size limit:** `<= 0xF6800` (`1,009,664 B`).
4. **Never commit vendor or generated binaries** (`*.uf2`, `*.bin`, `*.elf`, `*.hex`, `*.map`, `firmware/`, `build/`, `scratch/`, `local_plugins/`).
5. **Preserve all 3 rescue parachutes** (`fault_to_bootloader` vectors 3..6, 4 s `WDT` + 3-strike `BPR6`, `Esc+Bksp+Space` early combo) and the synchronous `[obj + 0x2C]` `wxa_live_page_on_pause` LIFO free callback.
6. **Note on colors:** QK80 MK2 LVGL uses **24-bit BGR** (`lv_color_make(r, g, b)` = `b | g<<8 | r<<16`), NOT RGB.
7. **Always verify in Unicorn before touching physical hardware.**

### Commands (Windows PowerShell — use `;`, not `&&`)
```powershell
.venv\Scripts\python.exe tools/build_uf2.py              # Build & audit 36-byte stock whitelist
.venv\Scripts\python.exe tools/build_uf2.py --smoke-1byte
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin
.venv\Scripts\python.exe -m pytest -v -s                 # All 19 Gate 1–3 tests
```
*(Ignore harmless Unicorn 2.1.4 Windows `faulthandler` `access violation` traces as long as pytest reports `19 passed` and exit code `0`.)*

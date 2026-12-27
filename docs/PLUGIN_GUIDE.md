# Plugin & Host-App Developer Guide (`IAMT` Protocol)

This guide contains everything needed to build a desktop app, CLI tool, or plugin in **any language** (Python, Rust, C#, TypeScript/Electron/Tauri, Go, C++) that streams live graphics to the QK80 MK2 **`Live`** theme.

Once the firmware is flashed once, **your plugin host never needs to reflash the keyboard**.

---

## 1. Architecture Model

```
┌──────────────────────────────────┐       USB CDC (VID 0x514B, PID 0x4D02)
│  Your Plugin / Desktop GUI App   │       115200 8N1 nominal · 64 B packets
│  • Renders 320×172 RGB frames    │ ───────────────────────────────────────►
│  • Any font, glow, emoji, CJK    │          0xE0 / 0xE1 / 0xE2 ("IAMT")
│  • Dirty-rect diff + LZO1X       │
└──────────────────────────────────┘
                                            ┌──────────────────────────────┐
                                            │ Master nRF52840 (100% stock) │
                                            └──────────────┬───────────────┘
                                                           │ 921,600 baud UART
                                                           ▼
                                            ┌──────────────────────────────┐
                                            │ PLC AT32F435 ("Live" theme)  │
                                            │ • Validates CRC-16 + bounds  │
                                            │ • Strictly validates LZO1X   │
                                            │ • Blits straight to SRAM     │
                                            │ • Zero QSPI NAND wear        │
                                            └──────────────────────────────┘
```

- **Firmware role:** dumb, safe 320×172 RGB565 framebuffer server + screensaver clock when idle.
- **Host/plugin role:** compose any 320×172 image (music now-playing, Steam game art, weather, volume mixer, stocks, Tamagotchi, system stats) and push changed pixels to the screen.

---

## 2. Quick Start with the Python SDK (`live/`)

Copy the `live/` folder into your project (or install this repo via `pip install -e .`). Runtime dependencies: `Pillow` (always) and `pyserial` (for USB hardware).

### Public API

| Symbol | Purpose |
|---|---|
| `CDCTransport(port=None, *, ser=None, baud=115200, timeout=2.0)` | Auto-discovers `VID 0x514B / PID 0x4D02` (or pass `port="COM4"` / `"/dev/ttyACM0"`). |
| `EmulatorTransport(emu, *, pump_ms=80, insns_per_step=300_000)` | Tests plugins directly against the Unicorn emulator with zero hardware. |
| `LiveCanvas(transport, *, auto_disconnect=True, prefer_lzo=True)` | Context-managed 320×172 streamer with dirty-rect diffing, dedup, and raw/LZO1X auto-selection. |
| `canvas.push(img, *, force_full=False) -> dict \| None` | Converts any PIL `Image` to 320×172 RGB565 LE and sends only changed pixels. Returns `None` if identical to previous frame. |
| `canvas.heartbeat() -> None` | Sends `op=0x03` to reset the keyboard's idle timeout without redrawing. |
| `canvas.set_standby(text, timeout_s=10) -> None` | Sends `op=0x04` to customize the bottom standby text (ASCII, ≤ 62 B) and idle timeout (`1..3600` s). |
| `canvas.disconnect() -> None` | Sends `op=0x02` to immediately return the screen to the pure-black big-clock screensaver. |
| `canvas.stats` | `StreamStats` (`frames_pushed`, `frames_skipped`, `lzo_frames`, `raw_frames`, `heartbeats`, `standby_updates`, `disconnects`, `raw_rect_bytes_total`, `wire_bytes_total`). |
| `lzo1x_compress(data: bytes) -> bytes` | Pure-Python LZO1X encoder guaranteed accepted by PLC `0x0803FE2C` + `lzo1x_validate()`. |
| `crc16_ccitt_false(data: bytes) -> int` | CRC-16/CCITT-FALSE (poly `0x1021`, init `0xFFFF`). |

### Recommended Plugin Loop Pattern
```python
import time
from live import CDCTransport, LiveCanvas

with CDCTransport() as transport:
    with LiveCanvas(transport) as canvas:
        canvas.set_standby("Music paused", timeout_s=10)
        last_hb = 0.0
        while running:
            img = render_my_plugin_320x172()
            info = canvas.push(img)
            now = time.monotonic()
            if info is not None:
                last_hb = now
            elif now - last_hb >= 4.0:
                canvas.heartbeat()
                last_hb = now
            time.sleep(0.25)  # ~4 FPS ceiling for smooth animation / scrolling
```

### Complete Minimal Example
See [examples/hello_live.py](../examples/hello_live.py) — supports `--save`, `--emu`, and `--usb` (`--port`, `--seconds`, `--fps`).

---

## 3. Language-Agnostic `IAMT` Wire Protocol Specification

Use this spec to implement a native client in Rust, C#, TypeScript (WebSerial / Node serialport), Go, or C++.

### 3.1 USB Device & Serial Framing
- **VID:** `0x514B` (`QK`)
- **PID:** `0x4D02` (QK80 MK2)
- **Interface:** USB CDC-ACM serial port (wired USB only; close `cfg.qwertykeys.com` first)
- **Line settings:** `115200` baud, `8N1`
- **Packet size:** **64 bytes** fixed (always zero-padded to 64 bytes)
- **Commands:**
  - `0xE0`: `TAB_FILE_SET_INFO` — `[0xE0, outer_hdr[0..19], 0...]`
  - `0xE1`: `TAB_FILE_SET_BUFFER` — `[0xE1, offset_be32(4), len(1), chunk[0..len-1], 0...]` (`len <= 56`)
  - `0xE2`: `TAB_FILE_SET_CANCEL` — `[0xE2, 0...]` (send on any error / interrupt mid-transfer)

### 3.2 Outer 20-Byte `IAMT` Header (Little-Endian)

All multi-byte fields inside the 20-byte `IAMT` header are **little-endian**.
*(The `0xE1` buffer `offset` field in the USB envelope is **big-endian** `uint32`.)*

| Offset | Size | Field | Required Value | Why |
|---:|---:|---|---|---|
| `0` | 4 | `magic` | `b"IAMT"` (`49 41 4D 54`) | Master maps `IAMT` → internal type `0x80` (intercepted by `Live` firmware, bypasses QSPI). |
| `4` | 2 | `version_hdr` | `20` (`0x0014`) | **Master rejects (`0xEE`) if `!= 20`.** |
| `6` | 2 | `hdr_size` | `20` (`0x0014`) | Keep `20` so Master skips UART `0x51` and forwards payload cleanly via `0x52`. |
| `8` | 4 | `total_size` | `20 + len(inner)` | Total byte length of outer header + inner packet. |
| `12` | 2 | `outer_w` | `320` | **Must NEVER be `0`!** Master executes hardware `udiv` by `outer_w * outer_h * 2`. |
| `14` | 2 | `outer_h` | `173` | **Must NEVER be `0`!** `320 * 173 * 2 = 110,720 B` keeps `frame_idx == 0` for every valid packet. |
| `16` | 2 | `hdr_u16` | `comp_len` (`op=0x01`), `pay_len` (`op=0x04`), else `0` | Forwarded verbatim by Master into UART `0x50` `pkt[4..5]`. |
| `18` | 2 | `reserved` | `0` | Must be `0` so Master computes `hdr_end = hdr[6:8] - 2*hdr[18:20] == 20`. |

### 3.3 Transfer Sequence & Critical Master `v1.1.1` Quirk

1. Send `0xE0` with the 20-byte outer header.
2. Read the 64-byte response:
   - Abort if `resp[21] == 0xEE` (header rejected).
   - Check `flow = (resp[22] != 0)`.
3. **CRITICAL:** Send the **first `0xE1` packet** containing **only the 20-byte outer header** (`offset = 0`, `len = 20`, `chunk = outer_hdr`).
   - *Why:* Master `v1.1.1`'s buffer state machine (`0x0002C9BE..0x0002C9DE`) strips the 20-byte header from the initial transfer. Sending `outer_hdr` alone guarantees tiny 12-byte control packets (`op=0x02` / `op=0x03`) commit identically to full frames!
4. If `flow` is true, read the 64-byte response and verify echo: `resp[0] == 0xE1` and `resp[1..6+len] == sent[1..6+len]`.
5. Send the `inner` bytes starting at `offset = 20` in chunks of **at most `56` bytes** (`be32(offset) + u8(len) + chunk`). Verify each echo if `flow` is true.
6. On any exception or cancellation, send `0xE2` (`cancel`).

*(Master automatically emits internal UART `0x53` commit once `offset + len >= total_size`.)*

### 3.4 Inner 12-Byte Packet Header (Little-Endian)

```
offset  size  type   field   description
0       2     u16    x       Left pixel coordinate (0..319)
2       2     u16    y       Top pixel coordinate (0..171)
4       2     u16    w       Rect width (1..320; x + w <= 320 for ops 0x00/0x01)
6       2     u16    h       Rect height (1..172; y + h <= 172 for ops 0x00/0x01)
8       1     u8     op      Opcode (0x00..0x04; 0x05..0xFF reserved and dropped)
9       1     u8     seq     Rolling sequence counter (0..255)
10      2     u16    crc16   CRC-16/CCITT-FALSE over bytes [0..9] + payload
12      ...   bytes  payload Opcode payload (see table below)
```

#### CRC-16/CCITT-FALSE Parameters
- Polynomial: `0x1021`
- Init: `0xFFFF`
- Reflect In / Out: `false` / `false`
- XorOut: `0x0000`
- Check vector: `crc16("123456789") == 0x29B1`

### 3.5 Opcodes

| Opcode | Name | `hdr_u16` (outer `hdr[16:18]`) | Payload | Firmware Behavior |
|---|---|---|---|---|
| `0x00` | `RAW` | `0` | `w * h * 2` bytes little-endian RGB565 | Blits rect directly to `g_live_canvas` and redraws. |
| `0x01` | `LZO1X` | `len(compressed)` | Strict LZO1X stream decompressing to exact `w * h * 2` bytes | Validated by `lzo1x_validate()` before calling stock `0x0803FE2C`. |
| `0x02` | `DISCONNECT` | `0` | *(empty)* | Immediately hides active frame and shows pure-black big-clock screensaver. |
| `0x03` | `HEARTBEAT` | `0` | *(empty)* | Resets idle timeout without redrawing the LCD. |
| `0x04` | `STANDBY_CFG` | `len(payload)` (`2..64`) | `u16_le timeout_s` (`1..3600`) + ASCII text (≤ 62 B, non-printable replaced with space) | Updates idle timeout and bottom status string immediately (if on standby) or for next standby. |
| `0x05..0xFF` | Reserved | — | — | Safely ignored / dropped. |

### 3.6 Pixel Format (RGB565 Little-Endian)
Row-major, top-down, **truncation** (matches official `PROTOCOL.md`):
```text
r5 = r >> 3
g6 = g >> 2
b5 = b >> 3
pixel = (r5 << 11) | (g6 << 5) | b5
bytes = [pixel & 0xFF, (pixel >> 8) & 0xFF]
```

### 3.7 Staging Buffer Limits & Partial-Rect Rule
The firmware allocates a `114,688 B` (`112 KB`) staging buffer (`LIVE_STAGING_SIZE`):
- **Total inner packet limit:** `12 + len(payload) <= 114,688`.
- **Decompressing `op=0x01`:**
  - If `x == 0` and `w == 320` (full-width span): decompresses **directly** into `g_live_canvas`. Only `12 + comp_len <= 114,688` is required.
  - If `w < 320` (partial rect): decompresses into the 4-byte-aligned tail of `g_live_staging`, then copies row-by-row. You **must** ensure:
    ```text
    align4(12 + comp_len) + (w * h * 2) <= 114,688
    ```
    If a large partial rect exceeds that, either widen it to full-width (`x=0, w=320`) or fall back to `op=0x00` raw (if `comp_len >= raw_len`).
- **LZO1X grammar requirement:** Our firmware validates **every** stream with strict bounds checking (`lzo1x_validate()` in `firmware_src/live_proto.c`) and requires the standard 3-byte EOF marker `0x11 0x00 0x00` at the **exact** end of input (`ip == ip_end` and `op == w*h*2`). Copy or port [live/lzo1x.py](../live/lzo1x.py) as the reference encoder.

---

## 4. Performance & Best Practices

Measured on real QK80 MK2 hardware over USB CDC (`COM4`):

| Update Type | Typical Wire Size | Latency |
|---|---:|---:|
| Full 320×172 UI frame w/ dark bg + album art (`op=0x01`) | ~9–24 KB | **~220–560 ms** |
| Marquee scrolling title strip (`165×18`, `op=0x01`) | ~1.5 KB | **~31 ms** |
| Progress bar / clock digit dirty rect (`op=0x00`/`0x01`) | ~60–700 B | **~15–32 ms** |

**Tips for great plugins:**
1. **Always diff dirty rects.** Static backgrounds compress to ~2–8% with LZO1X, and 1 Hz updates cost < 1 KB.
2. **Cap frame rates responsibly.** Use `1–2 FPS` for dashboards (weather, stocks, Steam), `4–8 FPS` for marquee text scrolling, and `10–15 FPS` max for small animated widgets (VU meters, Tamagotchi) so Master MCU typing latency stays unaffected.
3. **Send heartbeats while idle/paused.** Default firmware timeout is `10 s`. Send `op=0x03` every `~4 s` when nothing changed so the screen stays active without redrawing.
4. **Always send `op=0x02` on exit** (and optionally on PC lock/sleep) so the keyboard immediately returns to the crisp big-clock screensaver.
5. **Multilingual text:** Render Unicode (Japanese, Korean, Chinese, Cyrillic, Thai, Indic, Vietnamese, emoji/symbols) with a font fallback chain on the PC — the firmware draws exact pixels, so any script works natively!
6. **Hardware sleep mode:** Stock keyboard sleep timers still work on `"Live"`. Wired USB is required for live streaming; on wireless/unplugged, `"Live"` automatically falls back to the screensaver clock.

---

## 5. Troubleshooting

| Symptom | Cause & Fix |
|---|---|
| `could not open port` / `PermissionError` | `cfg.qwertykeys.com` (or another serial tool) holds the port. Close it and retry. |
| `serial port not found` | Keyboard is in Bluetooth/2.4G mode or unplugged. Switch to wired USB mode. |
| `IAMT header rejected (0xEE)` | Outer header `hdr[4:6] != 20` or magic is not `b"IAMT"`. |
| Keyboard resets / hangs on `0xE0`/`0xE1` | Outer `outer_w` or `outer_h` was set to `0` (causes `udiv` by zero in Master `v1.1.1`). Always use `320, 173`. |
| Tiny `op=0x02`/`0x03` packets silently ignored | First `0xE1` packet did not isolate the 20-byte outer header (`off=0, len=20`). See §3.3. |
| Screen flips back to clock every 10 s | App is neither pushing frames nor sending `op=0x03` heartbeats within the timeout window. |
| `op=0x01` frame silently dropped | Either CRC-16 mismatch, `x+w > 320` / `y+h > 172`, missing `0x11 0x00 0x00` EOF, or partial-rect staging budget exceeded. |
| Stream sent successfully but screen stays on `Default` | User hasn't selected **Themes → Live** (or cycled to theme 5 with the hardware button). |

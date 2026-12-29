# `IAMT` Live Display Wire Protocol Specification

Canonical wire-protocol specification implemented by the QK80 MK2 `"Live"` custom PLC firmware (`firmware_src/live_proto.c`).

> **Looking to build or run plugins?** This repository is **firmware-only**. For ready-made plugins, the standalone Python `LivePlugin` SDK, host runner, UI best practices, and plugin debugging guides, visit the companion repository:
>
> **[QK80 MK2 Live Display Plugins (`qk80mk2-plugins`)](https://github.com/Zephyr73/qk80mk2-plugins)**

---

## 1. Transport Envelope (USB CDC-ACM)

- **VID:** `0x514B` (`QK`)
- **PID:** `0x4D02` (QK80 MK2)
- **Interface:** USB CDC-ACM serial port (wired USB only)
- **Line settings:** `115200` baud, `8N1`
- **Packet size:** **64 bytes** fixed (always zero-padded to 64 bytes)
- **Commands:**
  - `0xE0`: `TAB_FILE_SET_INFO` — `[0xE0, outer_hdr[0..19], 0...]`
  - `0xE1`: `TAB_FILE_SET_BUFFER` — `[0xE1, offset_be32(4), len(1), chunk[0..len-1], 0...]` (`len <= 56`)
  - `0xE2`: `TAB_FILE_SET_CANCEL` — `[0xE2, 0...]` (abort in-progress transfer)

Master `nRF52840` (`v1.1.1`, **100% stock**) relays `IAMT` packets over internal 921,600-baud UART as type `0x80` (`0x50..0x54`). `hook_uart_5x_trampoline` in `firmware_src/live_proto.c` intercepts `type == 0x80` before it reaches QSPI flash storage.

### Non-Blocking Channel (`0xC0` / `0xC1` → UART `0x57..0x59`, Recommended in `v1.1.1-live.1.2.0+`)

On stock Master `v1.1.1`, legacy `0xE0`/`0xE1` sets RAM flag `0x2000D4A5 = 1`, which blocks `Fn+` shortcuts and `UART 0x2A` key delivery during frame transfers. The non-blocking matrix relay (`0xC0`/`0xC1`) **never sets `0x2000D4A5`**, keeping keyboard input and theme switching instant even during active streaming:

- `0xC0`: `[0xC0, frames(u8), 0x80, 49, cols(u8), 0...]` — `frames in 1..127`, `cols in 1..255`, `padded_len = frames * cols * 147`.
  - Master computes `smulbb(frames, rows) * u8(cols) * 3` (`49 * 3 = 147` B per block) and emits internal UART `0x57`.
  - Stock PLC only uses `rows == 7 && cols == 7`, so `rows == 49 && fps == 0x80` never conflicts with the stock 7×7 dot matrix.
  - Read the 64-byte `0xC0` response: abort if `resp[5] == 0xEE`, and record `flow = (resp[6] != 0)`. On stock Master `v1.1.1` USB CDC, `resp[6]` is **`0`** (uses USB Bulk OUT hardware NAK backpressure with **no** per-packet `0xC1` echo); virtual TCP/COM bridges may set `resp[6] = 1`. Only read/verify `0xC1` echoes when `flow` is true.
- `0xC1`: `[0xC1, offset_be32(4), len(1), chunk[0..len-1], 0...]` (`len <= 58`) — streams the exact same `build_iamt_file()` byte stream (20-byte outer `IAMT` header + inner packet), zero-padded to `padded_len`.
  - Master flushes 147-byte blocks via UART `0x58` (`u16 block_idx, u8 sub_off in {0, 64, 128}, u8 data[64]`, where `sub_off == 128` carries 19 valid bytes), yielding to `UART 0x2A` key delivery between blocks, and commits with UART `0x59`.
- Reference helper: `compute_c0_dims()` in [`live/protocol.py`](../live/protocol.py) and `CDCTransport(..., channel="c0")` in [`live/transport.py`](../live/transport.py).

---

## 2. Outer 20-Byte `IAMT` Header (Little-Endian)

All multi-byte fields in the outer 20-byte header are **little-endian**. *(Note: the `0xE1` USB envelope `offset` is **big-endian** `uint32`.)*

| Offset | Size | Field | Required Value | Notes |
|---:|---:|---|---|---|
| `0` | 4 | `magic` | `b"IAMT"` (`49 41 4D 54`) | Master maps `IAMT` → internal type `0x80`. |
| `4` | 2 | `version_hdr` | `20` (`0x0014`) | **Master rejects (`0xEE`) if `!= 20`.** |
| `6` | 2 | `hdr_size` | `20` (`0x0014`) | Keep `20` so Master skips UART `0x51` and forwards via `0x52`. |
| `8` | 4 | `total_size` | `20 + len(inner)` | Total byte length of outer header + inner packet. |
| `12` | 2 | `outer_w` | `320` | **Must NEVER be `0`!** Master executes hardware `udiv` by `outer_w * outer_h * 2`. |
| `14` | 2 | `outer_h` | `173` | **Must NEVER be `0`!** `320 * 173 * 2 = 110,720 B` keeps `frame_idx == 0`. |
| `16` | 2 | `hdr_u16` | `comp_len` (`0x01`), `pay_len` (`0x04`), else `0` | Forwarded verbatim into UART `0x50` `pkt[4..5]`. |
| `18` | 2 | `reserved` | `0` | Must be `0` (`hdr_end = hdr[6:8] - 2*hdr[18:20] == 20`). |

---

## 3. Transfer Sequence & Master `v1.1.1` Quirk

1. Send `0xE0` containing the 20-byte outer header.
2. Read the 64-byte response:
   - Abort if `resp[21] == 0xEE` (header rejected).
   - Record `flow = (resp[22] != 0)`.
3. **CRITICAL:** Send the **first `0xE1` packet** containing **only the 20-byte outer header** (`offset = 0`, `len = 20`, `chunk = outer_hdr`).
   - *Why:* Master `v1.1.1`'s buffer state machine (`0x0002C9BE..0x0002C9DE`) strips the 20-byte header from the initial transfer. Isolating it ensures tiny 12-byte control packets (`op=0x02`/`0x03`) commit identically to full frames.
4. If `flow` is true, read the 64-byte response and verify echo: `resp[0] == 0xE1` and `resp[1..6+len] == sent[1..6+len]`.
5. Send `inner` bytes starting at `offset = 20` in chunks of **at most `56` bytes** (`be32(offset) + u8(len) + chunk`). Verify each echo if `flow` is true.
6. On any exception or cancellation, send `0xE2` (`cancel`).

*(Master emits internal UART `0x53` commit automatically once `offset + len >= total_size`.)*

---

## 4. Inner 12-Byte Packet Header (Little-Endian)

```text
offset  size  type   field   description
0       2     u16    x       Left pixel coordinate (0..319)
2       2     u16    y       Top pixel coordinate (0..171)
4       2     u16    w       Rect width (1..320; x + w <= 320 for ops 0x00/0x01)
6       2     u16    h       Rect height (1..172; y + h <= 172 for ops 0x00/0x01)
8       1     u8     op      Opcode (0x00..0x04; 0x05..0xFF reserved and dropped)
9       1     u8     seq     Rolling sequence counter (0..255)
10      2     u16    crc16   CRC-16/CCITT-FALSE over bytes [0..9] + payload
12      ...   bytes  payload Opcode payload
```

### CRC-16/CCITT-FALSE
- Polynomial: `0x1021`
- Init: `0xFFFF`
- Reflect In / Out: `false` / `false`
- XorOut: `0x0000`
- Check vector: `crc16("123456789") == 0x29B1`

---

## 5. Opcodes

| Opcode | Name | `hdr_u16` (`hdr[16:18]`) | Payload | Firmware Behavior |
|---|---|---|---|---|
| `0x00` | `RAW` | `0` | `w * h * 2` B RGB565 LE | Blits rect directly into `g_live_canvas` (`110,080 B`) and redraws. |
| `0x01` | `LZO1X` | `len(comp)` | Strict LZO1X → exact `w * h * 2` B | Verified by `lzo1x_validate()` before calling stock `0x0803FE2C`. |
| `0x02` | `DISCONNECT` | `0` | *(empty)* | Immediately hides active frame and shows pure-black big-clock screensaver. |
| `0x03` | `HEARTBEAT` | `0` | *(empty)* | Resets idle timeout without redrawing the LCD. |
| `0x04` | `STANDBY_CFG` | `len(payload)` (`2..64`) | `u16_le timeout_s` (`1..3600`) + ASCII (≤ 62 B) | Updates idle timeout and bottom status label (non-printable bytes replaced with space). |
| `0x05..0xFF` | Reserved | — | — | Safely ignored / dropped. |

---

## 6. Pixel Format & Staging Buffer Limits

### RGB565 Little-Endian (Truncation)
```text
pixel = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
bytes = [pixel & 0xFF, (pixel >> 8) & 0xFF]
```

### Staging Budget (`LIVE_STAGING_SIZE = 114,688 B`)
- **Total inner packet limit:** `12 + len(payload) <= 114,688`.
- **Decompressing `op=0x01`:**
  - Full-width span (`x == 0 && w == 320`): decompresses **directly** into `g_live_canvas`. Requires `12 + comp_len <= 114,688`.
  - Partial rect (`w < 320`): decompresses into the 4-byte-aligned tail of `g_live_staging`, then copies row-by-row. Clients **must** enforce:
    ```text
    align4(12 + comp_len) + (w * h * 2) <= 114,688
    ```
- **Strict LZO1X grammar:** `lzo1x_validate()` in `firmware_src/live_proto.c` bounds-checks every token and requires the exact 3-byte EOF marker `0x11 0x00 0x00` with `ip == ip_end` and `op == w * h * 2`. Reference encoder: [`live/lzo1x.py`](../live/lzo1x.py).

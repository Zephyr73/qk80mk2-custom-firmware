# QK80 MK2 Custom Firmware — Antigravity Bootstrap Instructions

> **Purpose:** This file bootstraps a **separate, dedicated project** for
> building and testing the **5th `"Live"` theme** custom PLC firmware (Artery
> AT32F435) and PC-side live streaming engine for the **QK80 MK2**.
>
> The original repo (`d:\Programming\Projects\Keyboard`) stays strictly a
> read-only **reference & stock-uploader repo**. Do **not** modify it.

---

## 1. Prior Context & Reference Sources

Read these before writing any code:

- **Previous conversation (full reverse-engineering & planning context):**
  [QK80 MK2 Firmware Reverse Engineering & Live Theme Plan](conversation://e84c32d4-d845-4df4-b945-65fe85c0eef7)
  - Transcript (compact): `C:\Users\Zephyr\.gemini\antigravity\brain\e84c32d4-d845-4df4-b945-65fe85c0eef7\.system_generated\logs\transcript.jsonl`
- **Read-only reference repository:** `d:\Programming\Projects\Keyboard`
  - `FIRMWARE.md` — Complete verified `v1.1.1` reference for both Master (`nRF52840`) and PLC (`AT32F435`), memory maps, IRQs, pinouts, LVGL/`wxa_*` symbols, `XWFP`+`LZO1X`, UART protocol, and flashing/anti-bricking guide.
  - `PROTOCOL.md` — Host-facing USB wire protocol and media formats (`ABKT`/`ABKG`, `ANIT`/`ANIM`, `ANPS`/`ANPT`, `tabml`).
  - `README.md` — Stock SDK/CLI overview.
  - `firmware/` (gitignored in the reference repo) — Vendor `v1.1.1` binaries:
    - `qk80mk2_master_v1.1.1_20250321_b525ad55-8e6e-46b0-aa01-81c266bd6a4c.uf2` / `..._0x00027000.bin`
    - `qk80mk2_plc_v1.1.1_20250321_da133fbf-967c-4407-8a54-a547f1b00074.uf2` / `..._0x08008000.bin`
  - *Note:* Do **not** commit vendor `.uf2`/`.bin` files into this repository.

---

## 2. First Action: Initialize This Git Repository

Before starting Phase 1, run in `d:\Programming\Projects\qk80mk2 custom firmware`:

1. Initialize Git: `git init`
2. Create a `.gitignore` excluding:
   - Vendor & generated firmware binaries: `*.uf2`, `*.bin`, `*.elf`, `*.hex`, `*.map`, `firmware/`, `build/`
   - Python artifacts: `.venv/`, `__pycache__/`, `*.py[cod]`, `.pytest_cache/`
   - Virtual QSPI/emulator dumps & local temp files: `*.nand`, `*.qspi`, `scratch/`
3. Make an initial commit containing `INSTRUCTIONS.md` and `.gitignore`.

---

## 3. Non-Negotiable Safety & Design Requirements

> **Hardware reality:** This is an expensive keyboard. The user has **no
> physical recovery tools** (no SWD probe, multimeter, or logic analyzer), and
> the 32 KB PLC bootloader (`0x08000000..0x08007FFF`) is locked by AT32F435
> hardware Flash Access Protection (FAP).

### Hard safety rules
1. **Master MCU (`nRF52840`) stays 100% stock forever.** Do not build or flash Master patches — stock Master already accepts and forwards `IAMT` (`type = 0x80`).
2. **Never write `0x08000000..0x08007FFF` (PLC bootloader) or Option Bytes (`0x1FFFC000`).** Never suggest disabling FAP via SWD (triggers automatic 1 MB mass-erase destroying the bootloader).
3. **Hard PLC image size limit:** `<= 0xF6800` bytes (1,009,664 B). Master checks `< 0xF8000`, which would overwrite the 3 × 2 KB settings pages at `0x080FE800..0x080FFFFF`.
4. **Leave stock startup intact:** keep clocks, `USART3` (921,600 baud), UART `0x60` OTA handler, `SPI2`/DMA, `IS31FL3741`, `TIM3` WS2812, `PCF8563`, `QSPI1`, and LVGL core untouched.
5. **All live updates go ONLY to SRAM** — zero QSPI NAND erase/write cycles during streaming, zero `"Loading..."` screen (`wxa_set_upload_overlay`).

### Design requirements
1. **Add a brand-new 5th Theme: `Themes → Live` (`wxa_live_page`).**
   - All 4 stock themes (`Default`, `Code`, `Meow`, `Eva`) must remain **100% untouched** and switchable.
   - Right after flashing, the keyboard boots into **100% unmodified stock `Default` Theme** — none of the new `Live` rendering code executes until the user opens the menu and selects `Themes → Live`.
2. **Clear standby / no-stream screen.**
   - When `Themes → Live` is active with no valid PC stream (boot, USB unplugged, Bluetooth mode, PC software closed, or idle timeout e.g. 10 s), render a clean native LVGL status screen:
     - Title: `LIVE DISPLAY`
     - Status: `Waiting for PC stream...` (or `Stream disconnected` after timeout)
     - Current clock time (via stock `rtc_get_unix_time` @ `0x08010FA8`)
3. **AIO-cooler-style, GUI-ready architecture.**
   - Separate the **dumb, fast display receiver** (flashed once on PLC) from the **smart widget/layout engine** (PC software).
   - Use an extensible **12-byte inner header** inside `IAMT` (`type = 0x80`, outer 20-byte `0xE0` header has `hdr[4:6] == 20`, no Master changes needed) with CRC-16 validation:
     - `u16 x`, `u16 y`, `u16 w`, `u16 h` (strictly checked: `x + w <= 320`, `y + h <= 172`)
     - `u8 op`:
       - `0x00`: Raw RGB565 dirty-rectangle blit
       - `0x01`: **LZO1X-compressed** RGB565 dirty-rectangle blit (via stock `0x0803FE2C`)
       - `0x02`: Disconnect / show standby screen
       - `0x03`: Heartbeat / keepalive (resets idle timeout without redraw)
       - `0x04`: Set custom standby text / timeout (for future GUI status messages)
       - `0x05..0xFF`: Reserved for future desktop GUI features
     - `u8 seq` (frame sequence number)
     - `u16 crc16` (CCITT CRC-16 over header + payload; corrupted packets are dropped before touching decompression or the canvas)
   - Double-buffer into a staging SRAM buffer, validate CRC-16 on `0x53`, then blit/decompress into the 110 KB active SRAM canvas (`320 × 172 × 2 = 110,080 B`) and call `lv_obj_invalidate` (`0x0801C014`).
   - Once flashed once, a future desktop GUI (PySide6/Qt, Electron, Tauri, Web, etc.) only composes 320×172 frames and feeds `live.py` — **never requiring firmware reflashing again**.

---

## 4. Verified PLC `v1.1.1` Hook Points & Symbols

*(Full reference in `d:\Programming\Projects\Keyboard\FIRMWARE.md`. All function addresses are even Thumb-2 starts — set bit 0 `addr | 1` for function pointers / `BLX`.)*

| Role | Address | Notes |
|---|---|---|
| **App flash base / size** | `0x08008000` / `714,752 B` | Ends at `0x080B67FF` |
| **Free internal flash** | `0x080B6800..0x080FE7FF` | **~288 KB** for custom C code & `.rodata` |
| **Settings pages (DO NOT TOUCH)** | `0x080FE800..0x080FFFFF` | 3 × 2 KB wear-leveled `eeconfig` |
| **Free SRAM** | `0x2001EAA0..0x20080000` | **~389 KB** (initial MSP `0x20080000`) |
| **LCD framebuffer** | `0x20002940..0x2001D740` | `320×172` RGB565 (`0x1AE00` B); flushed by `0x0804375C` |
| **Core fault vectors** | `0x0800800C..0x0800801B` | Slots 3–6: `HardFault` (`0x08040B5F`), `MemManage` (`0x08040B75`), `BusFault` (`0x08040B77`), `UsageFault` (`0x08040B79`) → redirect to `fault_to_bootloader()` |
| **Bootloader magic (`ERTC->BPR5`)** | `0x40002864` | Unlock `PWC` (`0x40007000 |= 0x100`), write `0xF04669EF`, call `0x08019B24` (`NVIC_SystemReset`) |
| **Boot-loop counter (`ERTC->BPR6`)** | `0x40002868` | **Unused in stock `v1.1.1`** |
| **Independent Watchdog (`WDT`)** | `0x40003000` | **Unused in stock `v1.1.1`** |
| **UART `0x50..0x54` dispatch** | `0x08017938` | Intercept `type == 0x80` (`IAMT`); fall through to stock otherwise |
| **Themes menu builder** | `0x0803128E..0x080312FC` | Bump count `4 → 5`, clamp `4 → 5` (`0x080312A0`), append `"Live"` (ID `"THEM"`, index `4`) |
| **Theme factory** | `0x08030C0C` / `0x08030C4C` | If `current_theme_id` (`0x2001E017`) `== 5`, create `wxa_live_page`; `1..4` run stock |
| **Palette switcher** | `0x0802A9EC` | Already stores `5` into `0x2001E017` and falls through safely |
| **Saved theme ID** | `0x08030988` | Already a 4-bit field (`0..15`) — persists theme `5` natively |
| **Stock LZO1X decompressor** | `0x0803FE2C` | `lzo1x_decompress(src, src_len, dst, &dst_len)` |
| **Core LVGL / `wxa_*` APIs** | `0x0801A92C` / `0x0801F9F0` / `0x0801C014` / `0x08030F54` / `0x08025E3C` / `0x0803A6F6` / `0x08010FA8` | `lv_obj_class_create_obj`, `lv_obj_class_init_obj`, `lv_obj_invalidate`, `wxa_prepare_img_draw_dsc`, `lv_draw_img`, `lv_label_set_text`, `rtc_get_unix_time` |

---

## 5. Gated Implementation Plan (5 Phases)

Do **not** skip ahead; each phase must pass its gate before starting the next.

### Phase 1 — Unicorn AT32F435 Emulator Calibrated on Stock `v1.1.1` *(0% board risk)*
- Set up a Python `.venv` with `uv`, install `unicorn` (ARMv7E-M Cortex-M4F), `Pillow` (plus built-in `tkinter` for a live 320×172 preview window).
- Boot **unmodified** `qk80mk2_plc_v1.1.1_..._0x08008000.bin` at `0x08008000` with 512 KB SRAM (`0x20000000..0x20080000`) and minimal stubs (`CRM`, `FLASH->USD`, `SysTick`, `USART3`, virtual 128 MB `QSPI1` file, `I2C2` `IS31FL3741`/`PCF8563`, `ERTC->BPR0..BPR6`, `WDT`, `SCB->AIRCR`).
- Hook LCD flush `0x0804375C` to display SRAM framebuffer `0x20002940` live.
- Add **hard memory-write traps** on `0x08000000..0x08007FFF` (bootloader), `0x1FFFC000` (Option Bytes/FAP), and unexpected writes to `0x080FE800..0x080FFFFF`.
- **Gate 1 (Golden Calibration against real keyboard):**
  - All 4 stock themes (`Default`, `Code`, `Meow`, `Eva`) render identically to the physical screen.
  - Virtual UART `0x2A` keypresses open the menu and run Flappy Bird.
  - Virtual `ABKT` upload triggers `"Loading..."`, writes virtual QSPI, and displays the image.
  - Virtual UART `0x60` writes `0xF04669EF` to `ERTC->BPR5` and triggers `SCB->AIRCR` reset.

### Phase 2 — 5th `"Live"` Theme, Rescue Parachutes & UF2 Auditor *(0% board risk)*
- Set up `arm-none-eabi-gcc` + linker script placing custom `.text`/`.rodata` at `0x080B6800` and `.bss` in safe free SRAM.
- Implement:
  - `fault_to_bootloader()` + redirect vector slots `3..6` (`0x0800800C..0x0800801B`).
  - `WDT` (`0x40003000`) 4 s watchdog + `ERTC->BPR6` (`0x40002868`) 3-strike boot-loop counter + early rescue key combo (`0x20001218`).
  - `IAMT` (`type = 0x80`) UART `0x50..0x54` SRAM receiver with CRC-16, bounds checking, double-buffered staging, and stock `lzo1x_decompress` (`0x0803FE2C`).
  - `wxa_live_page` 5th theme (standby screen + live SRAM canvas draw) + menu/factory hooks.
- Build `tools/build_uf2.py` that outputs a standard Microsoft UF2 (`familyID = 0x514B4D50`, `base = 0x08008000`, `payloadSize = 256`), enforces `size <= 0xF6800`, rejects any byte change outside the explicit hook whitelist + `0x080B6800+`, checks Thumb bit `1` on function pointers, and prints a full byte-by-byte diff audit.
- **Gate 2 (Adversarial Emulator Tests):**
  - Intentional crash → `HardFault` → `BPR5 = 0xF04669EF` + reset.
  - Intentional infinite loop → `WDT` + 3-strike `BPR6` → `BPR5 = 0xF04669EF` + reset.
  - Fuzz `IAMT` (bad CRC, truncated, `w=9999`, `x+w > 320`, garbage LZO1X) → rejected cleanly, zero crashes, zero QSPI writes.
  - Switch across all 5 themes, verify reboot persistence into `Live`, verify standby message, verify stock `ABKT`/`ANIM`, Flappy Bird, and UART `0x60` still pass.
  - 1,000 consecutive `IAMT` updates → zero QSPI writes, zero `"Loading..."` overlays.

### Phase 3 — Python Streaming Engine & GUI-Ready Backend *(0% board risk)*
- Build `live/` Python package with `LiveCanvas` (pure-Python LZO1X compressor verified bit-for-bit against PLC `0x0803FE2C` inside Unicorn, automatic dirty-rect diffing, heartbeat/timeout, clean `op=0x02` release on exit).
- Build a simple reference script (e.g., media now-playing + progress bar + system stats) and design `LiveCanvas` so a future desktop GUI (PySide6/Qt, Electron, Tauri, etc.) can plug straight into it.
- **Gate 3 (Soak Test):** 30+ min continuous live streaming in the emulator — zero heap leaks, stable stack high-water mark, clean standby fallback on disconnect.

### Phase 4 — 1-Byte Real-Hardware Round-Trip Smoke Test *(Minimal risk)*
- Verify direct USB connection (rear motherboard port, no hub) and confirm official stock `v1.1.1` flashes cleanly.
- Build a UF2 identical to stock except **1 byte** (`"Flappy Bird"` → `"Flappy Birb"` at `0x08049480`, verified by the diff auditor).
- Flash it, verify `"Flappy Birb"` appears in the menu, then **flash stock `v1.1.1` back** and confirm `"Flappy Bird"` returns.
- **Gate 4:** Round-trip custom UF2 → stock UF2 recovery is proven on physical hardware.

### Phase 5 — Flash the 5th `"Live"` Theme Once & Verify
- Review the final byte-diff audit report.
- Flash the emulator-certified UF2 once (do not unplug during update).
- Verify:
  1. Boots into unmodified stock `Default` Theme.
  2. Opening **Themes → Live** shows the clean standby message (`LIVE DISPLAY` / `Waiting for PC stream...`).
  3. Live Python script streams seamless updates with zero `"Loading..."` screen and zero flash wear.
  4. Closing the script returns cleanly to the standby screen.
  5. Stock `v1.1.1` remains re-flashable anytime via OTA.

---

## 6. What To Do Right Now (First Turn)

1. Initialize the Git repository here (`git init`, `.gitignore`, initial commit).
2. Read `d:\Programming\Projects\Keyboard\FIRMWARE.md` and `PROTOCOL.md` (read-only) to confirm all constants.
3. Propose/start **Phase 1** (building the Unicorn AT32F435 emulator against unmodified stock `qk80mk2_plc_v1.1.1_..._0x08008000.bin`).
4. Do **not** touch the physical keyboard until Phase 4.

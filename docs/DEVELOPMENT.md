# Firmware Architecture, Build & Debugging Guide

This document covers the internal design, memory maps, whitelisted binary patches, rescue parachutes, and Unicorn debugging workflow for the QK80 MK2 custom PLC firmware (`v1.1.1` base).

---

## 1. Dual-MCU System Architecture

```
Host PC (USB-C, VID 0x514B / PID 0x4D02)
   │  • HID 0: Keyboard  • HID 1: VIA Raw (0xFF60)
   │  • HID 2: Consumer  • USB CDC-ACM (115200 8N1, 64 B)
   ▼
Master MCU — Nordic nRF52840 (100% STOCK, NEVER MODIFIED)
   │  Internal UART: 921,600 baud, [0x02, cmd, len, payload...]
   ▼
PLC MCU — Artery AT32F435 (ARM Cortex-M4F, 216 MHz, 1 MB Flash, 512 KB SRAM)
   • 320×172 RGB565 LCD (SPI2 + DMA)
   • 128 MB QSPI NAND (QSPI1 + DMA1) — untouched by Live streaming
   • 7×7 Dot Matrix (WS2812, TIM3 + DMA2)
   • Per-key RGB (IS31FL3741 @ I2C2) & External RTC (PCF8563 @ I2C2)
   • ERTC Backup Registers (BPR5 = OTA magic, BPR6 = boot-loop counter)
```

---

## 2. Memory Maps (AT32F435)

### Internal Flash (1 MB)

| Range | Size | Purpose |
|---|---:|---|
| `0x08000000..0x08007FFF` | 32 KB | Vendor bootloader (FAP-locked — **NEVER TOUCH**) |
| `0x08008000..0x080B67FF` | 714,752 B | Stock PLC `v1.1.1` app (only 44 whitelisted bytes patched) |
| `0x080B6800..0x080FE7FF` | ~288 KB | **Custom extension region** (`live_ext`: currently **4,932 B**) |
| `0x080FE800..0x080FFFFF` | 6 KB | 3 × 2 KB wear-leveled `eeconfig` (**HARD LIMIT: image `<= 0xF6800`**) |

- Current total image size: **`719,684 B` (`0xAFB44`)** — **71.3%** of the `0xF6800` (`1,009,664 B`) hard limit.
- `Option Bytes / USD` (`0x1FFFC000`): hardware Flash Access Protection (FAP). **Never modify or erase.**

### Internal SRAM (512 KB: `0x20000000..0x2007FFFF`)

| Range | Purpose |
|---|---|
| `0x20000000..0x2001EA9F` | Stock globals, LVGL framebuffer `0x20002940` (`110,080 B`), `eeconfig` mirror `0x2000132C`, key matrix `0x20001218`, `current_theme_id` `0x2001E017` |
| `0x2001EAA0..` | Dynamic C heap (`_sbrk` pointer @ `0x20000950`). Peak on stock `Meow`/`Eva`/`Default+ABKT` ≈ `0x20064ED8` |
| `0x2007A000..0x2007A09B` | **Static custom `.bss`** (`156 B` only — `ASSERT(SIZEOF(.data) == 0)` in `linker.ld`) |
| `..0x20080000` | Main stack (MSP grows downward from `0x20080000`; measured soak `min_sp = 0x2007F108`) |

### Dynamic Heap Allocation & Synchronous Pause Hook (Critical!)
- While stock themes `1..4` are active, `Live` uses **0 bytes of heap**.
- Inside `wxa_live_page_ctor`, the 2 small LVGL standby labels are created **first**, then `g_live_canvas` (`110,080 B`) + `g_live_staging` (`114,688 B`) are allocated at the top of the heap.
- **Why `[obj + 0x2C]` (`wxa_live_page_on_pause`) is mandatory:** stock `0x0801BCD8` is `lv_obj_del_async()` (deferred delete). When switching directly from `Live` to `Default` (with an `ABKT`/`ANIT` image in QSPI allocating 110 KB synchronously), relying on `dtor` caused heap overlap up to `0x2007FCE0`, smashing `.bss`/`MSP` and faulting. Registering `wxa_live_page_on_pause` at `[obj + 0x2C]` (called synchronously by `wxa_page_on_pause` @ `0x0802AB58` *before* the next theme constructs) frees `g_live_staging` then `g_live_canvas` in LIFO order, keeping peak heap rock-solid flat at **`0x20064ED8`**.
- `wxa_live_page_event` also calls `lv_obj_event_base(&wxa_live_page_class, e)` (`0x0801AA2A`) and checks the pause byte `[target + 0x30] == 0` before drawing, matching stock `wxa_*` pages.

---

## 3. Source Files (`firmware_src/`)

| File | Responsibility |
|---|---|
| `linker.ld` | Places `.text`/`.rodata` at `0x080B6800` (288 KB), `.bss` at `0x2007A000` (4 KB), asserts `SIZEOF(.data) == 0`. |
| `stock_syms.h` | Verified `v1.1.1` ROM/RAM addresses, `lv_obj_class_t`, `wxa_img_dsc_t`, `lv_color_make()` (24-bit **BGR**!), `STOCK_FONT_16` (`0x080488A8`), `STOCK_FONT_47` (`0x0804F190`). |
| `rescue.c` | Stackless `fault_to_bootloader()`, `hook_early_boot_wdt()` (zeroes custom `.bss`, increments `BPR6`, starts 4 s `WDT`), `hook_superloop_tick()` (feeds `WDT` at 4 Hz / `>= 250 ms`, clears `BPR6` after 2 s, checks `Esc+Bksp+Space` during first 3 s, ticks Live standby/clock at 10 Hz / `>= 100 ms`). |
| `live_proto.c` | Naked `hook_uart_5x_trampoline` intercepting UART `0x50..0x54` (`type == 0x80`) and non-blocking `0x57..0x59` (`rows == 49 && fps == 0x80`) for `IAMT`, 256-entry table CRC-16/CCITT-FALSE, strict bounds-checked `lzo1x_validate()` run **before** stock `lzo1x_decompress` (`0x0803FE2C`), partial-rect `lv_obj_invalidate_area()` (`0x0801BECC`), opcode handlers `0x00..0x04`. |
| `live_page.c` | `wxa_live_page_class` (36 B `lv_obj_class_t`, instance size `0x64`), pure-black `#000000` big-clock screensaver (`STOCK_FONT_47` `#EFEFEF` @ `y=-14`, `STOCK_FONT_16` `#848484` status @ `y=58`), synchronous `wxa_live_page_on_pause`, all-or-nothing SRAM allocation, monochrome greyscale menu palette (`#101010`/`#E7E7E7`/`#383838`) via `hook_set_theme_palette_trampoline` (`0x0802A9EC`), `hook_themes_menu_finish`, `hook_theme_create_obj`, `hook_app_create`. |

---

## 4. Complete 44-Byte Stock Patch Whitelist (`tools/build_uf2.py`)

`tools/build_uf2.py` asserts every original byte matches stock `v1.1.1` before patching and **fails the build** if even 1 unexpected byte changes below `0x080B6800`:

| Address | Bytes | Change | Purpose |
|---|---:|---|---|
| `0x0800800C..0x0800801B` | 12 | `HardFault`/`MemManage`/`BusFault`/`UsageFault` vectors → `fault_to_bootloader \| 1` | Stackless crash-to-bootloader parachute |
| `0x0801669C..0x0801669D` | 2 | `movs r3,#0` (`0023`) → `mov r3,r2` (`1346`) | Fix stock `v1.1.1` `eeconfig` 3-page boot bug (load `pg0`/`pg1` when `pg2` is erased) |
| `0x08016DE6..0x08016DE9` | 3 | `bl 0x080193EA` → `bl hook_early_boot_wdt` | Init `.bss`, 4 s `WDT`, 3-strike `BPR6` |
| `0x08017934..0x08017937` | 4 | `sub.w r2,r3,#0x50` → `b.w hook_uart_5x_trampoline` | Intercept `IAMT` (`0x50..0x54` & non-blocking `0x57..0x59`) before QSPI |
| `0x0802A9EC..0x0802A9EF` | 4 | `wxa_set_theme_palette` entry → `b.w hook_set_theme_palette_trampoline` | Apply Live monochrome greyscale menu palette (`#101010`/`#E7E7E7`/`#383838`), preserve `theme_id=5`, and free Live SRAM buffers on every switch to `1..4` |
| `0x08030A94..0x08030A97` | 4 | `bl 0x080309BC` → `bl hook_app_create` | Free Live SRAM buffers synchronously before launching apps (`BIRD`/`ANIM`) |
| `0x08030C4C..0x08030C4F` | 4 | `bl lv_obj_class_create_obj` → `bl hook_theme_create_obj` | Route `theme_id == 5` to `wxa_live_page_class` |
| `0x0803128C`, `0x080312A0`, `0x080312A4` | 3 × 1 | `04` → `05` | Themes menu item count & clamp |
| `0x080312F8..0x080312FB` | 4 | `bl wxa_menu_add_item` → `bl hook_themes_menu_finish` | Append 5th menu item `"Live"` (`"THEM"`, idx `4`) |
| `0x080317D6` | 1 | `04` → `05` (`cmp r5, #5`) | Hardware theme button cycles `1..5..1` |
| `0x08047BA0..0x08047BA3` | 3 | `0x0803D093` → `hook_superloop_tick \| 1` | Feed `WDT`, rescue combo, Live tick |

*(Contiguous diff count reports 44 changed bytes across 17 ranges because high bytes of some words/vectors match stock.)*

---

## 5. Rescue Parachutes & Anti-Bricking Rules

1. **Stackless fault parachute** (`fault_to_bootloader`): disables IRQs, unlocks `PWC` (`0x40007000 |= 0x100`), clears `ERTC->BPR6 = 0`, writes vendor OTA magic `0xF04669EF` into `ERTC->BPR5` (`0x40002864`), executes `DSB`, triggers `SCB->AIRCR = 0x05FA0004`. Uses zero stack — safe even if `SP` is corrupted.
2. **4 s Independent Watchdog + 3-strike boot-loop counter**: `hook_early_boot_wdt()` increments `ERTC->BPR6` and starts `WDT` (`DIV=4`, `RLD=2500`, ~4 s). `hook_superloop_tick()` feeds `WDT` on the first pass and every `>= 250 ms` (4 Hz) via unsigned elapsed checks against `stock_rtc_get_ms()`, clears `BPR6 = 0` after 2 s healthy execution, and runs `live_page_tick()` every `>= 100 ms` (10 Hz). On strike 3, jumps directly to `fault_to_bootloader()`.
3. **Early rescue key combo**: holding **`Esc + Backspace + Space`** during the first 3 s of boot triggers `fault_to_bootloader()`.
4. **Stock startup & `UART 0x60` untouched**: firmware always boots into unmodified stock `Default` theme (`theme_id = 1`) after a fresh flash; `Live` buffers aren't allocated until the user switches to `Live`.
5. **Never touch**: `0x08000000..0x08007FFF` (bootloader), `0x1FFFC000` (Option Bytes/FAP), `0x080FE800..0x080FFFFF` (`eeconfig`), or Master `nRF52840`.

---

## 6. Build Commands

```powershell
# Default: auto-discovers stock v1.1.1 .uf2/.bin in firmware/ or $QK80_STOCK_PLC
.venv\Scripts\python.exe tools/build_uf2.py

# Explicit stock path
.venv\Scripts\python.exe tools/build_uf2.py --stock path\to\qk80mk2_plc_v1.1.1.uf2

# 1-byte smoke-test UF2 ("Flappy Bird" -> "Flappy Birb" @ 0x0804948A)
.venv\Scripts\python.exe tools/build_uf2.py --smoke-1byte

# CI/release & inspection helpers
.venv\Scripts\python.exe tools/build_uf2.py --compile-only
.venv\Scripts\python.exe tools/build_uf2.py --release
.venv\Scripts\python.exe tools/build_uf2.py --inspect releases/qk80mk2_plc_v1.1.1-live.1.1.1.uf2
```

Compiler flags: `-mcpu=cortex-m4 -mthumb -Os -ffunction-sections -fdata-sections -fno-common -nostdlib -nostartfiles -Wall -Wextra -Werror`. All 9 entry and version symbols are explicitly preserved via `-Wl,-u,<sym>`.

---

## 7. Emulating & Debugging in Unicorn

### Interactive Preview Window
```powershell
.venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin
```
Key bindings: `Enter`/`m` (Menu/Confirm), `Esc` (Back), Arrow keys, `Space`. Status bar displays virtual ms, LCD flush count, `theme` ID, and QSPI erase/program counts (`E=` / `P=`).

### Automated Gate Suites (`pytest`)
- `tests/test_gate1_stock.py` — 5 calibration tests on unmodified stock `v1.1.1` (4 themes, Flappy Bird, ABKT+QSPI, `UART 0x60`, hard memory safety traps).
- `tests/test_gate2_live.py` — 12 adversarial tests on custom firmware (default boot + WDT, stackless HardFault, 3-strike boot-loop, early rescue combo, 5-theme cycle + reboot persistence, all `IAMT` opcodes + timeout, stock ABKT/Flappy compat, adversarial fuzzing, 1,000 consecutive updates, `KEY_SCR_HOME` + ABKT regression, Menu canvas preservation + synchronous release on theme/app switch, version metadata + embedded `.rodata` tag).
- `tests/test_gate3_streaming.py` — 4 streaming tests (LZO1X bit-exactness vs stock `0x0803FE2C`, `LiveCanvas` dirty-rect/dedup/disconnect, `CDCTransport` Master-relay wire framing, 30-min virtual-time soak test).

Run all 21 tests (takes ~11 min wall-clock) or filter with `-k`:
```powershell
.venv\Scripts\python.exe -m pytest -v -s
.venv\Scripts\python.exe -m pytest tests/test_gate2_live.py -k "hardware_theme_button" -v -s
```
*(Note: On Windows, Unicorn 2.1.4 prints a harmless `faulthandler` `Windows fatal exception: access violation` stack trace during `mem_map`/`emu_start`; ignore it as long as pytest passes with exit code `0`.)*

### Quick Hardware Notes (Verified Against `v1.1.1`)
- QK80 MK2 LVGL uses **24-bit BGR `lv_color_t` (`{b, g, r}`)** for styles/rects, and **16-bit LE RGB565** for framebuffer `0x20002940`.
- `QSPI1` read uses opcode `0xEB` (Fast Read Quad I/O).
- `USART3` RX ring has only 3 usable slots (`mod 4`); in Unicorn, `emu.pump_uart()` pumps chunks cleanly.
- Stock `eeconfig` writes to `0x080FE800..0x080FFFFF` are buffered in RAM `0x2000132C` and flushed after a **4-second debounce**.
- Key matrix (`UART 0x2A`): `Fn=(5,13)`, `Enter=(3,13)`, `Bksp=(1,14)`, `Esc=(0,0)`, `Space=(5,6)`, `SCR_HOME=(3,14)` (theme button), `Up/Down/Left/Right=(4,14)/(5,15)/(5,14)/(4,15)`.

---

## 8. Lessons Learned: What Works & What Doesn't

Hard-won gotchas encountered while developing and verifying this firmware:

| Issue Encountered | What Happened | What Works Instead |
|---|---|---|
| `lv_color_make` channel order | Passing RGB produced swapped red/blue on LVGL styles and rects. | QK80 MK2 LVGL uses **24-bit BGR (`{b, g, r}`)** for styles/rects (`stock_syms.h`), while LCD framebuffer `0x20002940` uses **16-bit LE RGB565**. |
| `Live → Default+ABKT` heap collision | Stock `0x0801BCD8` is `lv_obj_del_async()` (deferred delete); freeing 224 KB in `dtor` allowed `Default+ABKT` to allocate first and smash `.bss`/`MSP` (`0x2007FCE0`). | Register `wxa_live_page_on_pause` synchronously at `[obj + 0x2C]` (`wxa_page_on_pause` @ `0x0802AB58`) to free `g_live_staging` then `g_live_canvas` in LIFO order *before* the next theme constructs. |
| Master `v1.1.1` `udiv` reset | Sending `outer_w=0` or `outer_h=0` in `IAMT` triggers a hardware divide-by-zero / reset inside stock Master `v1.1.1`. | Always send `outer_w=320, outer_h=173` (keeps `frame_idx == 0`). |
| Tiny control packets dropped | Merging the 20-byte outer header and 12-byte `op=0x02`/`0x03` payload into the first `0xE1` packet broke commit reliability. | Always isolate the 20-byte outer header in the first `0xE1` packet (`offset=0, len=20`), then send `inner` starting at `offset=20`. |
| Unchecked stock `lzo1x_decompress` | Stock `0x0803FE2C` performs zero bounds checks — malformed payloads can corrupt SRAM or HardFault. | Always run strict `lzo1x_validate()` (exact `0x11 0x00 0x00` EOF + bounds checks) first, and enforce `align4(12 + comp_len) + w*h*2 <= 114,688` for partial rects. |
| Theme `5` reverting to `Default` | Stock `wxa_set_theme_palette` resets `theme_id > 4` back to `0`. | `0x0802A9EC` branches to `hook_set_theme_palette_trampoline` (applies monochrome greyscale `#101010`/`#E7E7E7`/`#383838`, keeps `theme_id = 5`, frees buffers on `1..4`) and `0x080317D6` is bumped to `5`. |
| AT32F435 FAP lock | Disabling FAP over SWD triggers an automatic 1 MB internal flash mass-erase, destroying the unextracted 32 KB vendor bootloader. | **Never disable FAP via SWD.** Flash via `cfg.qwertykeys.com` / `UART 0x60` OTA only. |
| `WDT_CMD = 0xAAAA` every superloop pass | Sluggish menu navigation, theme switching, and dropped rapid shortcuts on AT32F435 hardware (Unicorn doesn't model `APB1`→`LICK` sync stalls). | Rate-limit `WDT_CMD = WDT_CMD_RELOAD` by **elapsed time** (`>= 250 ms` / 4 Hz, with immediate feed on first pass) and `live_page_tick()` to `>= 100 ms` (10 Hz) — never a pass-count divider (breaks sparse redraw steps in Unicorn soak). |
| Stock `eeconfig` forgets saved theme 2/3 of the time | In official stock `v1.1.1`, `0x0801665E` branches to `0x0801669C: movs r3, #0` when `pg2` (`0x080FF800`) is erased (`0xFFFFFFFF`), skipping the `memcpy` from valid `pg0` or `pg1` on boot. | Patched `0x0801669C` (`0023` → `1346`, `mov r3, r2`), where `r2` is `1` iff `pg0` or `pg1` is valid and `0` iff all 3 pages are erased. |
| `USART3` RX ring overflow | Stock `USART3` RX ring has only 3 usable slots (`mod 4`). | In Unicorn tests, feed UART chunks through `emu.pump_uart()` rather than flooding the ring in one shot. |
| Windows Unicorn 2.1.4 teardown noise | Prints a `faulthandler` `Windows fatal exception: access violation` trace during `mem_map`/`emu_start` or teardown. | Harmless on Windows Unicorn 2.1.4 as long as `pytest` passes with exit code `0`. |

See also: **[CUSTOM_THEMES_AND_APPS.md](CUSTOM_THEMES_AND_APPS.md)** (if risking a custom on-device Theme/App), **[CONTRIBUTING.md](../CONTRIBUTING.md)**, and **[`qk80mk2/FIRMWARE.md`](https://github.com/Zephyr73/qk80mk2/blob/main/FIRMWARE.md)**.

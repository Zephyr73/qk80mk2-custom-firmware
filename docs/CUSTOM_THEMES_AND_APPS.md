# Creating a Custom On-Device Theme or App (Advanced / At Your Own Risk)

> [!WARNING]
> **Read this first: Almost every project should be a `"Live"` plugin instead!**
>
> Building a plugin for the `"Live"` theme in **[`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins)** gives you:
> - **Zero bricking risk** (no flashing firmware)
> - **Zero QSPI NAND flash wear** (pure SRAM streaming)
> - **Full PC capabilities** (network APIs, album art, media sessions, Python libraries, multilingual `FontChain`)
> - **Instant distribution** via the GitHub Marketplace (no user reflashing)
>
> Only build an on-device AT32F435 **Theme** or **App** if you specifically need **100% standalone offline operation without a host PC** and accept the risk of soft-bricking your display MCU if something faults early in boot.

All ROM/RAM addresses in this guide were verified directly against QK80 MK2 stock PLC firmware **`v1.1.1`** (and cross-referenced with [`FIRMWARE.md`](https://github.com/Zephyr73/qk80mk2/blob/main/FIRMWARE.md) in `Zephyr73/qk80mk2`).

---

## 1. Decision Guide: `"Live"` Plugin vs Custom Theme vs Custom App

| Goal | Recommended Approach | Risk |
|---|---|---|
| Music player, Steam, weather, stats, tickers, virtual pet, notifications | **Plugin for `"Live"`** in [`qk80mk2-plugins`](https://github.com/Zephyr73/qk80mk2-plugins) | None |
| Custom static image/GIF/slideshow without PC running | Stock `ABKT`/`ANIT`/`ANPS` upload via [`qk80mk2`](https://github.com/Zephyr73/qk80mk2) | None |
| Standalone offline clock/face/dashboard cycling under **Themes** | **Custom Theme** (Part A below) | High — firmware flash |
| Standalone offline mini-game or tool under **Apps** | **Custom App** (Part B below) | High — firmware flash |

---

## 2. Non-Negotiable Hardware Safety Rules

Before editing anything under `firmware_src/` or `tools/build_uf2.py`:

1. **Master MCU (`nRF52840`) stays 100% stock.** All custom code lives strictly on the PLC (`AT32F435`).
2. **Never write or erase protected regions:**
   - Bootloader: `0x08000000..0x08007FFF` (32 KB, FAP-protected)
   - Option Bytes / USD: `0x1FFFC000` (**disabling FAP via SWD triggers an automatic 1 MB mass-erase destroying the bootloader**)
   - Wear-leveled `eeconfig`: `0x080FE800..0x080FFFFF` (3 × 2 KB pages)
3. **Hard image size limit:** `<= 0xF6800` (`1,009,664 B`). Link all new C code into `0x080B6800..0x080FE7FF` (~288 KB free).
4. **Keep `SIZEOF(.data) == 0`:** `firmware_src/linker.ld` enforces this with an `ASSERT`. Store all mutable global state in `.bss` (`0x2007A000`, zeroed by `hook_early_boot_wdt()`).
5. **Keep all 3 rescue parachutes and `UART 0x60` intact** (`firmware_src/rescue.c`):
   - Stackless `fault_to_bootloader()` on vectors `3..6`
   - 4 s Independent Watchdog (`WDT`) + 3-strike `ERTC->BPR6` counter
   - Early rescue key combo (`Esc + Backspace + Space` during the first 3 s of boot)
6. **Thumb bit 1 rule:** All ROM/custom function pointers and vector entries **must** have bit 0 set (`addr | 1`).
7. **LVGL color format trap:**
   - `lv_color_make(r, g, b)` for LVGL styles/labels/rects is **24-bit BGR** (`b | (g << 8) | (r << 16)`), **NOT** RGB!
   - LCD framebuffer `0x20002940` and `wxa_img_dsc_t` (`LV_IMG_CF_TRUE_COLOR = 0x12`) are **16-bit LE RGB565**.
8. **Synchronous teardown via `[obj + 0x2C]` (`on_pause`) is mandatory:**
   - Stock `0x0801BCD8` is `lv_obj_del_async()` (deferred delete).
   - If your theme or app allocates heap buffers, timers, or LVGL animations and only frees them in `dtor`, switching straight to `Default + ABKT` causes heap collision past `0x2007FCE0` (smashing `.bss`/`MSP`).
   - Always register `on_pause` at `*(void (**)(void *))((uint8_t *)obj + 0x2Cu)` and clear `*((uint8_t *)obj + 0x30u) = 0u` inside `ctor`. Free buffers in LIFO order and call `lv_anim_del()` inside `on_pause`.
   - In `event_cb`, call `lv_obj_event_base(&my_class, e)` (`0x0801AA2A`) and bail out unless `((const uint8_t *)target)[0x30u] == 0u`.

---

## 3. Part A — Creating a New Custom Theme

Reference implementation: [`firmware_src/live_page.c`](../firmware_src/live_page.c).

You can either **modify/replace `Live` (`theme_id = 5`)** in a personal fork, or **add a 6th theme (`theme_id = 6`)** alongside `Live`:

### Step A1 — Define an `lv_obj_class_t` (Exact 36 Bytes)
```c
const lv_obj_class_t wxa_my_theme_class = {
    .base_class     = LV_OBJ_CLASS,          /* 0x080488CC */
    .constructor_cb = wxa_my_theme_ctor,
    .destructor_cb  = wxa_my_theme_dtor,     /* call on_pause(obj) as idempotent safety net */
    .event_cb       = wxa_my_theme_event,
    .user_data      = NULL,
    .name           = "wxa_my_theme",
    .width_def      = 320,
    .height_def     = 172,
    .flags          = (0x64u << 4),          /* instance_size >= 0x64 so +0x2C / +0x30 exist */
};
```

In `wxa_my_theme_ctor`:
- Set `*((uint8_t *)obj + 0x30u) = 0u;` and register `*(void (**)(void *))((uint8_t *)obj + 0x2Cu) = wxa_my_theme_on_pause;`.
- Call `wxa_obj_set_fullscreen(obj)` (`0x08030214`).
- Create any small persistent child widgets (`LV_LABEL_CLASS @ 0x0804F158`, `STOCK_FONT_16/21/47`) **before** allocating large heap buffers so large buffers sit at the top of the heap and return cleanly on pause.

### Step A2 — Hook the Themes Menu Builder (`0x0803128C..0x080312FB`)
Stock builds the 4-item `"THEM"` menu list:
- `0x0803128C` — item count (`04` → `05` for `Live`, `06` for `Live` + your theme)
- `0x080312A0` / `0x080312A4` — clamp upper bound (`04` → `05` / `06`)
- `0x080312F8` — `bl wxa_menu_add_item` (currently hooked by `hook_themes_menu_finish`)

For a 6th theme, add item index `5` inside `hook_themes_menu_finish`:
```c
uint8_t *item = wxa_menu_add_item(menu_list, 5u);
if (item) {
    *(uint32_t *)(item + 0)    = 0x4D454854u; /* "THEM" */
    *(const char **)(item + 4) = g_my_theme_name;
    item[0x18] = 1u;
}
```
`eeconfig` stores `theme_id` in a 4-bit field (`0..15`, decoded with `ubfx r3, r3, #0, #4` at `0x08031244`), so theme IDs `1..15` persist automatically across reboots.

### Step A3 — Route `theme_id` in `hook_theme_create_obj` (`0x08030C4C`)
Inside `hook_theme_create_obj` in `firmware_src/live_page.c`:
```c
if (CURRENT_THEME_ID == 5) cls = &wxa_live_page_class;
else if (CURRENT_THEME_ID == 6) cls = &wxa_my_theme_class;
```

### Step A4 — Preserve Palette Guard & Hardware Button Wrap
- `0x0802AADC` is already patched to `nop` (`00bf`) so `wxa_set_theme_palette(>4)` does not reset `CURRENT_THEME_ID` back to `0`.
- Update `0x080317D6` (`05` → `06`) so the hardware theme-switching button (`KEY_SCR_HOME`) cycles cleanly through all themes.

---

## 4. Part B — Creating a New Custom App (Verified on Stock `v1.1.1`)

Stock Apps (`Flappy Bird` / `"BIRD"` and `Custom Animation` / `"ANIM"`) follow a 3-point dispatch pattern verified from `v1.1.1` disassembly:

### Step B1 — Add the Entry to the Apps Submenu (`0x080312FE..0x08031332`)
The `"APP"` submenu list lives at `r4 + 0xEC`:
- `0x0803130C`: `movs r1, #2` (`02 21`) — bump byte at `0x0803130C` from `02` → `03` for 3 apps.
- `0x08031328`: `bl 0x08030ADC` (`ff f7 d8 fb`) — replace with `bl hook_apps_menu_add`:
  ```c
  uint8_t *hook_apps_menu_add(void *menu_list, uint32_t idx) {
      uint8_t *item = wxa_menu_add_item(menu_list, 2u);
      if (item) {
          *(uint32_t *)(item + 0)    = 0x5050414Du; /* e.g. "MAPP" (little-endian FourCC) */
          *(const char **)(item + 4) = g_my_app_name;
      }
      return wxa_menu_add_item(menu_list, idx); /* idx == 1 for stock "Custom Animation" */
  }
  ```

### Step B2 — Extend the 6-Entry App ID Dispatch Table (`0x0802E5E4..0x0802E60E`)
Stock loops `r3 = 0..5` over the 6-entry `{ uint32_t fourcc; void (*fn)(void *dev); }` table at `0x0804D4A8`:

| # | FourCC | Stock Entry (Thumb) |
|---:|---|---|
| 0 | `HELP` | `0x08030E7B` |
| 1 | `CHDT` | `0x08030E87` |
| 2 | `CHTM` | `0x08030E93` |
| 3 | `THEM` | `0x080308F9` |
| 4 | `BIRD` | `0x08030ABD` |
| 5 | `ANIM` | `0x08030ACD` |

To register a 7th entry in custom flash (`0x080B6800+`):
1. Define a `const` 7-entry table containing all 6 stock `{fourcc, fn}` pairs verbatim plus `{ MY_FOURCC, my_app_entry }` (where `my_app_entry(void *dev)` calls `wxa_app_launch(dev, MY_FOURCC)` at `0x08030A44`).
2. Patch `0x0802E5F6` (`cmp r3, #6` → `cmp r3, #7`, byte `06` → `07`).
3. Patch the literal-pool pointer at `0x0802E60C` (`a8 d4 04 08`) to the address of your 7-entry table in `0x080B6800+`.

### Step B3 — Intercept `wxa_app_factory` (`0x080309BC`)
`wxa_app_launch(dev, app_id)` (`0x08030A44`) calls `wxa_app_factory(dev, app_id, &out_obj, dry_run)` (`0x080309BC`) **twice**:
1. **`0x08030A54` (`dry_run = 1`):** Validate the `app_id` and return `1` (do **not** allocate yet!).
2. Stock pauses & async-deletes the previous screen (`0x0802AB58` + `0x0801BCD8`).
3. **`0x08030A94` (`dry_run = 0`):** Allocate and initialize your `lv_obj_class_t` (`lv_obj_class_create_obj` + `lv_obj_class_init_obj`), store it in `*out_obj`, and return `1`.

Hook both `bl 0x080309BC` call sites (`0x08030A54` and `0x08030A94`) to handle `MY_FOURCC` while forwarding all other IDs to stock `0x080309BC`.

> [!CAUTION]
> **CRITICAL boot-safety rule for custom apps (`eeconfig` bits `[8:5]`):**
> Stock `0x080309BC` persists `BIRD` (`1`) or `ANIM` (`2`) into `eeconfig` bits `[8:5]` (`bfi r3, r7, #5, #4` at `0x080309FA`), which stock firmware checks at power-on (`tst.w r3, #0x1e0` at `0x0803126A`) to auto-relaunch the app on boot.
> For custom apps, **leave `eeconfig` bits `[8:5]` as `0`!** That guarantees any reboot or crash returns cleanly to the user's selected Theme instead of auto-launching into a failing app.

### Step B4 — Animations, Drawing & Key Input
Verified ROM helpers from stock `v1.1.1` (full table in [`FIRMWARE.md`](https://github.com/Zephyr73/qk80mk2/blob/main/FIRMWARE.md)):
- **Animations:** `lv_anim_init` (`0x0802202C`), `lv_anim_start` (`0x080267C0`), `lv_anim_del` (`0x0802636C`). **Always call `lv_anim_del(var, exec_cb)` inside `on_pause`**, or the timer will dereference freed memory!
- **Drawing:** `lv_draw_rect_dsc_init` (`0x08021CBC`), `lv_draw_rect` (`0x08025958`), `lv_draw_img` (`0x08025E3C`).
- **Key Matrix (`UART 0x2A`):** `KEY_MATRIX_12B` (`0x20001218`, `volatile const uint16_t[6]`) — e.g. `Esc=(0,0)`, `Space=(5,6)`, `Enter=(3,13)`, `Bksp=(1,14)`, `SCR_HOME=(3,14)`, `Up/Down/Left/Right=(4,14)/(5,15)/(5,14)/(4,15)`.
- **Exit behavior:** Pressing `Esc` in stock Apps returns cleanly through `wxa_page_on_pause`.

---

## 5. Part C — Mandatory Verification Checklist Before Flashing Hardware

1. **Whitelist every byte patch:** Add each patched address below `0x080B6800` (with its exact verified stock `v1.1.1` bytes) to `EXPECTED_STOCK_BYTES` in [`tools/build_uf2.py`](../tools/build_uf2.py), and pass `-Wl,-u,<symbol>` for every new hook symbol.
2. **Build & audit:** Run `.venv\Scripts\python.exe tools/build_uf2.py` — confirm:
   - `0` unauthorized byte diffs below `0x080B6800`
   - All patched vector/function pointers have Thumb bit 0 set (`val & 1 == 1`)
   - `SIZEOF(.data) == 0`
   - Total size `<= 0xF6800` (`1,009,664 B`)
   - UF2 round-trip verification passes
3. **Interactive Unicorn preview:** Test navigation, rendering, `Esc` back-out, hardware theme button cycling, and switching directly to/from `Default + ABKT`:
   ```powershell
   .venv\Scripts\python.exe -m emu.viewer build/qk80mk2_plc_live.bin
   ```
4. **Automated Gate 1–3 tests:** Add Unicorn regression tests for your new Theme or App in `tests/` and pass the entire suite:
   ```powershell
   .venv\Scripts\python.exe -m pytest -v -s
   ```
   Verify flat peak heap (no leak across repeated enters/exits), healthy `min_sp`, zero unauthorized flash writes, and intact `UART 0x60` OTA entry.
5. **Hardware smoke test first:** On any new build setup, test `tools/build_uf2.py --smoke-1byte` first and prove clean stock `v1.1.1` recovery. Always flash via a **direct rear motherboard USB port** and keep the official `v1.1.1` `.uf2` ready.

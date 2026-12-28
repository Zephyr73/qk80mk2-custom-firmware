# Changelog

All notable changes to the QK80 MK2 `"Live"` Display Custom Firmware are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the release scheme tracks **both** the official Qwertykeys source firmware and our custom patch version.

---

## Versioning Scheme

```text
v<stock_version>-live.<major>.<minor>.<patch>
```

Example: **`v1.1.1-live.1.1.0`**

| Component | Meaning | When It Bumps |
|---|---|---|
| `<stock_version>` (`1.1.1`) | Official Qwertykeys QK80 MK2 PLC (`AT32F435`) base firmware version | Rebasing onto a newer official PLC release from Qwertykeys |
| `<major>` (`1`) | Custom patch major version | Breaking change to the `IAMT` wire protocol or host contract |
| `<minor>` (`1`) | Custom patch minor version | New firmware feature or behavior change (backward-compatible) |
| `<patch>` (`0`) | Custom patch fix version | Bugfix, safety tightening, or internal cleanup |

- Single source of truth: [`VERSION.json`](VERSION.json) (PEP 440 mirror in `pyproject.toml`: `<major>.<minor>.<patch>+plc<stock_version>`).
- Embedded self-identifying string inside `live_ext` `.rodata`: `QK80MK2_LIVE_FW=v<stock>-live.<major>.<minor>.<patch>`.
- Inspect any `.uf2` or `.bin` image with:
  ```powershell
  .venv\Scripts\python.exe tools/build_uf2.py --inspect path\to\qk80mk2_plc_v1.1.1-live.1.1.0.uf2
  ```

---

## [v1.1.1-live.1.1.1] - 2026-12-27

**Source Base:** QK80 MK2 PLC `v1.1.1` (`2025-03-21`, raw `.bin` SHA-256 `bd0ab7aeedc7f74854a36e0fa722d2bcaef15400787c9b9e3664b11d8f97a603`) · **Custom Patch:** `live.1.1.1` · **Release UF2:** `qk80mk2_plc_v1.1.1-live.1.1.1.uf2`

### Fixed
- **Input, menu & theme-switching lag on AT32F435 hardware:** `hook_superloop_tick()` previously wrote `WDT_CMD = 0xAAAA` (`0x40003000`) and called `live_page_tick()` on every superloop pass (thousands of times per second). Each AT32F435 `WDT_CMD` write synchronizes into the slow ~40 kHz `LICK` clock domain, starving key scanning, menu entry/exit, navigation, and rapid theme switching.
  - Rate-limited `WDT_CMD = WDT_CMD_RELOAD` to **4 Hz** (`>= 250 ms` via unsigned elapsed check against `stock_rtc_get_ms()`, with an immediate reload on the first superloop pass) — preserving a 16× safety margin inside the 4 s watchdog timeout.
  - Rate-limited `live_page_tick(now)` to **10 Hz** (`>= 100 ms`).
  - Kept the 2 s `ERTC->BPR6` clear and 3 s early rescue combo (`Esc + Backspace + Space`) checked cleanly on boot.
  - Confirmed stock-like responsiveness on physical QK80 MK2 hardware.

### Technical Details
- **Whitelisted stock diffs:** `43` changed bytes across `17` contiguous ranges (Master `nRF52840` stays 100% stock; zero new patch sites).
- **Custom extension (`live_ext`):** `4,140 B` @ `0x080B6800` · **Static `.bss`:** `124 B` @ `0x2007A000` (`+8 B` for `g_last_wdt_feed_ms` and `g_last_live_tick_ms`) · **`SIZEOF(.data)`:** `0 B`.

### Verification
- `tools/build_uf2.py --release`: 0 unexpected stock diffs, UF2 round-trip OK, embedded tag `QK80MK2_LIVE_FW=v1.1.1-live.1.1.1` verified.
- Unicorn WDT reload rate: reduced from ~8,000 reloads/s to **4 reloads / 1,000 ms idle** (**2 reloads across 5 rapid theme taps**).
- Full Gate 1–3 regression & 30-minute virtual-time soak suite (`pytest -v -s`): **21/21 passed**.

---

## [v1.1.1-live.1.1.0] - 2026-12-27

**Source Base:** QK80 MK2 PLC `v1.1.1` (`2025-03-21`, raw `.bin` SHA-256 `bd0ab7aeedc7f74854a36e0fa722d2bcaef15400787c9b9e3664b11d8f97a603`) · **Custom Patch:** `live.1.1.0` · **Release UF2:** `qk80mk2_plc_v1.1.1-live.1.1.0.uf2` (published on [GitHub Releases](https://github.com/Zephyr73/qk80mk2-custom-firmware/releases/tag/v1.1.1-live.1.1.0); or staged locally into gitignored `releases/` via `tools/build_uf2.py --release`)

### Added
- **Menu canvas preservation (`g_live_canvas_valid`):** opening the keyboard Menu (`Fn + Enter`) while on `"Live"` (`theme_id = 5`) keeps `g_live_canvas` (`110 KB`) and `g_live_staging` (`112 KB`) intact in SRAM, restoring the full `320×172` streamed image in **0 ms** on exit without waiting for a PC resend.
- **Silent background stream updates in Menu:** `IAMT` pixel updates and `op=0x03` heartbeats received while the Menu is open update `g_live_canvas` silently without disturbing the Menu UI.
- **Automatic Menu stream expiry:** `live_page_tick()` expires `g_live_canvas_valid` after `timeout_s` if the PC stops sending while the Menu is open, so closing the Menu shows the clean big-clock screensaver instead of a stale frame.
- **Synchronous release hooks before theme/app transitions:**
  - `hook_menu_set_theme` (`0x08030922`) calls `live_buffers_release()` synchronously before switching to stock themes `1..4` via the Menu.
  - `hook_app_create` (`0x08030A94`) calls `live_buffers_release()` synchronously before launching `Flappy Bird` / `Custom Animation`.
- **Dual-version release & audit tooling:**
  - Added [`VERSION.json`](VERSION.json) and this `CHANGELOG.md`.
  - Embedded `QK80MK2_LIVE_FW=v1.1.1-live.1.1.0` in `live_ext` `.rodata` (0 B RAM, 0 B `.data`, 0 extra stock patch bytes).
  - `tools/build_uf2.py` now enforces the expected stock `v1.1.1` SHA-256, outputs versioned `build/qk80mk2_plc_v1.1.1-live.1.1.0.uf2`, and supports `--version` and `--inspect <path>`.
  - Added `test_gate2_menu_preserves_live_canvas_and_releases_on_switch` and `test_gate2_version_metadata_embedded_and_synced`.

### Changed
- `live/canvas.py`: added `full_rect_threshold=0.35` (promotes large dirty rects to full frames), `invalidate()`, `keyframes` stat counter, and kept periodic keyframes off by default (`keyframe_interval_s=0.0`).
- Release image filename is now versioned (`qk80mk2_plc_v1.1.1-live.1.1.0.uf2`, replacing unversioned `qk80mk2_plc_live.uf2`) and published exclusively via GitHub Releases CI/CD (`.github/workflows/release.yml`).

### Fixed
- Fixed black-border / missing-album-art corruption after pressing `Fn + Enter` to open the keyboard Menu and returning to `"Live"`.
- Guarded `wxa_live_page_on_pause()` pointer clears (`if (obj && g_live_page_obj == obj)`) so deferred `lv_obj_del_async()` destruction of an older page cannot clobber a newly created `Live` page.

### Technical Details
- **Whitelisted stock diffs:** `43` changed bytes across `17` contiguous ranges (Master `nRF52840` stays 100% stock).
- **Custom extension (`live_ext`):** `4,100 B` @ `0x080B6800` · **Static `.bss`:** `116 B` @ `0x2007A000` · **`SIZEOF(.data)`:** `0 B`.
- **Total image size:** `718,852 B` (`0xAF804`) / limit `0xF6800` (`71.2%`).
- **UF2 SHA-256:** `f98e745e5919f34f3f02ab45414376a99d8de791988a24cb2e75292e79a60abb`.

### Verification
- `tools/build_uf2.py`: 0 unexpected diffs, UF2 round-trip verified, embedded version banner verified.
- Full Gate 1–3 Unicorn suite (`pytest -v -s`): **21/21 passed** (all 3 rescue parachutes, 5× Menu open/close cycles, `Live → Menu → Default+ABKT`, `Live → Menu → Apps → Flappy Bird`, Menu timeout, and 30-min virtual-time soak with flat heap and 0 QSPI writes).

---

## [v1.1.1-live.1.0.0] - 2026-12-27

**Source Base:** QK80 MK2 PLC `v1.1.1` (`2025-03-21`, raw `.bin` SHA-256 `bd0ab7aeedc7f74854a36e0fa722d2bcaef15400787c9b9e3664b11d8f97a603`) · **Custom Patch:** `live.1.0.0` · **Previous UF2:** `qk80mk2_plc_live.uf2` (SHA-256 `92908fdcb818d0990012c6856ac9ec0befe07d2db9ec3a0915f2c233376c85c2`)

### Added
- **5th theme: `Themes → Live` (`theme_id = 5`):** preserves all 4 stock themes (`Default`, `Code`, `Meow`, `Eva`), `Flappy Bird`, `Custom Animation`, 7×7 dot matrix, and official OTA updates.
- **Pure-black big-clock screensaver:** renders `HH:MM:SS` using stock `STOCK_FONT_47` on `#000000` with muted customizable `STOCK_FONT_16` bottom status text.
- **Hardware theme button integration:** cycles `Default → Code → Meow → Eva → Live → Default` (`0x080317D6`: `4 -> 5`).
- **Zero-flash-wear SRAM `IAMT` streaming (`type = 0x80`):**
  - `op=0x00` raw RGB565 LE dirty rects, `op=0x01` strict bounds-checked `lzo1x_validate()` + stock `0x0803FE2C`, `op=0x02` disconnect, `op=0x03` heartbeat, `op=0x04` standby config (`timeout_s` `1..3600` + ASCII status).
  - Table-driven CRC-16/CCITT-FALSE verification; 0 QSPI NAND erases/writes; 0 `"Loading..."` overlays.
- **3 hardware rescue parachutes:**
  1. Stackless `fault_to_bootloader()` on `HardFault` / `MemManage` / `BusFault` / `UsageFault`.
  2. 4 s Independent Watchdog (`WDT`) + 3-strike boot-loop counter (`ERTC->BPR6`).
  3. Early rescue key combo (`Esc + Backspace + Space` during the first 3 s of boot).
- **Synchronous `wxa_live_page_on_pause` (`[obj + 0x2C]`):** LIFO free of `g_live_staging` and `g_live_canvas` before the next theme allocates (prevents `Live → Default+ABKT` heap collision past `0x2007FCE0`).
- **Unicorn AT32F435 emulator (`emu/`), interactive viewer, and Gate 1–3 regression/fuzz/soak suite.**

### Technical Details
- **Whitelisted stock diffs:** `36` changed bytes across `15` contiguous ranges (Master `nRF52840` stays 100% stock).
- **Custom extension (`live_ext`):** `3,800 B` @ `0x080B6800` · **Static `.bss`:** `116 B` @ `0x2007A000` · **Total size:** `718,552 B` (`0xAF6D8`).

### Verification
- Verified across 19/19 automated Unicorn Gate 1–3 tests and on physical QK80 MK2 hardware (including 1-byte smoke test round-trip, hardware theme-button cycling, live USB CDC streaming, and clean revert to stock `v1.1.1`).

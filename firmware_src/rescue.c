#include "stock_syms.h"

#ifndef FW_VERSION_STR
#define FW_VERSION_STR "v1.1.1-live.0.0.0-dev"
#endif

/* Self-identifying version tag in live_ext .rodata (0 bytes RAM / .data) */
const char g_live_fw_version[] __attribute__((used, section(".rodata.fw_version"))) =
    "QK80MK2_LIVE_FW=" FW_VERSION_STR;

extern uint8_t __custom_bss_start[];
extern uint8_t __custom_bss_end[];

static uint32_t g_boot_start_ms;
static uint32_t g_last_wdt_feed_ms;
static uint32_t g_last_live_tick_ms;
static uint8_t  g_boot_ts_init;
static uint8_t  g_boot_healthy;

/* Zero-stack fault parachute: HardFault / MemManage / BusFault / UsageFault
 * (vector slots 3..6) jump here directly, unlock PWC, clear BPR6, write
 * bootloader OTA magic 0xF04669EF into ERTC->BPR5, and trigger SYSRESETREQ.
 * Safe even if SP is completely corrupted! */
void __attribute__((naked, noreturn, section(".text.fault_to_bootloader")))
fault_to_bootloader(void) {
    __asm volatile(
        "cpsid  i\n"
        /* PWC->CTRL |= PWC_CTRL_BPWEN (0x100) */
        "ldr    r0, =0x40007000\n"
        "ldr    r1, [r0]\n"
        "orr    r1, r1, #0x100\n"
        "str    r1, [r0]\n"
        /* ERTC->BPR6 = 0 (reset boot-loop counter) */
        "ldr    r0, =0x40002868\n"
        "movs   r1, #0\n"
        "str    r1, [r0]\n"
        /* ERTC->BPR5 = 0xF04669EF (vendor UART OTA bootloader magic) */
        "ldr    r0, =0x40002864\n"
        "ldr    r1, =0xF04669EF\n"
        "str    r1, [r0]\n"
        "dsb    sy\n"
        /* SCB->AIRCR = 0x05FA0004 (SYSRESETREQ) */
        "ldr    r0, =0xE000ED0C\n"
        "ldr    r1, =0x05FA0004\n"
        "str    r1, [r0]\n"
        "dsb    sy\n"
        "1: b   1b\n"
    );
}

static void zero_custom_bss(void) {
    uint32_t *p = (uint32_t *)(void *)__custom_bss_start;
    uint32_t *end = (uint32_t *)(void *)__custom_bss_end;
    while (p < end) {
        *p++ = 0u;
    }
}

/* Replaces `bl #0x080193EA` at 0x08016DE6 (early in main(), right after PWC/ERTC init). */
void hook_early_boot_wdt(void) {
    zero_custom_bss();
    live_state_init();

    /* Unlock backup domain and increment boot-loop strike counter (ERTC->BPR6) */
    PWC_CTRL |= PWC_CTRL_BPWEN;
    uint32_t strikes = ERTC_BPR6 + 1u;
    ERTC_BPR6 = strikes;

    if (strikes >= 3u) {
        fault_to_bootloader();
    }

    /* Configure & start AT32F435 Independent Watchdog (WDT) for ~4.0 seconds.
     * LICK nominal 40 kHz; DIV=4 -> /64 (625 Hz); RLD=2500 -> 4000 ms. */
    WDT_CMD = WDT_CMD_UNLOCK;
    WDT_DIV = 4u;
    WDT_RLD = 2500u;
    WDT_CMD = WDT_CMD_RELOAD;
    WDT_CMD = WDT_CMD_ENABLE;

    /* Run original stock init step */
    stock_boot_step_080193ea();
}

/* Replaces `0x0803D093` no-op callback pointer at 0x08047BA0 (runs every superloop pass). */
void hook_superloop_tick(void *dev) {
    (void)dev;

    uint32_t now = stock_rtc_get_ms();

    /* Time-based rate limiting for WDT feed and Live housekeeping.
     * On AT32F435, writing WDT_CMD (0x40003000) synchronizes into the slow ~40 kHz
     * LICK domain (up to ~100-125 us per write). Writing it every superloop pass
     * starves key scanning, menu navigation, and theme switching on real hardware.
     * Feed WDT at 4 Hz (every 250 ms — 16x margin inside the 4 s timeout). */
    if (!g_boot_ts_init) {
        g_boot_start_ms     = now;
        g_last_wdt_feed_ms  = now;
        g_last_live_tick_ms = now;
        g_boot_ts_init      = 1u;
        WDT_CMD = WDT_CMD_RELOAD;
    } else if ((uint32_t)(now - g_last_wdt_feed_ms) >= 250u) {
        g_last_wdt_feed_ms = now;
        WDT_CMD = WDT_CMD_RELOAD;
    }

    uint32_t elapsed = now - g_boot_start_ms;

    /* After 2 seconds of healthy superloop execution, clear the boot-loop counter */
    if (!g_boot_healthy && elapsed >= 2000u) {
        g_boot_healthy = 1u;
        PWC_CTRL |= PWC_CTRL_BPWEN;
        ERTC_BPR6 = 0u;
    }

    /* Early rescue key combo (Esc + Bksp + Space) held during first 3 seconds of boot:
     *   Esc   = row 0, col 0  (0x20001218 + 0)
     *   Bksp  = row 1, col 14 (0x20001218 + 2)
     *   Space = row 5, col 6  (0x20001218 + 10) */
    if (elapsed < 3000u) {
        uint16_t r0 = KEY_MATRIX_12B[0];
        uint16_t r1 = KEY_MATRIX_12B[1];
        uint16_t r5 = KEY_MATRIX_12B[5];
        if ((r0 & (1u << 0)) && (r1 & (1u << 14)) && (r5 & (1u << 6))) {
            fault_to_bootloader();
        }
    }

    /* Periodic Live theme housekeeping (idle timeout + clock refresh) at 10 Hz */
    if ((uint32_t)(now - g_last_live_tick_ms) >= 100u) {
        g_last_live_tick_ms = now;
        live_page_tick(now);
    }
}

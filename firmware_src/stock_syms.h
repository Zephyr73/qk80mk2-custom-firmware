#ifndef QK80_STOCK_SYMS_H
#define QK80_STOCK_SYMS_H

#include <stdint.h>
#include <stddef.h>

/* Screen dimensions */
#define LCD_WIDTH               320u
#define LCD_HEIGHT              172u
#define LIVE_CANVAS_BYTES       (LCD_WIDTH * LCD_HEIGHT * 2u)   /* 110,080 B */
#define LIVE_HDR_BYTES          12u
#define LIVE_STAGING_SIZE       (112u * 1024u)                  /* 114,688 B */

/* Hardware registers */
#define PWC_CTRL                (*(volatile uint32_t *)0x40007000u)
#define PWC_CTRL_BPWEN          (1u << 8)

#define ERTC_BPR5               (*(volatile uint32_t *)0x40002864u)
#define ERTC_BPR6               (*(volatile uint32_t *)0x40002868u)
#define BOOTLOADER_OTA_MAGIC    0xF04669EFu

#define WDT_CMD                 (*(volatile uint32_t *)0x40003000u)
#define WDT_DIV                 (*(volatile uint32_t *)0x40003004u)
#define WDT_RLD                 (*(volatile uint32_t *)0x40003008u)
#define WDT_STS                 (*(volatile uint32_t *)0x4000300Cu)
#define WDT_CMD_UNLOCK          0x5555u
#define WDT_CMD_RELOAD          0xAAAAu
#define WDT_CMD_ENABLE          0xCCCCu

#define SCB_AIRCR               (*(volatile uint32_t *)0xE000ED0Cu)
#define SCB_AIRCR_SYSRESETREQ   0x05FA0004u

/* Verified stock SRAM globals */
#define KEY_MATRIX_12B          ((volatile const uint16_t *)0x20001218u)
#define THEME_PALETTE_BG        ((volatile uint8_t *)0x2001E014u)
#define CURRENT_THEME_ID        (*(volatile int8_t *)0x2001E017u)
#define THEME_PALETTE_FG        ((volatile uint8_t *)0x2001E018u)
#define THEME_PALETTE_SEC       ((volatile uint8_t *)0x2001E01Cu)
#define LIVE_THEME_ID           5

/* LVGL constants (verified from v1.1.1 disassembly) */
#define LV_IMG_CF_TRUE_COLOR    0x12u  /* RGB565 (LVHX) */
#define LV_EVENT_DELETE         0x0Eu
#define LV_EVENT_DRAW_MAIN      0x18u
#define LV_OBJ_FLAG_HIDDEN      (1u << 0)

#define LV_STYLE_ALIGN          0x0Au
#define LV_STYLE_TEXT_COLOR     0x58u
#define LV_STYLE_TEXT_FONT      0x5Au
#define LV_ALIGN_CENTER         9u

/* Exact 36-byte lv_obj_class_t layout verified from v1.1.1 */
typedef struct lv_obj_class_s {
    const struct lv_obj_class_s *base_class;
    void (*constructor_cb)(const struct lv_obj_class_s *class_p, void *obj);
    void (*destructor_cb)(const struct lv_obj_class_s *class_p, void *obj);
    void (*event_cb)(const struct lv_obj_class_s *class_p, void *e);
    void *user_data;
    const char *name;
    int32_t width_def;
    int32_t height_def;
    uint32_t flags; /* instance_size = (flags >> 4) & 0xFFFF */
} lv_obj_class_t;

/* Stock image descriptor passed to wxa_prepare_img_draw_dsc (0x08030F54) */
typedef struct {
    const uint8_t *data;  /* +0x00 */
    const uint8_t *alpha; /* +0x04 */
    uint16_t stride;      /* +0x08 */
    uint8_t cf;           /* +0x0A */
    uint8_t pad;          /* +0x0B */
    uint16_t w;           /* +0x0C */
    uint16_t h;           /* +0x0E */
} wxa_img_dsc_t;

/* Stock LVGL coordinate box */
typedef struct {
    int32_t x1;
    int32_t y1;
    int32_t x2;
    int32_t y2;
} lv_area_t;

/* Stock classes */
#define LV_OBJ_CLASS            ((const lv_obj_class_t *)0x080488CCu)
#define LV_LABEL_CLASS          ((const lv_obj_class_t *)0x0804F158u)
#define STOCK_FONT_16           ((const void *)0x080488A8u)
#define STOCK_FONT_21           ((const void *)0x0804F120u)
#define STOCK_FONT_47           ((const void *)0x0804F190u)

/* Helper for Thumb function pointers */
#define THUMB_FN(type, addr)    ((type)((addr) | 1u))

/* Stock library & OS functions */
#define stock_malloc            THUMB_FN(void *(*)(uint32_t), 0x0800960Cu)
#define stock_free              THUMB_FN(void (*)(void *), 0x0800961Cu)
#define stock_memcpy            THUMB_FN(void *(*)(void *, const void *, uint32_t), 0x080084CCu)
#define stock_memset            THUMB_FN(void *(*)(void *, int, uint32_t), 0x08008600u)
#define stock_rtc_get_ms        THUMB_FN(uint32_t (*)(void), 0x080195E4u)
#define stock_rtc_get_unix_time THUMB_FN(uint64_t (*)(void), 0x08010FA8u)
#define stock_boot_step_080193ea THUMB_FN(void (*)(void), 0x080193EAu)
#define stock_uart_send_ack     THUMB_FN(void (*)(uint8_t, uint8_t), 0x080409EEu)
#define stock_lzo1x_decompress  THUMB_FN(int (*)(const uint8_t *, uint32_t, uint8_t *, uint32_t *), 0x0803FE2Cu)

/* Stock LVGL & wxa_* functions */
#define lv_obj_class_create_obj THUMB_FN(void *(*)(const lv_obj_class_t *, void *), 0x0801A92Cu)
#define lv_obj_class_init_obj   THUMB_FN(void (*)(void *), 0x0801F9F0u)
#define lv_obj_event_base       THUMB_FN(uint8_t (*)(const lv_obj_class_t *, void *), 0x0801AA2Au)
#define lv_obj_invalidate_area  THUMB_FN(void (*)(void *, const lv_area_t *), 0x0801BECCu)
#define lv_obj_invalidate       THUMB_FN(void (*)(void *), 0x0801C014u)
#define lv_obj_add_flag         THUMB_FN(void (*)(void *, uint32_t), 0x0801D164u)
#define lv_obj_clear_flag       THUMB_FN(void (*)(void *, uint32_t), 0x0801D1F4u)
#define lv_obj_set_local_style_prop THUMB_FN(void (*)(void *, uint8_t, uint32_t, uint32_t), 0x0801FB0Cu)
#define lv_obj_set_pos          THUMB_FN(void (*)(void *, int32_t, int32_t), 0x0801FC7Au)
#define lv_obj_set_y            THUMB_FN(void (*)(void *, int32_t), 0x0801FC4Au)
#define lv_obj_set_width        THUMB_FN(void (*)(void *, int32_t), 0x0801FC8Eu)
#define lv_label_set_text       THUMB_FN(void (*)(void *, const char *), 0x0803A6F6u)
#define lv_event_get_draw_ctx   THUMB_FN(void *(*)(void *), 0x0801AC34u)
#define lv_draw_rect_dsc_init   THUMB_FN(void (*)(void *), 0x08021CBCu)
#define lv_draw_rect            THUMB_FN(void (*)(void *, const void *, const lv_area_t *), 0x08025958u)
#define lv_draw_img             THUMB_FN(void (*)(void *, const void *, const lv_area_t *, const void *), 0x08025E3Cu)

#define wxa_obj_set_fullscreen  THUMB_FN(void (*)(void *), 0x08030214u)
#define wxa_prepare_img_draw_dsc THUMB_FN(int (*)(void *, const wxa_img_dsc_t *), 0x08030F54u)
#define wxa_menu_add_item       THUMB_FN(uint8_t *(*)(void *, uint32_t), 0x08030ADCu)
#define stock_wxa_app_create    THUMB_FN(int (*)(void *, uint32_t, void **, uint32_t), 0x080309BCu)

/* Cross-module interfaces inside firmware_src */
void fault_to_bootloader(void) __attribute__((naked, noreturn, section(".text.fault_to_bootloader")));
void live_state_init(void);
void live_proto_reset(void);
void live_buffers_release(void);
void live_page_tick(uint32_t now_ms);
int  live_uart_intercept(const uint8_t *pkt);
int  live_handle_theme_palette(uint8_t theme_id);

extern const lv_obj_class_t wxa_live_page_class;

/* Shared live theme state (lives in 4 KB static .bss @ 0x2007A000) */
extern void     *g_live_page_obj;
extern void     *g_live_status_lbl;
extern void     *g_live_clock_lbl;
extern uint8_t  *g_live_canvas;
extern uint8_t  *g_live_staging;
extern uint32_t  g_live_timeout_ms;
extern uint32_t  g_live_last_pkt_ms;
extern uint32_t  g_live_last_clock_sec;
extern uint8_t   g_live_stream_active;
extern uint8_t   g_live_canvas_valid;
extern uint8_t   g_live_disconnected;
extern char      g_live_custom_status[64];

static inline uint32_t lv_color_make(uint8_t r, uint8_t g, uint8_t b) {
    /* Verified from wxa_set_theme_palette (0x0802AA1C) & wxa_waitop_page (0x0803075E):
     * QK80 MK2 LVGL uses 3-byte BGR lv_color_t { b, g, r } (e.g. Default bg = F5 EB E8 -> #E8EBF5). */
    return (uint32_t)b | ((uint32_t)g << 8) | ((uint32_t)r << 16);
}

#endif /* QK80_STOCK_SYMS_H */

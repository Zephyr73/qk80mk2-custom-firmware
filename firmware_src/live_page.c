#include "stock_syms.h"

/* Static state in 4 KB .bss @ 0x2007A000 (zeroed by hook_early_boot_wdt) */
void     *g_live_page_obj;
void     *g_live_title_lbl;
void     *g_live_status_lbl;
void     *g_live_clock_lbl;
uint8_t  *g_live_canvas;
uint8_t  *g_live_staging;
uint32_t  g_live_timeout_ms;
uint32_t  g_live_last_pkt_ms;
uint32_t  g_live_last_clock_sec;
uint8_t   g_live_stream_active;
uint8_t   g_live_disconnected;
char      g_live_custom_status[64];

static const char g_default_status[] = "Waiting for PC stream...";
static const char g_live_menu_name[] = "Live";
static const char g_live_cls_name[]  = "wxa_live_page";

void live_state_init(void) {
    g_live_timeout_ms = 10000u;
    uint32_t i = 0;
    while (g_default_status[i] != '\0' && i < sizeof(g_live_custom_status) - 1u) {
        g_live_custom_status[i] = g_default_status[i];
        i++;
    }
    g_live_custom_status[i] = '\0';
}

static void format_hhmmss(uint32_t unix_sec, char out[9]) {
    uint32_t sod = unix_sec % 86400u;
    uint32_t hh  = sod / 3600u;
    uint32_t mm  = (sod % 3600u) / 60u;
    uint32_t ss  = sod % 60u;
    out[0] = (char)('0' + (hh / 10u));
    out[1] = (char)('0' + (hh % 10u));
    out[2] = ':';
    out[3] = (char)('0' + (mm / 10u));
    out[4] = (char)('0' + (mm % 10u));
    out[5] = ':';
    out[6] = (char)('0' + (ss / 10u));
    out[7] = (char)('0' + (ss % 10u));
    out[8] = '\0';
}

static void *create_styled_label(void *parent, const char *text, const void *font, uint32_t color, int32_t y_ofs) {
    void *lbl = lv_obj_class_create_obj(LV_LABEL_CLASS, parent);
    if (!lbl) return NULL;
    lv_obj_class_init_obj(lbl);
    lv_label_set_text(lbl, text);
    lv_obj_set_local_style_prop(lbl, LV_STYLE_TEXT_FONT, (uint32_t)font, 0u);
    lv_obj_set_local_style_prop(lbl, LV_STYLE_TEXT_COLOR, color, 0u);
    lv_obj_set_local_style_prop(lbl, LV_STYLE_ALIGN, LV_ALIGN_CENTER, 0u);
    lv_obj_set_y(lbl, y_ofs);
    return lbl;
}

/* Synchronous release callback invoked by wxa_page_on_pause() (0x0802AB58)
 * BEFORE lv_obj_del_async() and BEFORE the next theme's constructor runs.
 * Frees staging then canvas (LIFO) so peak SRAM never overlaps Default+ABKT! */
static void wxa_live_page_on_pause(void *obj) {
    (void)obj;

    g_live_page_obj      = NULL;
    g_live_title_lbl     = NULL;
    g_live_status_lbl    = NULL;
    g_live_clock_lbl     = NULL;
    g_live_stream_active = 0u;
    g_live_disconnected  = 0u;

    if (g_live_staging) {
        stock_free(g_live_staging);
        g_live_staging = NULL;
    }
    if (g_live_canvas) {
        stock_free(g_live_canvas);
        g_live_canvas = NULL;
    }
}

static void wxa_live_page_ctor(const lv_obj_class_t *class_p, void *obj) {
    (void)class_p;
    if (!obj) return;

    /* Register synchronous pause hook matching stock wxa_page_on_pause (0x0802AB58) */
    *((uint8_t *)obj + 0x30u) = 0u;
    *(void (**)(void *))((uint8_t *)obj + 0x2Cu) = wxa_live_page_on_pause;

    wxa_obj_set_fullscreen(obj);

    g_live_page_obj       = obj;
    g_live_stream_active  = 0u;
    g_live_disconnected   = 0u;
    g_live_last_pkt_ms    = stock_rtc_get_ms();
    g_live_last_clock_sec = 0xFFFFFFFFu;

    /* Create the 3 small standby labels BEFORE allocating the 224 KB buffers so
     * canvas+staging sit at the top of the heap and return cleanly on pause. */
    g_live_title_lbl  = create_styled_label(obj, "LIVE DISPLAY", STOCK_FONT_21, lv_color_make(0xE6, 0xED, 0xF3), -34);
    g_live_status_lbl = create_styled_label(obj, g_live_custom_status, STOCK_FONT_16, lv_color_make(0x8B, 0x94, 0x9E), 2);

    uint32_t now_sec = (uint32_t)stock_rtc_get_unix_time();
    char clock_buf[9];
    format_hhmmss(now_sec, clock_buf);
    g_live_clock_lbl  = create_styled_label(obj, clock_buf, STOCK_FONT_16, lv_color_make(0x58, 0xA6, 0xFF), 36);
    g_live_last_clock_sec = now_sec;

    /* Dynamically allocate 110 KB active canvas + 112 KB staging buffer ONLY while Live is active.
     * Ensures 0 extra RAM usage on stock themes (Default/Code/Meow/Eva). */
    g_live_canvas  = (uint8_t *)stock_malloc(LIVE_CANVAS_BYTES);
    g_live_staging = (uint8_t *)stock_malloc(LIVE_STAGING_SIZE);
    if (g_live_canvas) {
        stock_memset(g_live_canvas, 0, LIVE_CANVAS_BYTES);
    }
}

static void wxa_live_page_dtor(const lv_obj_class_t *class_p, void *obj) {
    (void)class_p;
    /* Idempotent safety net in case deleted without calling wxa_page_on_pause() */
    wxa_live_page_on_pause(obj);
}

static void wxa_live_page_event(const lv_obj_class_t *class_p, void *e) {
    (void)class_p;
    if (!e) return;

    if (lv_obj_event_base(&wxa_live_page_class, e) != 1u) {
        return;
    }

    uint16_t code = (*(const uint16_t *)((const uint8_t *)e + 8)) & 0x7FFFu;
    if (code != LV_EVENT_DRAW_MAIN) {
        return;
    }

    const uint8_t *target = *(const uint8_t * const *)e;
    if (!target || target[0x30u] != 0u) {
        return;
    }

    void *draw_ctx = lv_event_get_draw_ctx(e);
    if (!draw_ctx) return;

    lv_area_t coords;
    coords.x1 = 0;
    coords.y1 = 0;
    coords.x2 = (int32_t)(LCD_WIDTH - 1u);
    coords.y2 = (int32_t)(LCD_HEIGHT - 1u);

    if (g_live_stream_active && g_live_canvas) {
        wxa_img_dsc_t img;
        img.data   = g_live_canvas;
        img.alpha  = NULL;
        img.stride = (uint16_t)(LCD_WIDTH * 2u);
        img.cf     = LV_IMG_CF_TRUE_COLOR;
        img.pad    = 0u;
        img.w      = LCD_WIDTH;
        img.h      = LCD_HEIGHT;

        uint8_t dsc_buf[128];
        stock_memset(dsc_buf, 0, sizeof(dsc_buf));
        wxa_prepare_img_draw_dsc(dsc_buf, &img);
        lv_draw_img(draw_ctx, dsc_buf + 0x18, &coords, dsc_buf + 0x38);
    } else {
        /* Draw crisp dark slate background (#0E1117) behind standby labels */
        uint8_t rect_dsc[128];
        lv_draw_rect_dsc_init(rect_dsc);
        uint32_t bg = lv_color_make(0x0E, 0x11, 0x17);
        rect_dsc[0x21] = (uint8_t)(bg & 0xFFu);         /* B */
        rect_dsc[0x22] = (uint8_t)((bg >> 8) & 0xFFu);  /* G */
        rect_dsc[0x23] = (uint8_t)((bg >> 16) & 0xFFu); /* R */
        lv_draw_rect(draw_ctx, rect_dsc, &coords);
    }
}

void live_page_tick(uint32_t now_ms) {
    if (!g_live_page_obj) {
        return;
    }

    if (g_live_stream_active) {
        if ((now_ms - g_live_last_pkt_ms) >= g_live_timeout_ms) {
            g_live_stream_active = 0u;
            g_live_disconnected  = 1u;
            if (g_live_title_lbl)  lv_obj_clear_flag(g_live_title_lbl, LV_OBJ_FLAG_HIDDEN);
            if (g_live_status_lbl) {
                lv_label_set_text(g_live_status_lbl, "Stream disconnected");
                lv_obj_clear_flag(g_live_status_lbl, LV_OBJ_FLAG_HIDDEN);
            }
            if (g_live_clock_lbl)  lv_obj_clear_flag(g_live_clock_lbl, LV_OBJ_FLAG_HIDDEN);
            lv_obj_invalidate(g_live_page_obj);
        }
        return;
    }

    /* Update standby clock once per second */
    uint32_t now_sec = (uint32_t)stock_rtc_get_unix_time();
    if (now_sec != g_live_last_clock_sec && g_live_clock_lbl) {
        g_live_last_clock_sec = now_sec;
        char clock_buf[9];
        format_hhmmss(now_sec, clock_buf);
        lv_label_set_text(g_live_clock_lbl, clock_buf);
    }
}

/* Exact 36-byte lv_obj_class_t for the 5th theme "Live" */
const lv_obj_class_t wxa_live_page_class = {
    .base_class     = LV_OBJ_CLASS,
    .constructor_cb = wxa_live_page_ctor,
    .destructor_cb  = wxa_live_page_dtor,
    .event_cb       = wxa_live_page_event,
    .user_data      = NULL,
    .name           = g_live_cls_name,
    .width_def      = (int32_t)LCD_WIDTH,
    .height_def     = (int32_t)LCD_HEIGHT,
    .flags          = (0x64u << 4),
};

/* Replaces `bl #0x08030ADC` at 0x080312F8 inside Themes menu builder.
 * Appends index 4 ("Live", ID="THEM", flag=1), then fetches selected item. */
uint8_t *hook_themes_menu_finish(void *menu_list, uint32_t selected_idx) {
    uint8_t *item = wxa_menu_add_item(menu_list, 4u);
    if (item) {
        *(uint32_t *)(item + 0) = 0x4D454854u; /* "THEM" */
        *(const char **)(item + 4) = g_live_menu_name;
        item[0x18] = 1u;
    }
    return wxa_menu_add_item(menu_list, selected_idx);
}

/* Replaces `bl #0x0801A92C` at 0x08030C4C inside wxa_page_factory.
 * Routes theme_id == 5 to wxa_live_page_class; stock themes 1..4 pass through unchanged. */
void *hook_theme_create_obj(const lv_obj_class_t *cls, void *parent) {
    if (CURRENT_THEME_ID == LIVE_THEME_ID) {
        cls = &wxa_live_page_class;
    }
    return lv_obj_class_create_obj(cls, parent);
}

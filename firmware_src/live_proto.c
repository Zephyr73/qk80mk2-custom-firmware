#include "stock_syms.h"

/* IAMT protocol state (in 4 KB static .bss) */
static uint8_t  g_rx_active;
static uint8_t  g_rx_overflow;
static uint32_t g_rx_bytes;
static uint16_t g_rx_hdr_u16;
static uint16_t g_rx_outer_w;
static uint16_t g_rx_outer_h;

/* Non-blocking 0xC0/0xC1 (UART 0x57/0x58/0x59) channel state */
static uint8_t  g_c0_active;
static uint8_t  g_c0_overflow;
static uint8_t  g_c0_hdr_ok;
static uint32_t g_c0_total;
static uint32_t g_c0_payload_end;
static uint8_t  g_c0_hdr[20];

void live_proto_reset(void) {
    /* If a transfer was in progress when Live buffers were released (e.g. user pressed
     * the hardware theme button mid-stream), KEEP g_rx_active / g_c0_active latched
     * with overflow=1 so stray in-flight 0x51..0x54 / 0x58..0x59 packets from Master
     * are harmlessly drained and ACKed instead of falling through to stock's NULL memcpy. */
    if (g_rx_active) {
        g_rx_overflow = 1u;
    }
    if (g_c0_active) {
        g_c0_overflow = 1u;
    }
    g_rx_bytes       = 0u;
    g_c0_hdr_ok      = 0u;
    g_c0_total       = 0u;
    g_c0_payload_end = 0u;
}

/* CRC-16/CCITT-FALSE lookup table: poly 0x1021, init 0xFFFF, MSB-first */
static const uint16_t k_crc16_table[256] = {
    0x0000u, 0x1021u, 0x2042u, 0x3063u, 0x4084u, 0x50A5u, 0x60C6u, 0x70E7u,
    0x8108u, 0x9129u, 0xA14Au, 0xB16Bu, 0xC18Cu, 0xD1ADu, 0xE1CEu, 0xF1EFu,
    0x1231u, 0x0210u, 0x3273u, 0x2252u, 0x52B5u, 0x4294u, 0x72F7u, 0x62D6u,
    0x9339u, 0x8318u, 0xB37Bu, 0xA35Au, 0xD3BDu, 0xC39Cu, 0xF3FFu, 0xE3DEu,
    0x2462u, 0x3443u, 0x0420u, 0x1401u, 0x64E6u, 0x74C7u, 0x44A4u, 0x5485u,
    0xA56Au, 0xB54Bu, 0x8528u, 0x9509u, 0xE5EEu, 0xF5CFu, 0xC5ACu, 0xD58Du,
    0x3653u, 0x2672u, 0x1611u, 0x0630u, 0x76D7u, 0x66F6u, 0x5695u, 0x46B4u,
    0xB75Bu, 0xA77Au, 0x9719u, 0x8738u, 0xF7DFu, 0xE7FEu, 0xD79Du, 0xC7BCu,
    0x48C4u, 0x58E5u, 0x6886u, 0x78A7u, 0x0840u, 0x1861u, 0x2802u, 0x3823u,
    0xC9CCu, 0xD9EDu, 0xE98Eu, 0xF9AFu, 0x8948u, 0x9969u, 0xA90Au, 0xB92Bu,
    0x5AF5u, 0x4AD4u, 0x7AB7u, 0x6A96u, 0x1A71u, 0x0A50u, 0x3A33u, 0x2A12u,
    0xDBFDu, 0xCBDCu, 0xFBBFu, 0xEB9Eu, 0x9B79u, 0x8B58u, 0xBB3Bu, 0xAB1Au,
    0x6CA6u, 0x7C87u, 0x4CE4u, 0x5CC5u, 0x2C22u, 0x3C03u, 0x0C60u, 0x1C41u,
    0xEDAEu, 0xFD8Fu, 0xCDECu, 0xDDCDu, 0xAD2Au, 0xBD0Bu, 0x8D68u, 0x9D49u,
    0x7E97u, 0x6EB6u, 0x5ED5u, 0x4EF4u, 0x3E13u, 0x2E32u, 0x1E51u, 0x0E70u,
    0xFF9Fu, 0xEFBEu, 0xDFDDu, 0xCFFCu, 0xBF1Bu, 0xAF3Au, 0x9F59u, 0x8F78u,
    0x9188u, 0x81A9u, 0xB1CAu, 0xA1EBu, 0xD10Cu, 0xC12Du, 0xF14Eu, 0xE16Fu,
    0x1080u, 0x00A1u, 0x30C2u, 0x20E3u, 0x5004u, 0x4025u, 0x7046u, 0x6067u,
    0x83B9u, 0x9398u, 0xA3FBu, 0xB3DAu, 0xC33Du, 0xD31Cu, 0xE37Fu, 0xF35Eu,
    0x02B1u, 0x1290u, 0x22F3u, 0x32D2u, 0x4235u, 0x5214u, 0x6277u, 0x7256u,
    0xB5EAu, 0xA5CBu, 0x95A8u, 0x8589u, 0xF56Eu, 0xE54Fu, 0xD52Cu, 0xC50Du,
    0x34E2u, 0x24C3u, 0x14A0u, 0x0481u, 0x7466u, 0x6447u, 0x5424u, 0x4405u,
    0xA7DBu, 0xB7FAu, 0x8799u, 0x97B8u, 0xE75Fu, 0xF77Eu, 0xC71Du, 0xD73Cu,
    0x26D3u, 0x36F2u, 0x0691u, 0x16B0u, 0x6657u, 0x7676u, 0x4615u, 0x5634u,
    0xD94Cu, 0xC96Du, 0xF90Eu, 0xE92Fu, 0x99C8u, 0x89E9u, 0xB98Au, 0xA9ABu,
    0x5844u, 0x4865u, 0x7806u, 0x6827u, 0x18C0u, 0x08E1u, 0x3882u, 0x28A3u,
    0xCB7Du, 0xDB5Cu, 0xEB3Fu, 0xFB1Eu, 0x8BF9u, 0x9BD8u, 0xABBBu, 0xBB9Au,
    0x4A75u, 0x5A54u, 0x6A37u, 0x7A16u, 0x0AF1u, 0x1AD0u, 0x2AB3u, 0x3A92u,
    0xFD2Eu, 0xED0Fu, 0xDD6Cu, 0xCD4Du, 0xBDAAu, 0xAD8Bu, 0x9DE8u, 0x8DC9u,
    0x7C26u, 0x6C07u, 0x5C64u, 0x4C45u, 0x3CA2u, 0x2C83u, 0x1CE0u, 0x0CC1u,
    0xEF1Fu, 0xFF3Eu, 0xCF5Du, 0xDF7Cu, 0xAF9Bu, 0xBFBAu, 0x8FD9u, 0x9FF8u,
    0x6E17u, 0x7E36u, 0x4E55u, 0x5E74u, 0x2E93u, 0x3EB2u, 0x0ED1u, 0x1EF0u,
};

static uint16_t crc16_update(uint16_t crc, const uint8_t *data, uint32_t len) {
    for (uint32_t i = 0; i < len; i++) {
        crc = (uint16_t)((crc << 8) ^ k_crc16_table[((crc >> 8) ^ data[i]) & 0xFFu]);
    }
    return crc;
}

static uint16_t read_le16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static uint32_t read_le32(const uint8_t *p) {
    return (uint32_t)p[0]
        | ((uint32_t)p[1] << 8)
        | ((uint32_t)p[2] << 16)
        | ((uint32_t)p[3] << 24);
}

/* Strict bounds-checked LZO1X stream validator.
 * Verifies every source read, every output write, every back-reference offset,
 * exact decompressed byte count == expected_out, and proper LZO1X EOF (0x11 0x00 0x00).
 * Only called after CRC-16 passes, and BEFORE invoking stock lzo1x_decompress (0x0803FE2C),
 * guaranteeing garbage/malicious LZO1X payloads can never corrupt SRAM or HardFault. */
static int lzo1x_validate(const uint8_t *src, uint32_t src_len, uint32_t expected_out) {
    if (!src || src_len < 3u || expected_out == 0u) {
        return 0;
    }

    const uint8_t *ip = src;
    const uint8_t *ip_end = src + src_len;
    uint32_t op = 0u;
    uint32_t t;

    /* Helper macros enforce exact bounds on every step */
    #define NEED_IN(n)  do { if ((uint32_t)(ip_end - ip) < (uint32_t)(n)) return 0; } while (0)
    #define NEED_OUT(n) do { if (expected_out - op < (uint32_t)(n)) return 0; } while (0)

    if (*ip > 17u) {
        t = (uint32_t)(*ip++) - 17u;
        if (t < 4u) {
            goto match_next;
        }
        NEED_IN(t);
        NEED_OUT(t);
        ip += t;
        op += t;
        goto first_literal_run;
    }

    for (;;) {
        NEED_IN(1);
        t = *ip++;
        if (t >= 16u) {
            goto match;
        }
        if (t == 0u) {
            for (;;) {
                NEED_IN(1);
                if (*ip != 0u) break;
                t += 255u;
                ip++;
                if (t > expected_out) return 0;
            }
            t += 15u + *ip++;
        }
        NEED_IN(t + 3u);
        NEED_OUT(t + 3u);
        ip += t + 3u;
        op += t + 3u;

    first_literal_run:
        NEED_IN(1);
        t = *ip++;
        if (t >= 16u) {
            goto match;
        }
        /* M1 match (1..15) */
        NEED_IN(1);
        uint32_t m_off = (1u + 0x0800u) + (t >> 2) + ((uint32_t)*ip++ << 2);
        if (m_off > op) {
            return 0;
        }
        NEED_OUT(3);
        op += 3u;
        goto match_done;

        for (;;) {
        match:
            if (t >= 64u) {
                /* M2 match */
                NEED_IN(1);
                uint32_t m_off = ((t >> 2) & 7u) + ((uint32_t)*ip++ << 3) + 1u;
                if (m_off > op) return 0;
                uint32_t m_len = (t >> 5) - 1u + 2u;
                NEED_OUT(m_len);
                op += m_len;
            } else if (t >= 32u) {
                /* M3 match */
                t &= 31u;
                if (t == 0u) {
                    for (;;) {
                        NEED_IN(1);
                        if (*ip != 0u) break;
                        t += 255u;
                        ip++;
                        if (t > expected_out) return 0;
                    }
                    t += 31u + *ip++;
                }
                NEED_IN(2);
                uint32_t b0 = ip[0];
                uint32_t b1 = ip[1];
                ip += 2;
                uint32_t m_off = 1u + (b0 >> 2) + (b1 << 6);
                if (m_off > op) return 0;
                uint32_t m_len = t + 2u;
                NEED_OUT(m_len);
                op += m_len;
                t = b0; /* trailing literal count is in b0 & 3 */
                goto match_done_b0;
            } else if (t >= 16u) {
                /* M4 match or EOF */
                uint32_t off_hi = ((t & 8u) << 11);
                t &= 7u;
                if (t == 0u) {
                    for (;;) {
                        NEED_IN(1);
                        if (*ip != 0u) break;
                        t += 255u;
                        ip++;
                        if (t > expected_out) return 0;
                    }
                    t += 7u + *ip++;
                }
                NEED_IN(2);
                uint32_t b0 = ip[0];
                uint32_t b1 = ip[1];
                ip += 2;
                uint32_t m_off = off_hi + (b0 >> 2) + (b1 << 6);
                if (m_off == 0u) {
                    /* LZO1X EOF marker: must end cleanly at ip_end and exact expected_out */
                    return (t == 1u && op == expected_out && ip == ip_end) ? 1 : 0;
                }
                m_off += 0x4000u;
                if (m_off > op) return 0;
                uint32_t m_len = t + 2u;
                NEED_OUT(m_len);
                op += m_len;
                t = b0;
                goto match_done_b0;
            } else {
                /* M1 match (0..15) */
                NEED_IN(1);
                uint32_t m_off = 1u + (t >> 2) + ((uint32_t)*ip++ << 2);
                if (m_off > op) return 0;
                NEED_OUT(2);
                op += 2u;
                goto match_done;
            }

        match_done:
            t = ip[-2] & 3u;
            goto copy_lit;
        match_done_b0:
            t &= 3u;
        copy_lit:
            if (t == 0u) {
                break;
            }
        match_next:
            NEED_IN(t);
            NEED_OUT(t);
            ip += t;
            op += t;
            NEED_IN(1);
            t = *ip++;
        }
    }

    #undef NEED_IN
    #undef NEED_OUT
}

static void blit_rect_to_canvas(uint16_t x, uint16_t y, uint16_t w, uint16_t h, const uint8_t *src) {
    uint32_t row_bytes = (uint32_t)w * 2u;
    if (x == 0u && w == LCD_WIDTH) {
        stock_memcpy(g_live_canvas + ((uint32_t)y * LCD_WIDTH * 2u), src, row_bytes * h);
        return;
    }
    for (uint32_t r = 0; r < h; r++) {
        uint8_t *dst_row = g_live_canvas + (((uint32_t)(y + r) * LCD_WIDTH + x) * 2u);
        stock_memcpy(dst_row, src + (r * row_bytes), row_bytes);
    }
}

static void mark_stream_active(uint16_t x, uint16_t y, uint16_t w, uint16_t h) {
    uint8_t was_active = g_live_stream_active;
    g_live_canvas_valid = 1u;
    g_live_disconnected = 0u;
    g_live_last_pkt_ms = stock_rtc_get_ms();
    if (g_live_page_obj) {
        g_live_stream_active = 1u;
        if (was_active && w > 0u && h > 0u) {
            lv_area_t area;
            area.x1 = (int32_t)x;
            area.y1 = (int32_t)y;
            area.x2 = (int32_t)(x + w - 1u);
            area.y2 = (int32_t)(y + h - 1u);
            lv_obj_invalidate_area(g_live_page_obj, &area);
        } else {
            if (g_live_status_lbl) lv_obj_add_flag(g_live_status_lbl, LV_OBJ_FLAG_HIDDEN);
            if (g_live_clock_lbl)  lv_obj_add_flag(g_live_clock_lbl, LV_OBJ_FLAG_HIDDEN);
            lv_obj_invalidate(g_live_page_obj);
        }
    }
}

static void enter_standby(uint8_t disconnected) {
    g_live_stream_active = 0u;
    g_live_canvas_valid = 0u;
    g_live_disconnected = disconnected;
    if (g_live_status_lbl) {
        if (disconnected) {
            lv_label_set_text(g_live_status_lbl, "Stream disconnected");
        } else {
            lv_label_set_text(g_live_status_lbl, g_live_custom_status);
        }
        lv_obj_clear_flag(g_live_status_lbl, LV_OBJ_FLAG_HIDDEN);
    }
    if (g_live_clock_lbl)  lv_obj_clear_flag(g_live_clock_lbl, LV_OBJ_FLAG_HIDDEN);
    if (g_live_page_obj)   lv_obj_invalidate(g_live_page_obj);
}

static void iamt_commit_staging(uint32_t total_bytes) {
    if (!g_live_staging || !g_live_canvas) {
        return;
    }
    if (total_bytes < LIVE_HDR_BYTES) {
        return;
    }

    const uint8_t *hdr = g_live_staging;
    uint16_t x   = read_le16(hdr + 0);
    uint16_t y   = read_le16(hdr + 2);
    uint16_t w   = read_le16(hdr + 4);
    uint16_t h   = read_le16(hdr + 6);
    uint8_t  op  = hdr[8];
    uint16_t crc_rx = read_le16(hdr + 10);

    const uint8_t *payload = g_live_staging + LIVE_HDR_BYTES;

    if (op == 0x00u) {
        /* Raw RGB565 dirty rectangle blit */
        if (w == 0u || h == 0u || (uint32_t)x + w > LCD_WIDTH || (uint32_t)y + h > LCD_HEIGHT) {
            return;
        }
        uint32_t pay_len = (uint32_t)w * (uint32_t)h * 2u;
        if (total_bytes < LIVE_HDR_BYTES + pay_len) {
            return;
        }
        uint16_t crc = crc16_update(0xFFFFu, hdr, 10u);
        crc = crc16_update(crc, payload, pay_len);
        if (crc != crc_rx) {
            return;
        }
        blit_rect_to_canvas(x, y, w, h, payload);
        mark_stream_active(x, y, w, h);
    } else if (op == 0x01u) {
        /* LZO1X-compressed RGB565 dirty rectangle blit */
        if (w == 0u || h == 0u || (uint32_t)x + w > LCD_WIDTH || (uint32_t)y + h > LCD_HEIGHT) {
            return;
        }
        uint32_t comp_len = g_rx_hdr_u16;
        uint32_t expected_out = (uint32_t)w * (uint32_t)h * 2u;
        if (comp_len == 0u || comp_len > (LIVE_STAGING_SIZE - LIVE_HDR_BYTES)) {
            return;
        }
        if (total_bytes < LIVE_HDR_BYTES + comp_len) {
            return;
        }
        uint16_t crc = crc16_update(0xFFFFu, hdr, 10u);
        crc = crc16_update(crc, payload, comp_len);
        if (crc != crc_rx) {
            return;
        }
        /* Strictly validate compressed stream before touching stock decompressor */
        if (!lzo1x_validate(payload, comp_len, expected_out)) {
            return;
        }
        uint32_t out_len = expected_out;
        if (x == 0u && w == LCD_WIDTH) {
            /* Decompress full-width span directly into active SRAM canvas */
            uint8_t *dst = g_live_canvas + ((uint32_t)y * LCD_WIDTH * 2u);
            stock_lzo1x_decompress(payload, comp_len, dst, &out_len);
            if (out_len != expected_out) {
                return;
            }
        } else {
            /* Decompress partial rect into aligned tail of staging buffer, then blit */
            uint32_t tmp_off = (LIVE_HDR_BYTES + comp_len + 3u) & ~3u;
            if (tmp_off + expected_out > LIVE_STAGING_SIZE) {
                return;
            }
            uint8_t *tmp = g_live_staging + tmp_off;
            stock_lzo1x_decompress(payload, comp_len, tmp, &out_len);
            if (out_len != expected_out) {
                return;
            }
            blit_rect_to_canvas(x, y, w, h, tmp);
        }
        mark_stream_active(x, y, w, h);
    } else if (op == 0x02u) {
        /* Explicit disconnect -> standby screen */
        uint16_t crc = crc16_update(0xFFFFu, hdr, 10u);
        if (crc != crc_rx) {
            return;
        }
        enter_standby(0u);
    } else if (op == 0x03u) {
        /* Heartbeat / keepalive (no redraw) */
        uint16_t crc = crc16_update(0xFFFFu, hdr, 10u);
        if (crc != crc_rx) {
            return;
        }
        if (g_live_stream_active || g_live_canvas_valid) {
            g_live_last_pkt_ms = stock_rtc_get_ms();
        }
    } else if (op == 0x04u) {
        /* Set custom standby text / idle timeout */
        uint32_t pay_len = g_rx_hdr_u16;
        if (pay_len < 2u || pay_len > 64u || total_bytes < LIVE_HDR_BYTES + pay_len) {
            return;
        }
        uint16_t crc = crc16_update(0xFFFFu, hdr, 10u);
        crc = crc16_update(crc, payload, pay_len);
        if (crc != crc_rx) {
            return;
        }
        uint16_t timeout_s = read_le16(payload);
        if (timeout_s >= 1u && timeout_s <= 3600u) {
            g_live_timeout_ms = (uint32_t)timeout_s * 1000u;
        }
        if (pay_len > 2u) {
            uint32_t slen = pay_len - 2u;
            if (slen > 63u) slen = 63u;
            uint32_t j = 0;
            for (; j < slen && payload[2u + j] != 0u; j++) {
                char ch = (char)payload[2u + j];
                g_live_custom_status[j] = (ch >= 0x20 && ch <= 0x7E) ? ch : ' ';
            }
            g_live_custom_status[j] = '\0';
        }
        if (!g_live_stream_active && g_live_status_lbl) {
            g_live_disconnected = 0u;
            lv_label_set_text(g_live_status_lbl, g_live_custom_status);
            if (g_live_page_obj) lv_obj_invalidate(g_live_page_obj);
        }
    }
    /* op 0x05..0xFF reserved: drop safely */
}

/* Intercepts:
 *   - UART 0x50..0x54 when type == 0x80 (legacy IAMT over 0xE0/0xE1)
 *   - UART 0x57..0x59 when rows == 49 && fps == 0x80 (non-blocking IAMT over 0xC0/0xC1)
 * Returns 1 if handled (skip stock QSPI/Loading.../7x7 matrix path), 0 for stock fallback. */
int live_uart_intercept(const uint8_t *pkt) {
    uint8_t cmd = pkt[1];

    if (cmd == 0x50u) {
        g_c0_active = 0u;
        if (pkt[3] != 0x80u) {
            g_rx_active = 0u;
            return 0; /* Stock ABKT/ANIM/ANPS/etc. */
        }
        g_rx_active   = 1u;
        g_rx_overflow = 0u;
        g_rx_bytes    = 0u;
        g_rx_hdr_u16  = read_le16(pkt + 4);
        g_rx_outer_w  = read_le16(pkt + 8);
        g_rx_outer_h  = read_le16(pkt + 10);
        (void)g_rx_outer_w;
        (void)g_rx_outer_h;
        stock_uart_send_ack(0x50u, 0u);
        return 1;
    }

    if (cmd == 0x57u) {
        uint8_t pkt_len = pkt[2];
        if (pkt_len < 5u) {
            g_c0_active = 0u;
            return 0;
        }
        uint16_t frames = read_le16(pkt + 3);
        uint8_t  fps    = pkt[5];
        uint8_t  rows   = pkt[6];
        uint8_t  cols   = pkt[7];
        if (rows != 49u || fps != 0x80u || frames == 0u || cols == 0u) {
            g_c0_active = 0u;
            return 0; /* Stock 7x7 LED matrix path untouched */
        }
        uint32_t total = (uint32_t)frames * (uint32_t)cols * 147u;
        g_rx_active      = 0u;
        g_c0_active      = 1u;
        g_c0_overflow    = 0u;
        g_c0_hdr_ok      = 0u;
        g_c0_total       = total;
        g_c0_payload_end = 0u;
        g_rx_bytes       = 0u;
        if (total < (20u + LIVE_HDR_BYTES) || total > (20u + LIVE_STAGING_SIZE + 1024u)) {
            g_c0_overflow = 1u;
        }
        stock_uart_send_ack(0x57u, 0u);
        return 1;
    }

    if (cmd == 0x58u) {
        if (!g_c0_active) {
            return 0; /* Stock 7x7 LED matrix path */
        }
        uint8_t pkt_len = pkt[2];
        uint16_t block_idx = read_le16(pkt + 3);
        uint8_t  sub_off   = pkt[5];
        if (pkt_len < 3u || (sub_off != 0u && sub_off != 64u && sub_off != 128u)) {
            g_c0_overflow = 1u;
            stock_uart_send_ack(0x58u, 0u);
            return 1;
        }
        uint32_t stream_off = (uint32_t)block_idx * 147u + (uint32_t)sub_off;
        uint32_t valid_len  = (sub_off == 128u) ? 19u : 64u;
        uint32_t pkt_avail  = (uint32_t)(pkt_len - 3u);
        if (valid_len > pkt_avail) valid_len = pkt_avail;
        if (stream_off < g_c0_total) {
            uint32_t rem = g_c0_total - stream_off;
            if (valid_len > rem) valid_len = rem;
        } else {
            valid_len = 0u;
        }

        if (!g_c0_overflow && valid_len > 0u) {
            const uint8_t *data_ptr = pkt + 6;
            if (stream_off == 0u) {
                if (valid_len < 20u) {
                    g_c0_overflow = 1u;
                } else {
                    stock_memcpy(g_c0_hdr, data_ptr, 20u);
                    uint32_t tsz = read_le32(g_c0_hdr + 8);
                    if (g_c0_hdr[0] == 'I' && g_c0_hdr[1] == 'A'
                        && g_c0_hdr[2] == 'M' && g_c0_hdr[3] == 'T'
                        && read_le16(g_c0_hdr + 4) == 20u
                        && read_le16(g_c0_hdr + 6) == 20u
                        && tsz >= (20u + LIVE_HDR_BYTES)
                        && tsz <= (20u + LIVE_STAGING_SIZE)
                        && tsz <= g_c0_total) {
                        g_c0_hdr_ok      = 1u;
                        g_c0_payload_end = tsz;
                        g_rx_hdr_u16     = read_le16(g_c0_hdr + 16);
                    } else {
                        g_c0_overflow = 1u;
                    }
                    stream_off += 20u;
                    valid_len  -= 20u;
                    data_ptr   += 20u;
                }
            }
            if (!g_c0_overflow && g_c0_hdr_ok && g_live_staging
                && valid_len > 0u && stream_off >= 20u && stream_off < g_c0_payload_end) {
                uint32_t copy_len = valid_len;
                uint32_t pay_rem  = g_c0_payload_end - stream_off;
                if (copy_len > pay_rem) copy_len = pay_rem;
                uint32_t st_off = stream_off - 20u;
                if (st_off + copy_len <= LIVE_STAGING_SIZE) {
                    stock_memcpy(g_live_staging + st_off, data_ptr, copy_len);
                    if (st_off + copy_len > g_rx_bytes) {
                        g_rx_bytes = st_off + copy_len;
                    }
                } else {
                    g_c0_overflow = 1u;
                }
            }
        }
        stock_uart_send_ack(0x58u, 0u);
        return 1;
    }

    if (cmd == 0x59u) {
        if (!g_c0_active) {
            return 0; /* Stock 7x7 LED matrix path */
        }
        if (!g_c0_overflow && g_c0_hdr_ok && g_rx_bytes >= (g_c0_payload_end - 20u)) {
            iamt_commit_staging(g_c0_payload_end - 20u);
        }
        g_c0_active = 0u;
        stock_uart_send_ack(0x59u, 0u);
        return 1;
    }

    if (!g_rx_active) {
        return 0;
    }

    if (cmd == 0x51u) {
        /* IAMT does not use 0x51; ignore & ack cleanly */
        stock_uart_send_ack(0x51u, 0u);
        return 1;
    }

    if (cmd == 0x52u) {
        uint8_t pkt_len = pkt[2];
        uint32_t data_len = (pkt_len >= 4u) ? (uint32_t)(pkt_len - 4u) : 0u;
        if (data_len > 64u) data_len = 64u;
        if (g_live_staging && !g_rx_overflow && data_len > 0u) {
            if (g_rx_bytes + data_len <= LIVE_STAGING_SIZE) {
                stock_memcpy(g_live_staging + g_rx_bytes, pkt + 7, data_len);
                g_rx_bytes += data_len;
            } else {
                g_rx_overflow = 1u;
            }
        }
        stock_uart_send_ack(0x52u, 0u);
        return 1;
    }

    if (cmd == 0x53u) {
        if (!g_rx_overflow) {
            iamt_commit_staging(g_rx_bytes);
        }
        g_rx_active = 0u;
        stock_uart_send_ack(0x53u, 0u);
        return 1;
    }

    if (cmd == 0x54u) {
        g_rx_active = 0u;
        stock_uart_send_ack(0x54u, 0u);
        return 1;
    }

    return 0;
}

/* Naked Thumb-2 trampoline replacing 4-byte `sub.w r2, r3, #0x50` at 0x08017934.
 * Entry registers from 0x080178C2 / 0x08018124:
 *   r3 = UART command byte, r4 = pointer to UART packet buffer ([0x02, cmd, len, ...]) */
void __attribute__((naked, section(".text.hook_uart_5x_trampoline")))
hook_uart_5x_trampoline(void) {
    __asm volatile(
        "sub.w  r2, r3, #0x50\n"
        "cmp    r2, #9\n"
        "bhi    2f\n"
        /* Preserve caller-needed registers across C call */
        "push   {r3, r4, r5, lr}\n"
        "mov    r0, r4\n"
        "bl     live_uart_intercept\n"
        "cmp    r0, #0\n"
        "pop    {r3, r4, r5, lr}\n"
        "bne    1f\n"
        /* Unhandled (stock): restore r2 = r3 - 0x50; route 0x50..0x54 vs 0x55..0x59 */
        "sub.w  r2, r3, #0x50\n"
        "cmp    r2, #4\n"
        "bhi    2f\n"
        "ldr    r0, =0x0801793F\n"
        "bx     r0\n"
        /* Handled (IAMT): jump to stock handler exit @ 0x08017BD2 */
        "1:\n"
        "ldr    r0, =0x08017BD3\n"
        "bx     r0\n"
        /* Not 0x50..0x54 (or unhandled 0x55..0x59): jump to stock fallback @ 0x08017B1C */
        "2:\n"
        "ldr    r0, =0x08017B1D\n"
        "bx     r0\n"
    );
}

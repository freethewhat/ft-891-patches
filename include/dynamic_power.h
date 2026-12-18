/*
 * Shared behavioral model helpers for band- and mode-aware dynamic TX power
 * (TOOL:PWR, code 0xa5) and 28-byte operating-screen menu/power toasts.
 *
 * Original code (MIT). Keep in lockstep with include/dynamic_power.inc.
 */

#ifndef FT891_SHARED_DYNAMIC_POWER_H
#define FT891_SHARED_DYNAMIC_POWER_H

#include <stdbool.h>
#include <stdint.h>

#define DP_SHARED_ACTION_CODE 0xa5u

#define DP_SHARED_MENU_HF_SSB 0x84u /* 16-01 HF SSB PWR */
#define DP_SHARED_MENU_HF_AM 0x85u  /* 16-02 HF AM PWR */
#define DP_SHARED_MENU_HF_PWR 0x86u /* 16-03 HF PWR (CW/FM/RTTY/DATA) */
#define DP_SHARED_MENU_6M_SSB 0x87u /* 16-04 50M SSB PWR */
#define DP_SHARED_MENU_6M_AM 0x88u  /* 16-05 50M AM PWR */
#define DP_SHARED_MENU_6M_PWR 0x89u /* 16-06 50M PWR (CW/FM/RTTY/DATA) */

static inline bool dp_shared_is_power_menu(uint8_t menu_idx) {
    return menu_idx >= DP_SHARED_MENU_HF_SSB && menu_idx <= DP_SHARED_MENU_6M_PWR;
}

/*
 * Resolve the active TX VFO's stock power menu index (0x84..0x89).
 * Bit-identical to power_slot_for_mode in ft-891-firmware-study/c/menu_items.c.
 */
static inline uint8_t dp_shared_resolve_tx_pwr(uint8_t band_group, uint8_t tx_mode) {
    uint8_t idx = (band_group < 4u) ? DP_SHARED_MENU_HF_SSB : DP_SHARED_MENU_6M_SSB;
    if (tx_mode < 2u) {
        return idx; /* LSB / USB */
    }
    if (tx_mode == 4u) {
        return (uint8_t)(idx + 1u); /* AM */
    }
    return (uint8_t)(idx + 2u); /* CW / FM / RTTY / DATA */
}

/*
 * Return the 14-byte space-padded AUTO title for a power bucket (0x84..0x89),
 * or NULL if menu_idx is not a power row.
 */
static inline const char *dp_shared_auto_title(uint8_t menu_idx) {
    static const char kAutoTitles[6][15] = {
        "AUTO:HF SSB   ",
        "AUTO:HF AM    ",
        "AUTO:HF OTHER ",
        "AUTO:50M SSB  ",
        "AUTO:50M AM   ",
        "AUTO:50M OTHER",
    };
    if (!dp_shared_is_power_menu(menu_idx)) {
        return 0;
    }
    return kAutoTitles[menu_idx - DP_SHARED_MENU_HF_SSB];
}

/*
 * Format a 28-byte (2 x 14 ASCII) operating-screen toast buffer matching
 * DP_DEFINE_FORMAT_MENU_TOAST in include/dynamic_power.inc.
 *
 * - formatted_value: 14-byte value string produced by stock menu_item_format_value
 * - stock_title: 14-byte title from stock menu_labels[menu_idx] + 15
 */
static inline void dp_shared_format_menu_toast(
    uint8_t toast_buf[28],
    uint8_t menu_idx,
    bool is_auto,
    const uint8_t formatted_value[14],
    const uint8_t stock_title[14]
) {
    for (int i = 0; i < 28; i++) {
        toast_buf[i] = ' ';
    }

    /* Line 2: 1..3 digits + 'W' for power rows (0x84..0x89), else verbatim. */
    if (dp_shared_is_power_menu(menu_idx)) {
        int out = 14;
        for (int i = 0; i < 3; i++) {
            uint8_t c = formatted_value[i];
            if (c < '0' || c > '9') {
                break;
            }
            toast_buf[out++] = c;
        }
        toast_buf[out] = 'W';
    } else {
        for (int i = 0; i < 14; i++) {
            toast_buf[14 + i] = formatted_value[i];
        }
    }

    /* Line 1: AUTO:... title when auto power, else stock menu title. */
    const char *auto_title = is_auto ? dp_shared_auto_title(menu_idx) : 0;
    if (auto_title != 0) {
        for (int i = 0; i < 14; i++) {
            toast_buf[i] = (uint8_t)auto_title[i];
        }
    } else {
        for (int i = 0; i < 14; i++) {
            toast_buf[i] = stock_title[i];
        }
    }
}

#endif

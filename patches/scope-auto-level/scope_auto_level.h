/*
 * FT-891 MAIN 01-10: Band Scope Auto Level (scope-auto-level)
 *
 * Pure freestanding C99 reference specification mirroring entry.s:
 *   - 256-byte exact histogram over the 151 outgoing scope bins
 *   - Floor = p25 (rank 38 of 151), Ceiling = p98 (rank 148 of 151)
 *   - Span = max(ceiling - floor, 64)
 *   - All-zero pre-sweep buffer stays 0 px; out-of-band zero bins stay 0 px;
 *     0 < bin <= floor maps to 1 px; bin > floor scales linearly to 1..25 px
 *     with half-up integer rounding, clamped at 25 px
 *   - 26-byte inverse-PANEL lookup table targeting the center of each stock
 *     draw_scope_screen (0x004224) pixel bucket (avoiding the 13-px plateau)
 *   - 4-way [C] softkey cycle: LV1 -> LV2 -> LV3 -> AUT -> LV1 while keeping
 *     stock scope_and_panel_flags bits 1..0 strictly within 0..2
 */

#ifndef FT891_SCOPE_AUTO_LEVEL_H
#define FT891_SCOPE_AUTO_LEVEL_H

#include <stdint.h>

#define SAL_NUM_BINS 151u
#define SAL_P25_RANK 38u
#define SAL_P98_RANK 148u
#define SAL_MIN_SPAN 64u
#define SAL_BASE_PX 1u
#define SAL_MAX_PX 25u
#define SAL_SCALE_RANGE (SAL_MAX_PX - SAL_BASE_PX)

#define SAL_FRAM_MAGIC 0xA9u
#define SAL_RAM_MAGIC 0x5341u /* 'SA' */
#define SAL_AUT_SOFTKEY_ATTR 0x83u /* bit 7 inverted, bit 6 non-blinking, 3 chars */

/*
 * Inverse-PANEL lookup table: maps desired pixel height 0..25 to a bin byte
 * centered inside stock PANEL 01-01 draw_scope_screen (0x004224)'s bucket
 * when scope_level_offset == 0.
 */
static const uint8_t sal_px_lut[26] = {
    0,   52,  57,  65,  73,  81,  89,  97,  105, 113, 121, 129, 137,
    147, 157, 165, 173, 181, 189, 197, 205, 213, 221, 229, 237, 250,
};

/*
 * Exact stock PANEL 01-01 draw_scope_screen (0x004224) bar-height formula
 * for verifying LUT round-trips and rendered bar heights in host tests.
 */
static inline uint8_t sal_panel_bar_height(uint8_t bin, uint8_t level_offset) {
    uint8_t h;
    if (bin >= 0xFAu) {
        h = 25u;
    } else if (bin >= 0x96u) {
        uint8_t d = (uint8_t)(bin - 0x96u);
        h = (uint8_t)((d / 8u) + ((d % 8u) > 3u ? 1u : 0u) + 13u);
    } else if (bin >= 0x33u) {
        uint8_t d = (uint8_t)(bin - 0x32u);
        h = (uint8_t)((d / 8u) + ((d % 8u) > 3u ? 1u : 0u) + 1u);
    } else {
        h = 0u;
    }

    if (level_offset == 1u) {
        h = (h >= 8u) ? (uint8_t)(h - 8u) : 0u;
    } else if (level_offset >= 2u) {
        h = (h >= 16u) ? (uint8_t)(h - 16u) : 0u;
    }
    return h;
}

/*
 * Rescale 151 outgoing scope bins in place, matching entry.s bit-for-bit.
 */
static inline void sal_rescale_bins(uint8_t bins[SAL_NUM_BINS]) {
    uint8_t hist[256];
    for (unsigned i = 0; i < 256u; i++) {
        hist[i] = 0u;
    }
    for (unsigned i = 0; i < SAL_NUM_BINS; i++) {
        hist[bins[i]]++;
    }

    /* All-zero pre-sweep buffer: keep every bin at 0 (0 px). */
    if (hist[0] == SAL_NUM_BINS) {
        return;
    }

    uint8_t cum = 0u;
    uint8_t floor_val = 0u;
    uint8_t ceil_val = 255u;
    uint8_t have_floor = 0u;
    for (unsigned v = 0; v < 256u; v++) {
        cum = (uint8_t)(cum + hist[v]);
        if (!have_floor && cum >= SAL_P25_RANK) {
            floor_val = (uint8_t)v;
            have_floor = 1u;
        }
        if (cum >= SAL_P98_RANK) {
            ceil_val = (uint8_t)v;
            break;
        }
    }

    uint8_t span = (uint8_t)(ceil_val - floor_val);
    if (span < SAL_MIN_SPAN) {
        span = SAL_MIN_SPAN;
    }
    uint8_t half_span = (uint8_t)(span >> 1);

    for (unsigned i = 0; i < SAL_NUM_BINS; i++) {
        uint8_t b = bins[i];
        uint8_t px;
        if (b == 0u) {
            px = 0u;
        } else if (b <= floor_val) {
            px = SAL_BASE_PX;
        } else {
            uint8_t delta = (uint8_t)(b - floor_val);
            if (delta >= span) {
                px = SAL_MAX_PX;
            } else {
                uint16_t num = (uint16_t)((uint16_t)delta * SAL_SCALE_RANGE + half_span);
                px = (uint8_t)(SAL_BASE_PX + (num / span));
            }
        }
        bins[i] = sal_px_lut[px];
    }
}

/*
 * Reference model of stock [C] decrement (0x005206..0x005220) followed by
 * _sal_key_c hook (0x005222). Returns 1 if mod FRAM was written, 0 otherwise.
 */
static inline uint8_t sal_key_c_step(uint8_t *auto_enabled, uint8_t *scope_and_panel_flags) {
    /* Stock decrement: bits 1..0 decrement by 1, wrapping 0 -> 2. */
    uint8_t flags = *scope_and_panel_flags;
    uint8_t lo = (uint8_t)(flags & 0x03u);
    uint8_t hi = (uint8_t)(flags & 0xFCu);
    lo = (lo == 0u) ? 2u : (uint8_t)(lo - 1u);
    *scope_and_panel_flags = (uint8_t)(hi | lo);

    /* _sal_key_c hook: */
    if (*auto_enabled != 0u) {
        *auto_enabled = 0u;
        *scope_and_panel_flags = (uint8_t)((*scope_and_panel_flags & 0xFCu) | 0x02u);
        return 1u;
    }
    if ((*scope_and_panel_flags & 0x03u) == 0x02u) {
        *auto_enabled = 1u;
        *scope_and_panel_flags = (uint8_t)(*scope_and_panel_flags & 0xFCu);
        return 1u;
    }
    return 0u;
}

#endif /* FT891_SCOPE_AUTO_LEVEL_H */

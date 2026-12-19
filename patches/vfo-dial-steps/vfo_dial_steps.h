/*
 * Host-side C99 reference model for FT-891 VFO Dial Steps (patches/vfo-dial-steps).
 *
 * Mirrors the exact bitfield encoding, clamping, Clarifier cap, tuning-step
 * lookup, and CAT EX1402/EX1403/EX1405 mapping implemented in entry.s for
 * MAIN 01-10. All state lives inside the 200-byte stock menu block
 * (menu_dial_step_flags 0xFF8DAB + unused bit 7 of menu_am_fm_ch_step_flags
 * 0xFF8DAC), requiring 0 B scratch RAM and 0 B external FRAM while persisting
 * atomically across menu saves, factory resets, and Operating Profiles.
 */

#ifndef FT891_VFO_DIAL_STEPS_H
#define FT891_VFO_DIAL_STEPS_H

#include <stdbool.h>
#include <stdint.h>

#define VDS_SSB_COUNT 6u
#define VDS_AM_COUNT 4u
#define VDS_CW_COUNT 6u

#define VDS_DEFAULT_1402 2u  /* 10Hz */
#define VDS_DEFAULT_1403 0u  /* 10Hz (UI index 0) */
#define VDS_DEFAULT_1405 1u  /* 5Hz */

typedef enum {
    VDS_STEP_2HZ = 0,
    VDS_STEP_5HZ = 1,
    VDS_STEP_10HZ = 2,
    VDS_STEP_50HZ = 3,
    VDS_STEP_100HZ = 4,
    VDS_STEP_10HZ_1KHZ = 5,
} vds_unified_idx_t;

typedef struct {
    uint8_t menu_dial_step_flags;     /* 0xFF8DAB */
    uint8_t menu_am_fm_ch_step_flags; /* 0xFF8DAC (bit 7 = 14-05 extended flag) */
    uint8_t fast_and_lock_flags;      /* 0xFF8CD2 (bit 7 = FAST) */
} vds_state_t;

static const char *const VDS_LABELS[6] = {
    "2Hz            ",
    "5Hz            ",
    "10Hz           ",
    "50Hz           ",
    "100Hz          ",
    "10Hz/1kHz      ",
};

static const uint16_t VDS_STEPS_NORMAL[6] = {2, 5, 10, 50, 100, 10};
static const uint16_t VDS_STEPS_FAST[6] = {100, 100, 100, 500, 1000, 1000};

/* Menu 14-02 (SSB DIAL STEP): bits 7..6 in {0,1,2} + bit 1 extended flag. */
static inline uint8_t vds_get_1402(const vds_state_t *st) {
    uint8_t b76 = (uint8_t)((st->menu_dial_step_flags >> 6) & 0x03u);
    if (b76 > 2u) {
        b76 = 2u;
    }
    if ((st->menu_dial_step_flags & 0x02u) != 0u) {
        b76 = (uint8_t)(b76 + 3u);
    }
    return b76;
}

static inline void vds_set_1402(vds_state_t *st, uint8_t idx) {
    if (idx >= VDS_SSB_COUNT) {
        idx = VDS_SSB_COUNT - 1u;
    }
    uint8_t flags = (uint8_t)(st->menu_dial_step_flags & 0x3Du);
    if (idx >= 3u) {
        idx = (uint8_t)(idx - 3u);
        flags = (uint8_t)(flags | 0x02u);
    }
    flags = (uint8_t)(flags | (uint8_t)(idx << 6));
    st->menu_dial_step_flags = flags;
}

/* Menu 14-03 (AM DIAL STEP): bit 3 (stock) + bit 0 (extended) -> UI 0..3. */
static inline uint8_t vds_get_1403(const vds_state_t *st) {
    uint8_t ui = 0u;
    if ((st->menu_dial_step_flags & 0x08u) != 0u) {
        ui = (uint8_t)(ui | 0x02u);
    }
    if ((st->menu_dial_step_flags & 0x01u) != 0u) {
        ui = (uint8_t)(ui | 0x01u);
    }
    return ui;
}

static inline void vds_set_1403(vds_state_t *st, uint8_t ui) {
    if (ui >= VDS_AM_COUNT) {
        ui = VDS_AM_COUNT - 1u;
    }
    uint8_t flags = (uint8_t)(st->menu_dial_step_flags & 0xF6u);
    if ((ui & 0x02u) != 0u) {
        flags = (uint8_t)(flags | 0x08u);
    }
    if ((ui & 0x01u) != 0u) {
        flags = (uint8_t)(flags | 0x01u);
    }
    st->menu_dial_step_flags = flags;
}

/* Menu 14-05 (CW/RTTY/DATA DIAL STEP): 0xFF8DAB bits 5..4 + 0xFF8DAC bit 7. */
static inline uint8_t vds_get_1405(const vds_state_t *st) {
    uint8_t b54 = (uint8_t)((st->menu_dial_step_flags >> 4) & 0x03u);
    if (b54 > 2u) {
        b54 = 2u;
    }
    if ((st->menu_am_fm_ch_step_flags & 0x80u) != 0u) {
        b54 = (uint8_t)(b54 + 3u);
    }
    return b54;
}

static inline void vds_set_1405(vds_state_t *st, uint8_t idx) {
    if (idx >= VDS_CW_COUNT) {
        idx = VDS_CW_COUNT - 1u;
    }
    if (idx >= 3u) {
        idx = (uint8_t)(idx - 3u);
        st->menu_am_fm_ch_step_flags = (uint8_t)(st->menu_am_fm_ch_step_flags | 0x80u);
    } else {
        st->menu_am_fm_ch_step_flags = (uint8_t)(st->menu_am_fm_ch_step_flags & 0x7Fu);
    }
    st->menu_dial_step_flags =
        (uint8_t)((st->menu_dial_step_flags & 0xCFu) | (uint8_t)(idx << 4));
}

/* Increment / decrement (clamped at 0 and max, matching stock menu behavior). */
static inline void vds_1402_inc(vds_state_t *st) {
    uint8_t idx = vds_get_1402(st);
    if (idx + 1u < VDS_SSB_COUNT) {
        vds_set_1402(st, (uint8_t)(idx + 1u));
    }
}

static inline void vds_1402_dec(vds_state_t *st) {
    uint8_t idx = vds_get_1402(st);
    if (idx > 0u) {
        vds_set_1402(st, (uint8_t)(idx - 1u));
    }
}

static inline void vds_1403_inc(vds_state_t *st) {
    uint8_t ui = vds_get_1403(st);
    if (ui + 1u < VDS_AM_COUNT) {
        vds_set_1403(st, (uint8_t)(ui + 1u));
    }
}

static inline void vds_1403_dec(vds_state_t *st) {
    uint8_t ui = vds_get_1403(st);
    if (ui > 0u) {
        vds_set_1403(st, (uint8_t)(ui - 1u));
    }
}

static inline void vds_1405_inc(vds_state_t *st) {
    uint8_t idx = vds_get_1405(st);
    if (idx + 1u < VDS_CW_COUNT) {
        vds_set_1405(st, (uint8_t)(idx + 1u));
    }
}

static inline void vds_1405_dec(vds_state_t *st) {
    uint8_t idx = vds_get_1405(st);
    if (idx > 0u) {
        vds_set_1405(st, (uint8_t)(idx - 1u));
    }
}

static inline bool vds_1402_is_default(const vds_state_t *st) {
    return vds_get_1402(st) == VDS_DEFAULT_1402;
}

static inline bool vds_1403_is_default(const vds_state_t *st) {
    return vds_get_1403(st) == VDS_DEFAULT_1403;
}

static inline bool vds_1405_is_default(const vds_state_t *st) {
    return vds_get_1405(st) == VDS_DEFAULT_1405;
}

static inline void vds_1402_reset(vds_state_t *st) {
    vds_set_1402(st, VDS_DEFAULT_1402);
}

static inline void vds_1403_reset(vds_state_t *st) {
    vds_set_1403(st, VDS_DEFAULT_1403);
}

static inline void vds_1405_reset(vds_state_t *st) {
    vds_set_1405(st, VDS_DEFAULT_1405);
}

static inline const char *vds_1402_label(const vds_state_t *st) {
    return VDS_LABELS[vds_get_1402(st)];
}

static inline const char *vds_1403_label(const vds_state_t *st) {
    return VDS_LABELS[vds_get_1403(st) + 2u];
}

static inline const char *vds_1405_label(const vds_state_t *st) {
    return VDS_LABELS[vds_get_1405(st)];
}

/* CAT EX1402/EX1403/EX1405 read/write (single ASCII digit). */
static inline uint8_t vds_1403_swap_cat_ui(uint8_t val) {
    return (val == 1u || val == 2u) ? (uint8_t)(val ^ 3u) : val;
}

static inline bool vds_1402_cat_write(vds_state_t *st, char digit) {
    uint8_t d = (uint8_t)((uint8_t)digit - (uint8_t)'0');
    if (d >= VDS_SSB_COUNT) {
        return false;
    }
    vds_set_1402(st, d);
    return true;
}

static inline char vds_1402_cat_read(const vds_state_t *st) {
    return (char)('0' + vds_get_1402(st));
}

static inline bool vds_1403_cat_write(vds_state_t *st, char digit) {
    uint8_t d = (uint8_t)((uint8_t)digit - (uint8_t)'0');
    if (d >= VDS_AM_COUNT) {
        return false;
    }
    vds_set_1403(st, vds_1403_swap_cat_ui(d));
    return true;
}

static inline char vds_1403_cat_read(const vds_state_t *st) {
    return (char)('0' + vds_1403_swap_cat_ui(vds_get_1403(st)));
}

static inline bool vds_1405_cat_write(vds_state_t *st, char digit) {
    uint8_t d = (uint8_t)((uint8_t)digit - (uint8_t)'0');
    if (d >= VDS_CW_COUNT) {
        return false;
    }
    vds_set_1405(st, d);
    return true;
}

static inline char vds_1405_cat_read(const vds_state_t *st) {
    return (char)('0' + vds_get_1405(st));
}

/* Tuning step calculation (Hz) and Clarifier step cap (<= 10 Hz). */
static inline uint32_t vds_lookup_step_hz(const vds_state_t *st, uint8_t unified_idx) {
    if (unified_idx > 5u) {
        unified_idx = 2u;
    }
    bool fast = (st->fast_and_lock_flags & 0x80u) != 0u;
    return fast ? (uint32_t)VDS_STEPS_FAST[unified_idx]
                : (uint32_t)VDS_STEPS_NORMAL[unified_idx];
}

static inline uint32_t vds_ssb_cw_step_hz(const vds_state_t *st, bool is_ssb) {
    uint8_t idx = is_ssb ? vds_get_1402(st) : vds_get_1405(st);
    return vds_lookup_step_hz(st, idx);
}

static inline uint32_t vds_am_step_hz(const vds_state_t *st) {
    return vds_lookup_step_hz(st, (uint8_t)(vds_get_1403(st) + 2u));
}

static inline uint16_t vds_clar_step_hz(const vds_state_t *st, bool is_ssb) {
    uint8_t idx = is_ssb ? vds_get_1402(st) : vds_get_1405(st);
    if (idx == 0u) {
        return 2u;
    }
    if (idx == 1u) {
        return 5u;
    }
    return 10u;
}

#endif /* FT891_VFO_DIAL_STEPS_H */

#ifndef US_60M_H
#define US_60M_H

#include <stdint.h>

enum {
    US60M_NONE = 0,
    US60M_CH1 = 1,
    US60M_CH2 = 2,
    US60M_CH4 = 4,
    US60M_CH5 = 5,
    US60M_SUBBAND = 9,
};

#define US60M_SUB_LO_HZ      5351500u
#define US60M_SUB_HI_HZ      5366500u
#define US60M_CW_SUB_LO_HZ   5351800u
#define US60M_CW_SUB_HI_HZ   5366200u
#define US60M_USB_SUB_LO_HZ  5351500u
#define US60M_USB_SUB_HI_HZ  5363500u
#define US60M_POWER_CAP_W    9u

#define US60M_BADGE_60M      0xC036304Du /* 0xC0 '6' '0' 'M' */
#define US60M_BADGE_9W       0xE0395720u /* 0xE0 '9' 'W' ' ' */
#define US60M_BADGE_CH_BASE  0xC0434830u /* 0xC0 'C' 'H' '0' */

typedef struct {
    uint8_t jumper_config_lo;
    uint8_t region_band_config_flags;
    uint8_t radio_mode_flags;
    uint8_t panel_test_mode_flags;
    uint8_t vfo_memory_mode_flags;
    uint8_t proc_eq_and_split_flags;
    uint8_t vfo_temp_and_tx_flags;
    uint8_t menu_clar_select;
    uint8_t vfo_a_clarifier_flags;
    uint32_t clar_xit_marker;
    uint8_t clar_xit_state;
    uint8_t active_mem_ch;
    uint8_t operating_mode;
    uint32_t active_vfo_freq_hz;
    uint32_t vfo_direct_freq_hz_buf;
    uint8_t band_step_flags;
    uint8_t vfo_a_mode;
    uint32_t vfo_a_freq_hz;
    uint8_t vfo_b_mode;
    uint32_t vfo_b_freq_hz;
    uint32_t synth_tx_effective_hz;
} us60m_state_t;

typedef struct {
    uint32_t top;
    uint32_t bottom;
    uint32_t compact;
} us60m_badge_t;

static inline int us60m_is_stock_us(const us60m_state_t *s) {
    return ((s->jumper_config_lo & 0x67u) == 0x00u) &&
           ((s->region_band_config_flags & 0xE0u) == 0xA0u);
}

static inline uint8_t us60m_classify_vfo(
    const us60m_state_t *s, uint8_t raw_mode, uint32_t freq_hz
) {
    if (!us60m_is_stock_us(s)) return US60M_NONE;
    if ((s->radio_mode_flags & 0x80u) != 0u) return US60M_NONE;
    if ((s->panel_test_mode_flags & 0x08u) != 0u) return US60M_NONE;
    if ((s->vfo_memory_mode_flags & 0x7Eu) != 0u) return US60M_NONE;
    if ((s->proc_eq_and_split_flags & 0x10u) != 0u) return US60M_NONE;
    if ((s->vfo_temp_and_tx_flags & 0x20u) != 0u) return US60M_NONE;
    if ((s->vfo_a_clarifier_flags & 0x80u) != 0u) {
        uint8_t eff = s->menu_clar_select;
        if (s->clar_xit_marker == 0x43585431u &&
            (s->clar_xit_state & 0x80u) != 0u) {
            eff = s->clar_xit_state;
        }
        if ((eff & 0x03u) != 0u) {
            return US60M_NONE;
        }
    }
    if ((raw_mode & 0x80u) != 0u) return US60M_NONE;

    uint8_t mode = raw_mode & 0x0Fu;
    if (mode == 2u || mode == 3u) { /* CW-U, CW-L */
        if (freq_hz >= US60M_CW_SUB_LO_HZ && freq_hz <= US60M_CW_SUB_HI_HZ) {
            return US60M_SUBBAND;
        }
        if (freq_hz == 5332000u) return US60M_CH1;
        if (freq_hz == 5348000u) return US60M_CH2;
        if (freq_hz == 5373000u) return US60M_CH4;
        if (freq_hz == 5405000u) return US60M_CH5;
        return US60M_NONE;
    }
    if (mode == 1u || mode == 9u) { /* USB, DATA-U */
        if (freq_hz >= US60M_USB_SUB_LO_HZ && freq_hz <= US60M_USB_SUB_HI_HZ) {
            return US60M_SUBBAND;
        }
        if (freq_hz == 5330500u) return US60M_CH1;
        if (freq_hz == 5346500u) return US60M_CH2;
        if (freq_hz == 5371500u) return US60M_CH4;
        if (freq_hz == 5403500u) return US60M_CH5;
        return US60M_NONE;
    }
    return US60M_NONE;
}

static inline int us60m_check_tx(const us60m_state_t *s, int stock_allowed) {
    if (stock_allowed) return 1;
    uint32_t hz = ((s->band_step_flags & 0x20u) != 0u)
                      ? s->vfo_direct_freq_hz_buf
                      : s->active_vfo_freq_hz;
    return us60m_classify_vfo(s, s->operating_mode, hz) != US60M_NONE;
}

static inline uint8_t us60m_power_cap(const us60m_state_t *s, uint8_t watts) {
    if (watts <= US60M_POWER_CAP_W) return watts;
    if (!us60m_is_stock_us(s)) return watts;
    if ((s->radio_mode_flags & 0x80u) != 0u) return watts;
    if (s->synth_tx_effective_hz < US60M_SUB_LO_HZ ||
        s->synth_tx_effective_hz > US60M_SUB_HI_HZ) {
        return watts;
    }
    return US60M_POWER_CAP_W;
}

static inline us60m_badge_t us60m_badge(const us60m_state_t *s) {
    us60m_badge_t out = {0u, 0u, 0u};
    uint8_t mem_bits = s->vfo_memory_mode_flags & 0x7Eu;
    uint8_t cls = US60M_NONE;

    if (mem_bits == 0u) {
        uint8_t raw_mode = ((s->proc_eq_and_split_flags & 0x80u) != 0u)
                               ? s->vfo_b_mode
                               : s->vfo_a_mode;
        uint32_t hz = ((s->proc_eq_and_split_flags & 0x80u) != 0u)
                          ? s->vfo_b_freq_hz
                          : s->vfo_a_freq_hz;
        cls = us60m_classify_vfo(s, raw_mode, hz);
    } else if (mem_bits == 0x40u && us60m_is_stock_us(s) &&
               ((s->radio_mode_flags & 0x80u) == 0u) &&
               ((s->panel_test_mode_flags & 0x08u) == 0u) &&
               ((s->proc_eq_and_split_flags & 0x10u) == 0u) &&
               s->active_mem_ch >= 0x75u &&
               s->synth_tx_effective_hz >= US60M_SUB_LO_HZ &&
               s->synth_tx_effective_hz <= US60M_SUB_HI_HZ) {
        cls = US60M_SUBBAND;
    }

    if (cls == US60M_NONE) return out;
    out.top = US60M_BADGE_60M;
    out.bottom = (cls == US60M_SUBBAND)
                     ? US60M_BADGE_9W
                     : (US60M_BADGE_CH_BASE + (uint32_t)cls);
    out.compact = out.bottom;
    return out;
}

#endif

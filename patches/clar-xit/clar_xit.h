/*
 * Portable C99 behavioral model for FT-891 Clarifier Long-Press XIT Toggle
 * (patches/clar-xit). Keep in lockstep with entry.s.
 *
 * Original code (MIT).
 */

#ifndef FT891_CLAR_XIT_H
#define FT891_CLAR_XIT_H

#include <stdbool.h>
#include <stdint.h>

#include "include/rx_guards.h"

#define CX_MODE_RX 0u
#define CX_MODE_TX 1u
#define CX_MODE_TRX 2u

#define CX_STATE_OVERRIDE_ACTIVE 0x80u
#define CX_STATE_PRESS_ARMED 0x40u
#define CX_STATE_MODE_MASK 0x03u

typedef struct {
    /* Patch scratch RAM (1 B at 0xff8f4e) */
    uint8_t clar_xit_state;

    /* Stock radio RAM state */
    uint8_t menu_clar_select;
    uint8_t clarifier_flags;
    uint8_t vfo_a_clarifier_flags;
    int16_t clarifier_offset_hz;
    uint8_t key_event_flags;
    uint8_t panel_tx_trigger_flags;
    uint8_t softkey_saved_slot_idx;

    /* Screen & TX guards */
    uint8_t wait_display_flags;
    uint8_t tx_rx_seq_state;
    uint8_t mox_flags;
    uint8_t cw_spot_flags;
    uint8_t cat_control_flags;
    uint8_t io_phdr;
    uint8_t radio_mode_flags;
    uint8_t cw_edit_and_list_flags;
    uint8_t panel_list_screen_flags;
    uint8_t panel_popup_screen_flags;
    uint8_t panel_special_mode_flags;
    uint8_t panel_test_mode_flags;
    uint8_t tuner_active_flags;
    uint8_t vfo_temp_and_tx_flags;
    uint8_t scan_status_flags;
    uint8_t atas_active_and_tx_flags;
    bool tx_rx_check_blocked;

    /* Stock side-effect test controls / counters */
    bool empty_memory_channel;
    unsigned stock_press_calls;
    unsigned vfo_mark_dirty_calls;
    unsigned popup_aux_close_calls;
    unsigned toast_clear_calls;
    unsigned softkey_assign_calls;
    uint8_t softkey_last_func_id;
    unsigned long_beep_calls;
} cx_env_t;

static inline uint8_t cx_effective_mode(const cx_env_t *env) {
    if ((env->clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) != 0u) {
        return env->clar_xit_state & CX_STATE_MODE_MASK;
    }
    return env->menu_clar_select & CX_STATE_MODE_MASK;
}

static inline bool cx_is_eligible(const cx_env_t *env) {
    if (!ft891_tx_idle_ok(
            env->wait_display_flags,
            env->tx_rx_seq_state,
            env->mox_flags,
            env->cw_spot_flags,
            env->cat_control_flags,
            env->io_phdr
        )) {
        return false;
    }
    if (!ft891_screen_base_ok(
            env->panel_special_mode_flags,
            env->panel_list_screen_flags,
            env->cw_edit_and_list_flags,
            env->tuner_active_flags,
            env->vfo_temp_and_tx_flags
        )) {
        return false;
    }
    if ((env->radio_mode_flags & FT891_GUARD_RADIO_NORMAL) != 0u) {
        return false;
    }
    if ((env->panel_popup_screen_flags & FT891_GUARD_POPUP_HIGH) != 0u) {
        return false;
    }
    if ((env->panel_test_mode_flags & FT891_GUARD_PANEL_TEST) != 0u) {
        return false;
    }
    if ((env->panel_tx_trigger_flags & FT891_GUARD_PANEL_TX_TRIGGER) != 0u) {
        return false;
    }
    if ((env->scan_status_flags & FT891_GUARD_SCAN) != 0u) {
        return false;
    }
    if ((env->atas_active_and_tx_flags & 0x20u) != 0u) {
        return false;
    }
    if (env->tx_rx_check_blocked) {
        return false;
    }
    return true;
}

static inline void cx_stock_clar_toggle(cx_env_t *env) {
    env->stock_press_calls++;
    env->clarifier_flags = env->vfo_a_clarifier_flags;
    if (env->empty_memory_channel) {
        env->key_event_flags |= 0x01u;
        return;
    }
    env->clarifier_flags ^= 0x80u;
    env->vfo_a_clarifier_flags = env->clarifier_flags;
    env->vfo_mark_dirty_calls++;
    env->softkey_saved_slot_idx = 3u;
    env->softkey_assign_calls++;
    env->softkey_last_func_id = 0x2bu;
}

static inline uint8_t cx_on_press(cx_env_t *env) {
    env->clar_xit_state &= (uint8_t)~CX_STATE_PRESS_ARMED;
    if (!cx_is_eligible(env)) {
        return 0u;
    }
    env->clar_xit_state |= CX_STATE_PRESS_ARMED;
    return 1u;
}

static inline uint8_t cx_on_short_release(cx_env_t *env) {
    if ((env->clar_xit_state & CX_STATE_PRESS_ARMED) == 0u) {
        return 0u;
    }
    env->clar_xit_state &= (uint8_t)~CX_STATE_PRESS_ARMED;
    if (!cx_is_eligible(env)) {
        return 1u;
    }
    env->clar_xit_state &= (uint8_t)~CX_STATE_OVERRIDE_ACTIVE;
    cx_stock_clar_toggle(env);
    return 1u;
}

static inline uint8_t cx_on_long_hold(cx_env_t *env) {
    if ((env->clar_xit_state & CX_STATE_PRESS_ARMED) == 0u) {
        return 0u;
    }
    env->clar_xit_state &= (uint8_t)~CX_STATE_PRESS_ARMED;
    if (!cx_is_eligible(env)) {
        return 1u;
    }

    env->clarifier_flags = env->vfo_a_clarifier_flags;
    if ((env->clarifier_flags & 0x80u) == 0u) {
        uint8_t saved = env->menu_clar_select & CX_STATE_MODE_MASK;
        env->clar_xit_state = (saved == CX_MODE_TX) ? 0u : (CX_STATE_OVERRIDE_ACTIVE | CX_MODE_TX);
        cx_stock_clar_toggle(env);
        if ((env->clarifier_flags & 0x80u) == 0u) {
            env->clar_xit_state = 0u;
            env->key_event_flags |= 0x01u;
            return 1u;
        }
        env->long_beep_calls++;
        env->key_event_flags |= 0x01u;
        return 1u;
    }

    uint8_t cur = cx_effective_mode(env);
    uint8_t next = (cur == CX_MODE_TX) ? CX_MODE_RX : CX_MODE_TX;
    uint8_t saved = env->menu_clar_select & CX_STATE_MODE_MASK;
    env->clar_xit_state = (next == saved) ? 0u : (uint8_t)(CX_STATE_OVERRIDE_ACTIVE | next);

    env->popup_aux_close_calls++;
    env->toast_clear_calls++;
    env->softkey_saved_slot_idx = 3u;
    env->softkey_assign_calls++;
    env->softkey_last_func_id = 0x2bu;
    env->vfo_mark_dirty_calls++;
    env->panel_tx_trigger_flags |= 0x01u;
    env->long_beep_calls++;
    env->key_event_flags |= 0x01u;
    return 1u;
}

static inline bool cx_rx_should_apply_offset(cx_env_t *env) {
    if ((env->vfo_a_clarifier_flags & 0x80u) == 0u) {
        env->clar_xit_state &= (uint8_t)~CX_STATE_OVERRIDE_ACTIVE;
        return false;
    }
    return (cx_effective_mode(env) & 1u) == 0u;
}

static inline bool cx_tx_should_apply_offset(cx_env_t *env) {
    if ((env->vfo_a_clarifier_flags & 0x80u) == 0u) {
        env->clar_xit_state &= (uint8_t)~CX_STATE_OVERRIDE_ACTIVE;
        return false;
    }
    return (cx_effective_mode(env) & 3u) != 0u;
}

static inline bool cx_format_panel_prefix(cx_env_t *env, char out[9]) {
    if ((env->vfo_a_clarifier_flags & 0x80u) == 0u) {
        env->clar_xit_state &= (uint8_t)~CX_STATE_OVERRIDE_ACTIVE;
        out[0] = '\0';
        return false;
    }
    uint8_t eff = cx_effective_mode(env);
    const char *tag = (eff == CX_MODE_TX) ? "CLAR TX " :
                      (eff == CX_MODE_TRX) ? "CLAR TRX" :
                                             "CLAR RX ";
    for (int i = 0; i < 8; i++) {
        out[i] = tag[i];
    }
    out[8] = '\0';
    return true;
}

#endif /* FT891_CLAR_XIT_H */

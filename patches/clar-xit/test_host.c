/*
 * Host unit tests for FT-891 Clarifier Long-Press XIT Toggle (patches/clar-xit).
 */

#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "clar_xit.h"

static void init_env(cx_env_t *env, uint8_t saved_0518) {
    memset(env, 0, sizeof(*env));
    env->menu_clar_select = saved_0518;
    env->clarifier_offset_hz = 250;
}

static void test_off_short_and_long_saved_rx(void) {
    cx_env_t env;
    char prefix[9];

    /* OFF -> short press -> ON in saved RX, offset preserved */
    init_env(&env, CX_MODE_RX);
    assert(cx_on_press(&env) == 1u);
    assert((env.clar_xit_state & CX_STATE_PRESS_ARMED) != 0u);
    /* Panel redraw while Clarifier is still OFF must preserve press_armed! */
    assert(!cx_format_panel_prefix(&env, prefix));
    assert((env.clar_xit_state & CX_STATE_PRESS_ARMED) != 0u);

    assert(cx_on_short_release(&env) == 1u);
    assert((env.vfo_a_clarifier_flags & 0x80u) != 0u);
    assert(cx_effective_mode(&env) == CX_MODE_RX);
    assert(env.menu_clar_select == CX_MODE_RX);
    assert(env.clarifier_offset_hz == 250);
    assert(cx_rx_should_apply_offset(&env));
    assert(!cx_tx_should_apply_offset(&env));
    assert(cx_format_panel_prefix(&env, prefix));
    assert(strcmp(prefix, "CLAR RX ") == 0);

    /* ON (RX) -> short press -> OFF, offset preserved */
    assert(cx_on_press(&env) == 1u);
    assert(cx_on_short_release(&env) == 1u);
    assert((env.vfo_a_clarifier_flags & 0x80u) == 0u);
    assert(env.clarifier_offset_hz == 250);

    /* OFF -> long press -> ON in temporary TX (XIT), saved 05-18 untouched */
    assert(cx_on_press(&env) == 1u);
    assert(cx_on_long_hold(&env) == 1u);
    assert((env.vfo_a_clarifier_flags & 0x80u) != 0u);
    assert(cx_effective_mode(&env) == CX_MODE_TX);
    assert(env.menu_clar_select == CX_MODE_RX);
    assert((env.clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) != 0u);
    assert(env.clarifier_offset_hz == 250);
    assert(env.long_beep_calls == 1u);
    assert((env.key_event_flags & 0x01u) != 0u);
    assert(!cx_rx_should_apply_offset(&env));
    assert(cx_tx_should_apply_offset(&env));
    assert(cx_format_panel_prefix(&env, prefix));
    assert(strcmp(prefix, "CLAR TX ") == 0);

    /* ON (temp TX) -> short press -> OFF and override cleared */
    env.key_event_flags = 0u;
    assert(cx_on_press(&env) == 1u);
    assert(cx_on_short_release(&env) == 1u);
    assert((env.vfo_a_clarifier_flags & 0x80u) == 0u);
    assert((env.clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) == 0u);
    assert(env.menu_clar_select == CX_MODE_RX);
    assert(env.clarifier_offset_hz == 250);

    /* Subsequent short press turns ON in saved RX */
    assert(cx_on_press(&env) == 1u);
    assert(cx_on_short_release(&env) == 1u);
    assert(cx_effective_mode(&env) == CX_MODE_RX);
}

static void test_on_long_hold_toggles_rx_tx_for_all_saved_modes(void) {
    cx_env_t env;
    char prefix[9];

    /* Saved RX: ON (RX) -> long -> TX -> long -> RX (override cleared!) */
    init_env(&env, CX_MODE_RX);
    env.vfo_a_clarifier_flags = 0x80u;
    env.clarifier_offset_hz = -400;

    assert(cx_on_press(&env) == 1u);
    assert(cx_on_long_hold(&env) == 1u);
    assert((env.vfo_a_clarifier_flags & 0x80u) != 0u);
    assert(cx_effective_mode(&env) == CX_MODE_TX);
    assert((env.clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) != 0u);
    assert(env.menu_clar_select == CX_MODE_RX);
    assert(env.clarifier_offset_hz == -400);
    assert(env.vfo_mark_dirty_calls == 1u);
    assert(env.softkey_saved_slot_idx == 3u);
    assert(env.softkey_last_func_id == 0x2bu);
    assert((env.panel_tx_trigger_flags & 0x01u) != 0u);
    assert(cx_format_panel_prefix(&env, prefix) && strcmp(prefix, "CLAR TX ") == 0);

    assert(cx_on_press(&env) == 1u);
    assert(cx_on_long_hold(&env) == 1u);
    assert(cx_effective_mode(&env) == CX_MODE_RX);
    assert((env.clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) == 0u);
    assert(env.clarifier_offset_hz == -400);
    assert(cx_format_panel_prefix(&env, prefix) && strcmp(prefix, "CLAR RX ") == 0);

    /* Saved TX: OFF -> long -> ON (TX, no override needed); ON -> long -> temp RX */
    init_env(&env, CX_MODE_TX);
    assert(cx_on_press(&env) == 1u);
    assert(cx_on_long_hold(&env) == 1u);
    assert((env.vfo_a_clarifier_flags & 0x80u) != 0u);
    assert(cx_effective_mode(&env) == CX_MODE_TX);
    assert((env.clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) == 0u);

    assert(cx_on_press(&env) == 1u);
    assert(cx_on_long_hold(&env) == 1u);
    assert(cx_effective_mode(&env) == CX_MODE_RX);
    assert((env.clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) != 0u);
    assert(env.menu_clar_select == CX_MODE_TX);

    /* Saved TRX: short ON -> TRX -> long -> TX -> long -> RX -> short OFF -> short ON -> TRX */
    init_env(&env, CX_MODE_TRX);
    assert(cx_on_press(&env) == 1u);
    assert(cx_on_short_release(&env) == 1u);
    assert(cx_effective_mode(&env) == CX_MODE_TRX);
    assert(cx_rx_should_apply_offset(&env) && cx_tx_should_apply_offset(&env));
    assert(cx_format_panel_prefix(&env, prefix) && strcmp(prefix, "CLAR TRX") == 0);

    assert(cx_on_press(&env) == 1u);
    assert(cx_on_long_hold(&env) == 1u);
    assert(cx_effective_mode(&env) == CX_MODE_TX);
    assert(env.menu_clar_select == CX_MODE_TRX);

    assert(cx_on_press(&env) == 1u);
    assert(cx_on_long_hold(&env) == 1u);
    assert(cx_effective_mode(&env) == CX_MODE_RX);
    assert(env.menu_clar_select == CX_MODE_TRX);

    assert(cx_on_press(&env) == 1u);
    assert(cx_on_short_release(&env) == 1u);
    assert((env.vfo_a_clarifier_flags & 0x80u) == 0u);
    assert((env.clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) == 0u);

    assert(cx_on_press(&env) == 1u);
    assert(cx_on_short_release(&env) == 1u);
    assert(cx_effective_mode(&env) == CX_MODE_TRX);
}

static void test_guards_and_edge_cases(void) {
    cx_env_t env;
    char prefix[9];

    /* Menus, popups, scope, scan, and TX pass straight through on press */
    init_env(&env, CX_MODE_RX);
    env.radio_mode_flags = 0x08u; /* Menu */
    assert(cx_on_press(&env) == 0u);
    assert(cx_on_short_release(&env) == 0u);
    assert(cx_on_long_hold(&env) == 0u);

    init_env(&env, CX_MODE_RX);
    env.panel_popup_screen_flags = 0x80u; /* F-LIST */
    assert(cx_on_press(&env) == 0u);

    init_env(&env, CX_MODE_RX);
    env.tuner_active_flags = 0x02u; /* Scope */
    assert(cx_on_press(&env) == 0u);

    init_env(&env, CX_MODE_RX);
    env.scan_status_flags = 0x80u; /* Scan */
    assert(cx_on_press(&env) == 0u);

    init_env(&env, CX_MODE_RX);
    env.wait_display_flags = 0x80u; /* TX active */
    assert(cx_on_press(&env) == 0u);

    init_env(&env, CX_MODE_RX);
    env.tx_rx_check_blocked = true;
    assert(cx_on_press(&env) == 0u);

    /* TX starting mid-hold blocks both short_release and long_hold without clearing active XIT! */
    init_env(&env, CX_MODE_RX);
    env.vfo_a_clarifier_flags = 0x80u;
    env.clar_xit_state = CX_STATE_OVERRIDE_ACTIVE | CX_MODE_TX;
    assert(cx_on_press(&env) == 1u);
    env.wait_display_flags = 0x80u; /* TX trips mid-hold */
    assert(cx_on_short_release(&env) == 1u);
    assert((env.vfo_a_clarifier_flags & 0x80u) != 0u);
    assert(cx_effective_mode(&env) == CX_MODE_TX);
    assert(env.stock_press_calls == 0u);

    env.wait_display_flags = 0u;
    assert(cx_on_press(&env) == 1u);
    env.tx_rx_seq_state = 2u; /* TX sequencer active mid-hold */
    assert(cx_on_long_hold(&env) == 1u);
    assert(cx_effective_mode(&env) == CX_MODE_TX);
    assert(env.long_beep_calls == 0u);

    /* Empty memory channel abort on OFF -> long_hold drops override */
    init_env(&env, CX_MODE_RX);
    env.empty_memory_channel = true;
    assert(cx_on_press(&env) == 1u);
    assert(cx_on_long_hold(&env) == 1u);
    assert((env.vfo_a_clarifier_flags & 0x80u) == 0u);
    assert((env.clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) == 0u);
    assert(env.long_beep_calls == 0u);

    /* External Clarifier OFF (CAT CF000; / MULTI / band change) auto-clears override */
    init_env(&env, CX_MODE_RX);
    env.vfo_a_clarifier_flags = 0x80u;
    env.clar_xit_state = CX_STATE_OVERRIDE_ACTIVE | CX_MODE_TX;
    env.vfo_a_clarifier_flags = 0x00u;
    assert(!cx_format_panel_prefix(&env, prefix));
    assert((env.clar_xit_state & CX_STATE_OVERRIDE_ACTIVE) == 0u);
    assert(cx_effective_mode(&env) == CX_MODE_RX);

    /* Power cycle resets scratch RAM while saved 05-18 stays RX */
    init_env(&env, CX_MODE_RX);
    assert(cx_on_press(&env) == 1u);
    assert(cx_on_long_hold(&env) == 1u);
    assert(cx_effective_mode(&env) == CX_MODE_TX);
    env.clar_xit_state = 0u; /* cold boot clears scratch RAM */
    assert(cx_effective_mode(&env) == CX_MODE_RX);
}

int main(void) {
    test_off_short_and_long_saved_rx();
    test_on_long_hold_toggles_rx_tx_for_all_saved_modes();
    test_guards_and_edge_cases();
    puts("clar-xit host tests passed");
    return 0;
}

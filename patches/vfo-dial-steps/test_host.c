#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "vfo_dial_steps.h"

/* Stock defaults:
 *   0xFF8DAB = 0x94 (14-02=10Hz, 14-05=5Hz, 14-03=10Hz, 14-04=100Hz, bits 1..0=0)
 *   0xFF8DAC = 0x01 (14-06=5kHz, 14-07=5kHz, bits 7..6=0) */
#define STOCK_DEFAULT_DAB 0x94u
#define STOCK_DEFAULT_DAC 0x01u

static vds_state_t make_stock_state(void) {
    vds_state_t st;
    memset(&st, 0, sizeof(st));
    st.menu_dial_step_flags = STOCK_DEFAULT_DAB;
    st.menu_am_fm_ch_step_flags = STOCK_DEFAULT_DAC;
    return st;
}

static void test_defaults_and_labels(void) {
    vds_state_t st = make_stock_state();

    assert(vds_get_1402(&st) == 2u);
    assert(vds_1402_is_default(&st));
    assert(strcmp(vds_1402_label(&st), "10Hz           ") == 0);
    assert(vds_1402_cat_read(&st) == '2');

    assert(vds_get_1403(&st) == 0u);
    assert(vds_1403_is_default(&st));
    assert(strcmp(vds_1403_label(&st), "10Hz           ") == 0);
    assert(vds_1403_cat_read(&st) == '0');

    assert(vds_get_1405(&st) == 1u);
    assert(vds_1405_is_default(&st));
    assert(strcmp(vds_1405_label(&st), "5Hz            ") == 0);
    assert(vds_1405_cat_read(&st) == '1');
}

static void test_1402_all_states_rollback_and_isolation(void) {
    vds_state_t st = make_stock_state();
    const uint16_t exp_norm[6] = {2, 5, 10, 50, 100, 10};
    const uint16_t exp_fast[6] = {100, 100, 100, 500, 1000, 1000};
    const uint16_t exp_clar[6] = {2, 5, 10, 10, 10, 10};
    const char *exp_lbl[6] = {
        "2Hz            ",
        "5Hz            ",
        "10Hz           ",
        "50Hz           ",
        "100Hz          ",
        "10Hz/1kHz      ",
    };

    for (uint8_t i = 0; i < 6u; i++) {
        assert(vds_1402_cat_write(&st, (char)('0' + i)));
        assert(vds_get_1402(&st) == i);
        assert(vds_1402_cat_read(&st) == (char)('0' + i));
        assert(strcmp(vds_1402_label(&st), exp_lbl[i]) == 0);
        assert(vds_1402_is_default(&st) == (i == 2u));

        /* Stock bits 7..6 must stay strictly in {0, 1, 2} for clean rollback. */
        uint8_t stock_b76 = (uint8_t)((st.menu_dial_step_flags >> 6) & 0x03u);
        assert(stock_b76 <= 2u);
        assert((st.menu_dial_step_flags & 0x3Du) == (STOCK_DEFAULT_DAB & 0x3Du));
        assert(st.menu_am_fm_ch_step_flags == STOCK_DEFAULT_DAC);

        st.fast_and_lock_flags = 0x00u;
        assert(vds_ssb_cw_step_hz(&st, true) == exp_norm[i]);
        st.fast_and_lock_flags = 0x80u;
        assert(vds_ssb_cw_step_hz(&st, true) == exp_fast[i]);
        assert(vds_clar_step_hz(&st, true) == exp_clar[i]);
    }

    /* 10Hz/1kHz rolls back specifically to stock 10Hz default (b76 == 2). */
    assert(vds_1402_cat_write(&st, '5'));
    assert(((st.menu_dial_step_flags >> 6) & 0x03u) == 2u);

    uint8_t saved = st.menu_dial_step_flags;
    assert(!vds_1402_cat_write(&st, '6'));
    assert(!vds_1402_cat_write(&st, '9'));
    assert(!vds_1402_cat_write(&st, '/'));
    assert(st.menu_dial_step_flags == saved);

    vds_1402_inc(&st);
    assert(vds_get_1402(&st) == 5u);
    for (int k = 0; k < 10; k++) {
        vds_1402_dec(&st);
    }
    assert(vds_get_1402(&st) == 0u);
    for (int k = 0; k < 10; k++) {
        vds_1402_inc(&st);
    }
    assert(vds_get_1402(&st) == 5u);

    vds_1402_reset(&st);
    assert(vds_get_1402(&st) == 2u);
    assert(vds_1402_is_default(&st));
}

static void test_1403_ascending_ui_and_stock_compat_cat(void) {
    vds_state_t st = make_stock_state();
    const char exp_cat[4] = {'0', '2', '1', '3'};
    const uint16_t exp_norm[4] = {10, 50, 100, 10};
    const uint16_t exp_fast[4] = {100, 500, 1000, 1000};
    const char *exp_lbl[4] = {
        "10Hz           ",
        "50Hz           ",
        "100Hz          ",
        "10Hz/1kHz      ",
    };

    for (uint8_t ui = 0; ui < 4u; ui++) {
        assert(vds_get_1403(&st) == ui);
        assert(vds_1403_cat_read(&st) == exp_cat[ui]);
        assert(strcmp(vds_1403_label(&st), exp_lbl[ui]) == 0);
        assert(vds_1403_is_default(&st) == (ui == 0u));
        assert((st.menu_dial_step_flags & 0xF6u) == (STOCK_DEFAULT_DAB & 0xF6u));

        st.fast_and_lock_flags = 0x00u;
        assert(vds_am_step_hz(&st) == exp_norm[ui]);
        st.fast_and_lock_flags = 0x80u;
        assert(vds_am_step_hz(&st) == exp_fast[ui]);

        vds_1403_inc(&st);
    }
    assert(vds_get_1403(&st) == 3u);

    assert(vds_1403_cat_write(&st, '1'));
    assert(vds_get_1403(&st) == 2u);
    assert(strcmp(vds_1403_label(&st), "100Hz          ") == 0);
    assert((st.menu_dial_step_flags & 0x08u) == 0x08u);
    assert((st.menu_dial_step_flags & 0x01u) == 0x00u);

    assert(vds_1403_cat_write(&st, '2'));
    assert(vds_get_1403(&st) == 1u);
    assert(strcmp(vds_1403_label(&st), "50Hz           ") == 0);

    assert(vds_1403_cat_write(&st, '3'));
    assert(vds_get_1403(&st) == 3u);
    assert(strcmp(vds_1403_label(&st), "10Hz/1kHz      ") == 0);

    uint8_t saved = st.menu_dial_step_flags;
    assert(!vds_1403_cat_write(&st, '4'));
    assert(!vds_1403_cat_write(&st, '9'));
    assert(st.menu_dial_step_flags == saved);

    vds_1403_reset(&st);
    assert(vds_get_1403(&st) == 0u);
    assert(vds_1403_is_default(&st));
}

static void test_1405_all_states_isolation_and_profile_snapshot(void) {
    vds_state_t st = make_stock_state();
    /* Set non-zero stock 14-06 (5 = 0b101) and 14-07 (6 = 0b110) in 0xFF8DAC bits 5..0. */
    st.menu_am_fm_ch_step_flags = 0x35u;
    const uint16_t exp_norm[6] = {2, 5, 10, 50, 100, 10};
    const uint16_t exp_fast[6] = {100, 100, 100, 500, 1000, 1000};
    const uint16_t exp_clar[6] = {2, 5, 10, 10, 10, 10};

    for (uint8_t i = 0; i < 6u; i++) {
        assert(vds_1405_cat_write(&st, (char)('0' + i)));
        assert(vds_get_1405(&st) == i);
        assert(vds_1405_cat_read(&st) == (char)('0' + i));
        assert(vds_1405_is_default(&st) == (i == 1u));
        assert(((st.menu_dial_step_flags >> 4) & 0x03u) <= 2u);
        /* 14-06 / 14-07 bits 6..0 in 0xFF8DAC must never be disturbed. */
        assert((st.menu_am_fm_ch_step_flags & 0x7Fu) == 0x35u);
        assert((st.menu_am_fm_ch_step_flags >> 7) == (i >= 3u ? 1u : 0u));

        st.fast_and_lock_flags = 0x00u;
        assert(vds_ssb_cw_step_hz(&st, false) == exp_norm[i]);
        st.fast_and_lock_flags = 0x80u;
        assert(vds_ssb_cw_step_hz(&st, false) == exp_fast[i]);
        assert(vds_clar_step_hz(&st, false) == exp_clar[i]);
    }

    /* Profile snapshot & recall: save at 5Hz, switch to 10Hz/1kHz, restore snapshot. */
    vds_1405_reset(&st);
    assert(vds_get_1405(&st) == 1u);
    uint8_t snap_dab = st.menu_dial_step_flags;
    uint8_t snap_dac = st.menu_am_fm_ch_step_flags;

    assert(vds_1405_cat_write(&st, '5'));
    assert(vds_get_1405(&st) == 5u);

    st.menu_dial_step_flags = snap_dab;
    st.menu_am_fm_ch_step_flags = snap_dac;
    assert(vds_get_1405(&st) == 1u);
    assert(vds_1405_is_default(&st));
}

static void test_corrupt_bitfield_sanitization(void) {
    vds_state_t st = make_stock_state();

    /* Invalid raw 2-bit value 3 in bits 7..6 and bits 5..4 clamps to 2. */
    st.menu_dial_step_flags = 0xF4u;
    st.menu_am_fm_ch_step_flags = 0x01u;
    assert(vds_get_1402(&st) == 2u);
    assert(vds_get_1405(&st) == 2u);

    /* With extended bits also set, clamps to max valid index 5. */
    st.menu_dial_step_flags = 0xF6u;
    st.menu_am_fm_ch_step_flags = 0x81u;
    assert(vds_get_1402(&st) == 5u);
    assert(vds_get_1405(&st) == 5u);
}

int main(void) {
    test_defaults_and_labels();
    test_1402_all_states_rollback_and_isolation();
    test_1403_ascending_ui_and_stock_compat_cat();
    test_1405_all_states_isolation_and_profile_snapshot();
    test_corrupt_bitfield_sanitization();
    printf("vfo-dial-steps host tests passed\n");
    return 0;
}

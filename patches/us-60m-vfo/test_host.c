#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "us_60m.h"

static us60m_state_t make_us_vfo(uint8_t mode, uint32_t hz) {
    us60m_state_t s;
    memset(&s, 0, sizeof(s));
    s.jumper_config_lo = 0x18;          /* US 100 W unmodified */
    s.region_band_config_flags = 0xA0;  /* US boot flags */
    s.vfo_memory_mode_flags = 0x80;     /* plain VFO (bits 6..1 clear) */
    s.operating_mode = mode;
    s.active_vfo_freq_hz = hz;
    s.vfo_a_mode = mode;
    s.vfo_a_freq_hz = hz;
    s.synth_tx_effective_hz = hz;
    return s;
}

static void test_region_predicate(void) {
    us60m_state_t s = make_us_vfo(2, 5358500u);
    assert(us60m_is_stock_us(&s));

    /* All valid US power-class jumper bits (0x00, 0x08, 0x10, 0x18) + bit 7 */
    uint8_t ok_lo[] = {0x00, 0x08, 0x10, 0x18, 0x80, 0x98};
    for (size_t i = 0; i < sizeof(ok_lo); i++) {
        s.jumper_config_lo = ok_lo[i];
        assert(us60m_is_stock_us(&s));
    }

    /* Non-US regions (1..7), expanded band (0x20), MARS (0x40) rejected */
    uint8_t bad_lo[] = {0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x20, 0x40, 0x60, 0x78};
    for (size_t i = 0; i < sizeof(bad_lo); i++) {
        s.jumper_config_lo = bad_lo[i];
        assert(!us60m_is_stock_us(&s));
        assert(!us60m_check_tx(&s, 0));
        assert(us60m_power_cap(&s, 50) == 50);
        assert(us60m_badge(&s).top == 0);
    }

    /* Wrong boot region flags (JA 0xC0, EU 0x00, ambiguous 0xE0/0x80/0x20) rejected */
    s.jumper_config_lo = 0x00;
    uint8_t bad_rf[] = {0x00, 0x20, 0x40, 0x60, 0x80, 0xC0, 0xE0};
    for (size_t i = 0; i < sizeof(bad_rf); i++) {
        s.region_band_config_flags = bad_rf[i];
        assert(!us60m_is_stock_us(&s));
        assert(!us60m_check_tx(&s, 0));
    }
}

static void test_cw_channels_and_subband(void) {
    const uint32_t ch_hz[4] = {5332000u, 5348000u, 5373000u, 5405000u};
    const uint8_t ch_id[4] = {US60M_CH1, US60M_CH2, US60M_CH4, US60M_CH5};

    for (uint8_t mode = 2; mode <= 3; mode++) { /* CW-U, CW-L */
        for (int i = 0; i < 4; i++) {
            us60m_state_t s = make_us_vfo(mode, ch_hz[i]);
            assert(us60m_classify_vfo(&s, mode, ch_hz[i]) == ch_id[i]);
            assert(us60m_check_tx(&s, 0) == 1);
            assert(us60m_power_cap(&s, 100) == 100);
            us60m_badge_t b = us60m_badge(&s);
            assert(b.top == US60M_BADGE_60M);
            assert(b.bottom == US60M_BADGE_CH_BASE + ch_id[i]);
            assert(b.compact == b.bottom);

            /* Off by 1 Hz or 10 Hz denied */
            s.active_vfo_freq_hz = ch_hz[i] - 1u;
            s.vfo_a_freq_hz = ch_hz[i] - 1u;
            assert(us60m_check_tx(&s, 0) == 0);
            assert(us60m_badge(&s).top == 0);
            s.active_vfo_freq_hz = ch_hz[i] + 10u;
            s.vfo_a_freq_hz = ch_hz[i] + 10u;
            assert(us60m_check_tx(&s, 0) == 0);
            assert(us60m_badge(&s).top == 0);
        }

        /* CW sub-band edges (+/-300 Hz guard inside 5351.5-5366.5 kHz) */
        const uint32_t ok_sub[] = {5351800u, 5358500u, 5366200u};
        for (int i = 0; i < 3; i++) {
            us60m_state_t s = make_us_vfo(mode, ok_sub[i]);
            assert(us60m_check_tx(&s, 0) == 1);
            assert(us60m_power_cap(&s, 50) == 9);
            us60m_badge_t b = us60m_badge(&s);
            assert(b.top == US60M_BADGE_60M);
            assert(b.bottom == US60M_BADGE_9W);
            assert(b.compact == US60M_BADGE_9W);
        }

        const uint32_t bad_sub[] = {5351500u, 5351799u, 5366201u, 5366500u, 5340000u, 5390000u};
        for (int i = 0; i < 6; i++) {
            us60m_state_t s = make_us_vfo(mode, bad_sub[i]);
            assert(us60m_check_tx(&s, 0) == 0);
            assert(us60m_badge(&s).top == 0);
        }
    }
}

static void test_usb_and_data_u(void) {
    const uint8_t modes[2] = {1u, 9u}; /* USB, DATA-U */
    const uint32_t ch_hz[4] = {5330500u, 5346500u, 5371500u, 5403500u};
    const uint8_t ch_id[4] = {US60M_CH1, US60M_CH2, US60M_CH4, US60M_CH5};

    for (int m = 0; m < 2; m++) {
        uint8_t mode = modes[m];
        for (int i = 0; i < 4; i++) {
            us60m_state_t s = make_us_vfo(mode, ch_hz[i]);
            assert(us60m_classify_vfo(&s, mode, ch_hz[i]) == ch_id[i]);
            assert(us60m_check_tx(&s, 0) == 1);
            assert(us60m_power_cap(&s, 100) == 100);
            us60m_badge_t b = us60m_badge(&s);
            assert(b.top == US60M_BADGE_60M);
            assert(b.bottom == US60M_BADGE_CH_BASE + ch_id[i]);

            /* Center frequency (not suppressed carrier) denied for USB/DATA-U */
            s.active_vfo_freq_hz = ch_hz[i] + 1500u;
            s.vfo_a_freq_hz = ch_hz[i] + 1500u;
            assert(us60m_check_tx(&s, 0) == 0);
            assert(us60m_badge(&s).top == 0);
        }

        const uint32_t ok_sub[] = {5351500u, 5357000u, 5363500u};
        for (int i = 0; i < 3; i++) {
            us60m_state_t s = make_us_vfo(mode, ok_sub[i]);
            assert(us60m_check_tx(&s, 0) == 1);
            assert(us60m_power_cap(&s, 50) == 9);
            assert(us60m_badge(&s).bottom == US60M_BADGE_9W);
        }

        const uint32_t bad_sub[] = {5351499u, 5363501u, 5365000u, 5366500u};
        for (int i = 0; i < 4; i++) {
            us60m_state_t s = make_us_vfo(mode, bad_sub[i]);
            assert(us60m_check_tx(&s, 0) == 0);
            assert(us60m_badge(&s).top == 0);
        }
    }
}

static void test_disallowed_modes_and_gates(void) {
    /* LSB(0), AM(4), FM(5), RTTY-L(6), RTTY-U(7), DATA-L(8), unknown(10), preset bit7 */
    const uint8_t bad_modes[] = {0, 4, 5, 6, 7, 8, 10, 0x81, 0x82};
    for (size_t i = 0; i < sizeof(bad_modes); i++) {
        us60m_state_t s = make_us_vfo(bad_modes[i], 5358500u);
        assert(us60m_check_tx(&s, 0) == 0);
        assert(us60m_badge(&s).top == 0);
    }

    /* SPLIT */
    us60m_state_t s = make_us_vfo(2, 5358500u);
    s.proc_eq_and_split_flags = 0x10;
    assert(us60m_check_tx(&s, 0) == 0);
    assert(us60m_badge(&s).top == 0);

    /* VFO-B simplex allowed */
    s = make_us_vfo(0, 14060000u); /* VFO-A unrelated */
    s.proc_eq_and_split_flags = 0x80;
    s.operating_mode = 2;
    s.active_vfo_freq_hz = 5358500u;
    s.vfo_b_mode = 2;
    s.vfo_b_freq_hz = 5358500u;
    s.synth_tx_effective_hz = 5358500u;
    assert(us60m_check_tx(&s, 0) == 1);
    assert(us60m_badge(&s).bottom == US60M_BADGE_9W);

    /* RIT allowed, XIT and TRX clarifier denied */
    s = make_us_vfo(2, 5358500u);
    s.vfo_a_clarifier_flags = 0x80;
    s.menu_clar_select = 0; /* RX CLAR (RIT) */
    assert(us60m_check_tx(&s, 0) == 1);
    assert(us60m_badge(&s).bottom == US60M_BADGE_9W);

    s.menu_clar_select = 1; /* TX CLAR (XIT) */
    assert(us60m_check_tx(&s, 0) == 0);
    assert(us60m_badge(&s).top == 0);

    s.menu_clar_select = 2; /* TRX CLAR */
    assert(us60m_check_tx(&s, 0) == 0);
    assert(us60m_badge(&s).top == 0);

    s.vfo_a_clarifier_flags = 0x00; /* Clarifier OFF -> allowed even if menu=TX */
    assert(us60m_check_tx(&s, 0) == 1);

    /* clar-xit CXT1 temporary RAM override takes precedence when installed */
    s.vfo_a_clarifier_flags = 0x80;
    s.menu_clar_select = 0; /* saved RX */
    s.clar_xit_marker = 0x43585431u; /* 'CXT1' */
    s.clar_xit_state = 0x81; /* temp TX (XIT) */
    assert(us60m_check_tx(&s, 0) == 0);
    assert(us60m_badge(&s).top == 0);
    s.menu_clar_select = 1; /* saved TX */
    s.clar_xit_state = 0x80; /* temp RX (RIT) */
    assert(us60m_check_tx(&s, 0) == 1);
    assert(us60m_badge(&s).bottom == US60M_BADGE_9W);
    s.clar_xit_marker = 0xFFFFFFFFu; /* clar-xit absent -> falls back to menu=TX */
    assert(us60m_check_tx(&s, 0) == 0);

    /* CW AUTO MODE bit 5 blocks */
    s = make_us_vfo(2, 5358500u);
    s.vfo_temp_and_tx_flags = 0x20;
    assert(us60m_check_tx(&s, 0) == 0);
    assert(us60m_badge(&s).top == 0);

    /* Alignment mode & panel test mode block */
    s = make_us_vfo(2, 5358500u);
    s.radio_mode_flags = 0x80;
    assert(us60m_check_tx(&s, 0) == 0);
    assert(us60m_power_cap(&s, 100) == 100);
    assert(us60m_badge(&s).top == 0);

    s = make_us_vfo(2, 5358500u);
    s.panel_test_mode_flags = 0x08;
    assert(us60m_check_tx(&s, 0) == 0);
    assert(us60m_badge(&s).top == 0);

    /* Memory / MT / HOME / PMS / QMB / QMB-MT all denied for VFO check */
    for (int bit = 1; bit <= 6; bit++) {
        s = make_us_vfo(2, 5358500u);
        s.vfo_memory_mode_flags = (uint8_t)(1u << bit);
        assert(us60m_check_tx(&s, 0) == 0);
        assert(us60m_badge(&s).top == 0);
    }

    /* Direct frequency buffer selector (band_step_flags bit 5) */
    s = make_us_vfo(2, 14060000u);
    s.band_step_flags = 0x20;
    s.vfo_direct_freq_hz_buf = 5358500u;
    assert(us60m_check_tx(&s, 0) == 1);
    s.vfo_direct_freq_hz_buf = 5351000u;
    assert(us60m_check_tx(&s, 0) == 0);

    /* Stock-allowed passthrough always wins */
    s = make_us_vfo(0, 14200000u);
    assert(us60m_check_tx(&s, 1) == 1);
}

static void test_memory_presets_and_power_cap(void) {
    /* M-503 (5357.0 carrier) and M-508 (5358.5 carrier): 9 W cap + 60M/9W badge */
    us60m_state_t s = make_us_vfo(0x81, 5357000u);
    s.vfo_memory_mode_flags = 0x40;
    s.active_mem_ch = 0x77; /* M-503 */
    s.synth_tx_effective_hz = 5357000u;
    assert(us60m_power_cap(&s, 50) == 9);
    assert(us60m_power_cap(&s, 9) == 9);
    assert(us60m_power_cap(&s, 6) == 6);
    assert(us60m_badge(&s).top == US60M_BADGE_60M);
    assert(us60m_badge(&s).bottom == US60M_BADGE_9W);

    s.active_mem_ch = 0x7C; /* M-508 */
    s.operating_mode = 0x82;
    s.synth_tx_effective_hz = 5358500u;
    assert(us60m_power_cap(&s, 100) == 9);
    assert(us60m_badge(&s).bottom == US60M_BADGE_9W);

    /* M-501 (5330.5 carrier) and M-506 (5332.0): full HF power, no badge */
    s.active_mem_ch = 0x75;
    s.synth_tx_effective_hz = 5330500u;
    assert(us60m_power_cap(&s, 100) == 100);
    assert(us60m_badge(&s).top == 0);

    /* Ordinary memory 001 on 5358.5: no badge (stock TX inhibited) */
    s.active_mem_ch = 0x00;
    s.synth_tx_effective_hz = 5358500u;
    assert(us60m_badge(&s).top == 0);

    /* Power cap exact boundaries: [5351500, 5366500] inclusive */
    s = make_us_vfo(2, 5351499u);
    assert(us60m_power_cap(&s, 50) == 50);
    s.synth_tx_effective_hz = 5351500u;
    assert(us60m_power_cap(&s, 50) == 9);
    s.synth_tx_effective_hz = 5366500u;
    assert(us60m_power_cap(&s, 50) == 9);
    s.synth_tx_effective_hz = 5366501u;
    assert(us60m_power_cap(&s, 50) == 50);
}

int main(void) {
    test_region_predicate();
    test_cw_channels_and_subband();
    test_usb_and_data_u();
    test_disallowed_modes_and_gates();
    test_memory_presets_and_power_cap();
    puts("us-60m-vfo host tests: PASS");
    return 0;
}

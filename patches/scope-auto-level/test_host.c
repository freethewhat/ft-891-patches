/*
 * Host unit tests for patches/scope-auto-level/scope_auto_level.h.
 * Runs completely offline with the host C compiler via `mise run test-c`.
 */

#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "scope_auto_level.h"

static void test_lut_matches_panel_heights_exact(void) {
    for (uint8_t px = 0; px <= SAL_MAX_PX; px++) {
        uint8_t byte_val = sal_px_lut[px];
        uint8_t rendered = sal_panel_bar_height(byte_val, 0);
        assert(rendered == px);
        if (px > 0) {
            assert(byte_val > sal_px_lut[px - 1]);
        }
    }
    /* Explicitly verify the 13-px plateau (142..153 -> 13 px) is navigated cleanly. */
    assert(sal_panel_bar_height(142, 0) == 13);
    assert(sal_panel_bar_height(153, 0) == 13);
    assert(sal_panel_bar_height(154, 0) == 14);
    assert(sal_panel_bar_height(sal_px_lut[12], 0) == 12);
    assert(sal_panel_bar_height(sal_px_lut[13], 0) == 13);
    assert(sal_panel_bar_height(sal_px_lut[14], 0) == 14);
}

static void test_all_zero_presweep_stays_zero(void) {
    uint8_t bins[SAL_NUM_BINS];
    memset(bins, 0, sizeof(bins));
    sal_rescale_bins(bins);
    for (unsigned i = 0; i < SAL_NUM_BINS; i++) {
        assert(bins[i] == 0);
        assert(sal_panel_bar_height(bins[i], 0) == 0);
    }
}

static void test_flat_noise_all_levels_map_to_base_px(void) {
    uint8_t bins[SAL_NUM_BINS];
    for (unsigned level = 1; level <= 255; level++) {
        memset(bins, (uint8_t)level, sizeof(bins));
        sal_rescale_bins(bins);
        for (unsigned i = 0; i < SAL_NUM_BINS; i++) {
            assert(bins[i] == sal_px_lut[SAL_BASE_PX]);
            assert(sal_panel_bar_height(bins[i], 0) == SAL_BASE_PX);
        }
    }
}

static void test_out_of_band_zeros_stay_zero_while_inband_maps_to_base(void) {
    uint8_t bins[SAL_NUM_BINS];
    /* 15 out-of-band blank bins (< 30 kHz / > 56 MHz), 120 noise bins at 90, 16 signals at 140 */
    for (unsigned i = 0; i < 15; i++) {
        bins[i] = 0;
    }
    for (unsigned i = 15; i < 135; i++) {
        bins[i] = 90;
    }
    for (unsigned i = 135; i < SAL_NUM_BINS; i++) {
        bins[i] = 140;
    }

    sal_rescale_bins(bins);

    for (unsigned i = 0; i < 15; i++) {
        assert(bins[i] == 0);
        assert(sal_panel_bar_height(bins[i], 0) == 0);
    }
    for (unsigned i = 15; i < 135; i++) {
        assert(bins[i] == sal_px_lut[1]);
        assert(sal_panel_bar_height(bins[i], 0) == 1);
    }
    /* floor=90, ceiling=140, span=max(50,64)=64; delta=50 -> 1 + (50*24+32)/64 = 20 px */
    for (unsigned i = 135; i < SAL_NUM_BINS; i++) {
        assert(bins[i] == sal_px_lut[20]);
        assert(sal_panel_bar_height(bins[i], 0) == 20);
    }
}

static void test_quiet_band_min_span_clamp(void) {
    uint8_t bins[SAL_NUM_BINS];
    /* Quiet 10 m / 6 m band: 120 bins at 25, 20 bumps at 30, 11 weak pips at 45 */
    for (unsigned i = 0; i < 120; i++) {
        bins[i] = 25;
    }
    for (unsigned i = 120; i < 140; i++) {
        bins[i] = 30;
    }
    for (unsigned i = 140; i < SAL_NUM_BINS; i++) {
        bins[i] = 45;
    }

    sal_rescale_bins(bins);

    /* floor=25, ceil=45 -> diff=20 < MIN_SPAN=64 -> span clamped to 64 */
    /* 25 -> 1 px; 30 -> 1 + (5*24+32)/64 = 3 px; 45 -> 1 + (20*24+32)/64 = 9 px */
    assert(sal_panel_bar_height(bins[0], 0) == 1);
    assert(sal_panel_bar_height(bins[125], 0) == 3);
    assert(sal_panel_bar_height(bins[145], 0) == 9);
    assert(bins[0] == sal_px_lut[1]);
    assert(bins[125] == sal_px_lut[3]);
    assert(bins[145] == sal_px_lut[9]);
}

static void test_noisy_band_and_single_strong_spike_p98_clipping(void) {
    uint8_t bins[SAL_NUM_BINS];
    /*
     * 10 out-of-band zeros (0..9),
     * 120 ambient noise bins at 110 (10..129),
     * 10 weak signals at 135 (130..139),
     * 8 medium signals at 174 (140..147),
     * 3 very strong adjacent-station bins at 255 (148..150).
     * Ranks: 1..10 = 0, 11..130 = 110 (p25 rank 38 -> 110),
     *        131..140 = 135, 141..148 = 174 (p98 rank 148 -> 174),
     *        149..151 = 255 (ignored by p98!).
     */
    for (unsigned i = 0; i < 10; i++) {
        bins[i] = 0;
    }
    for (unsigned i = 10; i < 130; i++) {
        bins[i] = 110;
    }
    for (unsigned i = 130; i < 140; i++) {
        bins[i] = 135;
    }
    for (unsigned i = 140; i < 148; i++) {
        bins[i] = 174;
    }
    for (unsigned i = 148; i < SAL_NUM_BINS; i++) {
        bins[i] = 255;
    }

    sal_rescale_bins(bins);

    /* floor=110, ceil=174 -> span=64 */
    assert(bins[0] == 0);
    assert(sal_panel_bar_height(bins[0], 0) == 0);
    assert(bins[10] == sal_px_lut[1]);
    assert(sal_panel_bar_height(bins[10], 0) == 1);
    /* Weak signal 135 (+25 above floor): 1 + (25*24+32)/64 = 10 px */
    assert(bins[130] == sal_px_lut[10]);
    assert(sal_panel_bar_height(bins[130], 0) == 10);
    /* Medium signal 174 (+64 above floor): 25 px */
    assert(bins[140] == sal_px_lut[25]);
    assert(sal_panel_bar_height(bins[140], 0) == 25);
    /* Strong adjacent spike 255: clamped cleanly at 25 px */
    assert(bins[148] == sal_px_lut[25]);
    assert(sal_panel_bar_height(bins[148], 0) == 25);

    /* Now add a 4th bin at 255 -> rank 148 becomes 255, span becomes 255-110 = 145 */
    for (unsigned i = 0; i < 10; i++) {
        bins[i] = 0;
    }
    for (unsigned i = 10; i < 130; i++) {
        bins[i] = 110;
    }
    for (unsigned i = 130; i < 140; i++) {
        bins[i] = 135;
    }
    for (unsigned i = 140; i < 147; i++) {
        bins[i] = 174;
    }
    for (unsigned i = 147; i < SAL_NUM_BINS; i++) {
        bins[i] = 255;
    }
    sal_rescale_bins(bins);
    /* span = 145, half = 72; delta=25 -> 1 + (600+72)/145 = 5 px */
    assert(sal_panel_bar_height(bins[130], 0) == 5);
    /* delta=64 -> 1 + (1536+72)/145 = 12 px */
    assert(sal_panel_bar_height(bins[140], 0) == 12);
    assert(sal_panel_bar_height(bins[147], 0) == 25);
}

static void test_monotonicity_across_sweeps(void) {
    uint8_t raw[SAL_NUM_BINS];
    uint8_t out[SAL_NUM_BINS];
    uint32_t rng = 0x12345678u;

    for (unsigned trial = 0; trial < 200; trial++) {
        for (unsigned i = 0; i < SAL_NUM_BINS; i++) {
            rng = rng * 1664525u + 1013904223u;
            raw[i] = (uint8_t)(rng >> 24);
            if (trial == 0) {
                raw[i] = (uint8_t)i; /* full ramp 0..150 */
            } else if (trial == 1) {
                raw[i] = (uint8_t)(105 + i); /* upper ramp 105..255 */
            }
        }
        memcpy(out, raw, sizeof(raw));
        sal_rescale_bins(out);

        for (unsigned i = 0; i < SAL_NUM_BINS; i++) {
            uint8_t hi = sal_panel_bar_height(out[i], 0);
            assert(hi <= SAL_MAX_PX);
            if (raw[i] == 0) {
                assert(out[i] == 0 && hi == 0);
            } else {
                assert(hi >= SAL_BASE_PX);
            }
            for (unsigned j = i + 1; j < SAL_NUM_BINS; j++) {
                uint8_t hj = sal_panel_bar_height(out[j], 0);
                if (raw[i] <= raw[j]) {
                    assert(out[i] <= out[j]);
                    assert(hi <= hj);
                } else {
                    assert(out[i] >= out[j]);
                    assert(hi >= hj);
                }
            }
        }
    }
}

static void test_key_c_four_way_cycle_and_rollback(void) {
    /* Test from every possible initial stock level (0=LV3, 1=LV2, 2=LV1, 3=invalid)
       and with upper bits (e.g. SWP bit 2 = 0x04, bit 7 = 0x80) set. */
    const uint8_t upper_patterns[] = {0x00, 0x04, 0x80, 0xFC};

    for (unsigned u = 0; u < sizeof(upper_patterns); u++) {
        uint8_t hi = upper_patterns[u];
        for (uint8_t init_lo = 0; init_lo < 4; init_lo++) {
            uint8_t auto_on = 1; /* Fresh flash defaults ON (AUT) */
            uint8_t flags = (uint8_t)(hi | init_lo);

            /* Tap 1: AUT -> LV1 (auto=0, bits=2, writes FRAM) */
            assert(sal_key_c_step(&auto_on, &flags) == 1);
            assert(auto_on == 0);
            assert((flags & 0xFCu) == hi);
            assert((flags & 0x03u) == 2);

            /* Tap 2: LV1 -> LV2 (auto=0, bits=1, no mod FRAM write) */
            assert(sal_key_c_step(&auto_on, &flags) == 0);
            assert(auto_on == 0);
            assert((flags & 0xFCu) == hi);
            assert((flags & 0x03u) == 1);

            /* Tap 3: LV2 -> LV3 (auto=0, bits=0, no mod FRAM write) */
            assert(sal_key_c_step(&auto_on, &flags) == 0);
            assert(auto_on == 0);
            assert((flags & 0xFCu) == hi);
            assert((flags & 0x03u) == 0);

            /* Tap 4: LV3 -> AUT (auto=1, bits=0 LV3 rollback fallback, writes FRAM) */
            assert(sal_key_c_step(&auto_on, &flags) == 1);
            assert(auto_on == 1);
            assert((flags & 0xFCu) == hi);
            assert((flags & 0x03u) == 0);

            /* Tap 5: AUT -> LV1 again */
            assert(sal_key_c_step(&auto_on, &flags) == 1);
            assert(auto_on == 0);
            assert((flags & 0xFCu) == hi);
            assert((flags & 0x03u) == 2);
        }
    }
}

int main(void) {
    test_lut_matches_panel_heights_exact();
    test_all_zero_presweep_stays_zero();
    test_flat_noise_all_levels_map_to_base_px();
    test_out_of_band_zeros_stay_zero_while_inband_maps_to_base();
    test_quiet_band_min_span_clamp();
    test_noisy_band_and_single_strong_spike_p98_clipping();
    test_monotonicity_across_sweeps();
    test_key_c_four_way_cycle_and_rollback();
    printf("PASS scope-auto-level host tests (8 suites)\n");
    return 0;
}

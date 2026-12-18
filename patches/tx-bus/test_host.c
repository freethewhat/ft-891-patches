#include <assert.h>
#include "tx_bus.h"

int main(void) {
    txb_state_t s = { .held_keys = 1, .panel_link = 0x80, .tx_band_allowed = 1 };
    for (unsigned mask = 0; mask <= 255; ++mask) {
        s.held_keys = mask;
        assert(txb_can_start(&s, TXB_QUICK_TUNE, 1) == (mask == 4 || mask == 8 || mask == 32));
        assert(!txb_can_start(&s, TXB_SCAN, 1));
        assert(txb_can_start(&s, TXB_QUICK_TUNE, 0) == (mask == 1));
        assert(txb_can_start(&s, TXB_SCAN, 0) == (mask == 0));
    }
    s.held_keys = 1;
    for (unsigned owner = 0; owner <= 255; ++owner) {
        if (owner == TXB_QUICK_TUNE) continue;
        txb_run_rx(&s, owner);
        assert(!s.active);
    }
    txb_run_rx(&s, TXB_QUICK_TUNE);
    for (unsigned owner = 0; owner <= 255; ++owner) {
        if (owner == TXB_QUICK_TUNE) continue;
        txb_cancel(&s, owner);
        assert(!txb_status(&s, owner));
        assert(s.active == (TXB_REQUEST | TXB_POWER_LOCK));
    }
    txb_cancel(&s, TXB_QUICK_TUNE);
    assert(s.active == TXB_POWER_LOCK && !s.ticks);
    txb_run_rx(&s, TXB_QUICK_TUNE);
    assert(s.active == TXB_POWER_LOCK && !s.ticks);
    txb_on_seq_poll(&s);
    assert(!s.active);
    txb_run_rx(&s, TXB_SCAN); /* opening push still held */
    assert(!s.active);
    s.held_keys = 0;
    txb_run_rx(&s, TXB_SCAN);
    assert(txb_status(&s, TXB_SCAN) == 3 && s.ticks == TXB_POINT_TIMEOUT);
    assert(!txb_status(&s, TXB_QUICK_TUNE));
    txb_cancel(&s, TXB_QUICK_TUNE);
    assert(txb_status(&s, TXB_SCAN) == 3 && txb_power_cap(&s, 50) == 5);
    s.tx_rx_seq_state = 3;
    s.dial_motion_flags = 1;
    for (unsigned i = 0; i < TXB_POINT_TIMEOUT; i++) txb_on_seq_poll(&s);
    assert(txb_status(&s, TXB_SCAN) == 2 && txb_power_cap(&s, 50) == 5);
    s.tx_rx_seq_state = 0;
    txb_on_seq_poll(&s);
    assert(!s.active);

    /* 0xFF2054 bit 6 = Menu 16-15 ATAS selected (idle); bits 7/5/4 = queued/active/TX. */
    s.held_keys = 1;
    s.atas_active_and_tx_flags = 0x40u;
    assert(txb_can_start(&s, TXB_QUICK_TUNE, 0) == 1u);
    txb_run_rx(&s, TXB_QUICK_TUNE);
    assert(txb_status(&s, TXB_QUICK_TUNE) == (TXB_REQUEST | TXB_POWER_LOCK));
    txb_on_seq_poll(&s);
    assert(txb_status(&s, TXB_QUICK_TUNE) == (TXB_REQUEST | TXB_POWER_LOCK));
    for (unsigned i = 0; i < 3; ++i) {
        static const uint8_t busy_bits[3] = { 0x80u, 0x20u, 0x10u };
        s.atas_active_and_tx_flags = (uint8_t)(0x40u | busy_bits[i]);
        s.tx_rx_seq_state = 3;
        txb_on_seq_poll(&s);
        assert(txb_status(&s, TXB_QUICK_TUNE) == TXB_POWER_LOCK);
        s.tx_rx_seq_state = 0;
        txb_on_seq_poll(&s);
        assert(!s.active);
        assert(txb_can_start(&s, TXB_QUICK_TUNE, 0) == 0u);
        s.atas_active_and_tx_flags = 0x40u;
        txb_run_rx(&s, TXB_QUICK_TUNE);
        assert(txb_status(&s, TXB_QUICK_TUNE) == (TXB_REQUEST | TXB_POWER_LOCK));
    }
    txb_cancel(&s, TXB_QUICK_TUNE);
    txb_on_seq_poll(&s);
    assert(!s.active);
    return 0;
}

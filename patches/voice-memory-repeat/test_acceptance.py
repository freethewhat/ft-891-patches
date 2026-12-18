"""Real-firmware dual-MCU acceptance tests for patches/voice-memory-repeat.

Note on RadioSim DVS mock scope:
RadioSim's current dsp_mock.c ACKs DSP opcode 0x47 (DVS playback control)
and logs the 16-bit argument, but does not yet emit asynchronous 0xC7
end-of-playback / empty-slot notifications back to MAIN. Multi-cycle EOF,
interval countdown, empty-slot abort, and stale-0xC7 handling are covered in
test_host.c and test_sim.s; these acceptance tests verify real-firmware
F-LIST integration, one-shot vs long-hold arming, DSP 0x47 wire commands,
TX keying, Badge Bus readout, safety cancellation, and full-stack safety.
"""

from __future__ import annotations

from tools.acceptance import UPSTREAM_RECOMMENDED, RadioTestCase

VMR_RAM = 0xFF9070
VMR_MAGIC = VMR_RAM + 0
VMR_STATE = VMR_RAM + 2
VMR_CH = VMR_RAM + 3
VMR_PENDING_PRESS = VMR_RAM + 4
VMR_REPEATS_REM = VMR_RAM + 12
VMR_EOF_SEEN = VMR_RAM + 19

VMR_STATE_IDLE = 0
VMR_STATE_REQUEST_START = 1
VMR_STATE_PLAYING = 2
VMR_STATE_WAIT_RX = 3
VMR_STATE_LISTEN = 4

MOX_FLAGS = 0xFF2018
DVS_ACK_FLAGS = 0xFF2041
DVS_CH_STATE = 0xFF2E9C
TX_RX_SEQ = 0xFF23FC
PANEL_GRID = 0xFF2A19


class _VoiceRepeatHelpers:
    """Shared F-LIST navigation and DSP 0x47 inspection helpers."""

    def _u8(self, addr: int) -> int:
        return self.ram(addr, 1)[0]

    def _dvs_cmds_since(self, start_count: int) -> list[int]:
        count = self.sim.dsp_summary().cmd_count - start_count
        log = self.sim.dsp_log()
        self.assertGreaterEqual(count, 0)
        self.assertLessEqual(count, len(log), "DSP command log overflowed")
        return [c.arg for c in log[len(log) - count :] if c.op == 0x47]

    def _highlight_flist_label(self, label: bytes) -> None:
        """Open F-LIST, find the page containing label (e.g. b'CH1'), highlight it."""
        self.assert_on_operating_screen()
        found_slot = None
        seen_pages = []
        for _ in range(8):
            self.tap("F", settle_ms=180)
            self.assert_in_flist()
            grid = self.panel_ram(PANEL_GRID, 80)
            cells = []
            item_idx = 0
            for s in range(10):
                cell_len = grid[19 + 6 * s] & 0x07
                cell = grid[20 + 6 * s : 20 + 6 * s + cell_len].strip(b" \x00")
                cells.append(cell)
                if cell_len == 0 or not cell:
                    continue
                if cell == label:
                    found_slot = item_idx
                    break
                item_idx += 1
            seen_pages.append((grid[3:11].strip(), cells))
            if found_slot is not None:
                break
        self.assertIsNotNone(
            found_slot, f"F-LIST item {label!r} not found in pages {seen_pages!r}"
        )
        for _ in range(12):
            cur = self.panel_ram(PANEL_GRID, 1)[0]
            if cur == found_slot:
                return
            self.turn_multi(1, step_ms=60, settle_ms=220)
        self.fail(f"could not move F-LIST cursor to slot {found_slot} ({label!r})")

    def _enable_pb(self) -> None:
        """Toggle F-LIST PB on if not already enabled (0xFF207A bit 1)."""
        if not (self._u8(0xFF207A) & 0x02):
            self._highlight_flist_label(b"PB")
            self.tap("MULTI", hold_ms=100, settle_ms=200)
            if self.in_flist():
                self.tap("CLAR", settle_ms=200)
            self.assert_on_operating_screen()
        self.assertTrue(self._u8(0xFF207A) & 0x02, "F-LIST PB did not enable")

    def _setup_usb_simplex(self, interval_s: int = 5, *, pb_on: bool = True) -> None:
        self.cat("FA014200000;", wait_ms=100)
        self.cat("MD02;", wait_ms=100)
        self.cat("ST0;", wait_ms=100)
        self.cat("EX05111;", wait_ms=150)
        self.cat(f"EX0404{interval_s:03d};", wait_ms=150)
        self.assert_cat("EX0404;", f"EX0404{interval_s:03d};")
        if pb_on:
            self._enable_pb()
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)

    def _assign_ch_to_softkey(self, ch_label: bytes = b"CH1", key: str = "A") -> None:
        """Assign CH1..CH5 to soft key A/B/C via standard F-LIST long-hold."""
        self._highlight_flist_label(ch_label)
        self.long_hold(key, hold_ms=1150, settle_ms=250)
        self.assert_on_operating_screen()
        slot = {"A": 0, "B": 1, "C": 2}[key]
        self.assert_softkey(slot, ch_label.decode("ascii"))

    def _arm_softkey_repeat(self, key: str = "A", expected_ch: int = 0) -> list[int]:
        """Long-hold soft key A/B/C (already assigned to CH1..CH5) until PLAYING."""
        before = self.sim.dsp_summary().cmd_count
        self.long_hold(key, hold_ms=1150, settle_ms=300)
        self.assert_on_operating_screen()
        self.wait_until(
            lambda: self._u8(VMR_STATE) == VMR_STATE_PLAYING,
            timeout_ms=600,
            poll_ms=20,
            description=f"voice-memory-repeat on {key} entered PLAYING",
        )
        self.wait_until(
            lambda: self._u8(TX_RX_SEQ) == 3 and bool(self._u8(MOX_FLAGS) & 0x10),
            timeout_ms=600,
            poll_ms=20,
            description="DVS TX keyed",
        )
        self.assertEqual(self._u8(VMR_CH), expected_ch)
        return self._dvs_cmds_since(before)


class VoiceMemoryRepeatAcceptance(_VoiceRepeatHelpers, RadioTestCase):
    patches = (
        "key-bus",
        "lifecycle-bus",
        "display-bus",
        "badge-bus",
        "voice-memory-repeat",
    )

    def test_boot_and_restart_stay_idle_zero_rf(self) -> None:
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)
        self.assertFalse(self.dsp().tx_active)
        self.power_cycle()
        self.advance(400)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)
        self.assertFalse(self.dsp().tx_active)
        self.assert_wdt_healthy()

    def test_flist_multi_stays_stock_short_and_long(self) -> None:
        self._setup_usb_simplex(interval_s=5)
        self._highlight_flist_label(b"CH1")
        before = self.sim.dsp_summary().cmd_count
        self.tap("MULTI", hold_ms=120, settle_ms=300)
        # Patch must remain IDLE and stock one-shot playback must run (0x47 0x2064).
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._u8(VMR_PENDING_PRESS), 0)
        cmds = self._dvs_cmds_since(before)
        self.assertIn(0x2064, cmds, f"expected stock DVS CH1 play 0x2064, got {cmds!r}")
        # Stop stock one-shot, then confirm long-hold MULTI in F-LIST stays stock (never arms repeat).
        self.tap("MULTI", hold_ms=120, settle_ms=300)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)
        if not self.in_flist():
            self._highlight_flist_label(b"CH1")
        before_lh = self.sim.dsp_summary().cmd_count
        self.long_hold("MULTI", hold_ms=1150, settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertIn(0x2064, self._dvs_cmds_since(before_lh))
        self.assert_wdt_healthy()

    def test_long_hold_refused_when_interval_off_or_pb_off_or_wrong_mode_or_split(
        self,
    ) -> None:
        # 0. F-LIST PB OFF (local speaker monitor only, no TX)
        self._setup_usb_simplex(interval_s=5, pb_on=False)
        self.assertFalse(self._u8(0xFF207A) & 0x02)
        self._assign_ch_to_softkey(b"CH1", "A")
        before = self.sim.dsp_summary().cmd_count
        self.long_hold("A", hold_ms=1150, settle_ms=250)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._dvs_cmds_since(before), [])

        # 1. Interval OFF (04-04 = 0)
        self._setup_usb_simplex(interval_s=0)
        before = self.sim.dsp_summary().cmd_count
        self.long_hold("A", hold_ms=1150, settle_ms=250)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._dvs_cmds_since(before), [])

        # 2. CW mode (not USB/LSB -> passes straight through to stock CW memory)
        self.cat("FA014060000;", wait_ms=100)
        self.cat("MD03;", wait_ms=100)
        self.cat("ST0;", wait_ms=100)
        self.cat("EX0404005;", wait_ms=150)
        self.assert_cat("MD0;", "MD03;")
        before = self.sim.dsp_summary().cmd_count
        self.long_hold("A", hold_ms=1150, settle_ms=250)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._dvs_cmds_since(before), [])

        # 3. Split active on USB
        self.cat("FA014200000;", wait_ms=100)
        self.cat("FB014205000;", wait_ms=100)
        self.cat("MD02;", wait_ms=100)
        self.cat("ST1;", wait_ms=100)
        self.cat("EX0404005;", wait_ms=150)
        self.assert_cat("MD0;", "MD02;")
        self.assert_cat("ST;", "ST1;")
        before = self.sim.dsp_summary().cmd_count
        self.long_hold("A", hold_ms=1150, settle_ms=250)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._dvs_cmds_since(before), [])
        self.assert_wdt_healthy()

    def test_long_hold_arms_tx_shows_badge_and_multi_cancels(self) -> None:
        self._setup_usb_simplex(interval_s=5)
        self._assign_ch_to_softkey(b"CH1", "A")
        cmds = self._arm_softkey_repeat("A", expected_ch=0)
        self.assertIn(0x2064, cmds, f"expected DVS CH1 start 0x2064, got {cmds!r}")
        self.assertEqual(self._u8(DVS_CH_STATE), 6)

        # Badge Bus should publish RP1 / TX on the operating frame.
        self.advance(250)
        op = self.operating_payload(board="panel")
        self.assertIn(b"\xc0RP1", op[56:100])

        # Any front-panel key (MULTI tap) cancels immediately and sends DVS stop 0x0000.
        before_stop = self.sim.dsp_summary().cmd_count
        self.tap("MULTI", settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertFalse(self._u8(MOX_FLAGS) & 0x10)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)
        stop_cmds = self._dvs_cmds_since(before_stop)
        self.assertIn(0x0000, stop_cmds, f"expected DVS stop 0x0000, got {stop_cmds!r}")
        # Badge disappears once idle
        self.advance(250)
        self.assertNotIn(b"\xc0RP1", self.operating_payload(board="panel")[56:100])
        self.assert_wdt_healthy()

    def test_softkey_a_short_oneshot_long_repeat_and_tap_cancel(self) -> None:
        self._setup_usb_simplex(interval_s=5)
        self._assign_ch_to_softkey(b"CH1", "A")

        # 1. Short tap A -> stock one-shot (0x47 0x2064, repeat stays IDLE)
        before = self.sim.dsp_summary().cmd_count
        self.tap("A", hold_ms=120, settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertIn(0x2064, self._dvs_cmds_since(before))

        # 2. Second tap A while stock one-shot is playing passes through to stop it immediately
        before_stop = self.sim.dsp_summary().cmd_count
        self.tap("A", hold_ms=120, settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertIn(0x0000, self._dvs_cmds_since(before_stop))
        self.assertEqual(self._u8(TX_RX_SEQ), 0)

        # 3. Long hold A (~1 s) on operating screen -> arms repeat on CH1 with 5 repeats cap
        cmds = self._arm_softkey_repeat("A", expected_ch=0)
        self.assertEqual(self._u8(VMR_REPEATS_REM), 5)
        self.assertIn(0x2064, cmds)
        self.advance(250)
        self.assertIn(b"\xc0RP1", self.operating_payload(board="panel")[56:100])

        # 4. Tap A again while repeating -> cancels cleanly without re-triggering one-shot
        before_cancel = self.sim.dsp_summary().cmd_count
        self.tap("A", hold_ms=120, settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)
        cancel_cmds = self._dvs_cmds_since(before_cancel)
        self.assertIn(0x0000, cancel_cmds)
        self.assertNotIn(0x2064, cancel_cmds)
        self.assert_wdt_healthy()

    def test_cancel_on_multi_turn_vfo_turn_cat_and_mic_ptt(self) -> None:
        # 1. MULTI turn cancels
        self._setup_usb_simplex(interval_s=5)
        self._assign_ch_to_softkey(b"CH1", "A")
        self._arm_softkey_repeat("A", expected_ch=0)
        self.turn_multi(1, step_ms=60, settle_ms=250)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)

        # 2. VFO dial turn cancels immediately during TX
        self._arm_softkey_repeat("A", expected_ch=0)
        self.turn_vfo(1, step_ms=60, settle_ms=250)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)

        # 3. Mic PTT takes over cleanly (patch disarms & clears DVS bit 4 while Mic PTT keeps TX)
        self._arm_softkey_repeat("A", expected_ch=0)
        self.ptt(True, settle_ms=250)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertFalse(self._u8(MOX_FLAGS) & 0x10)
        self.assertEqual(self._u8(TX_RX_SEQ), 3)
        self.ptt(False, settle_ms=250)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)
        self.assert_wdt_healthy()


class StackedVoiceMemoryRepeatAcceptance(_VoiceRepeatHelpers, RadioTestCase):
    patches = (
        "key-bus",
        "lifecycle-bus",
        "display-bus",
        "badge-bus",
        "function-pages",
        "menu-favorites",
        "softkey-pages",
        "shift-multi",
        "swr-meter",
        "swr-hold",
        "s-meter-hold",
        "cat-atas-tune",
        "voice-memory-repeat",
    )
    upstream_patches = UPSTREAM_RECOMMENDED

    def test_stacked_p1_p2_and_shift_favorite_behaviors(self) -> None:
        self._setup_usb_simplex(interval_s=5)

        # 1. Page 1 (P1): assign CH1 to A via stock F-LIST long-hold, and bind B to
        #    a Menu override (16-03 HF PWR) via softkey-pages CAT FK so we test mixed
        #    stock-CH + Menu-override cancellation during TX (softkey-pages modal_key[3]
        #    consumes B during TX before voice-memory-repeat modal_key[6]).
        self._assign_ch_to_softkey(b"CH1", "A")
        self.assert_cat(
            "FK01W,MODEKEYS,SSBB,MENU:1603;", "FK01V,MODEKEYS,SSBB,MENU:1603;"
        )
        self.advance(200)
        self.assert_softkey(1, "HFP")

        cmds_p1 = self._arm_softkey_repeat("A", expected_ch=0)
        self.assertIn(0x2064, cmds_p1)
        self.advance(250)
        self.assertIn(b"\xc0RP1", self.operating_payload(board="panel")[56:100])
        before_b_cancel = self.sim.dsp_summary().cmd_count
        self.tap("B", hold_ms=120, settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)
        self.assertIn(0x0000, self._dvs_cmds_since(before_b_cancel))

        # Re-arm A and verify tapping A cancels cleanly too.
        self._arm_softkey_repeat("A", expected_ch=0)
        self.tap("A", hold_ms=120, settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)

        # 2. Flip to Page 2 (P2) via [F] + [CLAR], assign CH2 to B, verify short=once, long=repeat.
        self.chord("F", "CLAR", settle_ms=300)
        self.assert_on_operating_screen()
        self._assign_ch_to_softkey(b"CH2", "B")

        before_p2_short = self.sim.dsp_summary().cmd_count
        self.tap("B", hold_ms=120, settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertIn(0x2164, self._dvs_cmds_since(before_p2_short))
        self.tap("B", hold_ms=120, settle_ms=300)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)

        cmds_p2 = self._arm_softkey_repeat("B", expected_ch=1)
        self.assertIn(0x2164, cmds_p2)
        self.assertEqual(self._u8(VMR_REPEATS_REM), 5)
        self.advance(250)
        self.assertIn(b"\xc0RP2", self.operating_payload(board="panel")[56:100])
        self.tap("B", hold_ms=120, settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertEqual(self._u8(TX_RX_SEQ), 0)

        # 3. Shift favorite ([F] + [A] via menu-favorites) bound to CH1 plays one-shot only.
        self._highlight_flist_label(b"CH1")
        self.chord("F", "A", settle_ms=300)
        self.assert_on_operating_screen()
        before_shift = self.sim.dsp_summary().cmd_count
        self.chord("F", "A", settle_ms=300)
        self.assertEqual(self._u8(VMR_STATE), VMR_STATE_IDLE)
        self.assertIn(0x2064, self._dvs_cmds_since(before_shift))
        self.assert_wdt_healthy()

"""Dual-MCU RadioSim acceptance tests for FT-891 VFO Dial Steps (vfo-dial-steps)."""

from __future__ import annotations

import struct

from tools.acceptance import UPSTREAM_RECOMMENDED, RadioTestCase

# MAIN 01-10 RAM & FRAM addresses
MAIN_ACTIVE_VFO_FREQ_HZ = 0xFF20BA
MAIN_PANEL_SCREEN_STAGE_BUF = 0xFF254A
MAIN_MENU_CURSOR_ROW = 0xFF8CD7
MAIN_MENU_DIAL_STEP_FLAGS = 0xFF8DAB
MAIN_MENU_AM_FM_CH_STEP_FLAGS = 0xFF8DAC

FRAM_MENU_DIAL_STEP_FLAGS = 0x022B
FRAM_MENU_AM_FM_CH_STEP_FLAGS = 0x022C

MENU_INDEX_1402 = 0x6C
MENU_INDEX_1403 = 0x6D
MENU_INDEX_1405 = 0x6F


class VfoDialStepsAcceptance(RadioTestCase):
    patches = ("vfo-dial-steps",)

    def _freq_hz(self) -> int:
        return struct.unpack(">I", self.ram(MAIN_ACTIVE_VFO_FREQ_HZ, 4))[0]

    def _set_fast(self, on: bool) -> None:
        self.assertEqual(self.cat(f"FS{1 if on else 0};", wait_ms=100), "")
        self.assertEqual(self.cat("FS;", wait_ms=80), f"FS{1 if on else 0};")

    def _menu_row(self, row: int) -> tuple[str, str, bool]:
        stage = self.ram(MAIN_PANEL_SCREEN_STAGE_BUF, 385)
        self.assertEqual(stage[0], 0x40, f"expected 0x40 menu frame, got {stage[0]:#x}")
        is_default = bool(stage[1 + 182 + 1] & (1 << row))
        base = 1 + 182 + 2 + row * 50
        label = stage[base : base + 35].decode("ascii", "replace")
        value = stage[base + 35 : base + 50].decode("ascii", "replace")
        return label, value, is_default

    def _open_menu_item(self, target_index: int) -> None:
        if not self.menu_state().open:
            self.long_hold("F", hold_ms=1300, settle_ms=300)
            self.assertTrue(self.menu_state().open, self.format_screen_debug())
        for _ in range(12):
            delta = target_index - self.menu_state().index
            if delta == 0:
                break
            self.turn_multi(delta, step_ms=30, settle_ms=150)
        self.assertEqual(
            self.menu_state().index, target_index, self.format_screen_debug()
        )
        self.advance(150)

    def _active_menu_value(self) -> tuple[str, bool]:
        row = self.ram(MAIN_MENU_CURSOR_ROW, 1)[0]
        self.assertIn(row, range(4))
        self.wait_until(
            lambda: self._menu_row(row)[1][0] != "\x00",
            timeout_ms=500,
            poll_ms=10,
            description="completed 0x40 menu frame row value",
        )
        _, value, is_default = self._menu_row(row)
        return value, is_default

    def test_cat_ex_read_write_rejection_and_rollback_invariants(self) -> None:
        # Stock defaults on fresh boot: 14-02=2 (10Hz), 14-03=0 (10Hz), 14-05=1 (5Hz)
        self.assertEqual(self.cat("EX1402;"), "EX14022;")
        self.assertEqual(self.cat("EX1403;"), "EX14030;")
        self.assertEqual(self.cat("EX1405;"), "EX14051;")

        # 14-02: all 6 digits 0..5 round-trip, keep stock bits 7..6 in {0,1,2}, reject 6..9
        for digit in range(6):
            self.assertEqual(self.cat(f"EX1402{digit};"), "")
            self.assertEqual(self.cat("EX1402;"), f"EX1402{digit};")
            flags = self.ram(MAIN_MENU_DIAL_STEP_FLAGS, 1)[0]
            self.assertIn(
                (flags >> 6) & 3, (0, 1, 2), f"14-02={digit} invalid stock b76"
            )
        # 10Hz/1kHz (5) specifically maps stock b76=2 (10Hz default) for clean rollback
        self.assertEqual((self.ram(MAIN_MENU_DIAL_STEP_FLAGS, 1)[0] >> 6) & 3, 2)
        for bad in ("6", "7", "9"):
            self.assertEqual(self.cat(f"EX1402{bad};"), "?;")
        self.assertEqual(self.cat("EX1402;"), "EX14025;")

        # 14-03: stock-compatible CAT 0=10Hz, 1=100Hz, 2=50Hz, 3=10Hz/1kHz; reject 4..9
        for digit in range(4):
            self.assertEqual(self.cat(f"EX1403{digit};"), "")
            self.assertEqual(self.cat("EX1403;"), f"EX1403{digit};")
        for bad in ("4", "5", "9"):
            self.assertEqual(self.cat(f"EX1403{bad};"), "?;")
        self.assertEqual(self.cat("EX1403;"), "EX14033;")

        # 14-05: all 6 digits 0..5 round-trip, keep stock bits 5..4 in {0,1,2}, and
        # never disturb stock 14-06 (AM CH STEP) or 14-07 (FM CH STEP) in 0xFF8DAC.
        self.assertEqual(self.cat("EX14064;"), "")
        self.assertEqual(self.cat("EX14075;"), "")
        for digit in range(6):
            self.assertEqual(self.cat(f"EX1405{digit};"), "")
            self.assertEqual(self.cat("EX1405;"), f"EX1405{digit};")
            self.assertEqual(self.cat("EX1406;"), "EX14064;")
            self.assertEqual(self.cat("EX1407;"), "EX14075;")
            flags = self.ram(MAIN_MENU_DIAL_STEP_FLAGS, 1)[0]
            self.assertIn(
                (flags >> 4) & 3, (0, 1, 2), f"14-05={digit} invalid stock b54"
            )
            dac = self.ram(MAIN_MENU_AM_FM_CH_STEP_FLAGS, 1)[0]
            self.assertEqual(dac >> 7, 1 if digit >= 3 else 0)
        # 10Hz/1kHz (5) maps stock b54=2 (10Hz) + FRAM 0x022C bit 7 set
        self.assertEqual((self.ram(MAIN_MENU_DIAL_STEP_FLAGS, 1)[0] >> 4) & 3, 2)
        self.assertEqual(self.fram(FRAM_MENU_AM_FM_CH_STEP_FLAGS, 1)[0] >> 7, 1)
        # Mutating 14-06 / 14-07 via CAT must preserve 14-05 extended bit 7
        self.assertEqual(self.cat("EX14062;"), "")
        self.assertEqual(self.cat("EX14073;"), "")
        self.assertEqual(self.cat("EX1405;"), "EX14055;")
        for bad in ("6", "8", "9"):
            self.assertEqual(self.cat(f"EX1405{bad};"), "?;")
        self.assertEqual(self.cat("EX1405;"), "EX14055;")

    def test_menu_ui_scroll_labels_and_clar_reset(self) -> None:
        # 14-02 (SSB): scroll down to 2Hz, walk up through all 6 labels, clamp, CLAR reset -> 10Hz
        self._open_menu_item(MENU_INDEX_1402)
        self.assertEqual(self._active_menu_value(), ("10Hz           ", True))
        self.tap("MULTI", settle_ms=180)
        self.assertTrue(self.menu_state().editing)
        self.turn_multi(-4, step_ms=40, settle_ms=150)  # clamp at 2Hz
        expected_6 = [
            "2Hz            ",
            "5Hz            ",
            "10Hz           ",
            "50Hz           ",
            "100Hz          ",
            "10Hz/1kHz      ",
        ]
        for i, label in enumerate(expected_6):
            self.assertEqual(
                self._active_menu_value(), (label, i == 2), f"14-02 idx {i}"
            )
            if i < len(expected_6) - 1:
                self.turn_multi(1, step_ms=40, settle_ms=150)
        self.turn_multi(2, step_ms=40, settle_ms=150)  # clamped at 10Hz/1kHz
        self.assertEqual(self._active_menu_value(), ("10Hz/1kHz      ", False))
        self.tap("CLAR", settle_ms=180)  # reset to 10Hz default
        self.assertEqual(self._active_menu_value(), ("10Hz           ", True))
        self.tap("MULTI", settle_ms=180)
        self.assertFalse(self.menu_state().editing)

        # 14-03 (AM): ascending scroll 10Hz -> 50Hz -> 100Hz -> 10Hz/1kHz + CLAR reset -> 10Hz
        self._open_menu_item(MENU_INDEX_1403)
        self.tap("MULTI", settle_ms=180)
        expected_am = [
            "10Hz           ",
            "50Hz           ",
            "100Hz          ",
            "10Hz/1kHz      ",
        ]
        for i, label in enumerate(expected_am):
            self.assertEqual(
                self._active_menu_value(), (label, i == 0), f"14-03 ui {i}"
            )
            if i < len(expected_am) - 1:
                self.turn_multi(1, step_ms=40, settle_ms=150)
        self.turn_multi(2, step_ms=40, settle_ms=150)  # clamped at 10Hz/1kHz
        self.assertEqual(self._active_menu_value(), ("10Hz/1kHz      ", False))
        self.tap("CLAR", settle_ms=180)
        self.assertEqual(self._active_menu_value(), ("10Hz           ", True))
        self.tap("MULTI", settle_ms=180)

        # 14-05 (CW/RTTY/DATA): scroll all 6, commit 10Hz/1kHz, verify FRAM, then CLAR reset -> 5Hz
        self._open_menu_item(MENU_INDEX_1405)
        self.assertEqual(self._active_menu_value(), ("5Hz            ", True))
        self.tap("MULTI", settle_ms=180)
        self.turn_multi(-3, step_ms=40, settle_ms=150)
        for i, label in enumerate(expected_6):
            self.assertEqual(
                self._active_menu_value(), (label, i == 1), f"14-05 idx {i}"
            )
            if i < len(expected_6) - 1:
                self.turn_multi(1, step_ms=40, settle_ms=150)
        self.tap("MULTI", settle_ms=220)
        self.assertEqual(self.fram(FRAM_MENU_AM_FM_CH_STEP_FLAGS, 1)[0] >> 7, 1)
        self.tap("MULTI", settle_ms=180)
        self.tap("CLAR", settle_ms=180)
        self.assertEqual(self._active_menu_value(), ("5Hz            ", True))
        self.tap("MULTI", settle_ms=220)
        self.assertEqual(self.fram(FRAM_MENU_AM_FM_CH_STEP_FLAGS, 1)[0] >> 7, 0)

    def test_vfo_tuning_steps_and_off_grid_snapping_all_modes(self) -> None:
        # --- SSB (USB MD02 and LSB MD01) via Menu 14-02 ---
        for mode_cmd in ("MD02;", "MD01;"):
            self.cat(mode_cmd, wait_ms=100)
            self.cat("EX14023;", wait_ms=100)  # 50Hz: 50 normal / 500 FAST
            self._set_fast(False)
            self.cat("FA007200000;", wait_ms=100)
            self.turn_vfo(1)
            self.assertEqual(self._freq_hz(), 7_200_050, f"{mode_cmd} 50Hz normal up")
            self.turn_vfo(-1)
            self.assertEqual(self._freq_hz(), 7_200_000, f"{mode_cmd} 50Hz normal down")

            self._set_fast(True)
            self.cat("FA007200340;", wait_ms=100)  # off-grid
            self.turn_vfo(1)
            self.assertEqual(self._freq_hz(), 7_200_500, f"{mode_cmd} 500Hz snap up")
            self.turn_vfo(1)
            self.assertEqual(self._freq_hz(), 7_201_000, f"{mode_cmd} 500Hz step up")
            self.cat("FA007200340;", wait_ms=100)
            self.turn_vfo(-1)
            self.assertEqual(self._freq_hz(), 7_200_000, f"{mode_cmd} 500Hz snap down")

            self.cat("EX14025;", wait_ms=100)  # 10Hz/1kHz: 10 normal / 1kHz FAST
            self._set_fast(False)
            self.cat("FA007200000;", wait_ms=100)
            self.turn_vfo(1)
            self.assertEqual(self._freq_hz(), 7_200_010, f"{mode_cmd} 10Hz/1kHz normal")
            self._set_fast(True)
            self.cat("FA007200340;", wait_ms=100)
            self.turn_vfo(1)
            self.assertEqual(self._freq_hz(), 7_201_000, f"{mode_cmd} 1kHz snap up")
            self.cat("FA007200340;", wait_ms=100)
            self.turn_vfo(-1)
            self.assertEqual(self._freq_hz(), 7_200_000, f"{mode_cmd} 1kHz snap down")

        # --- AM (MD05) via Menu 14-03 (stock-compat CAT: 0=10Hz, 1=100Hz, 2=50Hz, 3=10Hz/1kHz) ---
        self.cat("MD05;", wait_ms=100)
        for cat_digit, norm_hz, fast_hz in (
            (0, 10, 100),
            (2, 50, 500),
            (1, 100, 1000),
            (3, 10, 1000),
        ):
            self.cat(f"EX1403{cat_digit};", wait_ms=100)
            self._set_fast(False)
            self.cat("FA007200000;", wait_ms=100)
            self.turn_vfo(1)
            self.assertEqual(
                self._freq_hz(), 7_200_000 + norm_hz, f"AM EX1403={cat_digit} normal"
            )
            self._set_fast(True)
            self.cat("FA007200000;", wait_ms=100)
            self.turn_vfo(1)
            self.assertEqual(
                self._freq_hz(), 7_200_000 + fast_hz, f"AM EX1403={cat_digit} FAST"
            )

        # --- CW-U (MD03), RTTY-L (MD06), DATA-U (MD0C) via Menu 14-05 ---
        for mode_cmd in ("MD03;", "MD06;", "MD0C;"):
            self.cat(mode_cmd, wait_ms=100)
            self.cat("EX14054;", wait_ms=100)  # 100Hz -> 100 normal / 1000 FAST
            self._set_fast(False)
            self.cat("FA007030000;", wait_ms=100)
            self.turn_vfo(1)
            self.assertEqual(self._freq_hz(), 7_030_100, f"{mode_cmd} 100Hz normal")
            self._set_fast(True)
            self.cat("FA007030340;", wait_ms=100)
            self.turn_vfo(1)
            self.assertEqual(self._freq_hz(), 7_031_000, f"{mode_cmd} 1kHz snap up")
            self.cat("FA007030340;", wait_ms=100)
            self.turn_vfo(-1)
            self.assertEqual(self._freq_hz(), 7_030_000, f"{mode_cmd} 1kHz snap down")

            self.cat("EX14055;", wait_ms=100)  # 10Hz/1kHz
            self._set_fast(False)
            self.cat("FA007030000;", wait_ms=100)
            self.turn_vfo(1)
            self.assertEqual(self._freq_hz(), 7_030_010, f"{mode_cmd} 10Hz/1kHz normal")
            self._set_fast(True)
            self.cat("FA007030000;", wait_ms=100)
            self.turn_vfo(1)
            self.assertEqual(self._freq_hz(), 7_031_000, f"{mode_cmd} 10Hz/1kHz FAST")

        # --- FM (MD04) via Menu 14-04 stays stock (100Hz default normal / 1kHz FAST) ---
        self.cat("MD04;FA029600000;", wait_ms=100)
        self._set_fast(False)
        self.turn_vfo(1)
        self.assertEqual(self._freq_hz(), 29_600_100, "FM stock 100Hz normal")
        self._set_fast(True)
        self.cat("FA029600000;", wait_ms=100)
        self.turn_vfo(1)
        self.assertEqual(self._freq_hz(), 29_601_000, "FM stock 1kHz FAST")

    def test_clarifier_capped_at_10hz_in_ssb_and_cw(self) -> None:
        self._set_fast(False)
        for mode_cmd, ex_prefix in (("MD02;", "EX1402"), ("MD03;", "EX1405")):
            self.cat(f"{mode_cmd}FA007050000;RT0;RC;", wait_ms=100)
            self.tap("CLAR", settle_ms=200)
            for digit, expected_clar in (
                (0, 2),
                (1, 5),
                (2, 10),
                (3, 10),
                (4, 10),
                (5, 10),
            ):
                self.cat(f"{ex_prefix}{digit};RC;", wait_ms=120)
                if_before = self.cat("IF;")
                self.assertEqual(
                    if_before[14:19], "+0000", f"unexpected IF before: {if_before!r}"
                )
                self.turn_multi(1, step_ms=40, settle_ms=150)
                if_after = self.cat("IF;")
                self.assertEqual(
                    if_after[14:19],
                    f"+{expected_clar:04d}",
                    f"{mode_cmd} {ex_prefix}={digit} clarifier step ({if_after!r})",
                )
            self.tap("CLAR", settle_ms=150)
            self.cat("RT0;RC;", wait_ms=100)

    def test_power_cycle_persistence_and_factory_reset_cleanup(self) -> None:
        self.cat("EX14025;EX14032;EX14055;", wait_ms=150)
        self.assertEqual(self.fram(FRAM_MENU_AM_FM_CH_STEP_FLAGS, 1)[0] >> 7, 1)

        self.power_cycle()
        self.assertEqual(self.cat("EX1402;"), "EX14025;")
        self.assertEqual(self.cat("EX1403;"), "EX14032;")
        self.assertEqual(self.cat("EX1405;"), "EX14055;")

        self.cat("MD03;FA007030000;FS1;", wait_ms=100)
        self.turn_vfo(1)
        self.assertEqual(
            self._freq_hz(), 7_031_000, "14-05 10Hz/1kHz survived power cycle"
        )

        self.cold_boot_erased_fram()
        self.assertEqual(self.cat("EX1402;"), "EX14022;")
        self.assertEqual(self.cat("EX1403;"), "EX14030;")
        self.assertEqual(self.cat("EX1405;"), "EX14051;")
        self.assertEqual(self.fram(FRAM_MENU_AM_FM_CH_STEP_FLAGS, 1)[0] >> 7, 0)


class VfoDialStepsProfilesAcceptance(RadioTestCase):
    patches = (
        "key-bus",
        "lifecycle-bus",
        "function-pages",
        "profiles",
        "vfo-dial-steps",
    )

    def test_profiles_save_and_recall_complete_1402_1403_1405(self) -> None:
        # Save Profile 1 with 14-02=10Hz (2), 14-03=10Hz (0), 14-05=5Hz (1)
        self.cat("EX14022;EX14030;EX14051;", wait_ms=120)
        self.open_profiles()
        self.long_hold("MULTI")
        self.assert_sub_line("SAVED  P1:SSB", board="panel")
        self.advance(2500)
        self.assert_on_operating_screen()

        # Switch all three menus to extended values (including 14-05=10Hz/1kHz)
        self.cat("EX14025;EX14033;EX14055;", wait_ms=120)
        self.assertEqual(self.cat("EX1405;"), "EX14055;")

        # Recall Profile 1 -> 14-05 must return cleanly to 5Hz (NOT corrupted 100Hz)
        self.open_profiles()
        self.tap("MULTI")
        self.assert_sub_line("LOADED P1:SSB", board="panel")
        self.advance(2500)
        self.assertEqual(self.cat("EX1402;"), "EX14022;")
        self.assertEqual(self.cat("EX1403;"), "EX14030;")
        self.assertEqual(self.cat("EX1405;"), "EX14051;")

        # Now save Profile 1 with 14-05=10Hz/1kHz, switch back to 5Hz, and recall
        self.cat("EX14023;EX14032;EX14055;", wait_ms=120)
        self.open_profiles()
        self.long_hold("MULTI")
        self.assert_sub_line("SAVED  P1:SSB", board="panel")
        self.advance(2500)

        self.cat("EX14022;EX14030;EX14051;", wait_ms=120)
        self.open_profiles()
        self.tap("MULTI")
        self.assert_sub_line("LOADED P1:SSB", board="panel")
        self.advance(2500)
        self.assertEqual(self.cat("EX1402;"), "EX14023;")
        self.assertEqual(self.cat("EX1403;"), "EX14032;")
        self.assertEqual(self.cat("EX1405;"), "EX14055;")


class VfoDialStepsStackingAcceptance(RadioTestCase):
    patches = ("vfo-dial-steps",)
    upstream_patches = (*UPSTREAM_RECOMMENDED, "ft891_quickdial_fine")

    def test_stacks_cleanly_with_quickdial_fine_and_recommended(self) -> None:
        self.cat("MD02;FA007200000;EX14025;FS1;", wait_ms=120)
        self.assertEqual(self.cat("EX1402;"), "EX14025;")
        self.turn_vfo(1)
        freq = struct.unpack(">I", self.ram(MAIN_ACTIVE_VFO_FREQ_HZ, 4))[0]
        self.assertEqual(
            freq, 7_201_000, "vfo-dial-steps works under UPSTREAM_RECOMMENDED"
        )

        ex1401 = self.cat("EX1401;")
        self.assertTrue(
            ex1401.startswith("EX1401"), f"unexpected EX1401 reply: {ex1401!r}"
        )
        self.assert_wdt_healthy()

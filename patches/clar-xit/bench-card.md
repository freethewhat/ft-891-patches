# Bench Verification Card: `clar-xit`

Use this checklist when testing `patches/clar-xit` (stacked with `patches/key-bus`) on a physical FT-891 running stock MAIN `01-10` (decoded `AH065_M_V0110.bin`, SHA-256 `ce63d753f453a4de60cde100afaa1da607779b22af7dbd037187277e506272a3`).

## Pre-flight

1. Back up FRAM before flashing (`891flash` WebSerial or CLI).
2. Confirm Menu `05-18 CLAR SELECT` is set to `RX` (default) and Clarifier is OFF.
3. Connect a dummy load (or monitor receiver) before any TX checks.

## Checklist

- [ ] **OFF → short press `[CLAR]`:** Turns Clarifier ON on key release (`CLAR RX +0000Hz`). Turn `MULTI` to dial `+0250Hz` and verify RX pitch shifts while TX stays on carrier.
- [ ] **ON → short press `[CLAR]`:** Turns Clarifier OFF on key release. Short-press `[CLAR]` again and confirm `+0250Hz` is preserved. Turn OFF again.
- [ ] **OFF → long press `[CLAR]` (1 s):** Plays long-hold confirm beep and turns Clarifier ON directly in `CLAR TX +0250Hz`. Verify RX stays on carrier and brief low-power TX into dummy load shifts `+250 Hz` on a monitor receiver.
- [ ] **ON → long press `[CLAR]` (1 s) RX ↔ TX:** While ON at `+0250Hz`, long-press `[CLAR]` to toggle `CLAR TX +0250Hz` → `CLAR RX +0250Hz` → `CLAR TX +0250Hz`. Confirm immediate RX pitch shift and preserved offset on each toggle.
- [ ] **Clear to `0 Hz`:** With Clarifier ON and focused, long-hold `MULTI` and confirm offset resets to `0000Hz`. Also verify CAT `RC;` clears offset.
- [ ] **Power-cycle & menu safety:** With temporary `CLAR TX` active, open Menu `05-18` (should still show `RX`), adjust another menu item to force a save, then power-cycle the radio. Confirm XIT is not armed after reboot (`CLAR RX`, and Menu `05-18` is still `RX`).
- [ ] **Saved `TX` / `TRX` modes:** Set Menu `05-18` to `TRX`, verify short-press turns ON `CLAR TRX`, long-press toggles `CLAR TX` ↔ `CLAR RX`, and short-press OFF restores `CLAR TRX` on the next short-press ON. Restore `05-18` to `RX`.
- [ ] **Menus, popups, scan, and TX guard:** Confirm `[CLAR]` immediately closes F-LIST, resets a Menu item during edit, stops active scan on press, and is ignored during PTT/TX.
- [ ] **Stacking (`softkey-pages`):** If installed, confirm `[F]+[CLAR]` still switches P1/P2 without toggling Clarifier.

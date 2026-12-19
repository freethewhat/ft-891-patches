# VFO Dial Steps (`vfo-dial-steps`) — Bench Card

Receive-only VFO tuning and menu mod (`MAIN 01-10` only; no TX path changes).

## 1. Pre-flight (offline & simulator)

- `mise run check`
- `mise -E h8 run verify-all vfo-dial-steps`
- `FT891_STOCK_ZIP=/path/to/FT-891_Firmware_Update_2022_12.zip mise -E h8 run test-acceptance vfo-dial-steps`

## 2. On-radio checks (FT-891 MAIN 01-10)

1. **Menu `14-02` (`SSB DIAL STEP`) UI & reset:**
   - Open Menu `14-02`, press `MULTI`, and scroll across all six choices: `2Hz`, `5Hz`, `10Hz` (default indicator shown), `50Hz`, `100Hz`, `10Hz/1kHz`. Verify clean clamping at both ends (`2Hz` and `10Hz/1kHz`).
   - Select `10Hz/1kHz`, press `[CLAR]`, and confirm it resets to `10Hz` with the default indicator restored.
2. **Menu `14-03` (`AM DIAL STEP`) UI & reset:**
   - Open Menu `14-03`, scroll across all four choices in ascending order: `10Hz` (default indicator shown), `50Hz`, `100Hz`, `10Hz/1kHz`.
   - Select `10Hz/1kHz`, press `[CLAR]`, and confirm it resets to `10Hz`.
3. **Menu `14-05` (`CW/RTTY/DATA DIAL STEP`) UI & reset:**
   - Open Menu `14-05`, scroll across all six choices: `2Hz`, `5Hz` (default indicator shown), `10Hz`, `50Hz`, `100Hz`, `10Hz/1kHz`.
   - Select `10Hz/1kHz`, press `[CLAR]`, and confirm it resets to `5Hz`.
4. **SSB tuning & grid snapping (USB / LSB at `7.200.00` MHz):**
   - Set `14-02 = 50Hz`: confirm normal clicks step `50 Hz` (`7.200.00 → 7.200.05`) and `[FAST]` clicks step `500 Hz` (`7.200.00 → 7.200.50 → 7.201.00`). Tune to `7.200.34` and confirm `[FAST]` up snaps to `7.200.50` and down snaps to `7.200.00`.
   - Set `14-02 = 100Hz`: confirm normal clicks step `100 Hz` and `[FAST]` clicks step `1 kHz`.
   - Set `14-02 = 10Hz/1kHz`: confirm normal clicks step `10 Hz` (`7.200.00 → 7.200.01`) and `[FAST]` clicks step `1 kHz` (`7.200.00 → 7.201.00`). From `7.200.34`, `[FAST]` up snaps to `7.201.00` and down snaps to `7.200.00`.
5. **AM tuning (AM at `7.200.00` MHz):**
   - Verify `14-03 = 50Hz` gives `50 Hz` normal / `500 Hz` `[FAST]`, `100Hz` gives `100 Hz` normal / `1 kHz` `[FAST]`, and `10Hz/1kHz` gives `10 Hz` normal / `1 kHz` `[FAST]`.
6. **CW & DATA tuning (CW-U / DATA-U at `7.030.00` MHz):**
   - Verify `14-05 = 50Hz`, `100Hz`, and `10Hz/1kHz` produce `50/500 Hz`, `100/1000 Hz`, and `10/1000 Hz` steps with clean off-grid snapping.
   - Switch to `FM` and verify `14-04` (`FM DIAL STEP`) still behaves identically to stock.
7. **Clarifier (RIT/XIT) cap:**
   - With `14-02 = 100Hz` in USB and `14-05 = 100Hz` in CW-U, enable `RX CLAR`, turn `MULTI` one click, and verify the clarifier offset moves by `10 Hz` (not `100 Hz`). Repeat for `50Hz` (`10 Hz`), `10Hz/1kHz` (`10 Hz`), `5Hz` (`5 Hz`), and `2Hz` (`2 Hz`).
8. **CAT `EX` commands:**
   - Over USB CAT, verify `EX14023;` / `EX1402;` (`EX14023;`), `EX14025;` / `EX1402;` (`EX14025;`), `EX14026;` (`?;`).
   - Verify stock-compatible `EX14031;` selects `100Hz`, `EX14032;` selects `50Hz`, `EX14033;` selects `10Hz/1kHz`, `EX14034;` returns `?;`.
   - Verify `EX14053;` / `EX14055;` round-trip and `EX14056;` returns `?;`.
9. **Power-cycle persistence & factory reset:**
   - Set `14-02 = 10Hz/1kHz`, `14-03 = 50Hz`, `14-05 = 10Hz/1kHz`, power-cycle the radio, and verify all three persist across reboot and tune as expected.
   - Optional: perform a `MENU` reset (hold `[F]` + power on) and confirm `14-02 = 10Hz`, `14-03 = 10Hz`, `14-05 = 5Hz`.

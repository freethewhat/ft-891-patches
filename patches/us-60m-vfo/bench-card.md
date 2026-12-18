# US 60 m VFO Operation — Bench Card

Use a **50 Ω dummy load and external wattmeter / spectrum monitor** for every transmit check. Do not test on an antenna until every denied edge, power cap, and mode check passes into a dummy load.

## 1. Pre-flight (offline & simulator)

- `mise run check`
- `mise -E h8 run verify-all us-60m-vfo`
- `FT891_STOCK_ZIP=/path/to/FT-891_Firmware_Update_2022_12.zip mise -E h8 run test-acceptance us-60m-vfo`

## 2. On-radio dummy-load checks (unmodified US FT-891)

1. **Identity & baseline:** Confirm unmodified US unit (`JP0891;` region 0, no MARS/expanded bits). Set HF CW and SSB power (`16-01`, `16-03`) to `50 W`. Confirm 20 m (`14.060 MHz`) transmits at `50 W` and `PC;` returns `PC050;`.
2. **Contiguous sub-band CW (`5351.8–5366.2 kHz`):**
   - Tune VFO to `5351.800`, `5358.500`, `5366.200 kHz` in `CW-U` and `CW-L`. Confirm Badge Bus shows `60M` / `9W `, `PC;` returns `PC009;`, and dummy-load RF output measures ≤ `9 W`.
   - Tune to `5351.790` and `5366.210 kHz`: badge clears and keying produces **0 W** (TX inhibited).
   - Key at `5351.800 kHz` and turn VFO down: dial stops at `5351.800 kHz`.
3. **Contiguous sub-band USB & DATA-U (`5351.5–5363.5 kHz`):**
   - Verify menu `11-09 SSB TX BPF` is `1` (`100–2900 Hz`) or narrower for ≤ 2.8 kHz occupied bandwidth.
   - Confirm TX allowed at `5351.500`, `5357.000`, `5363.500 kHz` (≤ `9 W`, `60M` / `9W `, `PC009;`).
   - Confirm **0 W** (no badge, TX inhibited) at `5351.490`, `5363.510`, and `5365.000 kHz`.
4. **Discrete 100 W channels:**
   - CW (`CW-U`/`CW-L`) at `5332.0`, `5348.0`, `5373.0`, `5405.0 kHz`: badge shows `60M` / `CH1`, `CH2`, `CH4`, `CH5`; `PC;` returns `PC050;`; dummy load measures `50 W`. Off by 10 Hz: no badge, **0 W**.
   - USB / DATA-U at `5330.5`, `5346.5`, `5371.5`, `5403.5 kHz`: badge shows `60M` / `CH1`–`CH5`, `PC050;`, `50 W`. Center frequencies (`5332.0`, etc.) in USB/DATA-U: no badge, **0 W**.
5. **Factory memories & CAT `AI1;`:**
   - Recall `M-503` and `M-508`: confirm `60M` / `9W ` badge, `PC009;`, and ≤ `9 W` on dummy load.
   - Recall `M-501` and `M-506`: confirm no 60 m badge, `PC050;`, and `50 W`.
   - Enable `AI1;`, tune across `5348.0 → 5358.5 → 5373.0 kHz`, and confirm unsolicited `PC009;` on entry and `PC050;` on exit. Power-cycle and verify `16-01` / `16-03` remained `50 W` in FRAM.
6. **Fail-closed checks (must all produce 0 W, no badge):**
   - `LSB`, `AM`, `FM`, `DATA-L`, `RTTY-L`, `RTTY-U` at `5357.0` / `5358.5 kHz`.
   - `SPLIT` on, `XIT` on, `TRX CLAR` on (`RIT` on stays allowed).
   - `CW AUTO MODE` (`07-12 = ON`) keying from USB at `5365.0 kHz`.
   - Gaps (`5340.0`, `5390.0 kHz`) and ordinary memory `001` at `5358.5 kHz`.

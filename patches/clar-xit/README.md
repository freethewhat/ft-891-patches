# Clarifier Long-Press XIT Toggle (`clar-xit`)

MAIN `01-10` mod on top of [`key-bus`](../key-bus/README.md) that adds a 1-second **`[CLAR]` long-press** on the normal receive screen for one-button XIT (TX Clarifier) entry and RX/TX toggling—without ever overwriting your saved Menu `05-18 CLAR SELECT` setting.

> **Simulator-tested (`cpu`).** Verified on host C tests, the `h8sx_elf_run` CPU simulator, and dual-MCU `RadioSim` acceptance tests. Not yet verified on a physical FT-891; see the [bench card](bench-card.md).

## How it works on the radio

On the normal receive operating screen (no menu, popup, list, scope, scan, or TX active), `[CLAR]` short-press acts on key release (matching `[F]`, `[QMB]`, and `[BAND]`):

| Starting state | Gesture | Result |
| --- | --- | --- |
| Clarifier **OFF** | **Short press `[CLAR]`** | Turns Clarifier **ON** in your saved Menu `05-18 CLAR SELECT` mode (typically `RX`), preserving the current offset. |
| Clarifier **OFF** | **Long press `[CLAR]` (1 s)** | Turns Clarifier **ON** directly in temporary **`TX` (XIT)** mode in RAM without modifying saved Menu `05-18`, preserving the current offset (plays long-hold confirm beep). |
| Clarifier **ON** | **Short press `[CLAR]`** | Turns Clarifier **OFF** and clears any temporary RAM override (restoring saved Menu `05-18`), preserving the current offset. |
| Clarifier **ON** | **Long press `[CLAR]` (1 s)** | Toggles between **`RX`** and **`TX`** while keeping Clarifier **ON** and keeping the offset intact, immediately updating the RX/TX synthesizer and focusing `[CLAR]` (plays long-hold confirm beep). |

- **Clearing the offset to `0 Hz`:** Stock long-hold **`MULTI`** (when Clarifier has focus) and CAT **`RC;`** work unchanged.
- **Display:** Leaves the bottom-right **`CLA`** box stock; the sub-display row shows `CLAR RX +0000Hz` / `CLAR TX +0000Hz` / `CLAR TRX +0000Hz` from the active mode.
- **Power-cycle & menu-save safety:** Saved Menu `05-18 CLAR SELECT` (`0xFF8D80` / FRAM `0x0200`) is never mutated. Power cycles, menu edits, CAT `EX0518`, and Operating Profiles never persist temporary XIT.
- **Automatic cleanup:** Turning Clarifier OFF through any non-`[CLAR]` path (`MULTI` press, CAT `CF000;`, band change, VFO swap, or memory recall) automatically clears the temporary RAM override.
- **Menus, popups, scope, scan, and TX:** Pressing `[CLAR]` in menus, F-LIST/Band/Mode/Meter popups, scope, or active scan stays instant and 100% stock. Clarifier changes remain blocked during TX (including if TX begins mid-hold).

## Stacking & compatibility

- **Target:** MAIN `01-10` only.
- **Requires:** [`key-bus`](../key-bus/README.md).
- **Conflicts:** None.
- **Stacks cleanly with:** [`softkey-pages`](../softkey-pages/README.md) (`[F]+[CLAR]` stays untouched on `f_chord[4]`), [`function-pages`](../function-pages/README.md), [`menu-favorites`](../menu-favorites/README.md), [`band-filters`](../band-filters/README.md), [`vfo-dial-steps`](../vfo-dial-steps/README.md), and published `891flash` mods.

## Technical details

### Slots, hooks & footprint

| Resource | Usage | Notes |
| --- | --- | --- |
| `key-bus` slots | `press[4]` (`0x40010`), `short_release[4]` (`0x40090`), `long_hold[4]` (`0x40110`) | Leaves `f_chord[4]` (`0x40210`) free for `softkey-pages`. |
| MAIN flash cave | `0x402E0`–`0x40543` (612 B) | High erased arena between `key-bus` slot tables and `menu-favorites`. |
| ABI marker & entry | `0x405F8`–`0x405FF` (8 B) | `CXT1` marker + 4 B `jmp _cx_effective_mode` lets optional readers (such as `us-60m-vfo`) query effective mode (`r0l = 0/1/2`, preserving `r0h` and `er1`–`er6`). |
| MAIN flash hooks | `0x0267A4` (`vfo_apply_rx_clarifier_offset`), `0x0267C4` (`vfo_apply_tx_clarifier_offset`), `0x022C62` (`panel_build_operating_payload`) | Routes effective mode without touching `0xFF8D80`; auto-clears override when Clarifier is OFF. |
| MAIN scratch RAM | `0xFF8F4E` (1 B) | Bit 7 = override active, bit 6 = press armed, bits 1..0 = temp mode (`0` = RX, `1` = TX). |
| External SPI FRAM | `0 B` | Never writes FRAM. |

### Build & verify

After [toolchain setup](../../CONTRIBUTING.md#optional-h8sx-cross-toolchain-and-cpu-simulator), run `mise -E h8 run verify-all clar-xit` from the repo root. See [private builds](../../CONTRIBUTING.md#build-one-patch) and [the bench card](bench-card.md).

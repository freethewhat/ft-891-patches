"""Dual-MCU acceptance contract planner, observer bridge, and runtime verifier.

Enforces patch-specific ABI, memory, lifecycle, scratch-bus, I/O, and FRAM
contracts on real composed MAIN/PANEL images inside `ft-891-firmware-study`'s
`RadioSim` native observer without modifying shipped firmware bytes.
"""

from __future__ import annotations

import hashlib
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from tools.patchbuild import (
    PTR_SIZE,
    ROOT,
    Region,
    read_spec,
)
from tools.sim_contracts import (
    DIAL_MOTION_FLAGS,
    HOOK_ADDR,
    HOOK_CONT_ADDR,
    LC_CANCEL_ENTRY,
    LC_HANDLERS_BASE,
    LIFECYCLE_EVENT_NAMES,
    SB_ACQUIRE_ENTRY,
    SB_CONFIRM_ENTRY,
    SB_FINISH_ENTRY,
    SB_HEADER_END,
    SB_HEADER_START,
    SB_INSPECT_ENTRY,
    SB_PAYLOAD_END,
    SB_PAYLOAD_SIZE,
    SB_PAYLOAD_START,
    SCHED_STUB_ADDR,
    ContractFailure,
)

SUPPORTED_ACCEPTANCE_CONTRACTS: tuple[str, ...] = (
    "lifecycle-bus",
    "scratch-bus",
)

OBSERVER_ABI_VERSION = 1

# Stock MAIN 01-10 addresses from ft-891-firmware-study data/map/MAIN-01-10/.
MAIN_RAM_CLEAR_START = 0x0009E4
MAIN_RAM_CLEAR_END = 0x000B86
MAIN_IO_START = 0xFFF000
MAIN_IO_END = 0x1000000
MAIN_STACK_LO = 0xFF9000
MAIN_STACK_HI = 0xFFC000

# Lifecycle-bus RAM (0xFF9090..0xFF9092).
LC_RAM_START = 0xFF9090
LC_RAM_END = 0xFF9092

# Function-pages known stock flag exceptions during _fp_event (.Lcancel).
FP_KEY_FLAGS_ADDR = 0xFF200F
FP_POPUP_FLAGS_ADDR = 0xFF2031
FP_TOOLS_TABLE_START = 0x049000
FP_TOOLS_TABLE_END = 0x049018

# Default per-callback foreground budgets for dual-MCU acceptance runs.
DEFAULT_MAX_CALLBACK_FG_INSNS = 2048
DEFAULT_MAX_CALLBACK_STACK_BYTES = 128
DEFAULT_MAX_WRAPPER_FG_INSNS = 512
DEFAULT_MAX_WRAPPER_STACK_BYTES = 160
DEFAULT_STEP_CHUNK_MS = 100
DEFAULT_MAX_EVENTS = 65536


@dataclass(frozen=True)
class ContractException:
    """Explicit named exception to a general deny rule (no blanket exemptions)."""

    id: str
    actor: str
    entry_or_phase: str
    access_kind: str  # "data_read", "data_write", "call", "jump"
    lo: int
    hi: int
    rationale: str
    test_ref: str
    value_exact: int | None = None

    def matches_mem(
        self,
        *,
        actor: str,
        phase: str,
        kind: str,
        addr: int,
        width: int,
        value: int,
    ) -> bool:
        if self.actor != actor or self.access_kind != kind:
            return False
        if self.entry_or_phase != "*" and self.entry_or_phase != phase:
            return False
        if addr < self.lo or (addr + width) > self.hi:
            return False
        if self.value_exact is not None and value != self.value_exact:
            return False
        return True

    def matches_edge(self, *, actor: str, phase: str, kind: str, target: int) -> bool:
        if self.actor != actor or self.access_kind != kind:
            return False
        if self.entry_or_phase != "*" and self.entry_or_phase != phase:
            return False
        return self.lo <= target < self.hi


@dataclass(frozen=True)
class ContractOverlaySpec:
    """Metadata for an in-memory test-only overlay (e.g. scratch-bus probe.s)."""

    name: str
    code_ranges: tuple[tuple[int, int], ...]
    ram_ranges: tuple[tuple[int, int], ...] = ()
    fram_ranges: tuple[tuple[int, int], ...] = ()
    lifecycle_slot: int | None = None
    lifecycle_entry: int | None = None
    max_scratch_bytes: int = 0
    symbols: tuple[tuple[int, str], ...] = ()
    exceptions: tuple[ContractException, ...] = ()


@dataclass(frozen=True)
class ActorPlan:
    """Attributed code actor (patch or test overlay) on MAIN."""

    name: str
    code_ranges: tuple[tuple[int, int], ...]
    ram_ranges: tuple[tuple[int, int], ...]
    fram_ranges: tuple[tuple[int, int], ...]
    lifecycle_slot: int | None = None
    lifecycle_entry: int | None = None
    max_scratch_bytes: int = 0
    scratch_owner_id: int | None = None
    is_provider: bool = False
    symbols: tuple[tuple[int, str], ...] = ()

    def contains_pc(self, pc: int) -> bool:
        return any(lo <= pc < hi for lo, hi in self.code_ranges)

    def owns_ram(self, addr: int, width: int) -> bool:
        end = addr + width
        return any(lo <= addr and end <= hi for lo, hi in self.ram_ranges)

    def owns_fram(self, addr: int, width: int = 1) -> bool:
        end = addr + width
        return any(lo <= addr and end <= hi for lo, hi in self.fram_ranges)

    def symbol_for(self, pc: int) -> str:
        best: tuple[int, str] | None = None
        for sym_addr, sym_name in self.symbols:
            if sym_addr <= pc and (best is None or sym_addr > best[0]):
                best = (sym_addr, sym_name)
        if best is not None:
            off = pc - best[0]
            return f"{best[1]}+{off:#x}" if off else best[1]
        return f"{self.name}@0x{pc:06x}"


@dataclass(frozen=True)
class ComposedContractPlan:
    """Verified contract plan derived directly from the composed MAIN/PANEL images."""

    scenario: str
    contracts: tuple[str, ...]
    main_sha256: str
    panel_sha256: str
    actors: dict[str, ActorPlan]
    lifecycle_slots: dict[int, tuple[int, str]]  # slot -> (entry_pc, actor_name)
    exceptions: tuple[ContractException, ...]
    max_callback_fg_insns: int = DEFAULT_MAX_CALLBACK_FG_INSNS
    max_callback_stack_bytes: int = DEFAULT_MAX_CALLBACK_STACK_BYTES
    max_wrapper_fg_insns: int = DEFAULT_MAX_WRAPPER_FG_INSNS
    max_wrapper_stack_bytes: int = DEFAULT_MAX_WRAPPER_STACK_BYTES
    require_lifecycle_hit: bool = True
    require_scratch_hit: bool = False

    def resolve_actor(self, pc: int) -> ActorPlan | None:
        for actor in self.actors.values():
            if actor.contains_pc(pc):
                return actor
        return None

    def resolve_actor_name(self, pc: int) -> str | None:
        if MAIN_RAM_CLEAR_START <= pc < MAIN_RAM_CLEAR_END:
            return "stock:main_ram_clear"
        if pc == SCHED_STUB_ADDR:
            return "stock:scheduler_and_timers_task"
        actor = self.resolve_actor(pc)
        return actor.name if actor is not None else None

    def format_symbol(self, pc: int) -> str:
        if pc == HOOK_ADDR:
            return "stock:main_loop_sched_hook"
        if pc == HOOK_CONT_ADDR:
            return "stock:main_loop_sched_return"
        if pc == SCHED_STUB_ADDR:
            return "stock:scheduler_and_timers_task"
        if MAIN_RAM_CLEAR_START <= pc < MAIN_RAM_CLEAR_END:
            return f"stock:main_ram_clear+0x{pc - MAIN_RAM_CLEAR_START:x}"
        if pc == LC_CANCEL_ENTRY:
            return "_lc_cancel"
        if pc == SB_ACQUIRE_ENTRY:
            return "_sb_acquire"
        if pc == SB_INSPECT_ENTRY:
            return "_sb_inspect"
        if pc == SB_FINISH_ENTRY:
            return "_sb_finish"
        if pc == SB_CONFIRM_ENTRY:
            return "_sb_confirm"
        actor = self.resolve_actor(pc)
        if actor is not None:
            return actor.symbol_for(pc)
        return f"0x{pc:06x}"

    def build_observer_rules(self, radiosim_mod: Any) -> list[Any]:
        """Build compact C-side ObsRule entries for RadioSim.enable_observer()."""
        ObsRule = radiosim_mod.ObsRule
        BOARD_MAIN = radiosim_mod.OBS_BOARD_MAIN
        W_READ = radiosim_mod.OBS_WATCH_READ
        W_WRITE = radiosim_mod.OBS_WATCH_WRITE
        W_DEST = radiosim_mod.OBS_WATCH_DEST
        W_ORIGIN = radiosim_mod.OBS_WATCH_ORIGIN
        W_CTRL = radiosim_mod.OBS_WATCH_CONTROL

        rules: list[Any] = []
        seen: set[tuple[int, int, int, int]] = set()

        def add(board: int, flags: int, lo: int, hi: int) -> None:
            key = (board, flags, lo, hi)
            if key not in seen:
                seen.add(key)
                rules.append(ObsRule(board, flags, lo, hi))

        if "lifecycle-bus" in self.contracts:
            # Hook call site & scheduler boundary
            add(BOARD_MAIN, W_CTRL, HOOK_ADDR, HOOK_CONT_ADDR)
            # Global destination protection on lifecycle-bus RAM
            add(BOARD_MAIN, W_DEST | W_WRITE, LC_RAM_START, LC_RAM_END)
            # Pulse gating flag read by lifecycle-bus
            add(BOARD_MAIN, W_DEST | W_READ, DIAL_MOTION_FLAGS, DIAL_MOTION_FLAGS + 1)

        if "scratch-bus" in self.contracts:
            # Global destination protection on scratch-bus header + 96B payload
            add(BOARD_MAIN, W_DEST | W_WRITE, SB_HEADER_START, SB_PAYLOAD_END)
            add(BOARD_MAIN, W_DEST | W_READ, SB_PAYLOAD_START, SB_PAYLOAD_END)

        # Control & origin-write watches on opted-in providers and live lifecycle subscribers
        for actor in self.actors.values():
            for lo, hi in actor.code_ranges:
                add(BOARD_MAIN, W_CTRL, lo, hi)
                add(BOARD_MAIN, W_ORIGIN | W_WRITE, lo, hi)

        return rules


def parse_assert_contracts(raw: Sequence[str] | None) -> tuple[str, ...]:
    """Validate `--assert-contracts` arguments (None = disabled, [] = all supported)."""
    if raw is None:
        return ()
    if len(raw) == 0:
        return SUPPORTED_ACCEPTANCE_CONTRACTS
    selected: list[str] = []
    seen: set[str] = set()
    for item in raw:
        for part in item.split(","):
            name = part.strip()
            if not name:
                continue
            if name not in SUPPORTED_ACCEPTANCE_CONTRACTS:
                supported = ", ".join(SUPPORTED_ACCEPTANCE_CONTRACTS)
                raise ValueError(
                    f"unsupported contract {name!r}; supported contracts: {supported}"
                )
            if name not in seen:
                seen.add(name)
                selected.append(name)
    if not selected:
        return SUPPORTED_ACCEPTANCE_CONTRACTS
    return tuple(selected)


def default_contract_exceptions(
    *,
    main_image: bytes | None = None,
    has_function_pages: bool = False,
    has_swr_plot: bool = False,
    has_swr_sweep: bool = False,
    has_voice_memory_repeat: bool = False,
) -> list[ContractException]:
    """Build explicit, documented exceptions (never blanket stock/RAM exemptions)."""
    excs: list[ContractException] = [
        ContractException(
            id="stock.main_ram_clear",
            actor="stock:main_ram_clear",
            entry_or_phase="*",
            access_kind="data_write",
            lo=LC_RAM_START,
            hi=SB_PAYLOAD_END,
            value_exact=0,
            rationale="Stock MAIN 01-10 main_ram_clear (0x0009e4..0x000b86) zeroes RAM 0xff2008..0xffbfdf at cold boot, defining a RAM-clear epoch.",
            test_ref="tests/test_acceptance_contracts.py::test_main_ram_clear_zero_allowed_nonzero_denied",
        ),
        ContractException(
            id="lifecycle.scheduler_call",
            actor="lifecycle-bus",
            entry_or_phase="*",
            access_kind="call",
            lo=SCHED_STUB_ADDR,
            hi=SCHED_STUB_ADDR + 2,
            rationale="lifecycle-bus wraps the displaced JSR at 0x0015ba by calling stock scheduler_and_timers_task (0x02a86c) first.",
            test_ref="tests/test_acceptance_contracts.py::test_lifecycle_happy_path_and_stock_accounting",
        ),
        ContractException(
            id="lifecycle.dial_motion_read",
            actor="lifecycle-bus",
            entry_or_phase="*",
            access_kind="data_read",
            lo=DIAL_MOTION_FLAGS,
            hi=DIAL_MOTION_FLAGS + 1,
            rationale="lifecycle-bus reads stock dial_motion_flags (0xff200d) bit 0 to gate slow TICK pulses.",
            test_ref="tests/test_acceptance_contracts.py::test_lifecycle_pulse_gating",
        ),
    ]
    if has_function_pages:
        excs.extend(
            [
                ContractException(
                    id="function-pages.cancel_key_flags",
                    actor="function-pages",
                    entry_or_phase="CANCEL",
                    access_kind="data_write",
                    lo=FP_KEY_FLAGS_ADDR,
                    hi=FP_KEY_FLAGS_ADDR + 1,
                    rationale="function-pages _fp_event (.Lcancel) sets key_flags bit 0 when dismissing with a held key so release does not re-open F-LIST.",
                    test_ref="tests/test_acceptance_contracts.py::test_function_pages_lifecycle_client_exceptions_and_no_lease",
                ),
                ContractException(
                    id="function-pages.cancel_key_flags_tick",
                    actor="function-pages",
                    entry_or_phase="TICK",
                    access_kind="data_write",
                    lo=FP_KEY_FLAGS_ADDR,
                    hi=FP_KEY_FLAGS_ADDR + 1,
                    rationale="function-pages _fp_event (.Lcancel from TICK timeout/guard loss) sets key_flags bit 0 when dismissing with a held key.",
                    test_ref="tests/test_acceptance_contracts.py::test_function_pages_lifecycle_client_exceptions_and_no_lease",
                ),
                ContractException(
                    id="function-pages.cancel_key_flags_cleanup",
                    actor="function-pages",
                    entry_or_phase="CLEANUP",
                    access_kind="data_write",
                    lo=FP_KEY_FLAGS_ADDR,
                    hi=FP_KEY_FLAGS_ADDR + 1,
                    rationale="function-pages _fp_event (.Lcancel from CLEANUP) sets key_flags bit 0 when dismissing with a held key.",
                    test_ref="tests/test_acceptance_contracts.py::test_function_pages_lifecycle_client_exceptions_and_no_lease",
                ),
                ContractException(
                    id="function-pages.cancel_popup_cancel",
                    actor="function-pages",
                    entry_or_phase="CANCEL",
                    access_kind="data_write",
                    lo=FP_POPUP_FLAGS_ADDR,
                    hi=FP_POPUP_FLAGS_ADDR + 1,
                    rationale="function-pages _fp_event (.Lclose) clears popup bit 7 when closing the MODS grid on CANCEL.",
                    test_ref="tests/test_acceptance_contracts.py::test_function_pages_lifecycle_client_exceptions_and_no_lease",
                ),
                ContractException(
                    id="function-pages.cancel_popup_tick",
                    actor="function-pages",
                    entry_or_phase="TICK",
                    access_kind="data_write",
                    lo=FP_POPUP_FLAGS_ADDR,
                    hi=FP_POPUP_FLAGS_ADDR + 1,
                    rationale="function-pages _fp_event (.Lclose) clears popup bit 7 when closing the MODS grid on TICK timeout/guard loss.",
                    test_ref="tests/test_acceptance_contracts.py::test_function_pages_lifecycle_client_exceptions_and_no_lease",
                ),
                ContractException(
                    id="function-pages.cancel_popup_cleanup",
                    actor="function-pages",
                    entry_or_phase="CLEANUP",
                    access_kind="data_write",
                    lo=FP_POPUP_FLAGS_ADDR,
                    hi=FP_POPUP_FLAGS_ADDR + 1,
                    rationale="function-pages _fp_event (.Lclose) clears popup bit 7 when closing the MODS grid on CLEANUP.",
                    test_ref="tests/test_acceptance_contracts.py::test_function_pages_lifecycle_client_exceptions_and_no_lease",
                ),
            ]
        )
        if main_image is not None and len(main_image) >= FP_TOOLS_TABLE_END:
            for slot_off in range(FP_TOOLS_TABLE_START, FP_TOOLS_TABLE_END, PTR_SIZE):
                ptr = int.from_bytes(main_image[slot_off : slot_off + PTR_SIZE], "big")
                if 0x040000 <= ptr < 0x060000 and (ptr & 1) == 0:
                    excs.append(
                        ContractException(
                            id=f"function-pages.dismiss_tool_0x{ptr:06x}",
                            actor="function-pages",
                            entry_or_phase="*",
                            access_kind="jump",
                            lo=ptr,
                            hi=ptr + 2,
                            rationale="function-pages dismiss_view tail-jumps to an installed MODS tool handler with DISMISS.",
                            test_ref="tests/test_acceptance_contracts.py::test_function_pages_lifecycle_client_exceptions_and_no_lease",
                        )
                    )
    if has_swr_plot:
        excs.append(
            ContractException(
                id="swr-plot.swr_sample_call",
                actor="swr-plot",
                entry_or_phase="TICK",
                access_kind="call",
                lo=0x048600,
                hi=0x048602,
                rationale="swr-plot _plot_event calls swr-meter swr_sample (0x048600) to convert forward/reflected ADC bytes during TICK.",
                test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
            )
        )
    if has_swr_sweep:
        excs.extend(
            [
                ContractException(
                    id="swr-sweep.swr_sample_call",
                    actor="swr-sweep",
                    entry_or_phase="TICK",
                    access_kind="call",
                    lo=0x048600,
                    hi=0x048602,
                    rationale="swr-sweep _scan_event calls swr-meter swr_sample (0x048600) to convert forward/reflected ADC bytes during TICK.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="swr-sweep.tx_bus_call",
                    actor="swr-sweep",
                    entry_or_phase="*",
                    access_kind="call",
                    lo=0x042504,
                    hi=0x042506,
                    rationale="swr-sweep _scan_event calls tx-bus tx_call (0x042504) for TX ownership/release during sweep TICK/CANCEL/CLEANUP.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="swr-sweep.vfo_mark_dirty",
                    actor="swr-sweep",
                    entry_or_phase="*",
                    access_kind="call",
                    lo=0x003B7E,
                    hi=0x003B80,
                    rationale="swr-sweep _scan_event calls stock mark_dirty (0x003B7E) after stepping or restoring the VFO frequency.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="swr-sweep.vfo_load_rx",
                    actor="swr-sweep",
                    entry_or_phase="*",
                    access_kind="call",
                    lo=0x003A52,
                    hi=0x003A54,
                    rationale="swr-sweep _scan_event calls stock load_rx (0x003A52) to retune/restore RX frequency.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="swr-sweep.vfo_flush",
                    actor="swr-sweep",
                    entry_or_phase="*",
                    access_kind="call",
                    lo=0x002C2C,
                    hi=0x002C2E,
                    rationale="swr-sweep _scan_event calls stock flush_vfo (0x002C2C) after retuning/restoring VFO.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="swr-sweep.vfo_a_freq_write",
                    actor="swr-sweep",
                    entry_or_phase="*",
                    access_kind="data_write",
                    lo=0xFF2114,
                    hi=0xFF2118,
                    rationale="swr-sweep _scan_event updates VFO A frequency field (0xFF2114..0xFF2118) while stepping or restoring sweep points.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="swr-sweep.vfo_b_freq_write",
                    actor="swr-sweep",
                    entry_or_phase="*",
                    access_kind="data_write",
                    lo=0xFF216E,
                    hi=0xFF2172,
                    rationale="swr-sweep _scan_event updates VFO B frequency field (0xFF216E..0xFF2172) while stepping or restoring sweep points.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="swr-sweep.cleanup_restore_freq_cursor",
                    actor="swr-sweep",
                    entry_or_phase="CLEANUP",
                    access_kind="data_write",
                    lo=SB_PAYLOAD_START + 52,
                    hi=SB_PAYLOAD_START + 56,
                    rationale="swr-sweep _scan_event (.Lrecover) records the restored original frequency at payload+52..55 while recovering VFO state during phase-3 CLEANUP teardown.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="swr-sweep.fp_active_write",
                    actor="swr-sweep",
                    entry_or_phase="TICK",
                    access_kind="data_write",
                    lo=0xFF9050,
                    hi=0xFF9051,
                    rationale="swr-sweep _scan_event opens MODS review view via fp_active (0xFF9050) on pass completion.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="swr-sweep.popup_write",
                    actor="swr-sweep",
                    entry_or_phase="TICK",
                    access_kind="data_write",
                    lo=FP_POPUP_FLAGS_ADDR,
                    hi=FP_POPUP_FLAGS_ADDR + 1,
                    rationale="swr-sweep _scan_event sets popup bit 7 (0xFF2031) when entering MODS review view.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
            ]
        )
    if has_voice_memory_repeat:
        excs.extend(
            [
                ContractException(
                    id="vmr.dvs_stop_call",
                    actor="voice-memory-repeat",
                    entry_or_phase="*",
                    access_kind="call",
                    lo=0x0293D0,
                    hi=0x0293D2,
                    rationale="voice-memory-repeat _vmr_lifecycle calls stock dvs_stop_and_clear (0x0293D0) on abort/cancel.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="vmr.dvs_play_call",
                    actor="voice-memory-repeat",
                    entry_or_phase="TICK",
                    access_kind="call",
                    lo=0x02950C,
                    hi=0x02950E,
                    rationale="voice-memory-repeat _vmr_lifecycle calls stock dvs_channel_play_or_toggle (0x02950C) to start repeat playback.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="vmr.tx_band_check_call",
                    actor="voice-memory-repeat",
                    entry_or_phase="TICK",
                    access_kind="call",
                    lo=0x02EED2,
                    hi=0x02EED4,
                    rationale="voice-memory-repeat _vmr_lifecycle calls stock tx_band_check_update (0x02EED2) before repeating playback.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="vmr.vfo_load_rx_call",
                    actor="voice-memory-repeat",
                    entry_or_phase="TICK",
                    access_kind="call",
                    lo=0x003A52,
                    hi=0x003A54,
                    rationale="voice-memory-repeat _vmr_lifecycle calls stock vfo_load_rx (0x003A52) after TX band check.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
                ContractException(
                    id="vmr.dvs_sel_ch_write",
                    actor="voice-memory-repeat",
                    entry_or_phase="TICK",
                    access_kind="data_write",
                    lo=0xFF242F,
                    hi=0xFF2430,
                    rationale="voice-memory-repeat _vmr_lifecycle writes keyer_or_dvs_sel_ch (0xFF242F) before calling dvs_channel_play_or_toggle.",
                    test_ref="tests/test_acceptance_contracts.py::test_composed_image_stale_bytes_and_unknown_slot_attribution",
                ),
            ]
        )
    return excs


def _verify_regions_in_image(
    image: bytes,
    regions: Sequence[Region],
    *,
    board: str,
    owner: str,
    scenario: str,
) -> None:
    for reg in regions:
        start = reg.address
        end = start + len(reg.data)
        if start < 0 or end > len(image):
            raise ContractFailure(
                "image.stale_or_mismatch",
                f"{owner} ({board}) region 0x{start:06x}..0x{end:06x} out of composed image bounds",
                scenario=scenario,
                board=board,
                patch=owner,
            )
        actual = image[start:end]
        if actual != reg.data:
            raise ContractFailure(
                "image.stale_or_mismatch",
                f"composed {board} image bytes at 0x{start:06x}..0x{end:06x} do not match compiled {owner} output",
                scenario=scenario,
                board=board,
                patch=owner,
                addr=start,
                expected=reg.data[:16].hex(),
                actual=actual[:16].hex(),
            )


def _code_ranges_from_regions(regions: Sequence[Region]) -> tuple[tuple[int, int], ...]:
    """Return placed code ranges (>= 0x040000 excluding 4-byte slot pointer tables)."""
    out: list[tuple[int, int]] = []
    for reg in regions:
        if reg.address >= 0x040000 and len(reg.data) > 4:
            out.append((reg.address, reg.address + len(reg.data)))
    return tuple(sorted(out))


def build_composed_contract_plan(
    *,
    scenario: str,
    selected_contracts: Sequence[str],
    patches: Sequence[str],
    main_image: bytes,
    panel_image: bytes,
    compiled_by_patch: dict[str, dict[str, list[Region]]],
    overlays: Sequence[ContractOverlaySpec] = (),
) -> ComposedContractPlan | None:
    """Derive a verified contract plan from the actual composed images.

    Returns None only if none of ``selected_contracts`` are installed in ``patches``.
    """
    active = tuple(c for c in selected_contracts if c in patches)
    if not active:
        return None
    if "scratch-bus" in active and "lifecycle-bus" not in active:
        if "lifecycle-bus" in patches:
            active = ("lifecycle-bus", *active)

    main_sha = hashlib.sha256(main_image).hexdigest()
    panel_sha = hashlib.sha256(panel_image).hexdigest()

    actors: dict[str, ActorPlan] = {}
    exceptions: list[ContractException] = []

    # Verify every opted-in provider and lifecycle-participating patch in the composed image.
    for patch_name in patches:
        spec_path = ROOT / "patches" / patch_name / "patch.toml"
        if not spec_path.is_file():
            continue
        spec = read_spec(spec_path)
        is_selected_provider = patch_name in active
        is_lc_subscriber = spec.lifecycle is not None
        is_ws_client = spec.workspace is not None
        if not (is_selected_provider or is_lc_subscriber or is_ws_client):
            continue

        compiled = compiled_by_patch.get(patch_name, {})
        main_regions = compiled.get("main", [])
        if main_regions:
            _verify_regions_in_image(
                main_image,
                main_regions,
                board="main",
                owner=patch_name,
                scenario=scenario,
            )
        panel_regions = compiled.get("panel", [])
        if panel_regions:
            _verify_regions_in_image(
                panel_image,
                panel_regions,
                board="panel",
                owner=patch_name,
                scenario=scenario,
            )

        code_ranges = _code_ranges_from_regions(main_regions)
        ram_ranges = tuple(
            (int(a.start), int(a.end)) for a in spec.allocations.main_ram
        )
        fram_ranges = tuple((int(a.start), int(a.end)) for a in spec.allocations.fram)

        lc_slot: int | None = None
        lc_entry: int | None = None
        if spec.lifecycle is not None:
            lc_slot = int(spec.lifecycle.slot)
            slot_addr = LC_HANDLERS_BASE + lc_slot * PTR_SIZE
            ptr = int.from_bytes(main_image[slot_addr : slot_addr + PTR_SIZE], "big")
            lc_entry = ptr

        symbols: list[tuple[int, str]] = []
        if patch_name == "lifecycle-bus":
            symbols.extend(
                [
                    (LC_CANCEL_ENTRY, "_lc_cancel"),
                    (LC_CANCEL_ENTRY + 12, "_lc_scheduler"),
                ]
            )
        elif patch_name == "scratch-bus":
            symbols.extend(
                [
                    (SB_ACQUIRE_ENTRY, "_sb_acquire"),
                    (SB_INSPECT_ENTRY, "_sb_inspect"),
                    (SB_FINISH_ENTRY, "_sb_finish"),
                    (SB_CONFIRM_ENTRY, "_sb_confirm"),
                ]
            )
            if lc_entry is not None:
                symbols.append((lc_entry, "_sb_lifecycle"))
        elif lc_entry is not None:
            symbols.append((lc_entry, f"{patch_name}:lifecycle"))

        max_scratch_bytes = (
            int(spec.workspace.size) if spec.workspace is not None else 0
        )
        scratch_owner_id = (
            int(spec.workspace.owner_id) if spec.workspace is not None else None
        )

        actors[patch_name] = ActorPlan(
            name=patch_name,
            code_ranges=code_ranges,
            ram_ranges=ram_ranges,
            fram_ranges=fram_ranges,
            lifecycle_slot=lc_slot,
            lifecycle_entry=lc_entry,
            max_scratch_bytes=max_scratch_bytes,
            scratch_owner_id=scratch_owner_id,
            is_provider=is_selected_provider,
            symbols=tuple(sorted(set(symbols))),
        )

    # Register explicit test-only overlays (e.g., SyntheticLease probe.s)
    for ov in overlays:
        if ov.name in actors:
            raise ContractFailure(
                "contract.duplicate_actor",
                f"overlay {ov.name!r} collides with installed patch actor",
                scenario=scenario,
                patch=ov.name,
            )
        actors[ov.name] = ActorPlan(
            name=ov.name,
            code_ranges=tuple(ov.code_ranges),
            ram_ranges=tuple(ov.ram_ranges),
            fram_ranges=tuple(ov.fram_ranges),
            lifecycle_slot=ov.lifecycle_slot,
            lifecycle_entry=ov.lifecycle_entry,
            max_scratch_bytes=ov.max_scratch_bytes,
            is_provider=False,
            symbols=tuple(ov.symbols),
        )
        exceptions.extend(ov.exceptions)

    # Inspect actual installed lifecycle slot table in composed MAIN image (0x48200..0x48220).
    lifecycle_slots: dict[int, tuple[int, str]] = {}
    if "lifecycle-bus" in active:
        for slot in range(8):
            addr = LC_HANDLERS_BASE + slot * PTR_SIZE
            ptr = int.from_bytes(main_image[addr : addr + PTR_SIZE], "big")
            if ptr in (0, 0xFFFFFFFF) or not (0x040000 <= ptr < 0x060000) or (ptr & 1):
                continue
            matched = [a for a in actors.values() if a.contains_pc(ptr)]
            if not matched:
                raise ContractFailure(
                    "exec.unknown_actor",
                    f"lifecycle slot {slot} in composed image points to unattributed address 0x{ptr:06x}",
                    scenario=scenario,
                    board="main",
                    entry=f"slot {slot}",
                    pc=ptr,
                )
            lifecycle_slots[slot] = (ptr, matched[0].name)

    exceptions.extend(
        default_contract_exceptions(
            main_image=main_image,
            has_function_pages=("function-pages" in actors),
            has_swr_plot=("swr-plot" in actors),
            has_swr_sweep=("swr-sweep" in actors),
            has_voice_memory_repeat=("voice-memory-repeat" in actors),
        )
    )

    return ComposedContractPlan(
        scenario=scenario,
        contracts=active,
        main_sha256=main_sha,
        panel_sha256=panel_sha,
        actors=actors,
        lifecycle_slots=lifecycle_slots,
        exceptions=tuple(exceptions),
        require_lifecycle_hit=("lifecycle-bus" in active),
        require_scratch_hit=("scratch-bus" in active and len(lifecycle_slots) > 0),
    )


@dataclass
class _CallFrame:
    kind: str  # "lc_wrapper", "stock_sched", "lc_internal", "lc_subscriber", "lc_cancel", "sb_api", "sub_internal", "ws_client", "ws_internal", "ws_external"
    actor: str
    entry_pc: int
    caller_pc: int
    expected_ret_pc: int
    pre_call_sp: int
    entry_sp: int
    min_sp: int
    entry_fg_insn: int
    entry_total_insn: int
    irq_depth: int
    saved_er4_6: tuple[int, int, int] = (0, 0, 0)
    saved_er0_6: tuple[int, ...] = ()
    post_stock_er: tuple[int, ...] | None = None
    post_stock_ccr: int | None = None
    stock_sched_fg_insns: int = 0
    sub_fg_insns: int = 0
    stock_sched_calls: int = 0
    slot: int | None = None
    lc_event: int | None = None
    lc_reason: int = 0
    # Scratch API call arguments (for sb_api frames)
    sb_api_name: str | None = None
    sb_caller_actor: str | None = None
    sb_lc_event: int | None = None
    sb_arg_er0: int = 0
    sb_arg_er1: int = 0
    sb_arg_er2: int = 0
    sb_wiped_bytes: set[int] = field(default_factory=set)
    tail_from: _CallFrame | None = None
    # Dynamic scratch inspection grant (strictly per-callback, never inherited across actors!)
    inspected_token: int | None = None
    inspected_phase: int | None = None
    inspected_size: int = 0
    inspected_generation: int = 0
    inspected_owner: int = 0


@dataclass
class _ScratchLeaseState:
    phase: int = 0  # 0=RESET/UNINIT, 1=FREE, 2=ACTIVE, 3=CLEANUP
    owner: int = 0
    generation: int = 0
    token: int = 0
    grant_size: int = 0
    ttl: int = 0
    reason: int = 0
    holder_actor: str | None = None


@dataclass
class ContractStats:
    """Aggregate execution metrics captured during an observed run."""

    events_seen: int = 0
    lifecycle_passes: int = 0
    lifecycle_inits: int = 0
    lifecycle_ticks: int = 0
    lifecycle_cancels: int = 0
    lifecycle_cleanups: int = 0
    scratch_acquires: int = 0
    scratch_inspects: int = 0
    scratch_finishes: int = 0
    scratch_confirms: int = 0
    fram_events: int = 0
    max_callback_fg_insns: int = 0
    max_callback_stack_bytes: int = 0
    max_wrapper_fg_insns: int = 0
    max_wrapper_stack_bytes: int = 0
    epochs_seen: int = 0


class AcceptanceContractMonitor:
    """Stateful dual-MCU contract verifier consuming chronological `ObsEvent` batches."""

    def __init__(self, plan: ComposedContractPlan) -> None:
        self.plan = plan
        self.stats = ContractStats()
        self._frames: list[_CallFrame] = []
        self._recent: deque[str] = deque(maxlen=8)
        self._epoch: int | None = None
        self._ram_clear_epoch: int = 0
        self._irq_depth: int = 0
        self._finalized: bool = False

        # Lifecycle state for the current RAM-clear epoch
        self._lc_init_written_in_epoch: bool = False
        self._lc_init_completed_in_epoch: bool = False
        self._lc_pending_queued: int = 0
        self._lc_pass_pending_reason: int = 0
        self._lc_pass_pulse_seen: bool | None = None
        self._lc_pass_phase: int | None = None
        self._lc_pass_last_slot: int = -1
        self._lc_pass_phase_slots: list[int] = []
        self._lc_pass_phases_seen: list[int] = []
        self._lc_init_started_this_pass: bool = False
        self._expected_slots: tuple[int, ...] = tuple(
            sorted(plan.lifecycle_slots.keys())
        )

        # Scratch-bus lease state for the current RAM-clear epoch
        self._sb = _ScratchLeaseState()

        # Quick lookup maps
        self._slot_by_entry: dict[int, tuple[int, str]] = {
            entry_pc: (slot, name)
            for slot, (entry_pc, name) in plan.lifecycle_slots.items()
        }
        self._lc_actor = plan.actors.get("lifecycle-bus")
        self._sb_actor = plan.actors.get("scratch-bus")

    def _fail(
        self,
        rule: str,
        message: str,
        *,
        ev: Any | None = None,
        patch: str | None = None,
        entry: str | None = None,
        addr: int | None = None,
        width: int | None = None,
        access_kind: str | None = None,
        expected: str | None = None,
        actual: str | None = None,
    ) -> None:
        pc = getattr(ev, "pc", None) if ev is not None else None
        board = getattr(ev, "board", "main") if ev is not None else "main"
        symbol = self.plan.format_symbol(pc) if pc is not None else None
        raise ContractFailure(
            rule,
            message,
            scenario=self.plan.scenario,
            board=board,
            pass_num=self.stats.lifecycle_passes or self._epoch,
            patch=patch
            or (self.plan.resolve_actor_name(pc) if pc is not None else None),
            entry=entry,
            symbol=symbol,
            pc=pc,
            access_kind=access_kind,
            width=width,
            addr=addr,
            expected=expected,
            actual=actual,
            context=list(self._recent),
        )

    def _format_event_short(self, ev: Any) -> str:
        pc_sym = self.plan.format_symbol(ev.pc)
        return (
            f"seq={ev.seq} ep={ev.epoch} ms={ev.sim_ms} {ev.board}:{ev.kind} "
            f"pc={pc_sym}(0x{ev.pc:06x}) addr=0x{ev.addr:06x} val=0x{ev.value:x} "
            f"w={ev.width} irq={ev.irq_depth}"
        )

    def _reset_boot_local_state(self, *, clear_ram_epoch: bool) -> None:
        self._frames.clear()
        self._irq_depth = 0
        if clear_ram_epoch:
            self._ram_clear_epoch += 1
            self._lc_init_written_in_epoch = False
            self._lc_init_completed_in_epoch = False
            self._lc_pending_queued = 0
            self._lc_pass_pending_reason = 0
            self._lc_pass_pulse_seen = None
            self._lc_pass_phase = None
            self._lc_pass_last_slot = -1
            self._lc_pass_phase_slots.clear()
            self._lc_pass_phases_seen.clear()
            self._lc_init_started_this_pass = False
            self._sb = _ScratchLeaseState()

    def _sync_epoch(self, ev: Any) -> None:
        if self._epoch is None:
            self._epoch = ev.epoch
            self.stats.epochs_seen = 1
            return
        if ev.epoch == self._epoch:
            return
        if ev.epoch < self._epoch:
            self._fail(
                "observer.epoch_regression",
                f"observer epoch regressed from {self._epoch} to {ev.epoch}",
                ev=ev,
                expected=f">= {self._epoch}",
                actual=str(ev.epoch),
            )
        self._epoch = ev.epoch
        self.stats.epochs_seen += 1
        self._reset_boot_local_state(clear_ram_epoch=True)

    def _active_frame(self) -> _CallFrame | None:
        if not self._frames:
            return None
        top = self._frames[-1]
        if top.irq_depth != self._irq_depth:
            return None
        return top

    def _active_inspection_frame(self, actor_name: str) -> _CallFrame | None:
        if self._irq_depth != 0 or not self._frames:
            return None
        for frame in reversed(self._frames):
            if frame.irq_depth != self._irq_depth:
                break
            if frame.actor != actor_name:
                break
            if frame.kind not in (
                "lc_subscriber",
                "sub_internal",
                "ws_client",
                "ws_internal",
            ):
                break
            if frame.inspected_token is not None:
                return frame
        return None

    def _active_subscriber_frame(self) -> _CallFrame | None:
        if self._irq_depth != 0:
            return None
        for frame in reversed(self._frames):
            if frame.kind == "lc_subscriber":
                return frame
        return None

    def _active_wrapper_frame(self) -> _CallFrame | None:
        for frame in reversed(self._frames):
            if frame.kind == "lc_wrapper":
                return frame
        return None

    def _record_sp(self, sp: int) -> None:
        if not (MAIN_STACK_LO <= sp <= MAIN_STACK_HI):
            return
        for frame in self._frames:
            if sp < frame.min_sp:
                frame.min_sp = sp

    def _revoke_all_inspections(self) -> None:
        for frame in self._frames:
            frame.inspected_token = None
            frame.inspected_phase = None
            frame.inspected_size = 0
            frame.inspected_generation = 0
            frame.inspected_owner = 0

    def _is_lifecycle_pc(self, pc: int) -> bool:
        return self._lc_actor is not None and self._lc_actor.contains_pc(pc)

    def _is_scratch_pc(self, pc: int) -> bool:
        return self._sb_actor is not None and self._sb_actor.contains_pc(pc)

    def _matches_mem_exception(
        self,
        *,
        actor: str,
        phase: str,
        kind: str,
        addr: int,
        width: int,
        value: int,
    ) -> bool:
        return any(
            exc.matches_mem(
                actor=actor,
                phase=phase,
                kind=kind,
                addr=addr,
                width=width,
                value=value,
            )
            for exc in self.plan.exceptions
        )

    def _matches_edge_exception(
        self, *, actor: str, phase: str, kind: str, target: int
    ) -> bool:
        return any(
            exc.matches_edge(actor=actor, phase=phase, kind=kind, target=target)
            for exc in self.plan.exceptions
        )

    def _phase_label(self, frame: _CallFrame | None) -> str:
        if frame is None:
            return "GLOBAL"
        if frame.lc_event is not None:
            return LIFECYCLE_EVENT_NAMES.get(frame.lc_event, f"EVENT_{frame.lc_event}")
        return frame.kind

    def feed_all(self, events: Iterable[Any]) -> None:
        for ev in events:
            self.feed(ev)

    def feed(self, ev: Any) -> None:
        self.stats.events_seen += 1
        self._sync_epoch(ev)
        self._recent.append(self._format_event_short(ev))

        if ev.board == "fram":
            self._handle_fram_event(ev)
            return
        if ev.board != "main":
            return

        self._irq_depth = ev.irq_depth
        kind = ev.kind

        if kind in ("irq", "trap"):
            self._record_sp(ev.sp)
            return
        if kind == "rte":
            self._record_sp(ev.sp)
            return
        if kind in ("data_read", "data_write", "exc_read", "exc_write"):
            self._record_sp(ev.sp)
            if kind == "data_read":
                self._handle_data_read(ev)
            elif kind == "data_write":
                self._handle_data_write(ev)
            return
        if kind == "call":
            self._record_sp(ev.sp)
            self._handle_call(ev)
            return
        if kind == "return":
            self._record_sp(ev.sp)
            self._handle_return(ev)
            return
        if kind in ("jump", "bra_s"):
            self._record_sp(ev.sp)
            self._handle_jump(ev)
            return

    def _handle_fram_event(self, ev: Any) -> None:
        self.stats.fram_events += 1
        init_actor = self.plan.resolve_actor(ev.initiator_pc)
        cur_actor = self.plan.resolve_actor(ev.pc)
        active = self._active_frame()
        offender = init_actor or cur_actor
        if offender is None and active is not None:
            offender = self.plan.actors.get(active.actor)
        if offender is None:
            return
        # Any opted-in actor without FRAM allocation covering the accessed address is denied.
        if ev.kind in ("fram_incomplete", "fram_unknown_cmd"):
            self._fail(
                "fram.incomplete",
                f"{offender.name} caused incomplete/ambiguous FRAM transaction ({ev.kind})",
                ev=ev,
                patch=offender.name,
                addr=ev.addr,
                access_kind=ev.kind,
            )
        if not offender.owns_fram(ev.addr, 1):
            self._fail(
                "fram.unauthorized",
                f"{offender.name} initiated unauthorized FRAM {ev.kind} at 0x{ev.addr:04x}",
                ev=ev,
                patch=offender.name,
                addr=ev.addr,
                width=1,
                access_kind=ev.kind,
                expected="declared allocations.fram",
                actual=f"FRAM 0x{ev.addr:04x}",
            )

    def _handle_call(self, ev: Any) -> None:
        caller_pc = ev.pc
        target = ev.addr
        ret_pc = ev.value
        pre_call_sp = (ev.sp + 4) & 0x00FFFFFF
        er0 = ev.er[0]
        er4_6 = (ev.er[4], ev.er[5], ev.er[6])

        # 1) ISR guard: foreground-only services MUST NEVER be called at irq_depth > 0.
        if ev.irq_depth > 0:
            if (
                target == LC_CANCEL_ENTRY
                or self._is_lifecycle_pc(target)
                or self._is_scratch_pc(target)
                or target in self._slot_by_entry
            ):
                self._fail(
                    "lifecycle.isr_forbidden"
                    if not self._is_scratch_pc(target)
                    else "scratch.isr_forbidden",
                    f"ISR (irq_depth={ev.irq_depth}) called foreground-only entry 0x{target:06x}",
                    ev=ev,
                    addr=target,
                    access_kind="call",
                    expected="irq_depth == 0",
                    actual=f"irq_depth={ev.irq_depth}",
                )

        # 2) Entry into _lc_cancel (0x48220)
        if "lifecycle-bus" in self.plan.contracts and target == LC_CANCEL_ENTRY:
            req_reason = er0 & 0xFF
            if req_reason != 0 and self._lc_pending_queued == 0:
                self._lc_pending_queued = req_reason
            self._frames.append(
                _CallFrame(
                    kind="lc_cancel",
                    actor="lifecycle-bus",
                    entry_pc=target,
                    caller_pc=caller_pc,
                    expected_ret_pc=ret_pc,
                    pre_call_sp=pre_call_sp,
                    entry_sp=ev.sp,
                    min_sp=ev.sp,
                    entry_fg_insn=ev.fg_insn,
                    entry_total_insn=ev.insn,
                    irq_depth=ev.irq_depth,
                    saved_er4_6=er4_6,
                    saved_er0_6=tuple(ev.er[:7]),
                )
            )
            return

        # 3) Entry into _lc_scheduler (from hook 0x0015BA or any caller into lifecycle-bus)
        if "lifecycle-bus" in self.plan.contracts and self._is_lifecycle_pc(target):
            if self._is_lifecycle_pc(caller_pc):
                # Internal BSR inside lifecycle-bus (e.g. bsr .Ldispatch)
                self._frames.append(
                    _CallFrame(
                        kind="lc_internal",
                        actor="lifecycle-bus",
                        entry_pc=target,
                        caller_pc=caller_pc,
                        expected_ret_pc=ret_pc,
                        pre_call_sp=pre_call_sp,
                        entry_sp=ev.sp,
                        min_sp=ev.sp,
                        entry_fg_insn=ev.fg_insn,
                        entry_total_insn=ev.insn,
                        irq_depth=ev.irq_depth,
                        saved_er4_6=er4_6,
                    )
                )
                return

            # External call into _lc_scheduler: forbid recursion and excluded paths!
            if self._active_wrapper_frame() is not None:
                self._fail(
                    "lifecycle.no_recursion",
                    f"re-entrant call into _lc_scheduler (0x{target:06x}) while already active",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry="_lc_scheduler",
                    addr=target,
                    access_kind="call",
                )
            if caller_pc != HOOK_ADDR or ret_pc != HOOK_CONT_ADDR:
                self._fail(
                    "lifecycle.excluded_path",
                    f"_lc_scheduler called from excluded path 0x{caller_pc:06x} (ret=0x{ret_pc:06x}); only normal-loop hook 0x{HOOK_ADDR:06x} -> 0x{HOOK_CONT_ADDR:06x} is allowed",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry="_lc_scheduler",
                    addr=target,
                    access_kind="call",
                    expected=f"caller=0x{HOOK_ADDR:06x}, ret=0x{HOOK_CONT_ADDR:06x}",
                    actual=f"caller=0x{caller_pc:06x}, ret=0x{ret_pc:06x}",
                )

            self.stats.lifecycle_passes += 1
            self._lc_pass_pending_reason = self._lc_pending_queued
            self._lc_pending_queued = 0
            self._lc_pass_pulse_seen = None
            self._lc_pass_phase = None
            self._lc_pass_last_slot = -1
            self._lc_pass_phase_slots.clear()
            self._lc_pass_phases_seen.clear()
            self._lc_init_started_this_pass = False
            self._frames.append(
                _CallFrame(
                    kind="lc_wrapper",
                    actor="lifecycle-bus",
                    entry_pc=target,
                    caller_pc=caller_pc,
                    expected_ret_pc=ret_pc,
                    pre_call_sp=pre_call_sp,
                    entry_sp=ev.sp,
                    min_sp=ev.sp,
                    entry_fg_insn=ev.fg_insn,
                    entry_total_insn=ev.insn,
                    irq_depth=ev.irq_depth,
                    saved_er4_6=er4_6,
                    saved_er0_6=tuple(ev.er[:7]),
                )
            )
            return

        # 4) Call from _lc_scheduler to stock scheduler_and_timers_task (0x02A86C)
        if self._is_lifecycle_pc(caller_pc) and target == SCHED_STUB_ADDR:
            self._frames.append(
                _CallFrame(
                    kind="stock_sched",
                    actor="stock:scheduler_and_timers_task",
                    entry_pc=target,
                    caller_pc=caller_pc,
                    expected_ret_pc=ret_pc,
                    pre_call_sp=pre_call_sp,
                    entry_sp=ev.sp,
                    min_sp=ev.sp,
                    entry_fg_insn=ev.fg_insn,
                    entry_total_insn=ev.insn,
                    irq_depth=ev.irq_depth,
                )
            )
            return

        # 5) Subscriber dispatch from lifecycle-bus (.Ldispatch -> slot[i])
        if self._is_lifecycle_pc(caller_pc):
            wrap = self._active_wrapper_frame()
            if wrap is None or wrap.stock_sched_calls < 1:
                self._fail(
                    "lifecycle.stock_scheduler",
                    f"lifecycle-bus dispatched target 0x{target:06x} before stock scheduler completed",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry="_lc_scheduler",
                    addr=target,
                    expected="stock scheduler completed before subscriber dispatch",
                    actual=f"stock_sched_calls={wrap.stock_sched_calls if wrap else 0}",
                )
            slot_info = self._slot_by_entry.get(target)
            if slot_info is None:
                self._fail(
                    "exec.unexpected_call",
                    f"lifecycle-bus called unattributed target 0x{target:06x}",
                    ev=ev,
                    patch="lifecycle-bus",
                    addr=target,
                    access_kind="call",
                )
            slot, sub_name = slot_info
            lc_event = er0 & 0xFF
            lc_reason = (er0 >> 8) & 0xFF
            ev_name = LIFECYCLE_EVENT_NAMES.get(lc_event, f"EVENT_{lc_event}")

            # Check no recursion into subscriber
            if any(
                f.kind == "lc_subscriber" and f.actor == sub_name for f in self._frames
            ):
                self._fail(
                    "lifecycle.no_recursion",
                    f"re-entrant lifecycle callback into {sub_name} (slot {slot}) during {ev_name}",
                    ev=ev,
                    patch=sub_name,
                    entry=f"slot {slot} {ev_name}",
                    addr=target,
                )

            # Validate per-callback reason on EVERY subscriber (not only the first slot)
            if lc_event in (0, 1) and lc_reason != 0:
                self._fail(
                    "lifecycle.first_pending_reason",
                    f"{ev_name} on slot {slot} received nonzero reason {lc_reason}, expected 0",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry=f"slot {slot} {ev_name}",
                    expected="0",
                    actual=str(lc_reason),
                )
            elif lc_event in (2, 3) and lc_reason != self._lc_pass_pending_reason:
                self._fail(
                    "lifecycle.first_pending_reason",
                    f"{ev_name} on slot {slot} received reason {lc_reason}, expected first pending reason {self._lc_pass_pending_reason}",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry=f"slot {slot} {ev_name}",
                    expected=str(self._lc_pass_pending_reason),
                    actual=str(lc_reason),
                )

            # Check phase ordering (INIT -> CANCEL -> CLEANUP -> TICK) and slot ordering
            phase_rank = {0: 0, 2: 1, 3: 2, 1: 3}
            if lc_event not in phase_rank:
                self._fail(
                    "lifecycle.unknown_event",
                    f"unknown lifecycle event code {lc_event}",
                    ev=ev,
                    patch="lifecycle-bus",
                )
            if self._lc_pass_phase != lc_event:
                if self._lc_pass_phase is not None:
                    prev_name = LIFECYCLE_EVENT_NAMES.get(
                        self._lc_pass_phase, f"EVENT_{self._lc_pass_phase}"
                    )
                    if tuple(self._lc_pass_phase_slots) != self._expected_slots:
                        self._fail(
                            "lifecycle.slot_order",
                            f"lifecycle {prev_name} visited slots {tuple(self._lc_pass_phase_slots)}, expected {self._expected_slots}",
                            ev=ev,
                            patch="lifecycle-bus",
                            entry=prev_name,
                            expected=str(self._expected_slots),
                            actual=str(tuple(self._lc_pass_phase_slots)),
                        )
                    if phase_rank[lc_event] <= phase_rank[self._lc_pass_phase]:
                        self._fail(
                            "lifecycle.slot_order",
                            f"lifecycle phase {ev_name} dispatched out of order after {prev_name} (expected INIT -> CANCEL -> CLEANUP -> TICK)",
                            ev=ev,
                            patch="lifecycle-bus",
                            entry=f"slot {slot} {ev_name}",
                            expected="INIT -> CANCEL -> CLEANUP -> TICK",
                            actual=f"{prev_name} -> {ev_name}",
                        )
                if lc_event == 0:
                    if self._lc_init_completed_in_epoch:
                        self._fail(
                            "lifecycle.init_once_per_epoch",
                            f"duplicate INIT dispatched in RAM-clear epoch {self._ram_clear_epoch}",
                            ev=ev,
                            patch="lifecycle-bus",
                            entry=f"slot {slot} INIT",
                        )
                    if not self._lc_init_started_this_pass:
                        self._lc_init_started_this_pass = True
                        self.stats.lifecycle_inits += 1
                elif lc_event == 1:
                    if not (
                        self._lc_init_written_in_epoch
                        or self._lc_init_completed_in_epoch
                        or self._lc_init_started_this_pass
                    ):
                        self._fail(
                            "lifecycle.init_once_per_epoch",
                            "TICK dispatched before INIT completed in this epoch",
                            ev=ev,
                            patch="lifecycle-bus",
                            entry=f"slot {slot} TICK",
                        )
                    if self._lc_pass_pulse_seen is False:
                        self._fail(
                            "lifecycle.pulse_gating",
                            "TICK dispatched when dial_motion_flags bit 0 was clear",
                            ev=ev,
                            patch="lifecycle-bus",
                            entry=f"slot {slot} TICK",
                            expected="dial_motion_flags & 0x01 != 0",
                            actual="0",
                        )
                    self.stats.lifecycle_ticks += 1
                elif lc_event == 2:
                    if self._lc_pass_pending_reason == 0:
                        self._fail(
                            "lifecycle.deferred_cancel",
                            f"CANCEL({lc_reason}) dispatched with no prior deferred cancel request",
                            ev=ev,
                            patch="lifecycle-bus",
                            entry=f"slot {slot} CANCEL",
                            expected="deferred cancel from prior pass",
                            actual=f"reason={lc_reason}",
                        )
                    self.stats.lifecycle_cancels += 1
                elif lc_event == 3:
                    if 2 not in self._lc_pass_phases_seen:
                        self._fail(
                            "lifecycle.slot_order",
                            "CLEANUP dispatched without preceding CANCEL phase in same pass",
                            ev=ev,
                            patch="lifecycle-bus",
                            entry=f"slot {slot} CLEANUP",
                        )
                    self.stats.lifecycle_cleanups += 1

                # Phase transitions revoke any prior scratch inspection
                self._revoke_all_inspections()
                self._lc_pass_phase = lc_event
                self._lc_pass_last_slot = -1
                self._lc_pass_phase_slots.clear()
                self._lc_pass_phases_seen.append(lc_event)

            if slot <= self._lc_pass_last_slot:
                self._fail(
                    "lifecycle.slot_order",
                    f"lifecycle {ev_name} called slot {slot} after slot {self._lc_pass_last_slot}",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry=f"slot {slot} {ev_name}",
                    expected=f"slot > {self._lc_pass_last_slot}",
                    actual=f"slot {slot}",
                )
            self._lc_pass_last_slot = slot
            self._lc_pass_phase_slots.append(slot)

            # Revoke any scratch inspection when switching to another subscriber
            self._revoke_all_inspections()
            self._frames.append(
                _CallFrame(
                    kind="lc_subscriber",
                    actor=sub_name,
                    entry_pc=target,
                    caller_pc=caller_pc,
                    expected_ret_pc=ret_pc,
                    pre_call_sp=pre_call_sp,
                    entry_sp=ev.sp,
                    min_sp=ev.sp,
                    entry_fg_insn=ev.fg_insn,
                    entry_total_insn=ev.insn,
                    irq_depth=ev.irq_depth,
                    saved_er4_6=er4_6,
                    slot=slot,
                    lc_event=lc_event,
                    lc_reason=lc_reason,
                )
            )
            return

        # 6) Calls into installed scratch-bus public API (acquire / inspect / finish / confirm)
        if self._sb_actor is not None and target in (
            SB_ACQUIRE_ENTRY,
            SB_INSPECT_ENTRY,
            SB_FINISH_ENTRY,
            SB_CONFIRM_ENTRY,
        ):
            api_map = {
                SB_ACQUIRE_ENTRY: "acquire",
                SB_INSPECT_ENTRY: "inspect",
                SB_FINISH_ENTRY: "finish",
                SB_CONFIRM_ENTRY: "confirm",
            }
            api_name = api_map[target]
            if api_name == "acquire":
                self.stats.scratch_acquires += 1
            elif api_name == "inspect":
                self.stats.scratch_inspects += 1
            elif api_name == "finish":
                self.stats.scratch_finishes += 1
            elif api_name == "confirm":
                self.stats.scratch_confirms += 1
            active_caller = self._active_frame()
            self._frames.append(
                _CallFrame(
                    kind="sb_api",
                    actor="scratch-bus",
                    entry_pc=target,
                    caller_pc=caller_pc,
                    expected_ret_pc=ret_pc,
                    pre_call_sp=pre_call_sp,
                    entry_sp=ev.sp,
                    min_sp=ev.sp,
                    entry_fg_insn=ev.fg_insn,
                    entry_total_insn=ev.insn,
                    irq_depth=ev.irq_depth,
                    saved_er4_6=er4_6,
                    sb_api_name=api_name,
                    sb_lc_event=(
                        active_caller.lc_event if active_caller is not None else None
                    ),
                    sb_arg_er0=ev.er[0],
                    sb_arg_er1=ev.er[1],
                    sb_arg_er2=ev.er[2],
                )
            )
            return

        # 7) Calls originating inside an active opted-in frame (internal helper or unexpected call)
        active = self._active_frame()
        if active is not None and active.kind in (
            "lc_subscriber",
            "sub_internal",
            "sb_api",
        ):
            actor_plan = self.plan.actors.get(active.actor)
            if actor_plan is not None and actor_plan.contains_pc(target):
                # Allowed internal call within same actor
                self._frames.append(
                    _CallFrame(
                        kind="sub_internal",
                        actor=active.actor,
                        entry_pc=target,
                        caller_pc=caller_pc,
                        expected_ret_pc=ret_pc,
                        pre_call_sp=pre_call_sp,
                        entry_sp=ev.sp,
                        min_sp=ev.sp,
                        entry_fg_insn=ev.fg_insn,
                        entry_total_insn=ev.insn,
                        irq_depth=ev.irq_depth,
                        saved_er4_6=er4_6,
                        slot=active.slot,
                        lc_event=active.lc_event,
                        lc_reason=active.lc_reason,
                    )
                )
                return
            if self._matches_edge_exception(
                actor=active.actor,
                phase=self._phase_label(active),
                kind="call",
                target=target,
            ):
                ext_actor = self.plan.resolve_actor_name(target) or "stock"
                self._frames.append(
                    _CallFrame(
                        kind="ext_service",
                        actor=ext_actor,
                        entry_pc=target,
                        caller_pc=caller_pc,
                        expected_ret_pc=ret_pc,
                        pre_call_sp=pre_call_sp,
                        entry_sp=ev.sp,
                        min_sp=ev.sp,
                        entry_fg_insn=ev.fg_insn,
                        entry_total_insn=ev.insn,
                        irq_depth=ev.irq_depth,
                        saved_er4_6=er4_6,
                    )
                )
                return
            self._fail(
                "exec.unexpected_call",
                f"{active.actor} ({self._phase_label(active)}) called unexpected target 0x{target:06x}",
                ev=ev,
                patch=active.actor,
                entry=self._phase_label(active),
                addr=target,
                access_kind="call",
            )

        # 7b) Calls originating inside a foreground workspace-client invocation
        if active is not None and active.kind in ("ws_client", "ws_internal"):
            actor_plan = self.plan.actors.get(active.actor)
            if actor_plan is not None and actor_plan.contains_pc(target):
                self._frames.append(
                    _CallFrame(
                        kind="ws_internal",
                        actor=active.actor,
                        entry_pc=target,
                        caller_pc=caller_pc,
                        expected_ret_pc=ret_pc,
                        pre_call_sp=pre_call_sp,
                        entry_sp=ev.sp,
                        min_sp=ev.sp,
                        entry_fg_insn=ev.fg_insn,
                        entry_total_insn=ev.insn,
                        irq_depth=ev.irq_depth,
                        saved_er4_6=er4_6,
                    )
                )
                return
            # External callee never inherits scratch inspection grants
            self._revoke_all_inspections()
            ext_actor = self.plan.resolve_actor_name(target) or "stock"
            self._frames.append(
                _CallFrame(
                    kind="ws_external",
                    actor=ext_actor,
                    entry_pc=target,
                    caller_pc=caller_pc,
                    expected_ret_pc=ret_pc,
                    pre_call_sp=pre_call_sp,
                    entry_sp=ev.sp,
                    min_sp=ev.sp,
                    entry_fg_insn=ev.fg_insn,
                    entry_total_insn=ev.insn,
                    irq_depth=ev.irq_depth,
                    saved_er4_6=er4_6,
                )
            )
            return

        # 8) Foreground calls into a workspace-capable client outside lifecycle dispatch
        #    (e.g. function-pages invoking swr-plot _plot_tool or swr-sweep _scan_tool).
        if ev.irq_depth == 0 and "scratch-bus" in self.plan.contracts:
            target_actor = self.plan.resolve_actor(target)
            if (
                target_actor is not None
                and target_actor.max_scratch_bytes > 0
                and not target_actor.contains_pc(caller_pc)
            ):
                self._revoke_all_inspections()
                self._frames.append(
                    _CallFrame(
                        kind="ws_client",
                        actor=target_actor.name,
                        entry_pc=target,
                        caller_pc=caller_pc,
                        expected_ret_pc=ret_pc,
                        pre_call_sp=pre_call_sp,
                        entry_sp=ev.sp,
                        min_sp=ev.sp,
                        entry_fg_insn=ev.fg_insn,
                        entry_total_insn=ev.insn,
                        irq_depth=ev.irq_depth,
                        saved_er4_6=er4_6,
                    )
                )
                return

    def _handle_jump(self, ev: Any) -> None:
        target = ev.addr
        if ev.irq_depth > 0:
            if (
                target == LC_CANCEL_ENTRY
                or self._is_lifecycle_pc(target)
                or self._is_scratch_pc(target)
                or target in self._slot_by_entry
            ):
                self._fail(
                    "lifecycle.isr_forbidden"
                    if not self._is_scratch_pc(target)
                    else "scratch.isr_forbidden",
                    f"ISR (irq_depth={ev.irq_depth}) jumped to foreground-only entry 0x{target:06x}",
                    ev=ev,
                    addr=target,
                    access_kind="jump",
                )
        active = self._active_frame()

        # Permitted tail-call into installed scratch-bus public API
        # (e.g., include/scratch_lease.inc `jmp @confirm:24`, swr-sweep `jmp @inspect:24`).
        if self._sb_actor is not None and target in (
            SB_ACQUIRE_ENTRY,
            SB_INSPECT_ENTRY,
            SB_FINISH_ENTRY,
            SB_CONFIRM_ENTRY,
        ):
            api_map = {
                SB_ACQUIRE_ENTRY: "acquire",
                SB_INSPECT_ENTRY: "inspect",
                SB_FINISH_ENTRY: "finish",
                SB_CONFIRM_ENTRY: "confirm",
            }
            api_name = api_map[target]
            if api_name == "acquire":
                self.stats.scratch_acquires += 1
            elif api_name == "inspect":
                self.stats.scratch_inspects += 1
            elif api_name == "finish":
                self.stats.scratch_finishes += 1
            elif api_name == "confirm":
                self.stats.scratch_confirms += 1
            tail_frame = (
                self._frames.pop()
                if active is not None
                and active.kind
                in ("sub_internal", "ws_internal", "ws_client", "lc_subscriber")
                else None
            )
            caller_actor = (
                tail_frame.actor
                if tail_frame is not None
                else (self.plan.resolve_actor_name(ev.pc) or "unknown")
            )
            expected_ret = tail_frame.expected_ret_pc if tail_frame is not None else -1
            pre_sp = (
                tail_frame.pre_call_sp
                if tail_frame is not None
                else ((ev.sp + 4) & 0x00FFFFFF)
            )
            self._frames.append(
                _CallFrame(
                    kind="sb_api",
                    actor="scratch-bus",
                    entry_pc=target,
                    caller_pc=ev.pc,
                    expected_ret_pc=expected_ret,
                    pre_call_sp=pre_sp,
                    entry_sp=ev.sp,
                    min_sp=ev.sp,
                    entry_fg_insn=ev.fg_insn,
                    entry_total_insn=ev.insn,
                    irq_depth=ev.irq_depth,
                    saved_er4_6=(ev.er[4], ev.er[5], ev.er[6]),
                    sb_api_name=api_name,
                    sb_caller_actor=caller_actor,
                    sb_lc_event=(
                        tail_frame.lc_event
                        if tail_frame is not None
                        else (active.lc_event if active is not None else None)
                    ),
                    sb_arg_er0=ev.er[0],
                    sb_arg_er1=ev.er[1],
                    sb_arg_er2=ev.er[2],
                    tail_from=(
                        tail_frame
                        if tail_frame is not None and tail_frame.kind == "lc_subscriber"
                        else None
                    ),
                )
            )
            return

        # Tail-call into a foreground workspace-capable client (e.g. function-pages
        # dismiss_view / _fp_action jumping to _plot_tool / _scan_tool).
        if ev.irq_depth == 0 and "scratch-bus" in self.plan.contracts:
            target_actor = self.plan.resolve_actor(target)
            if (
                target_actor is not None
                and target_actor.max_scratch_bytes > 0
                and not target_actor.contains_pc(ev.pc)
            ):
                if active is None:
                    self._revoke_all_inspections()
                    self._frames.append(
                        _CallFrame(
                            kind="ws_client",
                            actor=target_actor.name,
                            entry_pc=target,
                            caller_pc=ev.pc,
                            expected_ret_pc=-1,
                            pre_call_sp=(ev.sp + 4) & 0x00FFFFFF,
                            entry_sp=ev.sp,
                            min_sp=ev.sp,
                            entry_fg_insn=ev.fg_insn,
                            entry_total_insn=ev.insn,
                            irq_depth=ev.irq_depth,
                            saved_er4_6=(ev.er[4], ev.er[5], ev.er[6]),
                        )
                    )
                    return
                if self._matches_edge_exception(
                    actor=active.actor,
                    phase=self._phase_label(active),
                    kind="jump",
                    target=target,
                ):
                    self._revoke_all_inspections()
                    prev = self._frames.pop()
                    self._frames.append(
                        _CallFrame(
                            kind="ws_client",
                            actor=target_actor.name,
                            entry_pc=target,
                            caller_pc=ev.pc,
                            expected_ret_pc=prev.expected_ret_pc,
                            pre_call_sp=prev.pre_call_sp,
                            entry_sp=ev.sp,
                            min_sp=ev.sp,
                            entry_fg_insn=ev.fg_insn,
                            entry_total_insn=ev.insn,
                            irq_depth=ev.irq_depth,
                            saved_er4_6=(ev.er[4], ev.er[5], ev.er[6]),
                        )
                    )
                    return

        if active is None:
            return
        actor_plan = self.plan.actors.get(active.actor)
        if actor_plan is not None and actor_plan.contains_pc(target):
            return
        if self._matches_edge_exception(
            actor=active.actor,
            phase=self._phase_label(active),
            kind="jump",
            target=target,
        ):
            # Permitted tail transfer: drop caller permissions (no inheritance)
            active.inspected_token = None
            active.inspected_phase = None
            active.inspected_size = 0
            return
        if active.kind in ("ws_client", "ws_internal"):
            self._revoke_all_inspections()
            return
        if active.kind in (
            "lc_wrapper",
            "lc_internal",
            "lc_subscriber",
            "sub_internal",
            "sb_api",
            "lc_cancel",
        ):
            self._fail(
                "exec.unexpected_call",
                f"{active.actor} ({self._phase_label(active)}) jumped out of bounds to 0x{target:06x}",
                ev=ev,
                patch=active.actor,
                entry=self._phase_label(active),
                addr=target,
                access_kind="jump",
            )

    def _handle_return(self, ev: Any) -> None:
        if not self._frames:
            return
        top = self._frames[-1]
        if top.irq_depth != ev.irq_depth:
            return

        # Ignore returns belonging to inner calls inside an untracked stock/external subtree
        if top.kind in ("stock_sched", "ws_external", "ext_service"):
            if ev.addr != top.expected_ret_pc:
                return
        elif top.expected_ret_pc == -1:
            actor_at_pc = self.plan.resolve_actor(ev.pc)
            if (
                actor_at_pc is None
                or actor_at_pc.name != top.actor
                or ev.sp != top.pre_call_sp
            ):
                return
        elif ev.addr != top.expected_ret_pc:
            # Enforce strict return matching when returning from a watched frame
            actor_at_pc = self.plan.resolve_actor(ev.pc)
            if (
                actor_at_pc is not None
                and actor_at_pc.name == top.actor
                or top.kind
                in (
                    "lc_wrapper",
                    "lc_subscriber",
                    "sb_api",
                    "lc_cancel",
                    "lc_internal",
                    "sub_internal",
                )
            ):
                self._fail(
                    "exec.unmatched_return",
                    f"return from {top.actor} to 0x{ev.addr:06x} != expected 0x{top.expected_ret_pc:06x}",
                    ev=ev,
                    patch=top.actor,
                    entry=self._phase_label(top),
                    addr=ev.addr,
                    expected=f"0x{top.expected_ret_pc:06x}",
                    actual=f"0x{ev.addr:06x}",
                )
            return

        frame = self._frames.pop()
        if (
            frame.kind not in ("ws_external", "ext_service")
            and ev.sp != frame.pre_call_sp
        ):
            self._fail(
                "lifecycle.abi_regs",
                f"{frame.actor} returned with unbalanced SP 0x{ev.sp:06x} != pre-call SP 0x{frame.pre_call_sp:06x}",
                ev=ev,
                patch=frame.actor,
                entry=self._phase_label(frame),
                expected=f"0x{frame.pre_call_sp:06x}",
                actual=f"0x{ev.sp:06x}",
            )

        fg_insns = ev.fg_insn - frame.entry_fg_insn
        max_stack = max(0, frame.pre_call_sp - frame.min_sp)

        if frame.kind == "stock_sched":
            wrap = self._active_wrapper_frame()
            if wrap is not None:
                wrap.stock_sched_calls += 1
                wrap.post_stock_er = tuple(ev.er[:7])
                wrap.post_stock_ccr = ev.ccr
                wrap.stock_sched_fg_insns += fg_insns
            return

        if frame.kind == "lc_internal":
            if self._lc_pass_phase == 0 or self._lc_init_started_this_pass:
                self._lc_init_completed_in_epoch = True
            return

        if frame.kind == "lc_wrapper":
            if frame.stock_sched_calls != 1:
                self._fail(
                    "lifecycle.stock_scheduler",
                    f"lifecycle-bus wrapper completed {frame.stock_sched_calls} stock scheduler calls, expected exactly 1",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry="_lc_scheduler",
                    expected="1",
                    actual=str(frame.stock_sched_calls),
                )
            if (
                self._lc_pass_phase is not None
                and tuple(self._lc_pass_phase_slots) != self._expected_slots
            ):
                last_name = LIFECYCLE_EVENT_NAMES.get(
                    self._lc_pass_phase, f"EVENT_{self._lc_pass_phase}"
                )
                self._fail(
                    "lifecycle.slot_order",
                    f"lifecycle {last_name} visited slots {tuple(self._lc_pass_phase_slots)}, expected {self._expected_slots}",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry=last_name,
                    expected=str(self._expected_slots),
                    actual=str(tuple(self._lc_pass_phase_slots)),
                )
            if self._expected_slots:
                expected_phases: list[int] = []
                if self._lc_init_started_this_pass:
                    expected_phases.append(0)
                if self._lc_pass_pending_reason != 0:
                    expected_phases.extend((2, 3))
                if self._lc_pass_pulse_seen is True:
                    expected_phases.append(1)
                if tuple(self._lc_pass_phases_seen) != tuple(expected_phases):
                    self._fail(
                        "lifecycle.slot_order",
                        f"lifecycle pass dispatched phases {tuple(self._lc_pass_phases_seen)}, expected ordered phases {tuple(expected_phases)}",
                        ev=ev,
                        patch="lifecycle-bus",
                        entry="_lc_scheduler",
                        expected=str(tuple(expected_phases)),
                        actual=str(tuple(self._lc_pass_phases_seen)),
                    )
            if self._lc_init_written_in_epoch or self._lc_init_started_this_pass:
                self._lc_init_completed_in_epoch = True
            own_fg_insns = max(
                0, fg_insns - frame.stock_sched_fg_insns - frame.sub_fg_insns
            )
            if own_fg_insns > self.stats.max_wrapper_fg_insns:
                self.stats.max_wrapper_fg_insns = own_fg_insns
            if max_stack > self.stats.max_wrapper_stack_bytes:
                self.stats.max_wrapper_stack_bytes = max_stack
            if own_fg_insns > self.plan.max_wrapper_fg_insns:
                self._fail(
                    "lifecycle.budget",
                    f"lifecycle-bus wrapper own work {own_fg_insns} fg insns > limit {self.plan.max_wrapper_fg_insns}",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry="_lc_scheduler",
                    expected=f"<= {self.plan.max_wrapper_fg_insns} fg insns",
                    actual=f"{own_fg_insns} fg insns",
                )

            # Verify post-stock ER0..ER6 and CCR restoration!
            if (
                frame.post_stock_er is not None
                and tuple(ev.er[:7]) != frame.post_stock_er
            ):
                self._fail(
                    "lifecycle.abi_regs",
                    "lifecycle-bus wrapper clobbered post-stock ER0..ER6",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry="_lc_scheduler",
                    expected=str(tuple(f"0x{x:08x}" for x in frame.post_stock_er)),
                    actual=str(tuple(f"0x{x:08x}" for x in ev.er[:7])),
                )
            if frame.post_stock_ccr is not None and ev.ccr != frame.post_stock_ccr:
                self._fail(
                    "lifecycle.abi_regs",
                    f"lifecycle-bus wrapper clobbered post-stock CCR (0x{ev.ccr:02x} != 0x{frame.post_stock_ccr:02x})",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry="_lc_scheduler",
                    expected=f"0x{frame.post_stock_ccr:02x}",
                    actual=f"0x{ev.ccr:02x}",
                )
            if max_stack > self.plan.max_wrapper_stack_bytes:
                self._fail(
                    "stack.overrun",
                    f"lifecycle-bus wrapper stack {max_stack} B exceeded limit {self.plan.max_wrapper_stack_bytes} B",
                    ev=ev,
                    patch="lifecycle-bus",
                    entry="_lc_scheduler",
                    expected=f"<= {self.plan.max_wrapper_stack_bytes} B",
                    actual=f"{max_stack} B",
                )
            return

        if frame.kind == "lc_subscriber":
            wrap = self._active_wrapper_frame()
            if wrap is not None:
                wrap.sub_fg_insns += fg_insns
            # Check ER4..ER6 preservation across every subscriber callback
            cur_er4_6 = (ev.er[4], ev.er[5], ev.er[6])
            if cur_er4_6 != frame.saved_er4_6:
                self._fail(
                    "lifecycle.abi_regs",
                    f"{frame.actor} (slot {frame.slot} {self._phase_label(frame)}) clobbered callee-saved ER4..ER6",
                    ev=ev,
                    patch=frame.actor,
                    entry=f"slot {frame.slot} {self._phase_label(frame)}",
                    expected=str(tuple(f"0x{x:08x}" for x in frame.saved_er4_6)),
                    actual=str(tuple(f"0x{x:08x}" for x in cur_er4_6)),
                )
            if fg_insns > self.stats.max_callback_fg_insns:
                self.stats.max_callback_fg_insns = fg_insns
            if max_stack > self.stats.max_callback_stack_bytes:
                self.stats.max_callback_stack_bytes = max_stack
            if fg_insns > self.plan.max_callback_fg_insns:
                self._fail(
                    "lifecycle.budget",
                    f"{frame.actor} (slot {frame.slot} {self._phase_label(frame)}) ran {fg_insns} fg insns > limit {self.plan.max_callback_fg_insns}",
                    ev=ev,
                    patch=frame.actor,
                    entry=f"slot {frame.slot} {self._phase_label(frame)}",
                    expected=f"<= {self.plan.max_callback_fg_insns} fg insns",
                    actual=f"{fg_insns} fg insns",
                )
            if max_stack > self.plan.max_callback_stack_bytes:
                self._fail(
                    "stack.overrun",
                    f"{frame.actor} (slot {frame.slot} {self._phase_label(frame)}) stack {max_stack} B > limit {self.plan.max_callback_stack_bytes} B",
                    ev=ev,
                    patch=frame.actor,
                    entry=f"slot {frame.slot} {self._phase_label(frame)}",
                    expected=f"<= {self.plan.max_callback_stack_bytes} B",
                    actual=f"{max_stack} B",
                )

            # Update scratch-bus state machine when slot 0 (_sb_lifecycle) returns
            if frame.actor == "scratch-bus":
                self._update_scratch_after_lifecycle(frame, ev)
            return

        if frame.kind == "lc_cancel":
            if frame.saved_er0_6:
                r0_mask = (
                    ~0xFF00 & 0xFFFFFFFF
                )  # only R0H (bits 8..15) and CCR are scratch
                if (ev.er[0] & r0_mask) != (frame.saved_er0_6[0] & r0_mask) or tuple(
                    ev.er[1:7]
                ) != frame.saved_er0_6[1:7]:
                    self._fail(
                        "lifecycle.abi_regs",
                        "lifecycle-bus _lc_cancel clobbered preserved registers (only R0H and CCR are scratch)",
                        ev=ev,
                        patch="lifecycle-bus",
                        entry="_lc_cancel",
                        expected=str(tuple(f"0x{x:08x}" for x in frame.saved_er0_6)),
                        actual=str(tuple(f"0x{x:08x}" for x in ev.er[:7])),
                    )
            return

        if frame.kind == "sb_api":
            cur_er4_6 = (ev.er[4], ev.er[5], ev.er[6])
            if cur_er4_6 != frame.saved_er4_6:
                self._fail(
                    "scratch.abi_regs",
                    f"scratch-bus _sb_{frame.sb_api_name} clobbered callee-saved ER4..ER6",
                    ev=ev,
                    patch="scratch-bus",
                    entry=f"_sb_{frame.sb_api_name}",
                    expected=str(tuple(f"0x{x:08x}" for x in frame.saved_er4_6)),
                    actual=str(tuple(f"0x{x:08x}" for x in cur_er4_6)),
                )
            self._update_scratch_after_api(frame, ev)
            if frame.tail_from is not None and frame.tail_from.kind == "lc_subscriber":
                self._finish_lc_subscriber_return(frame.tail_from, ev)
            return

    def _finish_lc_subscriber_return(self, frame: _CallFrame, ev: Any) -> None:
        fg_insns = ev.fg_insn - frame.entry_fg_insn
        max_stack = max(0, frame.pre_call_sp - frame.min_sp)
        wrap = self._active_wrapper_frame()
        if wrap is not None:
            wrap.sub_fg_insns += fg_insns
        cur_er4_6 = (ev.er[4], ev.er[5], ev.er[6])
        if cur_er4_6 != frame.saved_er4_6:
            self._fail(
                "lifecycle.abi_regs",
                f"{frame.actor} (slot {frame.slot} {self._phase_label(frame)}) clobbered callee-saved ER4..ER6",
                ev=ev,
                patch=frame.actor,
                entry=f"slot {frame.slot} {self._phase_label(frame)}",
                expected=str(tuple(f"0x{x:08x}" for x in frame.saved_er4_6)),
                actual=str(tuple(f"0x{x:08x}" for x in cur_er4_6)),
            )
        if fg_insns > self.stats.max_callback_fg_insns:
            self.stats.max_callback_fg_insns = fg_insns
        if max_stack > self.stats.max_callback_stack_bytes:
            self.stats.max_callback_stack_bytes = max_stack
        if fg_insns > self.plan.max_callback_fg_insns:
            self._fail(
                "lifecycle.budget",
                f"{frame.actor} (slot {frame.slot} {self._phase_label(frame)}) ran {fg_insns} fg insns > limit {self.plan.max_callback_fg_insns}",
                ev=ev,
                patch=frame.actor,
                entry=f"slot {frame.slot} {self._phase_label(frame)}",
                expected=f"<= {self.plan.max_callback_fg_insns} fg insns",
                actual=f"{fg_insns} fg insns",
            )
        if max_stack > self.plan.max_callback_stack_bytes:
            self._fail(
                "stack.overrun",
                f"{frame.actor} (slot {frame.slot} {self._phase_label(frame)}) stack {max_stack} B > limit {self.plan.max_callback_stack_bytes} B",
                ev=ev,
                patch=frame.actor,
                entry=f"slot {frame.slot} {self._phase_label(frame)}",
                expected=f"<= {self.plan.max_callback_stack_bytes} B",
                actual=f"{max_stack} B",
            )
        if frame.actor == "scratch-bus":
            self._update_scratch_after_lifecycle(frame, ev)

    def _update_scratch_after_lifecycle(self, frame: _CallFrame, ev: Any) -> None:
        if "scratch-bus" not in self.plan.contracts:
            return
        lc_event = frame.lc_event
        if lc_event == 0:  # INIT
            self._sb = _ScratchLeaseState(phase=1)  # FREE
            self._revoke_all_inspections()
        elif lc_event == 1:  # TICK
            if self._sb.phase == 2:  # ACTIVE
                self._sb.ttl -= 1
                if self._sb.ttl <= 0:
                    # Timeout MUST enter CLEANUP with reason 255, NEVER auto-release!
                    self._sb.ttl = 0
                    self._sb.phase = 3
                    self._sb.reason = 255
                    self._revoke_all_inspections()
        elif lc_event == 2:  # CANCEL
            if self._sb.phase == 2:
                self._sb.phase = 3
                self._sb.reason = frame.lc_reason
                self._revoke_all_inspections()

    def _update_scratch_after_api(self, frame: _CallFrame, ev: Any) -> None:
        if "scratch-bus" not in self.plan.contracts:
            return
        api = frame.sb_api_name
        caller_frame = self._active_frame()
        caller_actor = (
            frame.sb_caller_actor
            if frame.sb_caller_actor is not None
            else (
                caller_frame.actor
                if caller_frame is not None
                and caller_frame.kind
                in ("lc_subscriber", "sub_internal", "ws_client", "ws_internal")
                else (self.plan.resolve_actor_name(frame.caller_pc) or "unknown")
            )
        )
        caller_plan = self.plan.actors.get(caller_actor)
        ret_er0 = ev.er[0]
        ret_er1 = ev.er[1]
        ret_er2 = ev.er[2]

        if api == "acquire":
            teardown_event = (
                frame.sb_lc_event
                if frame.sb_lc_event is not None
                else (caller_frame.lc_event if caller_frame is not None else None)
            )
            if teardown_event in (2, 3):
                phase_name = LIFECYCLE_EVENT_NAMES.get(
                    teardown_event, f"EVENT_{teardown_event}"
                )
                self._fail(
                    "scratch.teardown_limit",
                    f"{caller_actor} called _sb_acquire during {phase_name} teardown",
                    ev=ev,
                    patch=caller_actor,
                    entry=phase_name,
                    expected="no new lease acquisition during CANCEL/CLEANUP",
                    actual="_sb_acquire",
                )
            owner = frame.sb_arg_er0
            size = frame.sb_arg_er1
            ttl = frame.sb_arg_er2
            valid_args = (
                (1 <= owner <= 254)
                and (1 <= size <= SB_PAYLOAD_SIZE)
                and (1 <= ttl <= 65535)
            )
            should_succeed = (self._sb.phase == 1) and valid_args
            if should_succeed:
                expected_gen = self._sb.generation + 1
                expected_tok = (expected_gen << 8) | owner
                if ret_er0 != expected_tok:
                    self._fail(
                        "scratch.lease_state",
                        f"_sb_acquire returned 0x{ret_er0:x}, expected token 0x{expected_tok:x}",
                        ev=ev,
                        patch="scratch-bus",
                        entry="_sb_acquire",
                        expected=f"0x{expected_tok:x}",
                        actual=f"0x{ret_er0:x}",
                    )
                if len(frame.sb_wiped_bytes) != SB_PAYLOAD_SIZE:
                    self._fail(
                        "scratch.wipe_incomplete",
                        f"_sb_acquire wiped {len(frame.sb_wiped_bytes)}/{SB_PAYLOAD_SIZE} payload bytes before returning token 0x{ret_er0:x}",
                        ev=ev,
                        patch="scratch-bus",
                        entry="_sb_acquire",
                        expected=f"{SB_PAYLOAD_SIZE} zeroed bytes",
                        actual=f"{len(frame.sb_wiped_bytes)} bytes",
                    )
                if (
                    caller_plan is not None
                    and caller_plan.scratch_owner_id is not None
                    and owner != caller_plan.scratch_owner_id
                ):
                    self._fail(
                        "scratch.owner_mismatch",
                        f"{caller_actor} acquired with owner_id {owner} != declared owner_id {caller_plan.scratch_owner_id}",
                        ev=ev,
                        patch=caller_actor,
                        entry="_sb_acquire",
                        expected=str(caller_plan.scratch_owner_id),
                        actual=str(owner),
                    )
                if caller_plan is not None and size > caller_plan.max_scratch_bytes:
                    self._fail(
                        "scratch.bounds",
                        f"{caller_actor} acquired {size} B > declared max {caller_plan.max_scratch_bytes} B",
                        ev=ev,
                        patch=caller_actor,
                        entry="_sb_acquire",
                        expected=f"<= {caller_plan.max_scratch_bytes}",
                        actual=str(size),
                    )
                self._sb.phase = 2
                self._sb.owner = owner
                self._sb.generation = expected_gen
                self._sb.token = expected_tok
                self._sb.grant_size = size
                self._sb.ttl = ttl
                self._sb.reason = 0
                self._sb.holder_actor = caller_actor
                # Acquiring a lease does NOT grant payload access without inspect()!
                self._revoke_all_inspections()
            else:
                if ret_er0 != 0:
                    self._fail(
                        "scratch.lease_state",
                        f"_sb_acquire succeeded (0x{ret_er0:x}) when phase={self._sb.phase} owner={owner} size={size} ttl={ttl}",
                        ev=ev,
                        patch="scratch-bus",
                        entry="_sb_acquire",
                        expected="0 (denied)",
                        actual=f"0x{ret_er0:x}",
                    )
            return

        if api == "inspect":
            token = frame.sb_arg_er0
            should_succeed = (token == self._sb.token) and (self._sb.phase in (2, 3))
            if should_succeed:
                if (
                    ret_er0 != self._sb.phase
                    or ret_er1 != SB_PAYLOAD_START
                    or ret_er2 != self._sb.reason
                ):
                    self._fail(
                        "scratch.lease_state",
                        f"_sb_inspect returned (phase={ret_er0}, ptr=0x{ret_er1:06x}, reason={ret_er2}), "
                        f"expected (phase={self._sb.phase}, ptr=0x{SB_PAYLOAD_START:06x}, reason={self._sb.reason})",
                        ev=ev,
                        patch="scratch-bus",
                        entry="_sb_inspect",
                        expected=f"({self._sb.phase}, 0x{SB_PAYLOAD_START:06x}, {self._sb.reason})",
                        actual=f"({ret_er0}, 0x{ret_er1:06x}, {ret_er2})",
                    )
                # Only the lease holder within its declared max_scratch_bytes may access payload!
                if (
                    self._sb.holder_actor is not None
                    and caller_actor != self._sb.holder_actor
                ):
                    self._fail(
                        "scratch.owner_mismatch",
                        f"{caller_actor} inspected lease token 0x{token:x} owned by {self._sb.holder_actor}",
                        ev=ev,
                        patch=caller_actor,
                        entry="_sb_inspect",
                        expected=self._sb.holder_actor,
                        actual=caller_actor,
                    )
                if (
                    caller_plan is not None
                    and self._sb.grant_size > caller_plan.max_scratch_bytes
                ):
                    self._fail(
                        "scratch.bounds",
                        f"{caller_actor} inspected {self._sb.grant_size} B lease > declared max {caller_plan.max_scratch_bytes} B",
                        ev=ev,
                        patch=caller_actor,
                        entry="_sb_inspect",
                        expected=f"<= {caller_plan.max_scratch_bytes}",
                        actual=str(self._sb.grant_size),
                    )
                # Grant scratch payload access strictly to THIS active callback frame!
                if (
                    caller_frame is not None
                    and caller_frame.actor == caller_actor
                    and caller_frame.kind
                    in ("lc_subscriber", "sub_internal", "ws_client", "ws_internal")
                ):
                    caller_frame.inspected_token = token
                    caller_frame.inspected_phase = self._sb.phase
                    caller_frame.inspected_size = self._sb.grant_size
                    caller_frame.inspected_generation = self._sb.generation
                    caller_frame.inspected_owner = self._sb.owner
            else:
                if ret_er0 != 0 or ret_er1 != 0 or ret_er2 != 0:
                    self._fail(
                        "scratch.lease_state",
                        f"_sb_inspect succeeded on invalid/stale token 0x{token:x} (active token 0x{self._sb.token:x}, phase={self._sb.phase})",
                        ev=ev,
                        patch="scratch-bus",
                        entry="_sb_inspect",
                        expected="(0, 0, 0)",
                        actual=f"({ret_er0}, 0x{ret_er1:06x}, {ret_er2})",
                    )
            return

        if api == "finish":
            token = frame.sb_arg_er0
            reason = frame.sb_arg_er1 & 0xFF
            should_succeed = (token == self._sb.token) and (self._sb.phase == 2)
            if should_succeed:
                if ret_er0 != 1:
                    self._fail(
                        "scratch.lease_state",
                        f"_sb_finish returned {ret_er0}, expected 1",
                        ev=ev,
                        patch="scratch-bus",
                        entry="_sb_finish",
                        expected="1",
                        actual=str(ret_er0),
                    )
                if (
                    self._sb.holder_actor is not None
                    and caller_actor != self._sb.holder_actor
                ):
                    self._fail(
                        "scratch.owner_mismatch",
                        f"{caller_actor} called _sb_finish on lease token 0x{token:x} owned by {self._sb.holder_actor}",
                        ev=ev,
                        patch=caller_actor,
                        entry="_sb_finish",
                        expected=self._sb.holder_actor,
                        actual=caller_actor,
                    )
                self._sb.phase = 3
                self._sb.reason = reason
                # Phase change IMMEDIATELY revokes payload access!
                self._revoke_all_inspections()
            else:
                if ret_er0 != 0:
                    self._fail(
                        "scratch.lease_state",
                        f"_sb_finish succeeded on invalid token/phase (tok=0x{token:x}, phase={self._sb.phase})",
                        ev=ev,
                        patch="scratch-bus",
                        entry="_sb_finish",
                        expected="0",
                        actual=str(ret_er0),
                    )
            return

        if api == "confirm":
            token = frame.sb_arg_er0
            should_succeed = (token == self._sb.token) and (self._sb.phase == 3)
            if should_succeed:
                if ret_er0 != 1:
                    self._fail(
                        "scratch.lease_state",
                        f"_sb_confirm returned {ret_er0}, expected 1",
                        ev=ev,
                        patch="scratch-bus",
                        entry="_sb_confirm",
                        expected="1",
                        actual=str(ret_er0),
                    )
                if (
                    self._sb.holder_actor is not None
                    and caller_actor != self._sb.holder_actor
                ):
                    self._fail(
                        "scratch.owner_mismatch",
                        f"{caller_actor} called _sb_confirm on lease token 0x{token:x} owned by {self._sb.holder_actor}",
                        ev=ev,
                        patch=caller_actor,
                        entry="_sb_confirm",
                        expected=self._sb.holder_actor,
                        actual=caller_actor,
                    )
                self._sb.phase = 1  # FREE (generation preserved!)
                self._sb.holder_actor = None
                self._sb.grant_size = 0
                # Confirmation IMMEDIATELY revokes payload access!
                self._revoke_all_inspections()
            else:
                if ret_er0 != 0:
                    self._fail(
                        "scratch.lease_state",
                        f"_sb_confirm succeeded on invalid token/phase (tok=0x{token:x}, phase={self._sb.phase})",
                        ev=ev,
                        patch="scratch-bus",
                        entry="_sb_confirm",
                        expected="0",
                        actual=str(ret_er0),
                    )

    def _check_scratch_payload_access(self, ev: Any, *, is_write: bool) -> None:
        addr = ev.addr
        width = ev.width
        end = addr + width
        kind_str = f"{'write' if is_write else 'read'}{width * 8}"

        # 1) Provider (scratch-bus) wiping 96 bytes during acquire
        if self._is_scratch_pc(ev.pc):
            if is_write and ev.irq_depth == 0:
                top = self._active_frame()
                if (
                    top is not None
                    and top.kind == "sb_api"
                    and top.sb_api_name == "acquire"
                    and ev.value == 0
                ):
                    lo_off = max(0, addr - SB_PAYLOAD_START)
                    hi_off = min(SB_PAYLOAD_SIZE, end - SB_PAYLOAD_START)
                    for off in range(lo_off, hi_off):
                        top.sb_wiped_bytes.add(off)
                return
            if not is_write:
                return

        # 2) Stock main_ram_clear zeroing RAM at cold boot
        if is_write and self._matches_mem_exception(
            actor=self.plan.resolve_actor_name(ev.pc) or "unknown",
            phase="GLOBAL",
            kind="data_write",
            addr=addr,
            width=width,
            value=ev.value,
        ):
            return

        # 3) Must have an active foreground frame (not IRQ-suspended!) with current-callback inspect!
        active = self._active_frame()
        pc_actor_name = self.plan.resolve_actor_name(ev.pc)
        actor_name = (
            pc_actor_name or (active.actor if active is not None else None) or "unknown"
        )
        grant_frame = self._active_inspection_frame(actor_name)
        entry_label = (
            f"{actor_name} slot {active.slot} {self._phase_label(active)}"
            if active is not None
            and active.actor == actor_name
            and active.slot is not None
            else actor_name
        )

        if ev.irq_depth > 0:
            self._fail(
                "scratch.revoked",
                f"{entry_label}: {kind_str} at payload+{addr - SB_PAYLOAD_START} while suspended in IRQ (irq_depth={ev.irq_depth})",
                ev=ev,
                patch=actor_name,
                entry=entry_label,
                addr=addr,
                width=width,
                access_kind=ev.kind,
                expected="no scratch access during IRQ",
                actual=f"irq_depth={ev.irq_depth}",
            )

        if grant_frame is None or grant_frame.inspected_token is None:
            rule = (
                "scratch.revoked"
                if (self._sb.phase in (1, 3) or self._sb.holder_actor != actor_name)
                else "scratch.inspect_required"
            )
            self._fail(
                rule,
                f"{entry_label}: {kind_str} at payload+{addr - SB_PAYLOAD_START} without active inspect in this callback",
                ev=ev,
                patch=actor_name,
                entry=entry_label,
                addr=addr,
                width=width,
                access_kind=ev.kind,
                expected="active inspect(token) in current callback",
                actual=f"phase={self._sb.phase}, holder={self._sb.holder_actor}",
            )

        if grant_frame.inspected_token != self._sb.token or self._sb.phase not in (
            2,
            3,
        ):
            self._fail(
                "scratch.revoked",
                f"{entry_label}: {kind_str} at payload+{addr - SB_PAYLOAD_START} using stale/revoked lease",
                ev=ev,
                patch=actor_name,
                entry=entry_label,
                addr=addr,
                width=width,
                access_kind=ev.kind,
                expected=f"active token 0x{self._sb.token:x}",
                actual=f"inspected 0x{grant_frame.inspected_token:x}, phase={self._sb.phase}",
            )

        # In CLEANUP teardown, restrict writes to zero-clearing (or explicitly named
        # recovery bookkeeping exceptions) within granted bounds (no new work).
        if (
            is_write
            and grant_frame.inspected_phase == 3
            and ev.value != 0
            and not self._matches_mem_exception(
                actor=actor_name,
                phase="CLEANUP",
                kind="data_write",
                addr=addr,
                width=width,
                value=ev.value,
            )
        ):
            self._fail(
                "scratch.teardown_limit",
                f"{entry_label}, non-zero {kind_str} (0x{ev.value:x}) at payload+{addr - SB_PAYLOAD_START} during CLEANUP teardown",
                ev=ev,
                patch=actor_name,
                entry=entry_label,
                addr=addr,
                width=width,
                access_kind=ev.kind,
                expected="read or zero-clear teardown only during CLEANUP",
                actual=f"0x{ev.value:x}",
            )

        grant_end = SB_PAYLOAD_START + grant_frame.inspected_size
        if addr < SB_PAYLOAD_START or end > grant_end:
            self._fail(
                "scratch.bounds",
                f"{entry_label}, {kind_str} at payload+{addr - SB_PAYLOAD_START}; "
                f"allowed [0,{grant_frame.inspected_size}), owner {grant_frame.inspected_owner} generation {grant_frame.inspected_generation}",
                ev=ev,
                patch=actor_name,
                entry=entry_label,
                addr=addr,
                width=width,
                access_kind=ev.kind,
                expected=f"[0,{grant_frame.inspected_size})",
                actual=f"[{addr - SB_PAYLOAD_START},{end - SB_PAYLOAD_START})",
            )

    def _handle_data_read(self, ev: Any) -> None:
        addr = ev.addr
        width = ev.width
        end = addr + width

        # Record dial_motion_flags bit 0 when read by lifecycle-bus
        if (
            addr <= DIAL_MOTION_FLAGS < end
            and self._is_lifecycle_pc(ev.pc)
            and self._active_wrapper_frame() is not None
        ):
            self._lc_pass_pulse_seen = bool(ev.value & 0x01)
            return

        # Check protected scratch payload reads
        if (
            "scratch-bus" in self.plan.contracts
            and end > SB_PAYLOAD_START
            and addr < SB_PAYLOAD_END
        ):
            self._check_scratch_payload_access(ev, is_write=False)

    def _handle_data_write(self, ev: Any) -> None:
        addr = ev.addr
        width = ev.width
        end = addr + width
        pc_actor_name = self.plan.resolve_actor_name(ev.pc) or "unknown"

        # 1) Stock main_ram_clear zeroing lifecycle/scratch RAM starts a fresh RAM-clear epoch.
        if (
            MAIN_RAM_CLEAR_START <= ev.pc < MAIN_RAM_CLEAR_END
            and ev.value == 0
            and addr >= LC_RAM_START
            and end <= SB_PAYLOAD_END
        ):
            if addr <= LC_RAM_START < end and self._lc_init_completed_in_epoch:
                self._reset_boot_local_state(clear_ram_epoch=True)
            return

        # 2) Global destination protection on lifecycle-bus RAM (0xFF9090..0xFF9092)
        if (
            "lifecycle-bus" in self.plan.contracts
            and end > LC_RAM_START
            and addr < LC_RAM_END
        ):
            if not self._is_lifecycle_pc(ev.pc):
                self._fail(
                    "mem.undeclared_write",
                    f"{pc_actor_name} wrote protected lifecycle-bus RAM 0x{addr:06x} (width={width})",
                    ev=ev,
                    patch=pc_actor_name,
                    addr=addr,
                    width=width,
                    access_kind="data_write",
                    expected="lifecycle-bus only",
                    actual=pc_actor_name,
                )
            if addr == LC_RAM_START and ev.value == 1:
                if self._lc_init_completed_in_epoch:
                    self._fail(
                        "lifecycle.init_once_per_epoch",
                        f"lifecycle-bus re-wrote lc_initialized=1 in RAM-clear epoch {self._ram_clear_epoch}",
                        ev=ev,
                        patch="lifecycle-bus",
                        addr=addr,
                        width=width,
                        access_kind="data_write",
                    )
                self._lc_init_written_in_epoch = True
                if not self._lc_init_started_this_pass:
                    self._lc_init_started_this_pass = True
                    self.stats.lifecycle_inits += 1
            return

        # 3) Global destination protection on scratch-bus header (0xFF9094..0xFF909C)
        if (
            "scratch-bus" in self.plan.contracts
            and end > SB_HEADER_START
            and addr < SB_HEADER_END
        ):
            if not self._is_scratch_pc(ev.pc):
                self._fail(
                    "scratch.header_owner",
                    f"{pc_actor_name} wrote scratch-bus header 0x{addr:06x} (width={width})",
                    ev=ev,
                    patch=pc_actor_name,
                    addr=addr,
                    width=width,
                    access_kind="data_write",
                    expected="scratch-bus only",
                    actual=pc_actor_name,
                )
            return

        # 4) Global destination protection on scratch-bus payload (0xFF909C..0xFF90FC)
        if end > SB_PAYLOAD_START and addr < SB_PAYLOAD_END:
            if "scratch-bus" in self.plan.contracts:
                self._check_scratch_payload_access(ev, is_write=True)
                return
            if self._sb_actor is not None:
                return

        # 5) Scoped origin-write enforcement for opted-in providers and active lifecycle callbacks
        origin_actor = self.plan.resolve_actor(ev.pc)
        if origin_actor is None:
            return

        # Non-provider multi-hook patches (e.g. function-pages _fp_frame, swr-plot _plot_tool)
        # are only general origin-write checked inside lifecycle callbacks; scratch header &
        # payload rules are already enforced globally above.
        active = self._active_frame()
        if not origin_actor.is_provider:
            if (
                active is None
                or active.actor != origin_actor.name
                or active.kind not in ("lc_subscriber", "sub_internal")
            ):
                return

        # 5a) Allow writes strictly within the active stack frame [sp, pre_call_sp)
        if active is not None and ev.sp >= MAIN_STACK_LO:
            if ev.sp <= addr and end <= active.pre_call_sp:
                stack_used = active.pre_call_sp - ev.sp
                limit = (
                    self.plan.max_wrapper_stack_bytes
                    if active.kind == "lc_wrapper"
                    else self.plan.max_callback_stack_bytes
                )
                if stack_used > limit:
                    self._fail(
                        "stack.overrun",
                        f"{origin_actor.name} stack write at 0x{addr:06x} uses {stack_used} B > limit {limit} B",
                        ev=ev,
                        patch=origin_actor.name,
                        entry=self._phase_label(active),
                        addr=addr,
                        width=width,
                        access_kind="data_write",
                        expected=f"<= {limit} B",
                        actual=f"{stack_used} B",
                    )
                return

        # 5b) Allow writes to actor's own declared RAM allocations
        if origin_actor.owns_ram(addr, width):
            return

        # 5c) Allow explicit named exceptions
        phase_name = self._phase_label(active)
        if self._matches_mem_exception(
            actor=origin_actor.name,
            phase=phase_name,
            kind="data_write",
            addr=addr,
            width=width,
            value=ev.value,
        ):
            return

        # 5d) Distinguish unauthorized I/O writes from general undeclared RAM writes
        if end > MAIN_IO_START and addr < MAIN_IO_END:
            self._fail(
                "io.unauthorized",
                f"{origin_actor.name} ({phase_name}) wrote unauthorized I/O 0x{addr:06x} (width={width}, val=0x{ev.value:x})",
                ev=ev,
                patch=origin_actor.name,
                entry=phase_name,
                addr=addr,
                width=width,
                access_kind="data_write",
                expected="declared RAM or named I/O exception",
                actual=f"I/O 0x{addr:06x}",
            )

        self._fail(
            "mem.undeclared_write",
            f"{origin_actor.name} ({phase_name}) wrote undeclared address 0x{addr:06x} (width={width}, val=0x{ev.value:x})",
            ev=ev,
            patch=origin_actor.name,
            entry=phase_name,
            addr=addr,
            width=width,
            access_kind="data_write",
            expected=str(
                tuple(f"0x{lo:06x}..0x{hi:06x}" for lo, hi in origin_actor.ram_ranges)
            ),
            actual=f"0x{addr:06x}..0x{end:06x}",
        )

    def has_active_frames(self) -> bool:
        """Return True if any watched invocation frame is currently on the stack."""
        return bool(self._frames)

    def finalize(self) -> ContractStats:
        """Verify end-of-run completeness invariants (idempotent)."""
        if self._finalized:
            return self.stats
        self._finalized = True

        if self._frames:
            top = self._frames[-1]
            self._fail(
                "exec.incomplete_run",
                f"run ended with {len(self._frames)} unreturned frame(s) (top: {top.actor} {self._phase_label(top)})",
                patch=top.actor,
                entry=self._phase_label(top),
                expected="0 active frames",
                actual=f"{len(self._frames)} active frames",
            )
        if self.plan.require_lifecycle_hit and self.stats.lifecycle_passes == 0:
            self._fail(
                "contract.missing_hit",
                "lifecycle-bus contract asserted, but _lc_scheduler never executed",
                patch="lifecycle-bus",
                expected=">= 1 lifecycle pass",
                actual="0",
            )
        if self.plan.require_lifecycle_hit and self.stats.lifecycle_inits == 0:
            self._fail(
                "contract.missing_hit",
                "lifecycle-bus contract asserted, but INIT was never dispatched",
                patch="lifecycle-bus",
                expected=">= 1 INIT dispatch",
                actual="0",
            )
        return self.stats


def verify_radiosim_observer_support(radiosim_mod: Any) -> None:
    """Fail closed if the configured ft-891-firmware-study lacks native observer ABI v1."""
    sim_cls = getattr(radiosim_mod, "RadioSim", None)
    if (
        sim_cls is None
        or not hasattr(sim_cls, "enable_observer")
        or not hasattr(sim_cls, "drain_observer_events")
        or not hasattr(sim_cls, "observer_status")
    ):
        raise ContractFailure(
            "observer.unsupported",
            "RadioSim in --study-dir lacks native observer support (enable_observer / drain_observer_events); pull latest rwjblue/ft-891-firmware-study",
        )
    abi = getattr(radiosim_mod, "OBS_ABI_VERSION", None)
    if abi != OBSERVER_ABI_VERSION:
        raise ContractFailure(
            "observer.unsupported",
            f"unsupported RadioSim observer ABI version {abi!r} (expected {OBSERVER_ABI_VERSION})",
            expected=str(OBSERVER_ABI_VERSION),
            actual=str(abi),
        )


def create_observed_sim(
    radiosim_mod: Any,
    main_image: bytes,
    panel_image: bytes,
    plan: ComposedContractPlan,
    monitor: AcceptanceContractMonitor,
    *,
    max_events: int = DEFAULT_MAX_EVENTS,
    step_chunk_ms: int = DEFAULT_STEP_CHUNK_MS,
) -> Any:
    """Create a cold-boot RadioSim subclass with native observation enabled before execution."""
    verify_radiosim_observer_support(radiosim_mod)
    base_cls = radiosim_mod.RadioSim
    obs_err_cls = radiosim_mod.SimObserverError

    class _ObservedRadioSim(base_cls):  # type: ignore[misc,valid-type]
        def __init__(self) -> None:
            self._contract_monitor = monitor
            self._contract_observing = False
            self._contract_chunk_ms = step_chunk_ms
            super().__init__(main_image, panel_image)
            rules = plan.build_observer_rules(radiosim_mod)
            self.enable_observer(rules, max_events=max_events, observe_fram=True)
            self._contract_observing = True

        def _drain_and_check(self) -> None:
            if not self._contract_observing:
                return
            events = self.drain_observer_events()
            if events:
                self._contract_monitor.feed_all(events)

        def _quiesce_active_invocations(self, *, max_ms: int = 20) -> None:
            """Advance briefly (<= max_ms) so a step ending mid-wrapper reaches a clean return."""
            self._drain_and_check()
            elapsed = 0
            while (
                self._contract_observing
                and self._contract_monitor.has_active_frames()
                and elapsed < max_ms
            ):
                self.step_ms(1)
                elapsed += 1

        def step_ms(self, ms: int) -> None:
            if ms <= 0:
                return
            if not self._contract_observing:
                super().step_ms(ms)
                return
            remaining = int(ms)
            while remaining > 0:
                chunk = min(remaining, self._contract_chunk_ms)
                try:
                    super().step_ms(chunk)
                except obs_err_cls as exc:
                    self._drain_and_check()
                    st = self.observer_status()
                    raise ContractFailure(
                        "observer.overflow",
                        f"native observer overflow during step_ms({chunk}): "
                        f"dropped={st.dropped}, capacity={st.capacity}, matched={st.total_matched} ({exc})",
                        scenario=plan.scenario,
                        expected="0 dropped events",
                        actual=f"{st.dropped} dropped",
                    ) from exc
                self._drain_and_check()
                remaining -= chunk

        def reset(self) -> None:
            self._drain_and_check()
            super().reset()

        def power_cycle(self, *, seed_power_on: bool = True) -> None:
            self._drain_and_check()
            super().power_cycle(seed_power_on=seed_power_on)

        def restore(self, snapshot: bytes) -> None:
            if self._contract_observing:
                raise ContractFailure(
                    "observer.restore_rejected",
                    "observed contract sessions reject restore(); run from cold boot or use "
                    "restore_baseline() only for post-observation baseline parity checks",
                    scenario=plan.scenario,
                )
            super().restore(snapshot)

        def finish_observation_and_restore_baseline(self, snapshot: bytes) -> None:
            """Finalize observed patched execution, then switch to an unobserved baseline snapshot."""
            if self._contract_observing:
                self._quiesce_active_invocations()
                self._contract_monitor.finalize()
                self.disable_observer()
                self._contract_observing = False
            super().restore(snapshot)

        def finalize_contracts(self) -> ContractStats:
            if self._contract_observing:
                self._quiesce_active_invocations()
                return self._contract_monitor.finalize()
            return self._contract_monitor.stats

    return _ObservedRadioSim()

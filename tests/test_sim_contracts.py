"""Offline unit tests for host-side H8SX patch contract verification (`tools/sim_contracts.py`)."""

from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path

from tools.sim_contracts import (
    BORROWER_CODE_ADDR,
    BORROWER_OWNER,
    BORROWER_RAM_END,
    BORROWER_RAM_START,
    BORROWER_SLOT,
    HOOK_ADDR,
    HOOK_CONT_ADDR,
    INITIAL_SP,
    LC_CANCEL_ENTRY,
    POST_STOCK_CCR,
    POST_STOCK_ER,
    SB_ACQUIRE_ENTRY,
    SB_CONFIRM_ENTRY,
    SB_HEADER_END,
    SB_HEADER_START,
    SB_INSPECT_ENTRY,
    SB_PAYLOAD_END,
    SB_PAYLOAD_START,
    SCHED_STUB_ADDR,
    STACK_FLOOR,
    ContractFailure,
    LinkedRegion,
    build_synthetic_elf,
    check_region_collisions,
    parse_event_stream,
    probe_observer_support,
    verify_elf_matches_sidecar,
    verify_lifecycle_scratch_contract,
)


def _synthetic_sidecar() -> dict:
    lc_sched = 0x048230
    sb_cb = 0x048410
    tb_cb = BORROWER_CODE_ADDR
    return {
        "schema_version": 1,
        "observer_protocol_version": 1,
        "board": "main",
        "release": "01-10",
        "scenario": "unit-test",
        "patches": ["lifecycle-bus", "scratch-bus", "test-borrower"],
        "dependencies": {
            "lifecycle-bus": [],
            "scratch-bus": ["lifecycle-bus"],
            "test-borrower": ["lifecycle-bus", "scratch-bus"],
        },
        "abis": {"lifecycle-bus": 1, "scratch-bus": 1},
        "inputs_sha256": {},
        "regions": [
            {
                "patch": "harness",
                "kind": "stub",
                "address": 0x001000,
                "size": 0x200,
                "sha256": "0" * 64,
                "text_end": 0x001200,
            },
            {
                "patch": "harness",
                "kind": "stub",
                "address": HOOK_CONT_ADDR,
                "size": 2,
                "sha256": "0" * 64,
                "text_end": HOOK_CONT_ADDR + 2,
            },
            {
                "patch": "harness",
                "kind": "stub",
                "address": SCHED_STUB_ADDR,
                "size": 0x40,
                "sha256": "0" * 64,
                "text_end": SCHED_STUB_ADDR + 0x40,
            },
            {
                "patch": "lifecycle-bus",
                "kind": "hook",
                "address": HOOK_ADDR,
                "size": 4,
                "sha256": "0" * 64,
                "text_end": HOOK_ADDR + 4,
            },
        ],
        "allocations": {
            "lifecycle-bus": {"ram": [[0xFF9090, 0xFF9092]], "slots": [], "fram": []},
            "scratch-bus": {
                "ram": [[SB_HEADER_START, SB_PAYLOAD_END]],
                "slots": [],
                "fram": [],
            },
            "test-borrower": {
                "ram": [[BORROWER_RAM_START, BORROWER_RAM_END]],
                "slots": [],
                "fram": [],
            },
        },
        "bindings": {
            "hook_site": HOOK_ADDR,
            "hook_continuation": HOOK_CONT_ADDR,
            "scheduler_stub": SCHED_STUB_ADDR,
            "lifecycle_cancel": LC_CANCEL_ENTRY,
            "lifecycle_slots": {
                "0": {
                    "patch": "scratch-bus",
                    "symbol": "_sb_lifecycle",
                    "entry": sb_cb,
                    "ptr_addr": 0x048200,
                },
                "1": {
                    "patch": "test-borrower",
                    "symbol": "_tb_lifecycle",
                    "entry": tb_cb,
                    "ptr_addr": 0x048204,
                },
            },
            "scratch_api": {
                "acquire": SB_ACQUIRE_ENTRY,
                "inspect": SB_INSPECT_ENTRY,
                "finish": 0x048408,
                "confirm": SB_CONFIRM_ENTRY,
                "header_ram": [SB_HEADER_START, SB_HEADER_END],
                "payload_ram": [SB_PAYLOAD_START, SB_PAYLOAD_END],
            },
        },
        "workspace_clients": {
            "test-borrower": {
                "lifecycle_slot": BORROWER_SLOT,
                "owner": BORROWER_OWNER,
                "max_size": 4,
            }
        },
        "executable_entries": {
            "lifecycle-bus": {
                "code_spans": [[0x048220, 0x0482BE], [HOOK_ADDR, HOOK_ADDR + 4]],
                "rodata_spans": [],
                "insn_addrs": [
                    HOOK_ADDR,
                    LC_CANCEL_ENTRY,
                    lc_sched,
                    0x048234,
                    0x048240,
                    0x0482B0,
                    0x0482B2,
                ],
            },
            "scratch-bus": {
                "code_spans": [[0x048400, 0x048542]],
                "rodata_spans": [],
                "insn_addrs": [
                    SB_ACQUIRE_ENTRY,
                    SB_INSPECT_ENTRY,
                    SB_CONFIRM_ENTRY,
                    sb_cb,
                    0x048420,
                ],
            },
            "test-borrower": {
                "code_spans": [[tb_cb, tb_cb + 0x100]],
                "rodata_spans": [],
                "insn_addrs": [tb_cb, tb_cb + 0x10, tb_cb + 0x20, tb_cb + 0x30],
            },
        },
        "symbols": {
            "lifecycle-bus": {"_lc_cancel": LC_CANCEL_ENTRY, "_lc_scheduler": lc_sched},
            "scratch-bus": {"_sb_lifecycle": sb_cb},
            "test-borrower": {"_tb_lifecycle": tb_cb},
        },
        "limits": {
            "max_callback_insns": 256,
            "max_callback_stack_bytes": 64,
            "max_run_insns": 4096,
            "initial_sp": INITIAL_SP,
            "stack_floor": STACK_FLOOR,
        },
        "expected_passes": [
            {
                "pass": 1,
                "slow_pulse": False,
                "callbacks": [
                    {"slot": 0, "patch": "scratch-bus", "event": "INIT", "reason": 0},
                    {"slot": 1, "patch": "test-borrower", "event": "INIT", "reason": 0},
                ],
            }
        ],
    }


def _call(seq, insn, pc, to_pc, ret_pc, sp, er=None, ccr=0x80):
    regs = list(er) if er is not None else [0] * 8
    regs[7] = sp
    return {
        "type": "event",
        "board": "main",
        "seq": seq,
        "insn": insn,
        "pc": pc,
        "kind": "call",
        "to_pc": to_pc,
        "ret_pc": ret_pc,
        "er": regs,
        "sp": sp,
        "ccr": ccr,
        "exr": 7,
        "delay_slot": False,
    }


def _ret(seq, insn, pc, to_pc, sp, er=None, ccr=0x80):
    regs = list(er) if er is not None else [0] * 8
    regs[7] = sp
    return {
        "type": "event",
        "board": "main",
        "seq": seq,
        "insn": insn,
        "pc": pc,
        "kind": "return",
        "to_pc": to_pc,
        "er": regs,
        "sp": sp,
        "ccr": ccr,
        "exr": 7,
        "delay_slot": False,
    }


def _mem(seq, insn, pc, kind, addr, width, value):
    return {
        "type": "event",
        "board": "main",
        "seq": seq,
        "insn": insn,
        "pc": pc,
        "kind": kind,
        "addr": addr,
        "width": width,
        "value": value,
        "delay_slot": False,
    }


def _single_pass_init_events() -> list[dict]:
    lc_sched = 0x048230
    sb_cb = 0x048410
    tb_cb = BORROWER_CODE_ADDR
    post_er = [*POST_STOCK_ER, INITIAL_SP - 8]
    saved_cb_er = [0, 0, 0, 0, 0x4444, 0x5555, 0x6666, INITIAL_SP - 40]
    return [
        _call(0, 1, 0x001010, HOOK_ADDR, 0x001014, INITIAL_SP - 4),
        _call(1, 2, HOOK_ADDR, lc_sched, HOOK_CONT_ADDR, INITIAL_SP - 8),
        _call(2, 3, lc_sched, SCHED_STUB_ADDR, 0x048234, INITIAL_SP - 12),
        _ret(
            3,
            10,
            SCHED_STUB_ADDR + 4,
            0x048234,
            INITIAL_SP - 8,
            er=post_er,
            ccr=POST_STOCK_CCR,
        ),
        _call(4, 20, 0x0482B0, sb_cb, 0x0482B2, INITIAL_SP - 40, er=saved_cb_er),
        _ret(5, 25, 0x048420, 0x0482B2, INITIAL_SP - 36, er=saved_cb_er),
        _call(6, 30, 0x0482B0, tb_cb, 0x0482B2, INITIAL_SP - 40, er=saved_cb_er),
        _ret(7, 35, tb_cb + 0x10, 0x0482B2, INITIAL_SP - 36, er=saved_cb_er),
        _ret(
            8,
            45,
            0x048240,
            HOOK_CONT_ADDR,
            INITIAL_SP - 4,
            er=post_er,
            ccr=POST_STOCK_CCR,
        ),
        _ret(9, 46, HOOK_CONT_ADDR, 0x001014, INITIAL_SP),
    ]


class SimContractsUnitTests(unittest.TestCase):
    def test_synthetic_passing_stream(self) -> None:
        sidecar = _synthetic_sidecar()
        events = _single_pass_init_events()
        summary = {"insns": 50, "events_emitted": len(events)}
        metrics = verify_lifecycle_scratch_contract(sidecar, events, summary)
        self.assertEqual(metrics["total_insns"], 50)
        self.assertEqual(metrics["max_callback_insns"], 5)
        self.assertEqual(metrics["max_callback_stack_bytes"], 4)

    def test_rejects_unsupported_schema_and_abi(self) -> None:
        events = _single_pass_init_events()
        summary = {"insns": 50, "events_emitted": len(events)}

        bad_schema = _synthetic_sidecar()
        bad_schema["schema_version"] = 99
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(bad_schema, events, summary)
        self.assertEqual(ctx.exception.rule, "contract.schema")

        bad_abi = _synthetic_sidecar()
        bad_abi["abis"]["lifecycle-bus"] = 2
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(bad_abi, events, summary)
        self.assertEqual(ctx.exception.rule, "contract.schema")

    def test_rejects_unknown_attribution_and_unmatched_return(self) -> None:
        sidecar = _synthetic_sidecar()
        events = _single_pass_init_events()
        summary = {"insns": 50, "events_emitted": len(events)}

        # Unknown PC writing to RAM
        bad_attr = [
            *events[:5],
            _mem(99, 22, 0x039990, "data_write", 0xFF9090, 1, 1),
            *events[5:],
        ]
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(sidecar, bad_attr, summary)
        self.assertEqual(ctx.exception.rule, "contract.unknown_attribution")

        # Unmatched return target (valid instruction boundary, wrong return PC)
        bad_ret = list(events)
        bad_ret[5] = _ret(5, 25, 0x048420, 0x048240, INITIAL_SP - 36)
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(sidecar, bad_ret, summary)
        self.assertEqual(ctx.exception.rule, "contract.unmatched_return")

        # Return target inside patch code span but not on a decoded instruction boundary
        bad_boundary = list(events)
        bad_boundary[5] = _ret(5, 25, 0x048420, 0x048241, INITIAL_SP - 36)
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(sidecar, bad_boundary, summary)
        self.assertEqual(ctx.exception.rule, "exec.boundary")

        # Jump from borrower into its own non-executable rodata and back must fail
        rodata_addr = BORROWER_CODE_ADDR + 0x100
        sidecar_with_rodata = _synthetic_sidecar()
        sidecar_with_rodata["executable_entries"]["test-borrower"]["rodata_spans"] = [
            [rodata_addr, rodata_addr + 16]
        ]
        rodata_jump = [
            *events[:7],
            {
                "type": "event",
                "board": "main",
                "seq": 90,
                "insn": 32,
                "pc": BORROWER_CODE_ADDR + 0x10,
                "kind": "jump",
                "to_pc": rodata_addr,
                "er": [0] * 7 + [INITIAL_SP - 40],
                "sp": INITIAL_SP - 40,
                "ccr": 0x80,
                "exr": 7,
                "delay_slot": False,
            },
            {
                "type": "event",
                "board": "main",
                "seq": 91,
                "insn": 33,
                "pc": rodata_addr,
                "kind": "jump",
                "to_pc": BORROWER_CODE_ADDR + 0x10,
                "er": [0] * 7 + [INITIAL_SP - 40],
                "sp": INITIAL_SP - 40,
                "ccr": 0x80,
                "exr": 7,
                "delay_slot": False,
            },
            *events[7:],
        ]
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(sidecar_with_rodata, rodata_jump, summary)
        self.assertEqual(ctx.exception.rule, "exec.boundary")

    def test_rejects_callee_saved_clobber_and_wrapper_restore(self) -> None:
        sidecar = _synthetic_sidecar()
        events = _single_pass_init_events()
        summary = {"insns": 50, "events_emitted": len(events)}

        # Clobber ER5 in slot 1 callback
        bad_cb = list(events)
        clobbered_er = list(bad_cb[7]["er"])
        clobbered_er[5] = 0xDEADBEEF
        bad_cb[7] = dict(bad_cb[7], er=clobbered_er)
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(sidecar, bad_cb, summary)
        self.assertEqual(ctx.exception.rule, "abi.callee_saved")

        # Corrupt post-stock CCR in wrapper return
        bad_ccr = list(events)
        bad_ccr[8] = dict(bad_ccr[8], ccr=POST_STOCK_CCR ^ 1)
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(sidecar, bad_ccr, summary)
        self.assertEqual(ctx.exception.rule, "lifecycle.restore_ccr")

    def test_rejects_budget_overruns_and_scratch_header_write(self) -> None:
        sidecar = _synthetic_sidecar()
        events = _single_pass_init_events()
        summary = {"insns": 50, "events_emitted": len(events)}

        # Exceed 256 insn callback budget
        slow = list(events)
        slow[7] = dict(slow[7], insn=slow[6]["insn"] + 300)
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(sidecar, slow, summary)
        self.assertEqual(ctx.exception.rule, "budget.callback_insns")

        # Borrower writes scratch header
        hdr_write = [
            *events[:7],
            _mem(
                99, 32, BORROWER_CODE_ADDR + 0x10, "data_write", SB_HEADER_START, 1, 9
            ),
            *events[7:],
        ]
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(sidecar, hdr_write, summary)
        self.assertEqual(ctx.exception.rule, "scratch.header")

        # Borrower writes above its own callback entry_sp (stack smashing)
        smash = [
            *events[:7],
            _mem(
                99,
                32,
                BORROWER_CODE_ADDR + 0x10,
                "data_write",
                events[6]["sp"],
                4,
                0x11223344,
            ),
            *events[7:],
        ]
        with self.assertRaises(ContractFailure) as ctx:
            verify_lifecycle_scratch_contract(sidecar, smash, summary)
        self.assertEqual(ctx.exception.rule, "memory.undeclared_write")

    def test_stream_parser_rejects_overflow_incomplete_and_truncated(self) -> None:
        hdr = json.dumps({"type": "header", "version": 1, "board": "main"})
        ev = json.dumps(
            {
                "type": "event",
                "board": "main",
                "seq": 0,
                "insn": 1,
                "pc": 0x1000,
                "kind": "data_write",
                "addr": 0xFF9090,
                "width": 1,
                "value": 1,
                "delay_slot": False,
            }
        )

        # Truncated (no summary)
        with self.assertRaises(ContractFailure) as ctx:
            parse_event_stream(f"{hdr}\n{ev}\n")
        self.assertEqual(ctx.exception.rule, "stream.truncated")

        # Overflow
        ovf = json.dumps(
            {
                "type": "summary",
                "version": 1,
                "completed": True,
                "overflow": True,
                "dropped": 3,
                "events_emitted": 1,
            }
        )
        with self.assertRaises(ContractFailure) as ctx:
            parse_event_stream(f"{hdr}\n{ev}\n{ovf}\n")
        self.assertEqual(ctx.exception.rule, "stream.overflow")

        # Incomplete run
        inc = json.dumps(
            {
                "type": "summary",
                "version": 1,
                "completed": False,
                "stop_reason": "strict_write",
                "exit_code": 99,
                "overflow": False,
                "dropped": 0,
                "events_emitted": 1,
            }
        )
        with self.assertRaises(ContractFailure) as ctx:
            parse_event_stream(f"{hdr}\n{ev}\n{inc}\n")
        self.assertEqual(ctx.exception.rule, "stream.incomplete")

    def test_collision_and_image_hash_verification(self) -> None:
        r1 = LinkedRegion(patch="a", kind="place", address=0x48200, data=b"\x01" * 16)
        r2 = LinkedRegion(patch="b", kind="place", address=0x48208, data=b"\x02" * 8)
        with self.assertRaises(ValueError):
            check_region_collisions([r1, r2], [])

        with self.assertRaises(ValueError):
            check_region_collisions(
                [], [("a", 0xFF9090, 0xFF9094), ("b", 0xFF9092, 0xFF9096)]
            )

        elf = build_synthetic_elf(0x48200, [r1])
        sidecar = {
            "scenario": "hash-check",
            "board": "main",
            "regions": [
                {
                    "patch": "a",
                    "kind": "place",
                    "address": r1.address,
                    "size": r1.size,
                    "sha256": r1.sha256,
                }
            ],
        }
        verify_elf_matches_sidecar(elf, sidecar)

        tampered = bytearray(elf)
        tampered[-1] ^= 0x01
        with self.assertRaises(ContractFailure) as ctx:
            verify_elf_matches_sidecar(bytes(tampered), sidecar)
        self.assertEqual(ctx.exception.rule, "image.hash")

    def test_probe_rejects_simulator_without_observer_support(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_sim = Path(tmp) / "fake_sim"
            fake_sim.write_text(
                "#!/bin/sh\necho 'unknown option --observe' >&2\nexit 2\n"
            )
            fake_sim.chmod(fake_sim.stat().st_mode | stat.S_IXUSR)
            with self.assertRaises(ContractFailure) as ctx:
                probe_observer_support(fake_sim)
            self.assertEqual(ctx.exception.rule, "observer.unsupported")

    def test_simrun_contract_selection_defaults_and_opt_out(self) -> None:
        from tools.simrun import select_contract_suites

        # Default (assert_contracts=None) runs contracts for unfiltered runs
        # and for any filtered run touching a provider patch, while allowing
        # unrelated single-patch runs to pass cleanly.
        self.assertEqual(
            select_contract_suites([], assert_contracts=None),
            ("lifecycle-scratch",),
        )
        self.assertEqual(
            select_contract_suites(["lifecycle-bus"], assert_contracts=None),
            ("lifecycle-scratch",),
        )
        self.assertEqual(
            select_contract_suites(["key-bus"], assert_contracts=None),
            (),
        )
        # Explicit --assert-contracts fails closed when no suite matches.
        with self.assertRaises(RuntimeError):
            select_contract_suites(["key-bus"], assert_contracts=True)
        # --no-assert-contracts opts out completely.
        self.assertEqual(
            select_contract_suites([], assert_contracts=False),
            (),
        )
        self.assertEqual(
            select_contract_suites(
                ["lifecycle-bus", "scratch-bus"], assert_contracts=False
            ),
            (),
        )


if __name__ == "__main__":
    unittest.main()

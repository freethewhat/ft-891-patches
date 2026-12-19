"""Host-side patch contract sidecar generation, synthetic ELF execution, and checking.

Runs unmodified linked provider bytes (`link_target`) inside `h8sx_elf_run` with
the opt-in execution observer (`--observe WATCHES --events EVENTS`), enforcing
lifecycle-bus and scratch-bus ABI/memory contracts with zero target-side changes.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from tools.patchbuild import (
    LIFECYCLE_TABLE,
    PTR_SIZE,
    link_target,
    read_spec,
)
from tools.verify_patches import parse_instructions, parse_place_text_ends

SCHEMA_VERSION = 1
OBSERVER_PROTOCOL_VERSION = 1

# Synthetic MAIN address assignments for the stock-free contract lane.
HOOK_ADDR = 0x0015BA
HOOK_CONT_ADDR = 0x0015BE
SCHED_STUB_ADDR = 0x02A86C
HARNESS_ADDR = 0x001000
HARNESS_MSG_BUF = 0xFF9220
STUB_SCHED_COUNT = 0xFF9200
HARNESS_PASS_RAM = 0xFF9204

DIAL_MOTION_FLAGS = 0xFF200D
LC_HANDLERS_BASE = 0x048200
LC_HANDLERS_END = 0x048220
LC_CANCEL_ENTRY = 0x048220

SB_ACQUIRE_ENTRY = 0x048400
SB_INSPECT_ENTRY = 0x048404
SB_FINISH_ENTRY = 0x048408
SB_CONFIRM_ENTRY = 0x04840C
SB_HEADER_START = 0xFF9094
SB_HEADER_END = 0xFF909C
SB_PAYLOAD_START = 0xFF909C
SB_PAYLOAD_SIZE = 96
SB_PAYLOAD_END = SB_PAYLOAD_START + SB_PAYLOAD_SIZE  # 0xFF90FC

BORROWER_CODE_ADDR = 0x048600
BORROWER_SLOT = 1
BORROWER_SLOT_PTR_ADDR = LC_HANDLERS_BASE + BORROWER_SLOT * PTR_SIZE  # 0x048204
BORROWER_OWNER = 1
BORROWER_MAX_SIZE = 4
BORROWER_RAM_START = 0xFF90FC
BORROWER_RAM_END = 0xFF9104
BORROWER_TOKEN_RAM = 0xFF90FC
BORROWER_SAVED_PTR_RAM = 0xFF9100

INITIAL_SP = 0x00FFC000
STACK_FLOOR = 0x00FFBF00

# Synthetic contract ceilings (not radio timing claims).
MAX_CALLBACK_INSNS = 256
MAX_CALLBACK_STACK_BYTES = 64
MAX_RUN_INSNS = 4096
SUBPROCESS_TIMEOUT_S = 15.0

# Distinctive post-stock registers & CCR set by scheduler_and_timers_task stub.
POST_STOCK_ER = (
    0x10010001,
    0x11010002,
    0x12010003,
    0x13010004,
    0x14010005,
    0x15010006,
    0x16010007,
)
POST_STOCK_CCR = 0x85  # I=1, Z=1, C=1

LIFECYCLE_EVENT_NAMES = {0: "INIT", 1: "TICK", 2: "CANCEL", 3: "CLEANUP"}


class ContractFailure(RuntimeError):
    """Structured contract assertion failure with actionable diagnostics."""

    def __init__(
        self,
        rule: str,
        message: str,
        *,
        scenario: str = "",
        board: str = "main",
        pass_num: int | None = None,
        patch: str | None = None,
        entry: str | None = None,
        symbol: str | None = None,
        pc: int | None = None,
        access_kind: str | None = None,
        width: int | None = None,
        addr: int | None = None,
        expected: str | None = None,
        actual: str | None = None,
        context: list[str] | None = None,
    ) -> None:
        self.rule = rule
        self.scenario = scenario
        self.board = board
        self.pass_num = pass_num
        self.patch = patch
        self.entry = entry
        self.symbol = symbol
        self.pc = pc
        self.access_kind = access_kind
        self.width = width
        self.addr = addr
        self.expected = expected
        self.actual = actual
        self.context = list(context or [])

        parts = [f"{rule}:"]
        loc: list[str] = []
        if scenario:
            loc.append(f"scenario={scenario}")
        if board:
            loc.append(f"board={board}")
        if pass_num is not None:
            loc.append(f"pass={pass_num}")
        if patch:
            loc.append(f"patch={patch}")
        if entry:
            loc.append(f"entry={entry}")
        if symbol and pc is not None:
            loc.append(f"at={symbol} (pc={pc:#08x})")
        elif pc is not None:
            loc.append(f"pc={pc:#08x}")
        if loc:
            parts.append(" ".join(loc) + " —")
        parts.append(message)
        if expected is not None or actual is not None:
            parts.append(f"(expected={expected}; actual={actual})")
        text = " ".join(parts)
        if self.context:
            text += "\nRecent events:\n  " + "\n  ".join(self.context[-8:])
        super().__init__(text)


@dataclass(frozen=True)
class LinkedRegion:
    patch: str
    kind: str  # "place", "hook", "ptr", "erased_slots", "stub"
    address: int
    data: bytes
    text_end: int | None = None
    insn_addrs: tuple[int, ...] = ()
    target_symbol: str | None = None
    target_addr: int | None = None

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def end(self) -> int:
        return self.address + len(self.data)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True)
class LinkedArtifact:
    patch_id: str
    version: str
    board: str
    release: str
    bus_abi: int | None
    requires: tuple[str, ...]
    lifecycle_slot: int | None
    inputs_sha256: str
    regions: tuple[LinkedRegion, ...]
    symbols: dict[str, int]
    ram_spans: tuple[tuple[int, int], ...]
    slot_spans: tuple[tuple[int, int], ...]
    fram_spans: tuple[tuple[int, int], ...]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _parse_symtab(symtab_listing: str) -> dict[str, int]:
    """Parse `objdump -t` output into {symbol_name: address}, skipping *ABS* constants."""
    symbols: dict[str, int] = {}
    for line in symtab_listing.splitlines():
        fields = line.split()
        if len(fields) < 5:
            continue
        if not re.fullmatch(r"[0-9a-fA-F]+", fields[0]):
            continue
        if "*ABS*" in fields[1:-1]:
            continue
        name = fields[-1]
        if name.startswith(".") and not name.startswith(".L"):
            continue
        symbols[name] = int(fields[0], 16)
    return symbols


def _hash_patch_inputs(spec, target) -> str:
    h = hashlib.sha256()
    spec_path = spec.root / "patch.toml"
    if spec_path.is_file():
        h.update(b"patch.toml\0")
        h.update(spec_path.read_bytes())
        h.update(b"\0")
    for place in target.places:
        for rel in (*place.sources, *place.headers):
            p = spec.root / rel
            h.update(rel.encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
    return h.hexdigest()


def collect_linked_patch(
    patch_dir: Path,
    bindir: Path,
    *,
    board: str = "main",
    gcc_image: str | None = None,
) -> LinkedArtifact:
    """Link a patch normally via `link_target` and capture symbols, insns, and regions."""
    spec = read_spec(patch_dir / "patch.toml")
    if board not in spec.targets:
        raise ValueError(f"patches/{patch_dir.name}: missing target.{board}")
    target = spec.targets[board]
    objdump = bindir / "h8300-elf-objdump"

    with tempfile.TemporaryDirectory(prefix=f"ft891-contract-{patch_dir.name}-") as tmp:
        work = Path(tmp) / board
        regions = link_target(target, spec.root, bindir, gcc_image, work)
        linked_elf = work / "linked.elf"
        symtab = subprocess.check_output([objdump, "-t", linked_elf], text=True)
        symbols = _parse_symtab(symtab)
        text_ends = parse_place_text_ends(symtab)

        collected: list[LinkedRegion] = []
        n_places = len(target.places)
        n_hooks = len(target.hooks)

        for i, region in enumerate(regions[:n_places]):
            text_end = text_ends.get(i, region.address + len(region.data))
            insns: tuple[int, ...] = ()
            if text_end > region.address:
                listing = subprocess.check_output(
                    [
                        objdump,
                        "-d",
                        "-j",
                        f".place{i}",
                        f"--stop-address={text_end:#x}",
                        linked_elf,
                    ],
                    text=True,
                )
                insns = tuple(addr for addr, _, _, _ in parse_instructions(listing))
            collected.append(
                LinkedRegion(
                    patch=patch_dir.name,
                    kind="place",
                    address=region.address,
                    data=region.data,
                    text_end=text_end,
                    insn_addrs=insns,
                )
            )

        for i, (hook, region) in enumerate(
            zip(target.hooks, regions[n_places : n_places + n_hooks], strict=True)
        ):
            hook_listing = subprocess.check_output(
                [objdump, "-d", "-j", f".hook{i}", linked_elf], text=True
            )
            insns = tuple(addr for addr, _, _, _ in parse_instructions(hook_listing))
            collected.append(
                LinkedRegion(
                    patch=patch_dir.name,
                    kind="hook",
                    address=region.address,
                    data=region.data,
                    text_end=region.address + len(region.data),
                    insn_addrs=insns,
                    target_symbol=hook.symbol,
                    target_addr=symbols.get(hook.symbol),
                )
            )

        for ptr, region in zip(target.ptrs, regions[n_places + n_hooks :], strict=True):
            target_addr = int.from_bytes(region.data, "big")
            collected.append(
                LinkedRegion(
                    patch=patch_dir.name,
                    kind="ptr",
                    address=region.address,
                    data=region.data,
                    text_end=region.address,  # pointer table is non-executable data
                    insn_addrs=(),
                    target_symbol=ptr.symbol,
                    target_addr=target_addr,
                )
            )

    ram_spans = tuple(
        (a.start, a.end) for a in getattr(spec.allocations, f"{board}_ram", ())
    )
    slot_spans = tuple(
        (a.start, a.end) for a in getattr(spec.allocations, f"{board}_slots", ())
    )
    fram_spans = tuple((a.start, a.end) for a in spec.allocations.fram)
    lifecycle_slot = spec.lifecycle.slot if spec.lifecycle is not None else None

    return LinkedArtifact(
        patch_id=patch_dir.name,
        version=spec.version,
        board=board,
        release=target.base_name,
        bus_abi=spec.bus_abi,
        requires=tuple(spec.requires),
        lifecycle_slot=lifecycle_slot,
        inputs_sha256=_hash_patch_inputs(spec, target),
        regions=tuple(collected),
        symbols=symbols,
        ram_spans=ram_spans,
        slot_spans=slot_spans,
        fram_spans=fram_spans,
    )


def _borrower_assembly(fault: str | None) -> str:
    """Return H8SX assembly for the test-only slot-1 / owner-1 / 4-byte borrower.

    Passing case (`fault=None`) and one-change negative fixtures share the exact
    same structure and leave the exact same final payload when unobserved.
    """
    if fault not in (None, "oob_read", "restored_write", "use_after_confirm"):
        raise ValueError(f"unknown borrower fault mode: {fault!r}")

    tick_fault = ""
    if fault == "oob_read":
        tick_fault = (
            "\t.global _tb_fault_oob_read\n"
            "_tb_fault_oob_read:\n"
            "\tmov.b @(4, er1), r2l\t\t; one-change fault: read offset 4 and ignore\n"
            "\tsub.b r2l, r2l\n"
        )
    elif fault == "restored_write":
        tick_fault = (
            "\tmov.b #0x5a, r2l\t\t; one-change fault: write offset 4\n"
            "\t.global _tb_fault_restored_write\n"
            "_tb_fault_restored_write:\n"
            "\tmov.b r2l, @(4, er1)\n"
            "\tsub.b r2l, r2l\t\t\t; restore known post-wipe fixture value (0x00)\n"
            "\tmov.b r2l, @(4, er1)\n"
        )

    post_confirm_fault = ""
    if fault == "use_after_confirm":
        post_confirm_fault = (
            f"\tmov.l @{BORROWER_SAVED_PTR_RAM:#x}:24, er1\n"
            "\tsub.b r2l, r2l\n"
            "\t.global _tb_fault_use_after_confirm\n"
            "_tb_fault_use_after_confirm:\n"
            "\tmov.b r2l, @er1\t\t\t; one-change fault: write saved ptr after confirm\n"
        )

    return f"""\t.h8300sx
\t.text
\t.global _tb_lifecycle
_tb_lifecycle:
\tcmp.b #0, r0l
\tbeq .Ltb_init
\tcmp.b #1, r0l
\tbeq .Ltb_tick
\tcmp.b #2, r0l
\tbeq .Ltb_cancel
\tcmp.b #3, r0l
\tbeq .Ltb_cleanup
\trts

.Ltb_init:
\tsub.l er0, er0
\tmov.l er0, @{BORROWER_TOKEN_RAM:#x}:24
\tmov.l er0, @{BORROWER_SAVED_PTR_RAM:#x}:24
\trts

.Ltb_tick:
\tmov.l #{BORROWER_OWNER}, er0
\tmov.l #{BORROWER_MAX_SIZE}, er1
\tmov.l #4, er2
\tjsr @{SB_ACQUIRE_ENTRY:#x}:24
\tmov.l er0, er0
\tbeq .Ltb_done
\tmov.l er0, @{BORROWER_TOKEN_RAM:#x}:24
\tjsr @{SB_INSPECT_ENTRY:#x}:24
\tcmp.l #2, er0
\tbne .Ltb_done
\tmov.l er1, @{BORROWER_SAVED_PTR_RAM:#x}:24
\tmov.b @(3, er1), r2l
\tadd.b #0x3c, r2l
\tmov.b r2l, @(3, er1)
{tick_fault}\tmov.b #7, r0l
\tjsr @{LC_CANCEL_ENTRY:#x}:24
\trts

.Ltb_cancel:
\trts

.Ltb_cleanup:
\tmov.l @{BORROWER_TOKEN_RAM:#x}:24, er0
\tbeq .Ltb_done
\tjsr @{SB_INSPECT_ENTRY:#x}:24
\tcmp.l #3, er0
\tbne .Ltb_done
\tmov.b @(3, er1), r2l
\txor.b #0x0f, r2l
\tmov.b r2l, @(3, er1)
\tmov.l @{BORROWER_TOKEN_RAM:#x}:24, er0
\tjsr @{SB_CONFIRM_ENTRY:#x}:24
\tsub.l er0, er0
\tmov.l er0, @{BORROWER_TOKEN_RAM:#x}:24
{post_confirm_fault}.Ltb_done:
\trts
"""


def link_test_borrower(
    bindir: Path,
    *,
    fault: str | None = None,
    include_slot_ptr: bool = True,
) -> LinkedArtifact:
    """Assemble and link the test-only borrower at its fixed MAIN address."""
    as_bin = bindir / "h8300-elf-as"
    ld_bin = bindir / "h8300-elf-ld"
    objcopy = bindir / "h8300-elf-objcopy"
    objdump = bindir / "h8300-elf-objdump"
    src_text = _borrower_assembly(fault)

    with tempfile.TemporaryDirectory(prefix="ft891-borrower-") as tmp:
        work = Path(tmp)
        src = work / "borrower.s"
        obj = work / "borrower.o"
        src.write_text(src_text, encoding="ascii")
        subprocess.run([as_bin, "-mach=h8300sx", "-o", obj, src], check=True)

        ptr_section = ""
        ptr_obj_args: list[str] = []
        if include_slot_ptr:
            ptr_src = work / "ptr0.s"
            ptr_obj = work / "ptr0.o"
            ptr_src.write_text(
                ".h8300sx\n.text\n\t.long _tb_lifecycle\n", encoding="ascii"
            )
            subprocess.run(
                [as_bin, "-mach=h8300sx", "-o", ptr_obj, ptr_src], check=True
            )
            ptr_section = f"  .ptr0 {BORROWER_SLOT_PTR_ADDR:#x} : {{ ptr0.o(.text) }}\n"
            ptr_obj_args = ["ptr0.o"]

        ld_script = f"""OUTPUT_FORMAT("elf32-h8300")
OUTPUT_ARCH(h8300sx)
SECTIONS {{
  .place0 {BORROWER_CODE_ADDR:#x} : {{ borrower.o(.text .text.*) __place0_text_end = .; borrower.o(.rodata .rodata.*) }}
{ptr_section}  /DISCARD/ : {{ *(.comment .note.GNU-stack) }}
}}
"""
        (work / "borrower.x").write_text(ld_script, encoding="ascii")
        subprocess.run(
            [
                ld_bin,
                "-m",
                "h8300sxelf",
                "--no-relax",
                "-T",
                "borrower.x",
                "-o",
                "borrower.elf",
                "borrower.o",
                *ptr_obj_args,
            ],
            cwd=work,
            check=True,
        )

        symtab = subprocess.check_output(
            [objdump, "-t", work / "borrower.elf"], text=True
        )
        symbols = _parse_symtab(symtab)
        text_ends = parse_place_text_ends(symtab)
        place_raw = work / "place0.bin"
        subprocess.run(
            [objcopy, "-j", ".place0", "-O", "binary", "borrower.elf", place_raw],
            cwd=work,
            check=True,
        )
        place_bytes = place_raw.read_bytes()
        text_end = text_ends.get(0, BORROWER_CODE_ADDR + len(place_bytes))
        listing = subprocess.check_output(
            [
                objdump,
                "-d",
                "-j",
                ".place0",
                f"--stop-address={text_end:#x}",
                work / "borrower.elf",
            ],
            text=True,
        )
        insns = tuple(addr for addr, _, _, _ in parse_instructions(listing))

        regions: list[LinkedRegion] = [
            LinkedRegion(
                patch="test-borrower",
                kind="place",
                address=BORROWER_CODE_ADDR,
                data=place_bytes,
                text_end=text_end,
                insn_addrs=insns,
            )
        ]
        if include_slot_ptr:
            ptr_raw = work / "ptr0.bin"
            subprocess.run(
                [objcopy, "-j", ".ptr0", "-O", "binary", "borrower.elf", ptr_raw],
                cwd=work,
                check=True,
            )
            ptr_bytes = ptr_raw.read_bytes()
            regions.append(
                LinkedRegion(
                    patch="test-borrower",
                    kind="ptr",
                    address=BORROWER_SLOT_PTR_ADDR,
                    data=ptr_bytes,
                    text_end=BORROWER_SLOT_PTR_ADDR,
                    insn_addrs=(),
                    target_symbol="_tb_lifecycle",
                    target_addr=int.from_bytes(ptr_bytes, "big"),
                )
            )

    return LinkedArtifact(
        patch_id="test-borrower",
        version="0.0.0-test",
        board="main",
        release="01-10",
        bus_abi=None,
        requires=("lifecycle-bus", "scratch-bus"),
        lifecycle_slot=BORROWER_SLOT if include_slot_ptr else None,
        inputs_sha256=_sha256_bytes(src_text.encode("ascii")),
        regions=tuple(regions),
        symbols=symbols,
        ram_spans=((BORROWER_RAM_START, BORROWER_RAM_END),),
        slot_spans=(),
        fram_spans=(),
    )


def _harness_and_stubs_assembly() -> str:
    """Build original harness driver, continuation stub, and stock scheduler stub.

    Calls through the exact installed 4-byte hook at 0x015BA for all 4 passes,
    verifies post-stock ER0-6/CCR/SP restoration in-guest too, prints final
    scratch phase + first 8 payload bytes to stdout via magic 0xc7 syscall, and
    terminates cleanly via the GNU sim sleep convention.
    """
    return f"""\t.h8300sx
\t.section .harness, "ax"
\t.global _start
_start:
\tmov.l #{INITIAL_SP:#x}, er7

\t; Pass 1: slow pulse = 0 (INIT)
\tsub.b r0l, r0l
\tmov.b r0l, @{DIAL_MOTION_FLAGS:#x}:24
\tmov.b #1, r0l
\tmov.b r0l, @{HARNESS_PASS_RAM:#x}:24
\tjsr @{HOOK_ADDR:#x}:24
\tbsr .Lcheck_post_stock:16

\t; Pass 2: slow pulse = 0 (no callbacks)
\tsub.b r0l, r0l
\tmov.b r0l, @{DIAL_MOTION_FLAGS:#x}:24
\tmov.b #2, r0l
\tmov.b r0l, @{HARNESS_PASS_RAM:#x}:24
\tjsr @{HOOK_ADDR:#x}:24
\tbsr .Lcheck_post_stock:16

\t; Pass 3: slow pulse = 1 (TICK -> acquire, inspect, R/W offset 3, cancel(7))
\tmov.b #1, r0l
\tmov.b r0l, @{DIAL_MOTION_FLAGS:#x}:24
\tmov.b #3, r0l
\tmov.b r0l, @{HARNESS_PASS_RAM:#x}:24
\tjsr @{HOOK_ADDR:#x}:24
\tbsr .Lcheck_post_stock:16

\t; Pass 4: slow pulse = 0 (CANCEL(7) all, CLEANUP(7) all -> confirm -> FREE)
\tsub.b r0l, r0l
\tmov.b r0l, @{DIAL_MOTION_FLAGS:#x}:24
\tmov.b #4, r0l
\tmov.b r0l, @{HARNESS_PASS_RAM:#x}:24
\tjsr @{HOOK_ADDR:#x}:24
\tbsr .Lcheck_post_stock:16

\t; Copy [sb_phase, sb_reason, sb_data[0..7]] to HARNESS_MSG_BUF and write via 0xc7
\tmov.b @0xff909a:24, r0l
\tmov.b r0l, @{HARNESS_MSG_BUF:#x}:24
\tmov.b @0xff909b:24, r0l
\tmov.b r0l, @{HARNESS_MSG_BUF + 1:#x}:24
\tmov.l @{SB_PAYLOAD_START:#x}:24, er0
\tmov.l er0, @{HARNESS_MSG_BUF + 2:#x}:24
\tmov.l @{SB_PAYLOAD_START + 4:#x}:24, er0
\tmov.l er0, @{HARNESS_MSG_BUF + 6:#x}:24
\tmov.l #1, er0
\tmov.l #{HARNESS_MSG_BUF:#x}, er1
\tmov.l #10, er2
\t.long 0x5e0000c7\t\t; jsr @0x0000c7:24 (GNU sim magic write syscall)

\t; Clean exit(0)
\tmov.w #0xdead, r1
\tmov.w #0xbeef, r2
\tsub.b r0h, r0h
\tsleep

.Lcheck_post_stock:
\tstc ccr, r0l
\tcmp.b #{POST_STOCK_CCR:#x}, r0l
\tbne .Lbad_restore
\tcmp.l #{POST_STOCK_ER[1]:#x}, er1
\tbne .Lbad_restore
\tcmp.l #{POST_STOCK_ER[2]:#x}, er2
\tbne .Lbad_restore
\tcmp.l #{POST_STOCK_ER[3]:#x}, er3
\tbne .Lbad_restore
\tcmp.l #{POST_STOCK_ER[4]:#x}, er4
\tbne .Lbad_restore
\tcmp.l #{POST_STOCK_ER[5]:#x}, er5
\tbne .Lbad_restore
\tcmp.l #{POST_STOCK_ER[6]:#x}, er6
\tbne .Lbad_restore
\trts

.Lbad_restore:
\tmov.w #0xdead, r1
\tmov.w #0xbeef, r2
\tmov.b #42, r0h
\tsleep

\t.section .hook_cont, "ax"
\t.global _hook_continuation
_hook_continuation:
\trts

\t.section .sched_stub, "ax"
\t.global _scheduler_and_timers_task_stub
_scheduler_and_timers_task_stub:
\tmov.b @{STUB_SCHED_COUNT:#x}:24, r0l
\tadd.b #1, r0l
\tmov.b r0l, @{STUB_SCHED_COUNT:#x}:24
\tmov.l #{POST_STOCK_ER[0]:#x}, er0
\tmov.l #{POST_STOCK_ER[1]:#x}, er1
\tmov.l #{POST_STOCK_ER[2]:#x}, er2
\tmov.l #{POST_STOCK_ER[3]:#x}, er3
\tmov.l #{POST_STOCK_ER[4]:#x}, er4
\tmov.l #{POST_STOCK_ER[5]:#x}, er5
\tmov.l #{POST_STOCK_ER[6]:#x}, er6
\tldc #{POST_STOCK_CCR:#x}, ccr
\trts
"""


def link_harness_stubs(bindir: Path) -> tuple[LinkedRegion, ...]:
    """Assemble and link the original stock scheduler/continuation stubs and driver."""
    as_bin = bindir / "h8300-elf-as"
    ld_bin = bindir / "h8300-elf-ld"
    objcopy = bindir / "h8300-elf-objcopy"
    objdump = bindir / "h8300-elf-objdump"

    with tempfile.TemporaryDirectory(prefix="ft891-stubs-") as tmp:
        work = Path(tmp)
        src = work / "stubs.s"
        obj = work / "stubs.o"
        src.write_text(_harness_and_stubs_assembly(), encoding="ascii")
        subprocess.run([as_bin, "-mach=h8300sx", "-o", obj, src], check=True)
        ld_script = f"""OUTPUT_FORMAT("elf32-h8300")
OUTPUT_ARCH(h8300sx)
ENTRY(_start)
SECTIONS {{
  .harness {HARNESS_ADDR:#x} : {{ stubs.o(.harness) }}
  .hook_cont {HOOK_CONT_ADDR:#x} : {{ stubs.o(.hook_cont) }}
  .sched_stub {SCHED_STUB_ADDR:#x} : {{ stubs.o(.sched_stub) }}
  /DISCARD/ : {{ *(.comment .note.GNU-stack) }}
}}
"""
        (work / "stubs.x").write_text(ld_script, encoding="ascii")
        subprocess.run(
            [
                ld_bin,
                "-m",
                "h8300sxelf",
                "--no-relax",
                "-T",
                "stubs.x",
                "-o",
                "stubs.elf",
                "stubs.o",
            ],
            cwd=work,
            check=True,
        )
        regions: list[LinkedRegion] = []
        for sec, addr in (
            (".harness", HARNESS_ADDR),
            (".hook_cont", HOOK_CONT_ADDR),
            (".sched_stub", SCHED_STUB_ADDR),
        ):
            raw = work / f"{sec[1:]}.bin"
            subprocess.run(
                [objcopy, "-j", sec, "-O", "binary", "stubs.elf", raw],
                cwd=work,
                check=True,
            )
            data = raw.read_bytes()
            listing = subprocess.check_output(
                [objdump, "-d", "-j", sec, work / "stubs.elf"], text=True
            )
            insns = tuple(a for a, _, _, _ in parse_instructions(listing))
            regions.append(
                LinkedRegion(
                    patch="harness",
                    kind="stub",
                    address=addr,
                    data=data,
                    text_end=addr + len(data),
                    insn_addrs=insns,
                )
            )
        return tuple(regions)


def check_region_collisions(
    regions: list[LinkedRegion], ram_spans: list[tuple[str, int, int]]
) -> None:
    """Fail if any two flash/ELF regions or two RAM spans overlap."""
    ordered = sorted(regions, key=lambda r: (r.address, r.end))
    for prev, curr in zip(ordered, ordered[1:], strict=False):
        if curr.address < prev.end:
            raise ValueError(
                f"region collision: {prev.patch}:{prev.kind} "
                f"[{prev.address:#x}, {prev.end:#x}) overlaps "
                f"{curr.patch}:{curr.kind} [{curr.address:#x}, {curr.end:#x})"
            )
    ordered_ram = sorted(ram_spans, key=lambda x: (x[1], x[2]))
    for prev, curr in zip(ordered_ram, ordered_ram[1:], strict=False):
        if curr[1] < prev[2]:
            raise ValueError(
                f"RAM collision: {prev[0]} [{prev[1]:#x}, {prev[2]:#x}) overlaps "
                f"{curr[0]} [{curr[1]:#x}, {curr[2]:#x})"
            )


def build_synthetic_elf(entry: int, regions: list[LinkedRegion]) -> bytes:
    """Pack non-overlapping linked regions into a big-endian ELF32-H8300 image."""
    segments = sorted(regions, key=lambda r: r.address)
    ehdr_size = 52
    phdr_size = 32
    phnum = len(segments)
    data_off = ehdr_size + phdr_size * phnum
    ehdr = struct.pack(
        ">16sHHIIIIIHHHHHH",
        b"\x7fELF\x01\x02\x01" + b"\x00" * 9,
        2,  # ET_EXEC
        46,  # EM_H8_300
        1,  # EV_CURRENT
        entry & 0x00FFFFFF,
        ehdr_size,
        0,
        0,
        ehdr_size,
        phdr_size,
        phnum,
        0,
        0,
        0,
    )
    phdrs = bytearray()
    payload = bytearray()
    offset = data_off
    for region in segments:
        flags = 5 if region.insn_addrs else 4  # PF_R|PF_X for code, PF_R for data/ptrs
        phdrs.extend(
            struct.pack(
                ">IIIIIIII",
                1,  # PT_LOAD
                offset,
                region.address,
                region.address,
                len(region.data),
                len(region.data),
                flags,
                2,
            )
        )
        payload.extend(region.data)
        offset += len(region.data)
    return ehdr + bytes(phdrs) + bytes(payload)


def load_elf_segments(elf_bytes: bytes) -> dict[int, int]:
    """Parse PT_LOAD bytes of a big-endian ELF32 image into {addr: byte}."""
    if len(elf_bytes) < 52 or elf_bytes[:6] != b"\x7fELF\x01\x02":
        raise ContractFailure("image.hash", "not a valid big-endian ELF32 image")
    phoff = struct.unpack_from(">I", elf_bytes, 28)[0]
    phentsize = struct.unpack_from(">H", elf_bytes, 42)[0]
    phnum = struct.unpack_from(">H", elf_bytes, 44)[0]
    mem: dict[int, int] = {}
    for i in range(phnum):
        off = phoff + i * phentsize
        p_type, p_offset, _vaddr, p_paddr, p_filesz, p_memsz, _, _ = struct.unpack_from(
            ">IIIIIIII", elf_bytes, off
        )
        if p_type != 1:
            continue
        p_paddr &= 0x00FFFFFF
        chunk = elf_bytes[p_offset : p_offset + p_filesz]
        for idx, byte in enumerate(chunk):
            mem[(p_paddr + idx) & 0x00FFFFFF] = byte
        for idx in range(p_filesz, p_memsz):
            mem[(p_paddr + idx) & 0x00FFFFFF] = 0
    return mem


def build_sidecar(
    *,
    scenario: str,
    artifacts: list[LinkedArtifact],
    extra_regions: list[LinkedRegion],
    workspace_clients: dict[str, dict[str, int]],
    expected_passes: list[dict],
) -> dict:
    """Generate the versioned per-run contract sidecar from specs + linked output."""
    all_regions: list[LinkedRegion] = []
    ram_check: list[tuple[str, int, int]] = []
    lifecycle_slots: dict[str, dict] = {}
    allocations: dict[str, dict] = {}
    symbols: dict[str, dict[str, int]] = {}
    executable_entries: dict[str, dict] = {}
    inputs_sha256: dict[str, str] = {}
    dependencies: dict[str, list[str]] = {}
    abis: dict[str, int] = {}

    for art in artifacts:
        inputs_sha256[art.patch_id] = art.inputs_sha256
        dependencies[art.patch_id] = list(art.requires)
        if art.bus_abi is not None:
            abis[art.patch_id] = art.bus_abi
        allocations[art.patch_id] = {
            "ram": [list(s) for s in art.ram_spans],
            "slots": [list(s) for s in art.slot_spans],
            "fram": [list(s) for s in art.fram_spans],
        }
        for lo, hi in art.ram_spans:
            ram_check.append((art.patch_id, lo, hi))
        symbols[art.patch_id] = dict(art.symbols)

        code_spans: list[list[int]] = []
        rodata_spans: list[list[int]] = []
        insn_addrs: list[int] = []
        for region in art.regions:
            all_regions.append(region)
            if region.kind == "place":
                text_end = (
                    region.text_end if region.text_end is not None else region.end
                )
                if text_end > region.address:
                    code_spans.append([region.address, text_end])
                if region.end > text_end:
                    rodata_spans.append([text_end, region.end])
                insn_addrs.extend(region.insn_addrs)
            elif region.kind == "hook":
                code_spans.append([region.address, region.end])
                insn_addrs.extend(region.insn_addrs)
            elif region.kind == "ptr" and region.address in LIFECYCLE_TABLE:
                slot_idx = (region.address - LC_HANDLERS_BASE) // PTR_SIZE
                lifecycle_slots[str(slot_idx)] = {
                    "patch": art.patch_id,
                    "symbol": region.target_symbol,
                    "entry": region.target_addr,
                    "ptr_addr": region.address,
                }
        executable_entries[art.patch_id] = {
            "code_spans": code_spans,
            "rodata_spans": rodata_spans,
            "insn_addrs": sorted(set(insn_addrs)),
        }

    all_regions.extend(extra_regions)
    check_region_collisions(all_regions, ram_check)

    return {
        "schema_version": SCHEMA_VERSION,
        "observer_protocol_version": OBSERVER_PROTOCOL_VERSION,
        "board": "main",
        "release": "01-10",
        "scenario": scenario,
        "patches": [art.patch_id for art in artifacts],
        "dependencies": dependencies,
        "abis": abis,
        "inputs_sha256": inputs_sha256,
        "regions": [
            {
                "patch": r.patch,
                "kind": r.kind,
                "address": r.address,
                "size": r.size,
                "sha256": r.sha256,
                "text_end": r.text_end,
            }
            for r in sorted(all_regions, key=lambda x: x.address)
        ],
        "allocations": allocations,
        "bindings": {
            "hook_site": HOOK_ADDR,
            "hook_continuation": HOOK_CONT_ADDR,
            "scheduler_stub": SCHED_STUB_ADDR,
            "lifecycle_cancel": LC_CANCEL_ENTRY,
            "lifecycle_slots": lifecycle_slots,
            "scratch_api": {
                "acquire": SB_ACQUIRE_ENTRY,
                "inspect": SB_INSPECT_ENTRY,
                "finish": SB_FINISH_ENTRY,
                "confirm": SB_CONFIRM_ENTRY,
                "header_ram": [SB_HEADER_START, SB_HEADER_END],
                "payload_ram": [SB_PAYLOAD_START, SB_PAYLOAD_END],
            },
        },
        "workspace_clients": workspace_clients,
        "executable_entries": executable_entries,
        "symbols": symbols,
        "limits": {
            "max_callback_insns": MAX_CALLBACK_INSNS,
            "max_callback_stack_bytes": MAX_CALLBACK_STACK_BYTES,
            "max_run_insns": MAX_RUN_INSNS,
            "initial_sp": INITIAL_SP,
            "stack_floor": STACK_FLOOR,
        },
        "expected_passes": expected_passes,
    }


def verify_elf_matches_sidecar(elf_bytes: bytes, sidecar: dict) -> None:
    """Verify every region recorded in the sidecar matches the loaded ELF bytes."""
    scenario = sidecar.get("scenario", "")
    board = sidecar.get("board", "main")
    mem = load_elf_segments(elf_bytes)
    for region in sidecar.get("regions", []):
        addr = region["address"]
        size = region["size"]
        expected_hash = region["sha256"]
        actual_bytes = bytearray()
        for off in range(size):
            a = (addr + off) & 0x00FFFFFF
            if a not in mem:
                raise ContractFailure(
                    "image.hash",
                    f"region {region['patch']}:{region['kind']} missing loaded byte at {a:#x}",
                    scenario=scenario,
                    board=board,
                    patch=region["patch"],
                    expected=expected_hash,
                    actual="<unmapped>",
                )
            actual_bytes.append(mem[a])
        actual_hash = _sha256_bytes(bytes(actual_bytes))
        if actual_hash != expected_hash:
            raise ContractFailure(
                "image.hash",
                f"loaded bytes for {region['patch']}:{region['kind']} "
                f"[{addr:#x}, {addr + size:#x}) do not match sidecar digest",
                scenario=scenario,
                board=board,
                patch=region["patch"],
                expected=expected_hash,
                actual=actual_hash,
            )


def build_watch_spec(sidecar: dict) -> str:
    """Generate the `h8sx_elf_run --observe` watch spec from a sidecar."""
    lines = [
        f"version {OBSERVER_PROTOCOL_VERSION}",
        f"board {sidecar['board']}",
        "max_events 65536",
    ]
    # Watch all writes and reads originating from every patch's executable spans.
    for patch_id in sidecar["patches"]:
        for lo, hi in sidecar["executable_entries"][patch_id]["code_spans"]:
            lines.append(f"watch origin rw {lo:#x} {hi:#x}")
    # Watch all reads/writes to lifecycle + scratch + borrower protected RAM even from unknown code.
    for patch_id in sidecar["patches"]:
        for lo, hi in sidecar["allocations"][patch_id]["ram"]:
            lines.append(f"watch dest rw {lo:#x} {hi:#x}")
    # Watch all control edges across the tiny stock-free run so pass/callback boundaries are exact.
    lines.append("watch control all")
    return "\n".join(lines) + "\n"


def probe_observer_support(sim: Path) -> None:
    """Fail fast if the configured simulator binary lacks PR 1 observer support."""
    with tempfile.TemporaryDirectory(prefix="ft891-obs-probe-") as tmp:
        tmp_dir = Path(tmp)
        # Tiny 1-instruction ELF: sleep at 0x1000
        elf_region = LinkedRegion(
            patch="probe",
            kind="stub",
            address=0x1000,
            data=b"\x01\x80",
            insn_addrs=(0x1000,),
        )
        elf = tmp_dir / "probe.elf"
        watches = tmp_dir / "watches.txt"
        events = tmp_dir / "events.ndjson"
        elf.write_bytes(build_synthetic_elf(0x1000, [elf_region]))
        watches.write_text(f"version {OBSERVER_PROTOCOL_VERSION}\n", encoding="utf-8")
        proc = subprocess.run(
            [sim, "--h8300sx", "--observe", watches, "--events", events, elf],
            capture_output=True,
            text=True,
            timeout=SUBPROCESS_TIMEOUT_S,
            check=False,
        )
        if proc.returncode != 0 or not events.is_file():
            raise ContractFailure(
                "observer.unsupported",
                f"configured simulator {sim} does not support --observe/--events "
                f"(exit={proc.returncode}, stderr={proc.stderr.strip()!r}); "
                "refusing silent fallback",
            )
        try:
            lines = [
                json.loads(line)
                for line in events.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        except json.JSONDecodeError as exc:
            raise ContractFailure(
                "observer.unsupported",
                f"simulator {sim} produced invalid observer stream: {exc}",
            ) from exc
        if (
            len(lines) < 2
            or lines[0].get("type") != "header"
            or lines[0].get("version") != OBSERVER_PROTOCOL_VERSION
            or lines[-1].get("type") != "summary"
            or lines[-1].get("completed") is not True
        ):
            raise ContractFailure(
                "observer.unsupported",
                f"simulator {sim} observer stream failed protocol v{OBSERVER_PROTOCOL_VERSION} handshake",
            )


def parse_event_stream(
    raw_text: str, *, scenario: str = "", board: str = "main"
) -> tuple[dict, list[dict], dict]:
    """Strictly parse and validate an observer NDJSON stream."""
    raw_lines = [line for line in raw_text.splitlines() if line.strip()]
    if not raw_lines:
        raise ContractFailure(
            "stream.truncated",
            "observer event stream is empty",
            scenario=scenario,
            board=board,
        )
    records: list[dict] = []
    for idx, line in enumerate(raw_lines, start=1):
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ContractFailure(
                "stream.truncated",
                f"malformed or truncated JSON on line {idx}: {exc}",
                scenario=scenario,
                board=board,
            ) from exc
        if not isinstance(rec, dict):
            raise ContractFailure(
                "stream.truncated",
                f"expected JSON object on line {idx}",
                scenario=scenario,
                board=board,
            )
        records.append(rec)

    header = records[0]
    summary = records[-1]
    if header.get("type") != "header":
        raise ContractFailure(
            "stream.truncated",
            "missing header record at start of event stream",
            scenario=scenario,
            board=board,
        )
    if header.get("version") != OBSERVER_PROTOCOL_VERSION:
        raise ContractFailure(
            "contract.schema",
            f"unsupported observer stream version {header.get('version')!r}",
            scenario=scenario,
            board=board,
            expected=str(OBSERVER_PROTOCOL_VERSION),
            actual=str(header.get("version")),
        )
    if summary.get("type") != "summary":
        raise ContractFailure(
            "stream.truncated",
            "missing summary trailer (stream truncated before completion)",
            scenario=scenario,
            board=board,
        )
    if summary.get("version") != OBSERVER_PROTOCOL_VERSION:
        raise ContractFailure(
            "contract.schema",
            f"unsupported summary version {summary.get('version')!r}",
            scenario=scenario,
            board=board,
            expected=str(OBSERVER_PROTOCOL_VERSION),
            actual=str(summary.get("version")),
        )
    events = records[1:-1]
    for ev in events:
        if ev.get("type") != "event":
            raise ContractFailure(
                "stream.truncated",
                f"unexpected record type {ev.get('type')!r} inside event body",
                scenario=scenario,
                board=board,
            )
    if summary.get("overflow") or int(summary.get("dropped", 0)) > 0:
        raise ContractFailure(
            "stream.overflow",
            f"observer dropped {summary.get('dropped')} events",
            scenario=scenario,
            board=board,
            expected="0 dropped",
            actual=f"{summary.get('dropped')} dropped",
        )
    if summary.get("completed") is not True:
        raise ContractFailure(
            "stream.incomplete",
            f"run did not complete cleanly (stop_reason={summary.get('stop_reason')!r}, "
            f"exit_code={summary.get('exit_code')})",
            scenario=scenario,
            board=board,
            expected="completed=true",
            actual=f"stop_reason={summary.get('stop_reason')}",
        )
    if int(summary.get("events_emitted", -1)) != len(events):
        raise ContractFailure(
            "stream.truncated",
            "event count does not match summary events_emitted",
            scenario=scenario,
            board=board,
            expected=str(summary.get("events_emitted")),
            actual=str(len(events)),
        )
    return header, events, summary


def _format_symbol(sidecar: dict, pc: int) -> str:
    best_name: str | None = None
    best_delta = 1 << 30
    for _patch, symmap in sidecar.get("symbols", {}).items():
        for name, addr in symmap.items():
            if addr <= pc and (pc - addr) < best_delta:
                best_delta = pc - addr
                best_name = name
    if best_name is None:
        return f"{pc:#08x}"
    if best_delta == 0:
        return best_name
    return f"{best_name}+{best_delta:#x}"


def _resolve_actor(sidecar: dict, pc: int) -> str | None:
    for patch_id, info in sidecar["executable_entries"].items():
        for lo, hi in info["code_spans"]:
            if lo <= pc < hi:
                return patch_id
    for region in sidecar["regions"]:
        if region["patch"] == "harness" and region["address"] <= pc < (
            region["address"] + region["size"]
        ):
            return "harness"
        if region["kind"] == "hook" and region["address"] <= pc < (
            region["address"] + region["size"]
        ):
            return region["patch"]
    return None


def _is_in_spans(addr: int, width: int, spans: list[list[int]]) -> bool:
    for b in range(width):
        byte_addr = (addr + b) & 0x00FFFFFF
        if not any(lo <= byte_addr < hi for lo, hi in spans):
            return False
    return True


def _touches_span(addr: int, width: int, lo: int, hi: int) -> bool:
    return any(lo <= ((addr + b) & 0x00FFFFFF) < hi for b in range(width))


def _fmt_event(ev: dict, sidecar: dict) -> str:
    kind = ev["kind"]
    pc = ev["pc"]
    sym = _format_symbol(sidecar, pc)
    if kind in ("data_read", "data_write", "vector_read", "exc_read", "exc_write"):
        return (
            f"seq={ev['seq']} insn={ev['insn']} {kind}{ev['width'] * 8} "
            f"pc={pc:#08x}({sym}) addr={ev['addr']:#08x} val={ev['value']:#x}"
        )
    return (
        f"seq={ev['seq']} insn={ev['insn']} {kind} "
        f"pc={pc:#08x}({sym}) -> {ev['to_pc']:#08x} sp={ev['sp']:#08x}"
    )


def verify_lifecycle_scratch_contract(
    sidecar: dict,
    events: list[dict],
    summary: dict,
) -> dict:
    """Assert lifecycle-bus + scratch-bus contracts over an observed event stream.

    Returns a metrics dict with measured callback instruction/stack margins.
    """
    scenario = sidecar.get("scenario", "")
    board = sidecar.get("board", "main")

    if sidecar.get("schema_version") != SCHEMA_VERSION:
        raise ContractFailure(
            "contract.schema",
            f"unsupported sidecar schema_version {sidecar.get('schema_version')!r}",
            scenario=scenario,
            board=board,
            expected=str(SCHEMA_VERSION),
            actual=str(sidecar.get("schema_version")),
        )
    if sidecar.get("abis", {}).get("lifecycle-bus") != 1:
        raise ContractFailure(
            "contract.schema",
            "unsupported lifecycle-bus ABI",
            scenario=scenario,
            board=board,
            expected="1",
            actual=str(sidecar.get("abis", {}).get("lifecycle-bus")),
        )
    if sidecar.get("abis", {}).get("scratch-bus") != 1:
        raise ContractFailure(
            "contract.schema",
            "unsupported scratch-bus ABI",
            scenario=scenario,
            board=board,
            expected="1",
            actual=str(sidecar.get("abis", {}).get("scratch-bus")),
        )

    limits = sidecar["limits"]
    max_cb_insns = int(limits["max_callback_insns"])
    max_cb_stack = int(limits["max_callback_stack_bytes"])
    max_run_insns = int(limits["max_run_insns"])
    stack_floor = int(limits["stack_floor"])
    initial_sp = int(limits["initial_sp"])

    if int(summary["insns"]) > max_run_insns:
        raise ContractFailure(
            "budget.run_insns",
            f"total instructions {summary['insns']} exceeded run ceiling {max_run_insns}",
            scenario=scenario,
            board=board,
            expected=f"<= {max_run_insns}",
            actual=str(summary["insns"]),
        )

    bindings = sidecar["bindings"]
    hook_site = int(bindings["hook_site"])
    hook_cont = int(bindings["hook_continuation"])
    sched_stub = int(bindings["scheduler_stub"])
    lc_cancel = int(bindings["lifecycle_cancel"])
    lc_scheduler = int(sidecar["symbols"]["lifecycle-bus"]["_lc_scheduler"])
    scratch_api = bindings["scratch_api"]
    sb_acquire = int(scratch_api["acquire"])
    sb_inspect = int(scratch_api["inspect"])
    sb_finish = int(scratch_api["finish"])
    sb_confirm = int(scratch_api["confirm"])
    sb_hdr_lo, sb_hdr_hi = scratch_api["header_ram"]
    sb_pay_lo, sb_pay_hi = scratch_api["payload_ram"]

    # Map callback entry PC -> (slot_idx, patch_id, symbol)
    slot_by_entry: dict[int, tuple[int, str, str]] = {}
    for slot_str, info in bindings["lifecycle_slots"].items():
        slot_by_entry[int(info["entry"])] = (
            int(slot_str),
            info["patch"],
            info["symbol"],
        )

    # Instruction boundary sets per patch for executable entry checks
    insn_sets: dict[str, set[int]] = {
        pid: set(info["insn_addrs"])
        for pid, info in sidecar["executable_entries"].items()
    }

    # Dynamic state tracked across the stream
    recent: list[str] = []
    call_stack: list[dict] = []
    passes: list[dict] = []
    current_pass: dict | None = None
    active_callback: dict | None = None
    in_lc_wrapper = False

    # Scratch workspace model tracked purely from observed provider API + lifecycle events
    ws_phase = 0  # 0=uninitialized, 1=FREE, 2=ACTIVE, 3=CLEANUP
    ws_owner: int | None = None
    ws_gen = 0
    ws_token = 0
    ws_grant_size = 0
    ws_ttl = 0
    ws_reason = 0
    # Per-callback inspect grant (revoked on exit, confirm, phase/lease change, or other client)
    cb_inspected_owner: int | None = None
    cb_inspected_phase: int | None = None
    cb_confirmed_this_cb = False

    max_cb_insns_seen = 0
    max_cb_stack_seen = 0
    cb_metrics: list[dict] = []

    def fail(rule: str, msg: str, ev: dict, **kwargs) -> None:
        raise ContractFailure(
            rule,
            msg,
            scenario=scenario,
            board=board,
            pass_num=len(passes) if current_pass is not None else None,
            symbol=_format_symbol(sidecar, ev["pc"]),
            pc=ev["pc"],
            context=recent,
            **kwargs,
        )

    for ev in events:
        recent.append(_fmt_event(ev, sidecar))
        if len(recent) > 16:
            recent.pop(0)

        kind = ev["kind"]
        pc = ev["pc"]
        actor = _resolve_actor(sidecar, pc)

        if kind in ("call", "return", "jump", "bra_s", "syscall"):
            to_pc = ev["to_pc"]
            target_actor = _resolve_actor(sidecar, to_pc)

            # Reject control transfers originating from unattributed / non-executable addresses
            # (allow synthetic magic write syscall return from 0x0000c7).
            if actor is None and not (kind == "syscall" and pc == 0x0000C7):
                fail(
                    "exec.boundary",
                    f"control transfer {kind} originated from non-executable or unattributed PC {pc:#x}",
                    ev,
                    expected="executable patch or harness PC",
                    actual=f"{pc:#x}",
                )

            # Every control transfer target must land on a decoded patch instruction boundary,
            # the harness/stub code, or (for harness) the 0x0000c7 magic syscall.
            is_harness_syscall = (
                kind == "call" and to_pc == 0x0000C7 and actor == "harness"
            )
            if target_actor in insn_sets:
                if to_pc not in insn_sets[target_actor]:
                    fail(
                        "exec.boundary",
                        f"transfer to {to_pc:#x} in {target_actor} is not a decoded instruction boundary",
                        ev,
                        patch=target_actor,
                        expected="decoded instruction boundary in [place, text_end)",
                        actual=f"{to_pc:#x}",
                    )
            elif target_actor != "harness" and not is_harness_syscall:
                fail(
                    "exec.boundary",
                    f"transfer from {actor or 'unknown'} to non-executable or unattributed address {to_pc:#x}",
                    ev,
                    patch=actor,
                    expected="decoded instruction boundary or harness stub",
                    actual=f"{to_pc:#x}",
                )

            if kind == "call":
                frame = {
                    "caller_pc": pc,
                    "caller_actor": actor,
                    "target_pc": to_pc,
                    "target_actor": target_actor,
                    "ret_pc": ev["ret_pc"],
                    "entry_sp": ev["sp"],
                    "pre_sp": (ev["sp"] + 4) & 0x00FFFFFF,
                    "entry_er": list(ev["er"]),
                    "entry_ccr": ev["ccr"],
                    "entry_insn": ev["insn"],
                }
                call_stack.append(frame)

                # Track minimum SP inside active callback (includes callees + return addr)
                if active_callback is not None:
                    depth = active_callback["pre_sp"] - ev["sp"]
                    if depth > active_callback["max_stack"]:
                        active_callback["max_stack"] = depth

                # Pass start: harness calls installed hook at HOOK_ADDR
                if to_pc == hook_site:
                    current_pass = {
                        "pass_num": len(passes) + 1,
                        "sched_calls": 0,
                        "callbacks": [],
                        "post_stock_er": None,
                        "post_stock_ccr": None,
                        "wrapper_pre_sp": None,
                        "wrapper_returned": False,
                        "cancel_requests": [],
                    }
                    passes.append(current_pass)

                elif to_pc == lc_scheduler:
                    if current_pass is None:
                        fail(
                            "lifecycle.entry",
                            "_lc_scheduler called outside a hook pass",
                            ev,
                            patch="lifecycle-bus",
                        )
                    if in_lc_wrapper:
                        fail(
                            "lifecycle.recursion",
                            "recursive entry into _lc_scheduler",
                            ev,
                            patch="lifecycle-bus",
                        )
                    in_lc_wrapper = True
                    current_pass["wrapper_pre_sp"] = frame["pre_sp"]

                elif to_pc == sched_stub:
                    if current_pass is None:
                        fail(
                            "lifecycle.scheduler",
                            "stock scheduler called outside pass",
                            ev,
                            patch="lifecycle-bus",
                        )
                    if current_pass["callbacks"]:
                        fail(
                            "lifecycle.scheduler_order",
                            "stock scheduler called after lifecycle callbacks",
                            ev,
                            patch="lifecycle-bus",
                        )
                    current_pass["sched_calls"] += 1

                elif to_pc == lc_cancel:
                    reason = ev["er"][0] & 0xFF
                    if current_pass is not None:
                        current_pass["cancel_requests"].append(
                            {
                                "reason": reason,
                                "caller": active_callback["patch"]
                                if active_callback
                                else actor,
                                "during_event": active_callback["event_name"]
                                if active_callback
                                else None,
                            }
                        )

                elif to_pc in slot_by_entry:
                    slot_idx, cb_patch, cb_sym = slot_by_entry[to_pc]
                    if current_pass is None or not in_lc_wrapper:
                        fail(
                            "lifecycle.dispatch",
                            f"callback {cb_patch} slot {slot_idx} invoked outside _lc_scheduler",
                            ev,
                            patch=cb_patch,
                        )
                    if active_callback is not None:
                        fail(
                            "lifecycle.recursion",
                            f"recursive callback dispatch into {cb_patch} slot {slot_idx} "
                            f"while {active_callback['patch']} slot {active_callback['slot']} is active",
                            ev,
                            patch=cb_patch,
                        )
                    if current_pass["sched_calls"] != 1:
                        fail(
                            "lifecycle.scheduler_order",
                            f"callback {cb_patch} slot {slot_idx} ran before stock scheduler completed",
                            ev,
                            patch=cb_patch,
                            expected="1 stock scheduler call first",
                            actual=str(current_pass["sched_calls"]),
                        )
                    r0l = ev["er"][0] & 0xFF
                    r0h = (ev["er"][0] >> 8) & 0xFF
                    ev_name = LIFECYCLE_EVENT_NAMES.get(r0l, f"EVENT({r0l})")
                    # Revoke any previous client's inspect right on entering another client
                    cb_inspected_owner = None
                    cb_inspected_phase = None
                    cb_confirmed_this_cb = False
                    active_callback = {
                        "slot": slot_idx,
                        "patch": cb_patch,
                        "symbol": cb_sym,
                        "event": r0l,
                        "event_name": ev_name,
                        "reason": r0h,
                        "call_depth": len(call_stack),
                        "entry_insn": ev["insn"],
                        "entry_sp": ev["sp"],
                        "pre_sp": frame["pre_sp"],
                        "entry_er4_6": list(ev["er"][4:7]),
                        "max_stack": frame["pre_sp"] - ev["sp"],  # includes return addr
                        "returned": False,
                    }
                    current_pass["callbacks"].append(active_callback)

                elif to_pc in (sb_acquire, sb_inspect, sb_finish, sb_confirm):
                    # Validate scratch API call arguments
                    frame["scratch_call"] = {
                        "api": to_pc,
                        "er0": ev["er"][0],
                        "er1": ev["er"][1],
                        "er2": ev["er"][2],
                        "caller_patch": active_callback["patch"]
                        if active_callback
                        else actor,
                    }
                    if to_pc == sb_acquire:
                        caller = frame["scratch_call"]["caller_patch"]
                        client_cfg = sidecar["workspace_clients"].get(caller)
                        if client_cfg is None:
                            fail(
                                "scratch.undeclared_client",
                                f"{caller} called scratch acquire without declared workspace client config",
                                ev,
                                patch=caller,
                            )
                        req_owner = ev["er"][0]
                        req_size = ev["er"][1]
                        req_ttl = ev["er"][2]
                        if req_owner != client_cfg["owner"]:
                            fail(
                                "scratch.owner",
                                f"{caller} requested owner {req_owner}, declared owner {client_cfg['owner']}",
                                ev,
                                patch=caller,
                                expected=str(client_cfg["owner"]),
                                actual=str(req_owner),
                            )
                        if not (1 <= req_size <= client_cfg["max_size"]):
                            fail(
                                "scratch.size",
                                f"{caller} requested {req_size} bytes, declared max {client_cfg['max_size']}",
                                ev,
                                patch=caller,
                                expected=f"1..{client_cfg['max_size']}",
                                actual=str(req_size),
                            )
                        if req_ttl < 1 or req_ttl > 65535:
                            fail(
                                "scratch.ttl",
                                f"{caller} requested invalid TTL {req_ttl}",
                                ev,
                                patch=caller,
                            )

            elif kind == "return":
                if not call_stack:
                    fail(
                        "contract.unmatched_return",
                        f"return to {to_pc:#x} with empty call stack",
                        ev,
                        patch=actor,
                    )
                frame = call_stack.pop()
                if to_pc != frame["ret_pc"]:
                    fail(
                        "contract.unmatched_return",
                        f"return target {to_pc:#x} does not match expected return PC {frame['ret_pc']:#x}",
                        ev,
                        patch=frame["target_actor"],
                        expected=f"{frame['ret_pc']:#x}",
                        actual=f"{to_pc:#x}",
                    )
                if ev["sp"] != frame["pre_sp"]:
                    fail(
                        "abi.sp_balance",
                        f"SP unbalanced across {frame['target_actor']} return",
                        ev,
                        patch=frame["target_actor"],
                        expected=f"{frame['pre_sp']:#x}",
                        actual=f"{ev['sp']:#x}",
                    )

                # Stock scheduler return captures exact post-stock ER0-6 and CCR
                if frame["target_pc"] == sched_stub and current_pass is not None:
                    current_pass["post_stock_er"] = list(ev["er"][:7])
                    current_pass["post_stock_ccr"] = ev["ccr"]

                # Lifecycle wrapper return checks full post-stock restoration!
                elif frame["target_pc"] == lc_scheduler and current_pass is not None:
                    in_lc_wrapper = False
                    if ev["er"][:7] != current_pass["post_stock_er"]:
                        fail(
                            "lifecycle.restore_regs",
                            "_lc_scheduler did not restore post-stock ER0-ER6",
                            ev,
                            patch="lifecycle-bus",
                            expected=str(
                                [hex(x) for x in current_pass["post_stock_er"]]
                            ),
                            actual=str([hex(x) for x in ev["er"][:7]]),
                        )
                    if ev["ccr"] != current_pass["post_stock_ccr"]:
                        fail(
                            "lifecycle.restore_ccr",
                            "_lc_scheduler did not restore post-stock CCR",
                            ev,
                            patch="lifecycle-bus",
                            expected=f"{current_pass['post_stock_ccr']:#x}",
                            actual=f"{ev['ccr']:#x}",
                        )
                    if to_pc != hook_cont:
                        fail(
                            "lifecycle.continuation",
                            f"_lc_scheduler returned to {to_pc:#x} instead of hook continuation {hook_cont:#x}",
                            ev,
                            patch="lifecycle-bus",
                            expected=f"{hook_cont:#x}",
                            actual=f"{to_pc:#x}",
                        )
                    current_pass["wrapper_returned"] = True

                # Scratch API return updates host lease state
                elif "scratch_call" in frame:
                    sc = frame["scratch_call"]
                    api = sc["api"]
                    if api == sb_acquire:
                        tok = ev["er"][0]
                        if tok != 0:
                            ws_phase = 2  # ACTIVE
                            ws_owner = tok & 0xFF
                            ws_gen = (tok >> 8) & 0xFFFFFF
                            ws_token = tok
                            ws_grant_size = sc["er1"]
                            ws_ttl = sc["er2"]
                            ws_reason = 0
                            cb_inspected_owner = None
                            cb_inspected_phase = None
                    elif api == sb_inspect:
                        phase_ret = ev["er"][0]
                        ptr_ret = ev["er"][1] & 0x00FFFFFF
                        reason_ret = ev["er"][2] & 0xFF
                        if (
                            phase_ret in (2, 3)
                            and ptr_ret == sb_pay_lo
                            and sc["er0"] == ws_token
                            and reason_ret == ws_reason
                        ):
                            cb_inspected_owner = ws_owner
                            cb_inspected_phase = phase_ret
                        else:
                            cb_inspected_owner = None
                            cb_inspected_phase = None
                    elif api == sb_finish:
                        if ev["er"][0] == 1:
                            ws_phase = 3  # CLEANUP
                            ws_reason = sc["er1"] & 0xFF
                            cb_inspected_owner = None
                            cb_inspected_phase = None
                    elif api == sb_confirm:
                        if ev["er"][0] == 1:
                            ws_phase = 1  # FREE
                            ws_owner = None
                            ws_token = 0
                            ws_grant_size = 0
                            ws_ttl = 0
                            ws_reason = 0
                            cb_inspected_owner = None
                            cb_inspected_phase = None
                            cb_confirmed_this_cb = True

                # Callback return: check ER4-6, SP, instruction/stack budgets, revoke lease view
                if (
                    active_callback is not None
                    and len(call_stack) == active_callback["call_depth"] - 1
                ):
                    cb = active_callback
                    cb["returned"] = True
                    cb_insns = ev["insn"] - cb["entry_insn"]
                    cb["insns"] = cb_insns
                    if ev["er"][4:7] != cb["entry_er4_6"]:
                        fail(
                            "abi.callee_saved",
                            f"{cb['patch']} slot {cb['slot']} {cb['event_name']} clobbered ER4-ER6",
                            ev,
                            patch=cb["patch"],
                            entry=f"slot {cb['slot']} {cb['event_name']}",
                            expected=str([hex(x) for x in cb["entry_er4_6"]]),
                            actual=str([hex(x) for x in ev["er"][4:7]]),
                        )
                    if cb_insns > max_cb_insns:
                        fail(
                            "budget.callback_insns",
                            f"{cb['patch']} slot {cb['slot']} {cb['event_name']} used {cb_insns} insns",
                            ev,
                            patch=cb["patch"],
                            entry=f"slot {cb['slot']} {cb['event_name']}",
                            expected=f"<= {max_cb_insns}",
                            actual=str(cb_insns),
                        )
                    if cb["max_stack"] > max_cb_stack:
                        fail(
                            "budget.callback_stack",
                            f"{cb['patch']} slot {cb['slot']} {cb['event_name']} used {cb['max_stack']} stack bytes",
                            ev,
                            patch=cb["patch"],
                            entry=f"slot {cb['slot']} {cb['event_name']}",
                            expected=f"<= {max_cb_stack}",
                            actual=str(cb["max_stack"]),
                        )

                    # Update scratch state for slot 0 supervisor lifecycle events
                    if cb["patch"] == "scratch-bus":
                        if cb["event"] == 0:  # INIT
                            ws_phase = 1  # FREE
                            ws_owner = None
                            ws_token = 0
                            ws_grant_size = 0
                            ws_ttl = 0
                            ws_reason = 0
                        elif cb["event"] == 2 and ws_phase == 2:  # CANCEL
                            ws_phase = 3  # CLEANUP
                            ws_reason = cb["reason"]
                        elif cb["event"] == 1 and ws_phase == 2:  # TICK
                            ws_ttl -= 1
                            if ws_ttl <= 0:
                                ws_phase = 3
                                ws_reason = 255

                    max_cb_insns_seen = max(max_cb_insns_seen, cb_insns)
                    max_cb_stack_seen = max(max_cb_stack_seen, cb["max_stack"])
                    cb_metrics.append(
                        {
                            "pass": len(passes),
                            "slot": cb["slot"],
                            "patch": cb["patch"],
                            "event": cb["event_name"],
                            "insns": cb_insns,
                            "stack_bytes": cb["max_stack"],
                        }
                    )
                    # Revoke inspect grant upon callback exit
                    cb_inspected_owner = None
                    cb_inspected_phase = None
                    cb_confirmed_this_cb = False
                    active_callback = None

            elif kind == "syscall":
                if not call_stack:
                    fail(
                        "contract.unmatched_return",
                        "syscall return with empty call stack",
                        ev,
                    )
                frame = call_stack.pop()
                if to_pc != frame["ret_pc"]:
                    fail(
                        "contract.unmatched_return",
                        f"syscall return {to_pc:#x} != expected {frame['ret_pc']:#x}",
                        ev,
                    )

        elif kind in ("data_read", "data_write"):
            addr = ev["addr"]
            width = ev["width"]
            if actor is None:
                fail(
                    "contract.unknown_attribution",
                    f"{kind}{width * 8} at {addr:#x} from unattributed PC {pc:#x}",
                    ev,
                    access_kind=kind,
                    width=width,
                    addr=addr,
                )

            # Track stack depth if access writes to stack frame during active callback
            if (
                active_callback is not None
                and kind == "data_write"
                and stack_floor <= addr < initial_sp
            ):
                depth = active_callback["pre_sp"] - addr
                if depth > active_callback["max_stack"]:
                    active_callback["max_stack"] = depth

            # Check scratch header & payload contract for all non-provider actors
            if actor not in ("scratch-bus", "harness"):
                if (
                    _touches_span(addr, width, sb_hdr_lo, sb_hdr_hi)
                    and kind == "data_write"
                ):
                    fail(
                        "scratch.header",
                        f"{actor} wrote scratch header at {addr:#x} (width={width}); "
                        "only scratch-bus may write header",
                        ev,
                        patch=actor,
                        entry=(
                            f"slot {active_callback['slot']} {active_callback['event_name']}"
                            if active_callback
                            else None
                        ),
                        access_kind=kind,
                        width=width,
                        addr=addr,
                        expected="scratch-bus only",
                        actual=f"{actor} {kind}{width * 8} @ {addr:#x}",
                    )

                if _touches_span(addr, width, sb_pay_lo, sb_pay_hi):
                    entry_label = (
                        f"slot {active_callback['slot']} {active_callback['event_name']}"
                        if active_callback
                        else "outside-callback"
                    )
                    off = addr - sb_pay_lo
                    op_desc = (
                        f"{'write' if kind == 'data_write' else 'read'}{width * 8}"
                    )
                    client_cfg = sidecar["workspace_clients"].get(actor)
                    if (
                        active_callback is None
                        or client_cfg is None
                        or cb_inspected_owner != client_cfg["owner"]
                        or cb_inspected_phase not in (2, 3)
                        or ws_phase not in (2, 3)
                        or ws_owner != client_cfg["owner"]
                    ):
                        rule = (
                            "scratch.use_after_confirm"
                            if cb_confirmed_this_cb
                            else "scratch.no_lease"
                        )
                        fail(
                            rule,
                            f"{actor} {entry_label}, {op_desc} at payload+{off} ({addr:#x}) "
                            f"without an active inspected lease (phase={ws_phase})",
                            ev,
                            patch=actor,
                            entry=entry_label,
                            access_kind=kind,
                            width=width,
                            addr=addr,
                            expected="active inspected lease in current callback",
                            actual=f"{op_desc} at payload+{off} after release/without inspect",
                        )
                    allowed_hi = sb_pay_lo + ws_grant_size
                    if not _is_in_spans(addr, width, [[sb_pay_lo, allowed_hi]]):
                        fail(
                            "scratch.bounds",
                            f"{actor} {entry_label}, {op_desc} at payload+{off}; "
                            f"allowed [0,{ws_grant_size}), owner {ws_owner} generation {ws_gen}",
                            ev,
                            patch=actor,
                            entry=entry_label,
                            access_kind=kind,
                            width=width,
                            addr=addr,
                            expected=f"[0,{ws_grant_size})",
                            actual=f"payload+{off}..payload+{off + width}",
                        )

            # Deny undeclared writes by patch actors outside own RAM, active stack, or active lease
            if actor != "harness" and kind == "data_write":
                allowed_write_spans = list(sidecar["allocations"][actor]["ram"])
                # Allow writes inside current stack frame (never above callback's own entry_sp)
                stack_hi = (
                    active_callback["entry_sp"]
                    if active_callback is not None
                    else initial_sp
                )
                allowed_write_spans.append([stack_floor, stack_hi])
                if (
                    actor in sidecar["workspace_clients"]
                    and cb_inspected_owner
                    == sidecar["workspace_clients"][actor]["owner"]
                    and ws_phase in (2, 3)
                ):
                    allowed_write_spans.append([sb_pay_lo, sb_pay_lo + ws_grant_size])
                if not _is_in_spans(addr, width, allowed_write_spans):
                    fail(
                        "memory.undeclared_write",
                        f"{actor} wrote {width} byte(s) at {addr:#x} outside declared RAM/stack/lease",
                        ev,
                        patch=actor,
                        access_kind=kind,
                        width=width,
                        addr=addr,
                        expected=str(
                            [[hex(a), hex(b)] for a, b in allowed_write_spans]
                        ),
                        actual=f"[{addr:#x}, {addr + width:#x})",
                    )

    if call_stack:
        raise ContractFailure(
            "contract.unmatched_return",
            f"{len(call_stack)} unclosed call frame(s) remained at end of run",
            scenario=scenario,
            board=board,
            context=recent,
        )

    # Verify exact scenario expectations across all passes
    expected_passes = sidecar.get("expected_passes", [])
    if len(passes) != len(expected_passes):
        raise ContractFailure(
            "lifecycle.pass_count",
            f"expected {len(expected_passes)} passes, observed {len(passes)}",
            scenario=scenario,
            board=board,
            expected=str(len(expected_passes)),
            actual=str(len(passes)),
            context=recent,
        )

    for p_obs, p_exp in zip(passes, expected_passes, strict=True):
        pnum = p_obs["pass_num"]
        if p_obs["sched_calls"] != 1:
            raise ContractFailure(
                "lifecycle.scheduler_count",
                f"pass {pnum}: expected 1 stock scheduler call, observed {p_obs['sched_calls']}",
                scenario=scenario,
                board=board,
                pass_num=pnum,
                expected="1",
                actual=str(p_obs["sched_calls"]),
            )
        if not p_obs["wrapper_returned"]:
            raise ContractFailure(
                "lifecycle.missing_hit",
                f"pass {pnum}: _lc_scheduler never returned to continuation",
                scenario=scenario,
                board=board,
                pass_num=pnum,
            )
        got_cbs = [
            (cb["slot"], cb["patch"], cb["event_name"], cb["reason"], cb["returned"])
            for cb in p_obs["callbacks"]
        ]
        want_cbs = [
            (c["slot"], c["patch"], c["event"], c["reason"], True)
            for c in p_exp["callbacks"]
        ]
        if got_cbs != want_cbs:
            raise ContractFailure(
                "lifecycle.missing_hit",
                f"pass {pnum}: observed callback sequence did not match contract",
                scenario=scenario,
                board=board,
                pass_num=pnum,
                expected=str(want_cbs),
                actual=str(got_cbs),
            )

    if ws_phase != 1:
        raise ContractFailure(
            "scratch.end_state",
            f"expected workspace to end FREE (1), ended in phase {ws_phase}",
            scenario=scenario,
            board=board,
            expected="FREE (1)",
            actual=str(ws_phase),
        )

    return {
        "total_insns": int(summary["insns"]),
        "run_insn_ceiling": max_run_insns,
        "max_callback_insns": max_cb_insns_seen,
        "callback_insn_ceiling": max_cb_insns,
        "max_callback_stack_bytes": max_cb_stack_seen,
        "callback_stack_ceiling": max_cb_stack,
        "events_emitted": int(summary["events_emitted"]),
        "callbacks": cb_metrics,
    }


def _default_expected_passes() -> list[dict]:
    return [
        {
            "pass": 1,
            "slow_pulse": False,
            "callbacks": [
                {"slot": 0, "patch": "scratch-bus", "event": "INIT", "reason": 0},
                {"slot": 1, "patch": "test-borrower", "event": "INIT", "reason": 0},
            ],
        },
        {"pass": 2, "slow_pulse": False, "callbacks": []},
        {
            "pass": 3,
            "slow_pulse": True,
            "callbacks": [
                {"slot": 0, "patch": "scratch-bus", "event": "TICK", "reason": 0},
                {"slot": 1, "patch": "test-borrower", "event": "TICK", "reason": 0},
            ],
        },
        {
            "pass": 4,
            "slow_pulse": False,
            "callbacks": [
                {"slot": 0, "patch": "scratch-bus", "event": "CANCEL", "reason": 7},
                {"slot": 1, "patch": "test-borrower", "event": "CANCEL", "reason": 7},
                {"slot": 0, "patch": "scratch-bus", "event": "CLEANUP", "reason": 7},
                {"slot": 1, "patch": "test-borrower", "event": "CLEANUP", "reason": 7},
            ],
        },
    ]


def _build_erased_unused_slots(occupied_slots: set[int]) -> list[LinkedRegion]:
    regions: list[LinkedRegion] = []
    for slot in range(8):
        if slot in occupied_slots:
            continue
        regions.append(
            LinkedRegion(
                patch="lifecycle-bus",
                kind="erased_slots",
                address=LC_HANDLERS_BASE + slot * PTR_SIZE,
                data=b"\xff\xff\xff\xff",
                text_end=LC_HANDLERS_BASE + slot * PTR_SIZE,
            )
        )
    return regions


def _run_elf(
    sim: Path,
    elf_path: Path,
    *,
    watches_path: Path | None = None,
    events_path: Path | None = None,
) -> subprocess.CompletedProcess[bytes]:
    cmd = [
        str(sim),
        "--h8300sx",
        "--strict",
        "--stack-floor",
        f"{STACK_FLOOR:#x}",
    ]
    if watches_path is not None and events_path is not None:
        cmd.extend(["--observe", str(watches_path), "--events", str(events_path)])
    cmd.append(str(elf_path))
    return subprocess.run(
        cmd,
        capture_output=True,
        timeout=SUBPROCESS_TIMEOUT_S,
        check=False,
    )


def _provider_region_fingerprints(artifacts: list[LinkedArtifact]) -> list[tuple]:
    out = []
    for art in artifacts:
        out.append(
            (
                art.patch_id,
                art.board,
                art.ram_spans,
                art.slot_spans,
                art.fram_spans,
                tuple((r.kind, r.address, r.size, r.sha256) for r in art.regions),
            )
        )
    return out


def run_lifecycle_scratch_suite(
    root: Path,
    bindir: Path,
    sim: Path,
    *,
    gcc_image: str | None = None,
) -> dict:
    """Run the stock-free lifecycle-bus + scratch-bus contract suite end-to-end."""
    probe_observer_support(sim)

    lc_art = collect_linked_patch(
        root / "patches" / "lifecycle-bus", bindir, board="main", gcc_image=gcc_image
    )
    sb_art = collect_linked_patch(
        root / "patches" / "scratch-bus", bindir, board="main", gcc_image=gcc_image
    )
    provider_fp = _provider_region_fingerprints([lc_art, sb_art])
    stub_regions = list(link_harness_stubs(bindir))
    expected_passes = _default_expected_passes()

    def build_case(
        scenario: str, *, fault: str | None = None, include_slot_ptr: bool = True
    ) -> tuple[bytes, dict, LinkedArtifact]:
        borrower = link_test_borrower(
            bindir, fault=fault, include_slot_ptr=include_slot_ptr
        )
        occupied = {0}
        if include_slot_ptr:
            occupied.add(BORROWER_SLOT)
        erased = _build_erased_unused_slots(occupied)
        extra = [*stub_regions, *erased]
        sidecar = build_sidecar(
            scenario=scenario,
            artifacts=[lc_art, sb_art, borrower],
            extra_regions=extra,
            workspace_clients={
                "test-borrower": {
                    "lifecycle_slot": BORROWER_SLOT,
                    "owner": BORROWER_OWNER,
                    "max_size": BORROWER_MAX_SIZE,
                }
            },
            expected_passes=expected_passes,
        )
        all_regions = [*lc_art.regions, *sb_art.regions, *borrower.regions, *extra]
        elf_bytes = build_synthetic_elf(HARNESS_ADDR, all_regions)
        return elf_bytes, sidecar, borrower

    with tempfile.TemporaryDirectory(prefix="ft891-contract-run-") as tmp:
        work = Path(tmp)

        # 1. Passing case: compare observer OFF vs ON + assert all contracts
        pass_elf_bytes, pass_sidecar, _ = build_case("lifecycle-scratch:pass")
        pass_elf = work / "pass.elf"
        pass_watches = work / "pass.watches"
        pass_events = work / "pass.ndjson"
        pass_sidecar_path = work / "pass.sidecar.json"
        pass_elf.write_bytes(pass_elf_bytes)
        pass_watches.write_text(build_watch_spec(pass_sidecar), encoding="utf-8")
        pass_sidecar_path.write_text(
            json.dumps(pass_sidecar, indent=2), encoding="utf-8"
        )

        verify_elf_matches_sidecar(pass_elf_bytes, pass_sidecar)

        res_off = _run_elf(sim, pass_elf)
        res_on = _run_elf(
            sim, pass_elf, watches_path=pass_watches, events_path=pass_events
        )
        if res_off.returncode != 0 or res_on.returncode != 0:
            raise ContractFailure(
                "runner.exit",
                f"passing case failed (off={res_off.returncode} stderr={res_off.stderr!r}, "
                f"on={res_on.returncode} stderr={res_on.stderr!r})",
                scenario="lifecycle-scratch:pass",
            )
        if res_off.stdout != res_on.stdout or res_off.stderr != res_on.stderr:
            raise ContractFailure(
                "observer.parity",
                "guest stdout/stderr differed between observer OFF and ON",
                scenario="lifecycle-scratch:pass",
                expected=repr((res_off.stdout, res_off.stderr)),
                actual=repr((res_on.stdout, res_on.stderr)),
            )
        # Verify final guest state reported by harness: phase=FREE(1), reason=7, payload[3]=0x33
        expected_stdout = bytes([1, 7, 0, 0, 0, 0x33, 0, 0, 0, 0])
        if res_off.stdout != expected_stdout:
            raise ContractFailure(
                "scenario.final_payload",
                "unexpected final guest payload on passing case",
                scenario="lifecycle-scratch:pass",
                expected=expected_stdout.hex(),
                actual=res_off.stdout.hex(),
            )

        raw_pass_stream = pass_events.read_text(encoding="utf-8")
        _, pass_ev_list, pass_summary = parse_event_stream(
            raw_pass_stream, scenario="lifecycle-scratch:pass"
        )
        metrics = verify_lifecycle_scratch_contract(
            pass_sidecar, pass_ev_list, pass_summary
        )

        # Measure paired host overhead (median of 5 warm runs, informational only)
        off_times: list[float] = []
        on_times: list[float] = []
        for _ in range(5):
            t0 = time.perf_counter()
            r0 = _run_elf(sim, pass_elf)
            off_times.append(time.perf_counter() - t0)
            t1 = time.perf_counter()
            r1 = _run_elf(
                sim, pass_elf, watches_path=pass_watches, events_path=pass_events
            )
            on_times.append(time.perf_counter() - t1)
            if r0.returncode != 0 or r1.returncode != 0:
                raise ContractFailure("runner.exit", "warm timing run failed")
        off_times.sort()
        on_times.sort()
        metrics["host_median_off_ms"] = round(off_times[2] * 1000.0, 2)
        metrics["host_median_on_ms"] = round(on_times[2] * 1000.0, 2)

        # 2. One-change negative fixtures (must pass unobserved with IDENTICAL payload,
        #    and fail with the exact rule, actor, PC, access kind, and width when observed!)
        negative_cases = (
            (
                "oob_read",
                "scratch.bounds",
                "_tb_fault_oob_read",
                "data_read",
                1,
                SB_PAYLOAD_START + 4,
            ),
            (
                "restored_write",
                "scratch.bounds",
                "_tb_fault_restored_write",
                "data_write",
                1,
                SB_PAYLOAD_START + 4,
            ),
            (
                "use_after_confirm",
                "scratch.use_after_confirm",
                "_tb_fault_use_after_confirm",
                "data_write",
                1,
                SB_PAYLOAD_START,
            ),
        )
        for (
            fault_name,
            want_rule,
            fault_sym,
            want_kind,
            want_width,
            want_addr,
        ) in negative_cases:
            scenario = f"lifecycle-scratch:neg-{fault_name}"
            neg_elf_bytes, neg_sidecar, neg_borrower = build_case(
                scenario, fault=fault_name
            )
            # Confirm provider bytes are 100% identical across all runs
            if _provider_region_fingerprints([lc_art, sb_art]) != provider_fp:
                raise ContractFailure(
                    "provider.drift", "provider bytes changed between runs"
                )
            verify_elf_matches_sidecar(neg_elf_bytes, neg_sidecar)

            neg_elf = work / f"{fault_name}.elf"
            neg_watches = work / f"{fault_name}.watches"
            neg_events = work / f"{fault_name}.ndjson"
            neg_elf.write_bytes(neg_elf_bytes)
            neg_watches.write_text(build_watch_spec(neg_sidecar), encoding="utf-8")

            # Unobserved: MUST complete normally with identical final payload!
            unobs = _run_elf(sim, neg_elf)
            if unobs.returncode != 0 or unobs.stdout != res_off.stdout:
                raise ContractFailure(
                    "negative.unobserved_mismatch",
                    f"{scenario} failed or changed final payload without observation",
                    scenario=scenario,
                    expected=f"exit=0 stdout={res_off.stdout.hex()}",
                    actual=f"exit={unobs.returncode} stdout={unobs.stdout.hex()}",
                )

            # Observed: MUST fail with the exact expected rule, actor, PC, kind, width!
            obs_res = _run_elf(
                sim, neg_elf, watches_path=neg_watches, events_path=neg_events
            )
            if obs_res.returncode != 0:
                raise ContractFailure(
                    "runner.exit",
                    f"{scenario} runner exited {obs_res.returncode} before contract check",
                    scenario=scenario,
                )
            _, neg_evs, neg_sum = parse_event_stream(
                neg_events.read_text(encoding="utf-8"), scenario=scenario
            )
            try:
                verify_lifecycle_scratch_contract(neg_sidecar, neg_evs, neg_sum)
            except ContractFailure as exc:
                fault_label_pc = neg_borrower.symbols[fault_sym]
                # Faulting store/load is at fault_label_pc (oob_read) or right after setup mov (restored_write / use_after_confirm)
                if exc.rule != want_rule:
                    raise ContractFailure(
                        "negative.wrong_rule",
                        f"{scenario} failed with wrong rule",
                        scenario=scenario,
                        expected=want_rule,
                        actual=f"{exc.rule}: {exc}",
                    ) from exc
                if (
                    exc.patch != "test-borrower"
                    or exc.access_kind != want_kind
                    or exc.width != want_width
                    or exc.addr != want_addr
                    or exc.pc != fault_label_pc
                ):
                    raise ContractFailure(
                        "negative.wrong_attribution",
                        f"{scenario} failure attribution mismatch: {exc}",
                        scenario=scenario,
                        expected=f"patch=test-borrower kind={want_kind} width={want_width} addr={want_addr:#x} pc={fault_label_pc:#x}",
                        actual=f"patch={exc.patch} kind={exc.access_kind} width={exc.width} addr={exc.addr} pc={exc.pc}",
                    ) from exc
            else:
                raise ContractFailure(
                    "negative.missed",
                    f"{scenario} unexpectedly passed contract checks!",
                    scenario=scenario,
                    expected=want_rule,
                    actual="PASS",
                )

        # 3. Missing callback negative check (slot 1 erased -> must fail lifecycle.missing_hit)
        miss_elf_bytes, miss_sidecar, _ = build_case(
            "lifecycle-scratch:neg-missing-callback", include_slot_ptr=False
        )
        miss_elf = work / "missing_cb.elf"
        miss_watches = work / "missing_cb.watches"
        miss_events = work / "missing_cb.ndjson"
        miss_elf.write_bytes(miss_elf_bytes)
        miss_watches.write_text(build_watch_spec(miss_sidecar), encoding="utf-8")
        miss_res = _run_elf(
            sim, miss_elf, watches_path=miss_watches, events_path=miss_events
        )
        if miss_res.returncode != 0:
            raise ContractFailure(
                "runner.exit",
                f"missing-callback fixture exited {miss_res.returncode}",
                scenario="lifecycle-scratch:neg-missing-callback",
            )
        _, miss_evs, miss_sum = parse_event_stream(
            miss_events.read_text(encoding="utf-8"),
            scenario="lifecycle-scratch:neg-missing-callback",
        )
        try:
            verify_lifecycle_scratch_contract(miss_sidecar, miss_evs, miss_sum)
        except ContractFailure as exc:
            if exc.rule != "lifecycle.missing_hit":
                raise ContractFailure(
                    "negative.wrong_rule",
                    f"missing-callback failed with {exc.rule} instead of lifecycle.missing_hit",
                ) from exc
        else:
            raise ContractFailure(
                "negative.missed", "missing-callback unexpectedly passed!"
            )

        # 4. Mismatched image hash negative check
        tampered = bytearray(pass_elf_bytes)
        tampered[-1] ^= 0xFF
        try:
            verify_elf_matches_sidecar(bytes(tampered), pass_sidecar)
        except ContractFailure as exc:
            if exc.rule != "image.hash":
                raise ContractFailure(
                    "negative.wrong_rule",
                    f"tampered image failed with {exc.rule} instead of image.hash",
                ) from exc
        else:
            raise ContractFailure(
                "negative.missed",
                "tampered image unexpectedly passed image verification!",
            )

        # 5. Truncated stream negative check
        truncated_lines = raw_pass_stream.splitlines()[:-1]
        try:
            parse_event_stream(
                "\n".join(truncated_lines) + "\n",
                scenario="lifecycle-scratch:neg-truncated",
            )
        except ContractFailure as exc:
            if exc.rule != "stream.truncated":
                raise ContractFailure(
                    "negative.wrong_rule",
                    f"truncated stream failed with {exc.rule} instead of stream.truncated",
                ) from exc
        else:
            raise ContractFailure(
                "negative.missed", "truncated stream unexpectedly passed!"
            )

    return metrics

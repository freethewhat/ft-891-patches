"""Boot complete files from the kit. This does not model an interrupted write."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from tools.acceptance import RadioTestCase
from tools.bench_kit import BENCH_STAGES, build_bench_kit, ensure_outside_vcs


class BenchKitAcceptanceTests(RadioTestCase):
    _mains: dict[str, bytes]
    _panels: dict[str, bytes]

    @classmethod
    def stack_images(cls, session):
        # Bench-kit pairs boot emitted board images directly; skip the unused stock build.
        return b"", b""

    @classmethod
    def stack_snapshot(cls, session):
        # Bench-kit pairs boot emitted board images directly; skip the unused stock boot.
        return b""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        session = cls._session
        with tempfile.TemporaryDirectory(prefix="ft891-pairs-") as tmp:
            root = ensure_outside_vcs(Path(tmp))
            main, panel = root / "main.bin", root / "panel.bin"
            main.write_bytes(session.stock_main)
            panel.write_bytes(session.stock_panel)
            kit = root / "kit"
            build_bench_kit(
                out_dir=kit,
                main_path=main,
                panel_path=panel,
                flash_dir=session.flash_patches_dir,
                gcc_image=session.gcc_image,
            )
            main_file = "AH065_M_V0110.bin"
            panel_file = "AH065_P_V0101.bin"
            commands = (kit / "BENCH_COMMANDS.md").read_text(encoding="utf-8")
            checksums = (kit / "SHA256SUMS.txt").read_text(encoding="utf-8")
            for name, expected in (
                (main_file, "0x060165E8"),
                (panel_file, "0x076605CC"),
            ):
                if f"| `stock/{name}` | `{expected}` |" not in commands:
                    raise AssertionError(
                        f"missing {name} checksum in BENCH_COMMANDS.md"
                    )
                if (
                    f"# Expected 0x4B User MAT {expected}  stock/{name}"
                    not in checksums
                ):
                    raise AssertionError(f"missing {name} User MAT in SHA256SUMS.txt")
            mains = {"stock": (kit / "stock" / main_file).read_bytes()}
            panels = {"stock": (kit / "stock" / panel_file).read_bytes()}
            if (
                hashlib.sha256(mains["stock"]).hexdigest()
                != hashlib.sha256(session.stock_main).hexdigest()
            ):
                raise AssertionError("stock MAIN SHA-256 mismatch")
            if (
                hashlib.sha256(panels["stock"]).hexdigest()
                != hashlib.sha256(session.stock_panel).hexdigest()
            ):
                raise AssertionError("stock PANEL SHA-256 mismatch")
            for stage in BENCH_STAGES:
                if stage.upstream_patches and session.flash_patches_dir is None:
                    continue
                folder = kit / "stages" / stage.slug
                # Independently linked acceptance stack catches swapped or stale files.
                expected_main, expected_panel = session.build_stack(
                    stage.local_patches, stage.upstream_patches
                )
                mains[stage.slug] = (folder / main_file).read_bytes()
                if (
                    hashlib.sha256(mains[stage.slug]).hexdigest()
                    != hashlib.sha256(expected_main).hexdigest()
                ):
                    raise AssertionError(f"{stage.slug}: MAIN SHA-256 mismatch")
                if mains[stage.slug] == session.stock_main:
                    raise AssertionError(f"{stage.slug}: MAIN unchanged from stock")
                if stage.panel_patches:
                    panels[stage.slug] = (folder / panel_file).read_bytes()
                    if (
                        hashlib.sha256(panels[stage.slug]).hexdigest()
                        != hashlib.sha256(expected_panel).hexdigest()
                    ):
                        raise AssertionError(f"{stage.slug}: PANEL SHA-256 mismatch")
                    if panels[stage.slug] == session.stock_panel:
                        raise AssertionError(
                            f"{stage.slug}: PANEL unchanged from stock"
                        )
                elif (folder / panel_file).exists():
                    raise AssertionError(f"{stage.slug}: unexpected PANEL file")
        cls._mains = mains
        cls._panels = panels

    def setUp(self) -> None:
        # Skip RadioTestCase.setUp()'s restore; each subtest boots an emitted pair.
        pass

    def _verify_main_with_all_panels(self, main_slug: str) -> None:
        if main_slug not in self._mains:
            self.skipTest(f"{main_slug} skipped without optional 891flash patches")
        session = self._session
        main_image = self._mains[main_slug]
        for panel_slug, panel_image in self._panels.items():
            with self.subTest(main=main_slug, panel=panel_slug):
                snap, _ = session.snapshot_images(main_image, panel_image)
                self.sim = session.shared_sim()
                self.sim.restore(snap)
                session._arm_wdt(self.sim)
                self.assert_on_operating_screen()
                self.assert_cat("FA014200000;", "", wait_ms=150)
                self.assert_cat("FA;", "FA014200000;")
                self.assertTrue(self.dsp().link_ready)
                self.assertFalse(self.dsp().tx_active)
                self.assert_wdt_healthy()


def _make_stage_test(slug: str):
    def _test(self: BenchKitAcceptanceTests) -> None:
        self._verify_main_with_all_panels(slug)

    _test.__name__ = f"test_emitted_pair_{slug.replace('-', '_')}"
    return _test


for _slug in ("stock", *(stage.slug for stage in BENCH_STAGES)):
    setattr(
        BenchKitAcceptanceTests,
        f"test_emitted_pair_{_slug.replace('-', '_')}",
        _make_stage_test(_slug),
    )

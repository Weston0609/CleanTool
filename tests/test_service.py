from __future__ import annotations

import contextlib
import shutil
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from cleantool.indexer import ScanOptions
from cleantool.models import Rule, Tier
from cleantool.occupancy import OccupancyOptions
from cleantool.service import RuleService, ScanCoordinator, ScanService


def _green(rule_id: str, root: Path) -> Rule:
    return Rule(
        id=rule_id,
        tier=Tier.GREEN,
        pattern=str(root),
        match="subtree",
        category="test",
        title=rule_id,
        explain="test",
        why="test",
        auto_select=True,
        deletable=True,
        p0_actionable=True,
    )


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("t-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield str(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


class RuleServiceTests(unittest.TestCase):
    def test_invalid_reload_keeps_last_known_good(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            good = _green("GOOD", root)
            service = RuleService([good], [good], "v1")
            before = service.snapshot()

            for rules, greens, version in (
                ([], [], "empty"),
                ([good], [], "no-green"),
                ([good], [good], ""),
            ):
                with self.assertRaises(ValueError):
                    service.reload(rules, greens, version)
                after = service.snapshot()
                self.assertEqual(after.version, before.version)
                self.assertEqual(after.hash, before.hash)
                self.assertIs(after, before)

    def test_valid_reload_swaps_snapshot_atomically(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            one = _green("ONE", root)
            two = _green("TWO", root)
            service = RuleService([one], [one], "v1")
            old = service.snapshot()
            new = service.reload([two], [two], "v2")
            self.assertEqual(new.version, "v2")
            self.assertEqual([r.id for r in new.rules], ["TWO"])
            self.assertNotEqual(new.hash, old.hash)
            self.assertIs(service.snapshot(), new)
            # The old snapshot remains immutable for an in-flight scan.
            self.assertEqual([r.id for r in old.rules], ["ONE"])


class CoordinatorTests(unittest.TestCase):
    def test_single_slot_busy_and_reload_rejected(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            one = _green("ONE", root)
            two = _green("TWO", root)
            service = RuleService([one], [one], "v1")
            coordinator = ScanCoordinator(service)
            entered = threading.Event()
            release = threading.Event()

            def fake_scan(**kwargs):
                entered.set()
                release.wait(5)
                return "FAKE-REPORT"

            try:
                with patch("cleantool.service.scan_candidates", side_effect=fake_scan):
                    first = coordinator.start_candidate_scan()
                    self.assertEqual(first.status, "started")
                    self.assertTrue(entered.wait(5))
                    second = coordinator.start_candidate_scan()
                    self.assertEqual(second.status, "busy")
                    self.assertEqual(second.scan_id, first.scan_id)
                    rejected = coordinator.reload_rules([two], [two], "v2")
                    self.assertEqual(rejected.status, "rejected")
                    self.assertEqual(rejected.code, "SCAN_IN_PROGRESS")
                    self.assertEqual(rejected.active_version, "v1")
                    self.assertEqual(rejected.scan_id, first.scan_id)
                    self.assertTrue(coordinator.cancel())
                    self.assertEqual(coordinator.status()["state"], "cancelling")
                    self.assertFalse(coordinator.cancel())
                    release.set()
                    self.assertEqual(coordinator.wait(5), "FAKE-REPORT")
            finally:
                release.set()

            status = coordinator.status()
            self.assertEqual(status["state"], "idle")
            self.assertFalse(status["busy"])
            self.assertEqual(status["rules_version"], "v1")
            reloaded = coordinator.reload_rules([two], [two], "v2")
            self.assertEqual(reloaded.status, "reloaded")
            self.assertEqual(coordinator.rules.snapshot().version, "v2")

    def test_failed_scan_clears_previous_report(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            rule = _green("ONE", root)
            service = RuleService([rule], [rule], "v1")
            coordinator = ScanCoordinator(service)

            def boom(**kwargs):
                raise RuntimeError("boom")

            with patch("cleantool.service.scan_candidates", side_effect=boom):
                self.assertEqual(coordinator.start_candidate_scan().status, "started")
                self.assertIsNone(coordinator.wait(5))
            status = coordinator.status()
            self.assertEqual(status["state"], "idle")
            self.assertIn("boom", status["last_error"])
            self.assertIsNone(coordinator.wait(0))

    def test_real_scan_completes_and_never_deletes(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "a.tmp").write_bytes(b"a" * 5)
            (root / "b.tmp").write_bytes(b"b" * 9)
            rule = _green("ONE", root)
            service = RuleService([rule], [rule], "v1")
            coordinator = ScanCoordinator(service)
            index_path = Path(td) / "real.sqlite"
            started = coordinator.start_candidate_scan(
                ScanOptions(index_path=str(index_path), max_seconds=10)
            )
            self.assertEqual(started.status, "started")
            report = coordinator.wait(15)
            self.assertIsNotNone(report)
            self.assertEqual(report.status, "complete")
            self.assertEqual(report.totals["candidate_files"], 2)
            self.assertEqual(report.totals["candidate_bytes"], 14)
            self.assertFalse(report.deleted_anything)
            self.assertTrue((root / "a.tmp").exists())
            self.assertTrue((root / "b.tmp").exists())
            self.assertEqual(coordinator.status()["state"], "idle")


class OccupancyServiceTests(unittest.TestCase):
    def _service(self, td: str, root: Path) -> ScanService:
        rule = _green("OCC-GREEN", root)
        rules = RuleService([rule], [rule], "occ-v1")
        return ScanService(
            rules,
            index_dir=str(Path(td) / "idx"),
            logs_dir=str(Path(td) / "logs"),
            cache_path=str(Path(td) / "cache.json"),
            quarantine_root=str(Path(td) / "quarantine"),
            load_cache=False,
        )

    def test_occupancy_roundtrip_never_deletes(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "volume"
            root.mkdir()
            (root / "big.bin").write_bytes(b"x" * 4096)
            (root / "sub").mkdir()
            (root / "sub" / "small.bin").write_bytes(b"y" * 8)
            service = self._service(td, root)
            started = service.start_occupancy_scan(
                OccupancyOptions(
                    root=str(root),
                    max_seconds=10,
                    index_dir=str(Path(td) / "idx"),
                )
            )
            self.assertEqual(started["status"], "started")
            report = service.wait_occupancy_scan(15)
            self.assertIsNotNone(report)
            self.assertEqual(report.status, "complete")
            self.assertTrue(report.complete)
            self.assertFalse(report.deleted_anything)

            summary = service.occupancy_summary()
            self.assertEqual(summary["source"], "occupancy")
            self.assertEqual(summary["scan_id"], report.scan_id)
            self.assertTrue(summary["complete"])
            self.assertFalse(summary["deleted_anything"])
            self.assertEqual(summary["totals"]["files"], 2)
            self.assertEqual(summary["totals"]["bytes"], 4104)
            self.assertEqual(summary["drive"]["path"], str(root)[:2] + "\\")

            top = service.occupancy_top(50)
            self.assertEqual(top[0]["path"], str(root / "big.bin").replace("/", "\\"))
            self.assertTrue(all(item["deletable"] is False for item in top))
            self.assertTrue((root / "big.bin").exists())
            self.assertTrue((root / "sub" / "small.bin").exists())

            tree = service.occupancy_tree("")
            self.assertEqual(tree["schema"], "cleantool.tree.v1")
            self.assertEqual(tree["total"], 1)
            root_node = tree["items"][0]
            self.assertFalse(root_node["deletable"])
            children = service.occupancy_tree(root_node["path"])
            self.assertEqual(children["total"], 1)
            self.assertEqual(children["items"][0]["name"], "sub")

            # The occupancy result must not fabricate a candidate file list.
            with self.assertRaises(Exception) as ctx:
                service.page()
            self.assertEqual(getattr(ctx.exception, "code", ""), "NO_INDEX")
            self.assertIn("上次索引已过期", str(ctx.exception))

            caps = service.describe()["capabilities"]
            self.assertTrue(caps["occupancy_scan"])
            self.assertFalse(caps["delete"])

    def test_occupancy_summary_from_published_index_after_restart(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "volume"
            root.mkdir()
            (root / "one.bin").write_bytes(b"z" * 32)
            service = self._service(td, root)
            service.start_occupancy_scan(
                OccupancyOptions(
                    root=str(root),
                    max_seconds=10,
                    index_dir=str(Path(td) / "idx"),
                )
            )
            report = service.wait_occupancy_scan(15)
            self.assertEqual(report.status, "complete")
            scan_id = report.scan_id

            restarted = self._service(td, root)
            summary = restarted.occupancy_summary(scan_id)
            self.assertEqual(summary["source"], "occupancy_index")
            self.assertEqual(summary["scan_id"], scan_id)
            self.assertEqual(summary["top_count"], 1)
            self.assertTrue(summary["index_path"].endswith(scan_id + ".occupancy.sqlite"))
            top = restarted.occupancy_top(50, scan_id=scan_id)
            self.assertEqual(top[0]["path"], str(root / "one.bin").replace("/", "\\"))


if __name__ == "__main__":
    unittest.main()

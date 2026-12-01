from __future__ import annotations

import contextlib
import shutil
import unittest
import uuid
from pathlib import Path

from cleantool.cache import CACHE_MODE
from cleantool.indexer import TOOL_VERSION
from cleantool.models import Rule, Tier
from cleantool.service import RuleService, ScanService, ServiceError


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
    path = base / ("s-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class ScanServiceTests(unittest.TestCase):
    def test_scan_then_summary_page_top_and_cache_reload(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "green"
            root.mkdir()
            (root / "a.bin").write_bytes(b"a" * 100)
            (root / "b.bin").write_bytes(b"b" * 50)
            rule = _green("TEST-GREEN", root)
            rules = RuleService([rule], [rule], "test-v1")
            index_dir = Path(td) / "index"
            cache_path = Path(td) / "cache.json"
            service = ScanService(
                rules,
                index_dir=str(index_dir),
                logs_dir=str(Path(td) / "logs"),
                cache_path=str(cache_path),
                quarantine_root=str(Path(td) / "quarantine"),
            )

            start = service.start_candidate_scan()
            self.assertIn(start["status"], ("started", "busy"), start)
            report = service.wait_scan(30)
            self.assertIsNotNone(report)
            assert report is not None
            self.assertEqual(report.status, "complete", report.errors)
            self.assertFalse(report.deleted_anything)
            self.assertEqual(report.tool_version, TOOL_VERSION)

            summary = service.summary()
            self.assertEqual(summary["source"], "scan")
            self.assertEqual(summary["scan_id"], report.scan_id)
            self.assertFalse(summary["deleted_anything"])
            self.assertIsNotNone(summary["by_tier"])
            self.assertEqual(summary["mode"], "candidate")
            self.assertEqual(summary["scope_tiers"], ["green"])

            page = service.page(limit=10)
            self.assertEqual(page["total"], 2)
            self.assertEqual(page["source"], "index")
            self.assertFalse(page["deleted_anything"])
            self.assertTrue(all(item["status"] == "candidate" for item in page["items"]))
            self.assertTrue(all(item["deletable"] is False for item in page["items"]))
            self.assertTrue(all(item["auto_select"] is False for item in page["items"]))

            top = service.top(10)
            self.assertEqual(len(top), 2)
            self.assertEqual(top[0]["size"], 100)

            unknown = service.classify(str(Path(td) / "unknown.bin"))
            self.assertEqual(unknown["tier"], "unknown")
            self.assertFalse(unknown["deletable"])
            self.assertFalse(unknown["auto_select"])
            self.assertEqual(unknown["risk_level"], "unknown")

            status = service.status()
            self.assertEqual(status["cache_status"], "ok")
            self.assertEqual(status["cache_scan_id"], report.scan_id)

            # A restart with the same cache but a different index directory must
            # show the summary from cache and refuse per-file pages explicitly.
            restarted = ScanService(
                rules,
                index_dir=str(Path(td) / "empty-index"),
                cache_path=str(cache_path),
                quarantine_root=str(Path(td) / "quarantine"),
            )
            cached = restarted.summary()
            self.assertEqual(cached["source"], "cache")
            self.assertEqual(cached["scan_id"], report.scan_id)
            self.assertEqual(cached["coverage"], report.coverage)
            self.assertFalse(cached["deleted_anything"])
            self.assertEqual(cached["mode"], "candidate")
            self.assertEqual(cached["scope_tiers"], ["green"])
            with self.assertRaises(ServiceError) as caught:
                restarted.page(limit=10)
            self.assertEqual(caught.exception.code, "NO_INDEX")

    def test_empty_service_never_reports_fake_zero(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "green"
            root.mkdir()
            rule = _green("TEST-GREEN", root)
            rules = RuleService([rule], [rule], "test-v1")
            service = ScanService(
                rules,
                index_dir=str(Path(td) / "index"),
                cache_path=str(Path(td) / "cache.json"),
                quarantine_root=str(Path(td) / "quarantine"),
            )
            summary = service.summary()
            self.assertEqual(summary["source"], "none")
            self.assertIsNone(summary["by_tier"])
            self.assertIsNone(summary["totals"])
            self.assertEqual(summary["scope_tiers"], [])
            self.assertFalse(summary["deleted_anything"])
            self.assertIn(summary["status"], ("no_result", "running"))

    def test_describe_capabilities_and_cache_mode_is_candidate(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "green"
            root.mkdir()
            rule = _green("TEST-GREEN", root)
            rules = RuleService([rule], [rule], "test-v1")
            service = ScanService(
                rules,
                index_dir=str(Path(td) / "index"),
                cache_path=str(Path(td) / "cache.json"),
                quarantine_root=str(Path(td) / "quarantine"),
            )
            described = service.describe()
            self.assertEqual(described["schema"], "cleantool.service.v1")
            self.assertFalse(described["capabilities"]["read_only"])
            self.assertTrue(described["capabilities"]["scan_read_only"])
            self.assertFalse(described["capabilities"]["delete"])
            self.assertTrue(described["capabilities"]["quarantine"])
            self.assertTrue(described["capabilities"]["purge"])
            self.assertTrue(described["capabilities"]["restore"])
            self.assertTrue(described["capabilities"]["occupancy_scan"])
            self.assertEqual(
                described["occupancy"]["schema"], "cleantool.occupancy.summary.v1"
            )
            self.assertEqual(described["occupancy"]["status"], "no_result")
            self.assertEqual(described["quarantine"]["schema"], "cleantool.quarantine.summary.v1")
            self.assertEqual(described["quarantine"]["status"], "empty")
            self.assertEqual(CACHE_MODE, "candidate")

    def test_service_module_does_not_import_tkinter(self) -> None:
        source = (Path("cleantool") / "service.py").read_text(encoding="utf-8")
        self.assertNotIn("import tkinter", source)
        self.assertNotIn("from tkinter", source)


if __name__ == "__main__":
    unittest.main()

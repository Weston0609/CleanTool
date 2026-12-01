from __future__ import annotations

import contextlib
import copy
import json
import shutil
import unittest
import uuid
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from cleantool.cache import (
    CACHE_MODE,
    CACHE_SCHEMA_VERSION,
    CacheEntry,
    build_cache_entry,
    read_cache,
    write_cache,
)
from cleantool.indexer import TOOL_VERSION
from cleantool.models import IndexCategory, ScanReportV2, Tier

TIERS = ("red", "yellow", "green", "unknown")
TOTAL_KEYS = (
    "files",
    "dirs",
    "bytes",
    "candidate_files",
    "candidate_bytes",
    "denied_files",
    "denied_dirs",
    "errors",
    "reparse_skipped",
)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("c-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _entry(root: Path, *, scan_id: str = "scan-001", coverage: str = "partial") -> CacheEntry:
    return CacheEntry(
        scan_id=scan_id,
        scanned_at=_now(),
        duration_ms=1234,
        mode=CACHE_MODE,
        coverage=coverage,
        complete=True,
        by_tier={tier: {"files": 1, "dirs": 0, "bytes": 10} for tier in TIERS},
        totals={key: 1 for key in TOTAL_KEYS},
        denied_dirs=0,
        rules_version="test-1",
        rules_hash="sha256:abc",
        schema_version=CACHE_SCHEMA_VERSION,
        tool_version=TOOL_VERSION,
        scanned_roots=(str(root),),
    )


def _write_raw(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


class CacheRoundTripTests(unittest.TestCase):
    def test_write_then_read_is_lossless_and_atomic(self) -> None:
        with _temp_dir() as td:
            path = td / "cache" / "candidate.json"
            entry = _entry(td)
            target = write_cache(path, entry)
            self.assertEqual(target, path)
            self.assertEqual(list(path.parent.glob("*.tmp-*")), [])
            load = read_cache(
                path,
                tool_version=TOOL_VERSION,
                rules_version="test-1",
                rules_hash="sha256:abc",
                expected_roots=(str(td),),
            )
            self.assertEqual(load.status, "ok", load.reason)
            self.assertEqual(load.warnings, ())
            self.assertIsNotNone(load.age_s)
            self.assertGreaterEqual(load.age_s or 0, 0)
            assert load.entry is not None
            self.assertEqual(load.entry.to_dict(), entry.to_dict())

    def test_missing_cache_is_missing_not_zero(self) -> None:
        with _temp_dir() as td:
            load = read_cache(td / "nope.json", tool_version=TOOL_VERSION)
            self.assertEqual(load.status, "missing")
            self.assertIsNone(load.entry)

    def test_rule_and_root_drift_is_kept_with_warnings(self) -> None:
        with _temp_dir() as td:
            path = td / "candidate.json"
            entry = _entry(td)
            write_cache(path, entry)
            other = td / "other"
            other.mkdir()
            load = read_cache(
                path,
                tool_version=TOOL_VERSION,
                rules_version="test-2",
                rules_hash="sha256:def",
                expected_roots=(str(other),),
            )
            self.assertEqual(load.status, "ok", load.reason)
            self.assertIn("rules_version_changed", load.warnings)
            self.assertIn("rules_hash_changed", load.warnings)
            self.assertIn("scanned_roots_changed", load.warnings)

    def test_missing_scanned_root_is_marked(self) -> None:
        with _temp_dir() as td:
            path = td / "candidate.json"
            write_cache(path, replace(_entry(td), scanned_roots=(str(td / "gone"),)))
            load = read_cache(path, tool_version=TOOL_VERSION)
            self.assertEqual(load.status, "ok", load.reason)
            self.assertIn("scanned_root_missing", load.warnings)

    def test_bad_json_and_bad_root_are_invalid(self) -> None:
        with _temp_dir() as td:
            broken = td / "broken.json"
            broken.write_text("{not json", encoding="utf-8")
            self.assertEqual(read_cache(broken, tool_version=TOOL_VERSION).status, "invalid")

            array = td / "array.json"
            array.write_text("[]", encoding="utf-8")
            self.assertEqual(read_cache(array, tool_version=TOOL_VERSION).status, "invalid")

    def test_invalid_entries_are_rejected_table_driven(self) -> None:
        with _temp_dir() as td:
            base = _entry(td).to_dict()
            path = td / "candidate.json"

            def mutation(name: str):
                data = copy.deepcopy(base)
                if name == "missing_key":
                    data.pop("scan_id")
                elif name == "extra_key":
                    data["extra"] = 1
                elif name == "schema":
                    data["schema_version"] = CACHE_SCHEMA_VERSION + 1
                elif name == "schema_bool":
                    data["schema_version"] = True
                elif name == "tool_version":
                    data["tool_version"] = "0.0.0-old"
                elif name == "mode":
                    data["mode"] = "occupancy"
                elif name == "complete_false":
                    data["complete"] = False
                elif name == "coverage":
                    data["coverage"] = "full"
                elif name == "scan_id":
                    data["scan_id"] = "   "
                elif name == "duration":
                    data["duration_ms"] = -1
                elif name == "denied_dirs":
                    data["denied_dirs"] = -1
                elif name == "rules_version":
                    data["rules_version"] = ""
                elif name == "rules_hash":
                    data["rules_hash"] = 5
                elif name == "scanned_at_naive":
                    data["scanned_at"] = "2026-01-01T00:00:00"
                elif name == "by_tier_missing":
                    data["by_tier"].pop("unknown")
                elif name == "by_tier_bool":
                    data["by_tier"]["red"]["bytes"] = True
                elif name == "totals_missing":
                    data["totals"].pop("errors")
                elif name == "roots_type":
                    data["scanned_roots"] = "x"
                elif name == "roots_empty_string":
                    data["scanned_roots"] = [""]
                elif name == "roots_int":
                    data["scanned_roots"] = [1]
                else:
                    raise AssertionError(name)
                return data

            for name in (
                "missing_key",
                "extra_key",
                "schema",
                "schema_bool",
                "tool_version",
                "mode",
                "complete_false",
                "coverage",
                "scan_id",
                "duration",
                "denied_dirs",
                "rules_version",
                "rules_hash",
                "scanned_at_naive",
                "by_tier_missing",
                "by_tier_bool",
                "totals_missing",
                "roots_type",
                "roots_empty_string",
                "roots_int",
            ):
                with self.subTest(name=name):
                    _write_raw(path, mutation(name))
                    load = read_cache(path, tool_version=TOOL_VERSION)
                    self.assertEqual(load.status, "invalid", name)
                    self.assertIsNone(load.entry, name)
                    self.assertTrue(load.reason, name)


def _report(root: Path, **overrides) -> ScanReportV2:
    category = IndexCategory(
        rule_id="TEST-GREEN",
        tier=Tier.GREEN,
        category="test",
        title="test",
        root=str(root),
        actionable=True,
        requires_admin=False,
        scanned=True,
        complete=True,
    )
    values = dict(
        scan_id="scan-build",
        started_at=_now(),
        finished_at=_now(),
        duration_s=1.25,
        mode=CACHE_MODE,
        status="complete",
        coverage="partial",
        rules_version="test-1",
        rules_hash="sha256:abc",
        tool_version=TOOL_VERSION,
        drive_path="C:/",
        drive_total=100,
        drive_used=50,
        drive_free=50,
        max_seconds=180.0,
        max_files=500000,
        categories=[category],
        totals={key: 2 for key in TOTAL_KEYS},
        by_tier={tier: {"files": 2, "dirs": 0, "bytes": 20} for tier in TIERS},
    )
    values.update(overrides)
    return ScanReportV2(**values)


class BuildCacheEntryTests(unittest.TestCase):
    def test_complete_partial_scan_is_cacheable(self) -> None:
        with _temp_dir() as td:
            entry = build_cache_entry(_report(td))
            assert entry is not None
            self.assertTrue(entry.complete)
            self.assertEqual(entry.coverage, "partial")
            self.assertEqual(entry.scanned_roots, (str(td),))
            self.assertEqual(entry.duration_ms, 1250)
            self.assertEqual(entry.denied_dirs, 2)

    def test_cancelled_or_error_scan_is_not_cacheable(self) -> None:
        with _temp_dir() as td:
            for status in ("cancelled", "error", "partial", "timeout"):
                with self.subTest(status=status):
                    self.assertIsNone(build_cache_entry(_report(td, status=status)))

    def test_wrong_mode_is_not_cacheable(self) -> None:
        with _temp_dir() as td:
            self.assertIsNone(build_cache_entry(_report(td, mode="occupancy")))


if __name__ == "__main__":
    unittest.main()

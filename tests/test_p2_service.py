from __future__ import annotations

import contextlib
import json
import shutil
import threading
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from cleantool.batch import BatchService
from cleantool.index import ScanIndex
from cleantool.indexer import ScanOptions, scan_candidates
from cleantool.models import Rule, Tier
from cleantool.p2 import (
    MAX_PLAN_ITEMS,
    P2_ALLOWLIST_SCHEMA,
    P2_MODE,
    P2CleanupService,
    rule_fingerprint,
)
from cleantool.purge import PurgeService
from cleantool.quarantine import QuarantineService
from cleantool.service import RuleService

OK_ENV = {"ok": True, "issues": [], "warnings": [], "details": {}}


def _rule(rule_id: str, root: Path) -> Rule:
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
    path = base / ("p2svc-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class _Fixture:
    def __init__(self, td: Path, *, retention_days: int = 3, scan_mode: str = P2_MODE):
        self.td = td
        self.scan_mode = scan_mode
        self.cache = td / "cache"
        self.cache.mkdir()
        self.rule = _rule("GREEN-TEST", self.cache)
        self.rules = RuleService([self.rule], [self.rule], "test-v1")
        snapshot = self.rules.snapshot()
        options = ScanOptions(
            index_dir=str(td / "index"), max_files=10000, max_seconds=60, publish=True
        )
        self.report = scan_candidates(
            rules=snapshot.rules,
            green_rules=[self.rule],
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
            options=options,
            mode=scan_mode,
        )
        if self.report.status != "complete":
            raise AssertionError(f"scan failed: {self.report.to_dict()}")
        self.quarantine = QuarantineService(
            self.rules, root=str(td / "q"), retention_days=retention_days
        )
        self.batch = BatchService(self.quarantine, PurgeService(self.quarantine))
        self.allowlist = td / "allow.json"
        payload = {
            "schema": P2_ALLOWLIST_SCHEMA,
            "version": "test-p2-1",
            "created_at": "2026-11-24T00:00:00Z",
            "rules_version": snapshot.version,
            "rules_hash": snapshot.hash,
            "entries": [
                {
                    "rule_id": self.rule.id,
                    "action_class": "B",
                    "rule_fingerprint": rule_fingerprint(self.rule),
                    "note": "test",
                }
            ],
        }
        self.allowlist.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.service = P2CleanupService(
            self.rules,
            self.batch,
            self.quarantine,
            index_dir=str(td / "index"),
            allowlist_path=str(self.allowlist),
            environment=OK_ENV,
        )
        self.service.set_current_scan(self.report)

    def write(self, name: str, data: bytes) -> Path:
        path = self.cache / name
        path.write_bytes(data)
        return path

    def rescan(self) -> None:
        snapshot = self.rules.snapshot()
        options = ScanOptions(
            index_dir=str(self.td / "index"), max_files=10000, max_seconds=60, publish=True
        )
        self.report = scan_candidates(
            rules=snapshot.rules,
            green_rules=[self.rule],
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
            options=options,
            mode=self.scan_mode,
        )
        if self.report.status != "complete":
            raise AssertionError(f"rescan failed: {self.report.to_dict()}")
        self.service.set_current_scan(self.report)

    def records(self, limit: int = 100) -> list[dict]:
        index = ScanIndex(self.report.index_path)
        try:
            return index.page(
                tier="green", status="candidate", offset=0, limit=limit, files_only=True
            )["items"]
        finally:
            index.close()


class P2ServiceTests(unittest.TestCase):
    def test_plan_is_dry_run_and_moves_nothing(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            path = fx.write("a.tmp", b"a" * 10)
            fx.rescan()
            record = fx.records()[0]
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=True)
            self.assertEqual(plan["status"], "planned", plan)
            self.assertEqual(plan["code"], "OK")
            self.assertEqual(plan["scan_mode"], P2_MODE)
            self.assertEqual(plan["summary"]["count"], 1)
            self.assertEqual(plan["summary"]["bytes"], 10)
            self.assertFalse(plan["deleted_anything"])
            self.assertTrue(path.is_file())
            self.assertFalse(Path(fx.quarantine.root).exists())
            dry = fx.service.apply(plan["plan_id"])
            self.assertEqual(dry["status"], "planned")
            self.assertTrue(path.is_file())
            self.assertFalse(dry["deleted_anything"])
            schema = json.loads(
                (Path("schemas") / "p2.plan.v1.schema.json").read_text(encoding="utf-8")
            )
            try:
                import jsonschema
            except ImportError:  # pragma: no cover
                jsonschema = None
            if jsonschema is not None:
                jsonschema.validate(plan, schema)

    def test_duplicate_paths_reject_the_whole_plan(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            fx.write("dup.tmp", b"x" * 10)
            fx.rescan()
            index = ScanIndex(fx.report.index_path)
            try:
                first = index.record(fx.records()[0]["record_id"])
            finally:
                index.close()
            self.assertIsNotNone(first)
            second = replace(first, record_id=int(first.record_id) + 100000)

            def fake_record(self, record_id):
                if int(record_id) == int(first.record_id):
                    return first
                if int(record_id) == int(second.record_id):
                    return second
                return None

            with patch.object(ScanIndex, "record", fake_record):
                plan = fx.service.plan(
                    fx.report.scan_id,
                    [first.record_id, second.record_id],
                    apps_closed=True,
                )
            self.assertEqual(plan["status"], "rejected")
            self.assertEqual(plan["code"], "INVALID_SELECTION")
            self.assertEqual(plan["plan_id"], "")
            codes = [item["code"] for item in plan.get("item_errors", [])]
            self.assertIn("DUPLICATE_PATH", codes)
            self.assertTrue((fx.cache / "dup.tmp").is_file())

    def test_apply_quarantines_lists_and_undo_restores_this_run_only(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            first = fx.write("a.tmp", b"a" * 10)
            second = fx.write("b.tmp", b"b" * 20)
            fx.rescan()
            ids = [item["record_id"] for item in fx.records()]
            plan = fx.service.plan(fx.report.scan_id, ids, apps_closed=True)
            self.assertEqual(plan["status"], "planned", plan)
            run = fx.service.apply(plan["plan_id"], apply=True)
            self.assertEqual(run["status"], "completed", run)
            self.assertFalse(run["deleted_anything"])
            self.assertEqual(run["summary"]["succeeded"], 2)
            self.assertEqual(run["summary"]["bytes"], 30)
            self.assertFalse(first.exists())
            self.assertFalse(second.exists())
            entries = fx.quarantine.list_entries()["entries"]
            self.assertEqual(len(entries), 2)
            self.assertTrue(all(entry["status"] == "quarantined" for entry in entries))
            self.assertTrue(all(entry["deletable"] is False for entry in entries))

            undo = fx.service.undo_run(run["run_id"], apply=True)
            self.assertEqual(undo["status"], "completed", undo)
            self.assertFalse(undo["deleted_anything"])
            self.assertTrue(first.is_file())
            self.assertTrue(second.is_file())
            self.assertEqual(first.read_bytes(), b"a" * 10)

    def test_stale_file_is_rejected_and_nothing_moves(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            path = fx.write("stale.tmp", b"x" * 10)
            fx.rescan()
            record = fx.records()[0]
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=True)
            self.assertEqual(plan["status"], "planned", plan)
            path.write_bytes(b"x" * 11)
            run = fx.service.apply(plan["plan_id"], apply=True)
            self.assertEqual(run["status"], "rejected")
            self.assertTrue(run["items"])
            self.assertEqual(run["items"][0]["code"], "STALE")
            self.assertFalse(Path(fx.quarantine.root).exists())

    def test_p1_candidate_scan_cannot_enter_p2_plan(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td, scan_mode="candidate")
            plan = fx.service.plan(fx.report.scan_id, [1])
            self.assertEqual(plan["status"], "rejected")
            self.assertEqual(plan["code"], "NOT_P2_SCOPE")

    def test_b_class_requires_apps_closed_confirmation(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            fx.write("b.tmp", b"b" * 5)
            fx.rescan()
            record = fx.records()[0]
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=False)
            self.assertEqual(plan["status"], "rejected")
            self.assertEqual(plan["code"], "INVALID_SELECTION")
            self.assertEqual(plan["item_errors"][0]["code"], "APPS_CLOSED_REQUIRED")

    def test_cancelled_apply_moves_nothing(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            path = fx.write("a.tmp", b"a")
            fx.rescan()
            record = fx.records()[0]
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=True)
            cancel = threading.Event()
            cancel.set()
            run = fx.service.apply(plan["plan_id"], apply=True, cancel_event=cancel)
            self.assertEqual(run["status"], "rejected")
            self.assertEqual(run["code"], "CANCELLED")
            self.assertFalse(run["deleted_anything"])
            self.assertEqual(run["summary"]["skipped"], 1)
            self.assertTrue(path.is_file())
            self.assertFalse(Path(fx.quarantine.root).exists())

    def test_selection_limits_are_enforced_before_any_lookup(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            empty = fx.service.plan(fx.report.scan_id, [])
            self.assertEqual(empty["code"], "EMPTY_SELECTION")
            too_many = fx.service.plan(
                fx.report.scan_id, range(1, MAX_PLAN_ITEMS + 2)
            )
            self.assertEqual(too_many["code"], "TOO_MANY_ITEMS")

    def test_expired_plan_is_rejected(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            fx.write("a.tmp", b"a")
            fx.rescan()
            record = fx.records()[0]
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=True)
            plan["expires_at"] = "2000-01-01T00:00:00Z"
            fx.service._plans[plan["plan_id"]] = plan
            run = fx.service.apply(plan["plan_id"], apply=True)
            self.assertEqual(run["status"], "rejected")
            self.assertEqual(run["code"], "PLAN_EXPIRED")

    def test_batches_are_capped_at_one_hundred(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            for index in range(101):
                fx.write(f"f{index:03d}.tmp", b"x")
            fx.rescan()
            ids = [item["record_id"] for item in fx.records(limit=200)]
            self.assertEqual(len(ids), 101)
            plan = fx.service.plan(fx.report.scan_id, ids, apps_closed=True)
            self.assertEqual(plan["status"], "planned", plan)
            self.assertEqual(plan["summary"]["batches"], 2)
            run = fx.service.apply(plan["plan_id"], apply=True)
            self.assertEqual(run["status"], "completed", run)
            self.assertEqual(run["summary"]["succeeded"], 101)
            self.assertEqual(run["batches"], 2)

    def test_long_unicode_path_is_planned_normally(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            name = "中文文件名-" + "长" * 30 + ".tmp"
            fx.write(name, b"u" * 7)
            fx.rescan()
            record = fx.records()[0]
            self.assertIn("中文文件名", record["path"])
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=True)
            self.assertEqual(plan["status"], "planned", plan)

    def test_release_requires_due_entries_and_exact_confirmation(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td, retention_days=0)
            fx.write("a.tmp", b"a" * 10)
            fx.rescan()
            record = fx.records()[0]
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=True)
            run = fx.service.apply(plan["plan_id"], apply=True)
            entry = fx.quarantine.list_entries()["entries"][0]
            self.assertTrue(entry["can_purge"])
            self.assertEqual(fx.service.due_entries()["count"], 1)

            wrong = fx.service.release_entries([entry["entry_id"]], confirm="删除", apply=True)
            self.assertEqual(wrong["status"], "rejected")
            self.assertEqual(wrong["code"], "CONFIRM_REQUIRED")
            dry = fx.service.release_entries([entry["entry_id"]], confirm="释放")
            self.assertEqual(dry["status"], "planned")
            self.assertFalse(dry["deleted_anything"])
            purged = fx.service.release_entries([entry["entry_id"]], confirm="释放", apply=True)
            self.assertEqual(purged["status"], "completed", purged)
            self.assertTrue(purged["deleted_anything"])
            self.assertEqual(purged["bytes_released"], 10)
            self.assertFalse(fx.service.due_entries()["count"])

    def test_not_due_entry_is_rejected_for_the_whole_release(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td, retention_days=3)
            fx.write("a.tmp", b"a")
            fx.rescan()
            record = fx.records()[0]
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=True)
            fx.service.apply(plan["plan_id"], apply=True)
            entry = fx.quarantine.list_entries()["entries"][0]
            self.assertFalse(entry["can_purge"])
            result = fx.service.release_entries([entry["entry_id"]], confirm="释放", apply=True)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "NOT_DUE")

    def test_allowlist_change_invalidates_plan(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            fx.write("a.tmp", b"a")
            fx.rescan()
            record = fx.records()[0]
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=True)
            payload = json.loads(fx.allowlist.read_text(encoding="utf-8"))
            payload["version"] = "test-p2-2"
            fx.allowlist.write_text(json.dumps(payload), encoding="utf-8")
            run = fx.service.apply(plan["plan_id"], apply=True)
            self.assertEqual(run["status"], "rejected")
            self.assertEqual(run["code"], "ALLOWLIST_CHANGED")

    def test_plan_cannot_be_replayed_after_apply(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            fx.write("a.tmp", b"hello")
            fx.rescan()
            record = fx.records()[0]
            plan = fx.service.plan(fx.report.scan_id, [record["record_id"]], apps_closed=True)
            first = fx.service.apply(plan["plan_id"], apply=True)
            self.assertEqual(first["status"], "completed")
            # Even after restoring the file, replaying the old plan must be rejected.
            fx.service.undo_run(first["run_id"], apply=True)
            replay = fx.service.apply(plan["plan_id"], apply=True)
            self.assertEqual(replay["status"], "rejected")
            self.assertEqual(replay["code"], "PLAN_ALREADY_APPLIED")

    def test_undo_over_100_entries_chunks_across_batches(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            for idx in range(105):
                fx.write(f"f{idx:03d}.tmp", b"x")
            fx.rescan()
            recs = fx.records(limit=200)
            self.assertEqual(len(recs), 105)
            plan = fx.service.plan(
                fx.report.scan_id, [r["record_id"] for r in recs], apps_closed=True
            )
            applied = fx.service.apply(plan["plan_id"], apply=True)
            self.assertEqual(applied["status"], "completed")
            self.assertEqual(applied["summary"]["succeeded"], 105)
            undone = fx.service.undo_run(applied["run_id"], apply=True)
            self.assertEqual(undone["status"], "completed", undone)
            self.assertEqual(undone["summary"]["succeeded"], 105)
            self.assertEqual(undone["batches"], 2)

    def test_busy_batch_does_not_report_completed(self) -> None:
        with _temp_dir() as td:
            fx = _Fixture(td)
            fx.write("a.tmp", b"1")
            fx.write("b.tmp", b"2")
            fx.rescan()
            recs = fx.records(limit=200)
            plan = fx.service.plan(
                fx.report.scan_id, [r["record_id"] for r in recs], apps_closed=True
            )
            orig = fx.service._batch.quarantine_paths
            try:
                fx.service._batch.quarantine_paths = lambda paths, apply=False: {
                    "status": "busy",
                    "code": "SCAN_IN_PROGRESS",
                    "message": "扫描进行中",
                    "items": [],
                }
                res = fx.service.apply(plan["plan_id"], apply=True)
            finally:
                fx.service._batch.quarantine_paths = orig
            self.assertNotEqual(res["status"], "completed")
            self.assertEqual(res["summary"]["requested"], 2)
            self.assertEqual(res["summary"]["succeeded"], 0)

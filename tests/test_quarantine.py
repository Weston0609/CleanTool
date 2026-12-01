from __future__ import annotations

import contextlib
import json
import os
import shutil
import unittest
import uuid
from pathlib import Path

from cleantool.models import Rule, Tier
from cleantool.paths import classify
from cleantool.quarantine import QuarantineService
from cleantool.service import RuleService, ScanService


def _rule(rule_id: str, tier: Tier, pattern: str) -> Rule:
    green = tier == Tier.GREEN
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match="subtree",
        category="test",
        title=rule_id,
        explain="test",
        why="test",
        auto_select=green,
        deletable=green,
        p0_actionable=green,
    )


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("q-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _setup(root: Path):
    cache = root / "cache"
    cache.mkdir()
    green = _rule("TEST-GREEN", Tier.GREEN, str(cache))
    rules = [green]
    rs = RuleService(rules, green_rules=[green], version="test-v1")
    svc = QuarantineService(rs, root=str(root / "quarantine"))
    return svc, cache, green


class QuarantineTests(unittest.TestCase):
    def test_plan_does_not_move_or_create_root(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "a.tmp"
            src.write_bytes(b"x" * 64)
            result = svc.quarantine_file(str(src))
            self.assertEqual(result["status"], "planned")
            self.assertEqual(result["code"], "OK")
            self.assertTrue(result["dry_run"])
            self.assertTrue(src.exists())
            self.assertFalse(Path(svc.root).exists())
            self.assertFalse(result["deleted_anything"])
            self.assertFalse(result["quarantined_anything"])
            self.assertFalse(result["entry"]["deletable"])

    def test_source_validation_uses_one_rule_snapshot(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "a.tmp"
            src.write_bytes(b"x" * 64)

            class CountingRules:
                def __init__(self, inner):
                    self.inner = inner
                    self.calls = 0

                def snapshot(self):
                    self.calls += 1
                    return self.inner.snapshot()

            counting = CountingRules(svc._rules)
            svc._rules = counting
            svc._validate_source(str(src))
            self.assertEqual(counting.calls, 1)

    def test_apply_moves_file_and_writes_manifest(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "a.tmp"
            src.write_bytes(b"quarantine me" * 50)
            result = svc.quarantine_file(str(src), apply=True)
            self.assertEqual(result["status"], "quarantined")
            self.assertFalse(src.exists())
            entry = result["entry"]
            qpath = Path(entry["quarantine_path"])
            self.assertTrue(qpath.is_file())
            self.assertEqual(qpath.stat().st_size, 650)
            self.assertEqual(entry["status"], "quarantined")
            self.assertEqual(len(entry["sha256"]), 64)
            self.assertTrue(result["quarantined_anything"])
            self.assertFalse(result["restored_anything"])
            self.assertFalse(result["deleted_anything"])
            manifest_path = qpath.parent / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema"], "cleantool.quarantine.v1.1")
            self.assertFalse(manifest["deleted_anything"])
            self.assertEqual(manifest["entries"][0]["status"], "quarantined")
            self.assertEqual(manifest["rules_version"], "test-v1")
            self.assertTrue(manifest["rules_hash"])
            self.assertTrue(manifest["tool_version"])
            schema = json.loads(
                (Path("schemas") / "quarantine.v1.1.schema.json").read_text(encoding="utf-8")
            )
            try:
                import jsonschema
            except ImportError:  # pragma: no cover - environment optional
                jsonschema = None
            if jsonschema is not None:
                jsonschema.validate(manifest, schema)

    def test_restore_returns_original_name_and_bytes(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "b.tmp"
            original = b"restore me" * 30
            src.write_bytes(original)
            moved = svc.quarantine_file(str(src), apply=True)
            entry_id = moved["entry"]["entry_id"]
            plan = svc.restore(entry_id)
            self.assertEqual(plan["status"], "restore_planned")
            self.assertEqual(plan["target_path"], str(src))
            self.assertEqual(plan["rules_version"], "test-v1")
            self.assertTrue(plan["rules_hash"])
            self.assertTrue(plan["rules_known"])
            self.assertFalse(src.exists())
            result = svc.restore(entry_id, apply=True)
            self.assertEqual(result["status"], "restored")
            self.assertTrue(src.is_file())
            self.assertEqual(src.read_bytes(), original)
            self.assertFalse(Path(moved["entry"]["quarantine_path"]).exists())
            self.assertFalse(result["deleted_anything"])
            self.assertTrue(result["restored_anything"])
            self.assertEqual(result["rules_version"], "test-v1")
            self.assertTrue(result["rules_hash"])
            self.assertTrue(result["rules_known"])
            self.assertEqual(result["entry"]["rules_version"], "test-v1")
            self.assertEqual(svc.summary()["counts"]["restored"], 1)

    def test_restore_does_not_overwrite_existing_original(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "c.tmp"
            src.write_bytes(b"old")
            moved = svc.quarantine_file(str(src), apply=True)
            src.write_bytes(b"new")
            result = svc.restore(moved["entry"]["entry_id"], apply=True)
            self.assertEqual(result["status"], "restored")
            self.assertNotEqual(result["target_path"], str(src))
            self.assertIn(".restored-", result["target_path"])
            self.assertEqual(src.read_bytes(), b"new")
            self.assertEqual(Path(result["target_path"]).read_bytes(), b"old")

    def test_reject_red_yellow_unknown_directory_and_reparse(self) -> None:
        with _temp_dir() as td:
            cache = td / "cache"
            cache.mkdir()
            protected = td / "protected"
            protected.mkdir()
            cautious = td / "cautious"
            cautious.mkdir()
            unknown_dir = td / "unknown"
            unknown_dir.mkdir()
            green = _rule("TEST-GREEN", Tier.GREEN, str(cache))
            red = _rule("TEST-RED", Tier.RED, str(protected))
            yellow = _rule("TEST-YELLOW", Tier.YELLOW, str(cautious))
            rs = RuleService([green, red, yellow], green_rules=[green], version="test-v1")
            svc = QuarantineService(rs, root=str(td / "quarantine"))
            red_file = protected / "x.bin"
            yellow_file = cautious / "x.bin"
            unknown_file = unknown_dir / "x.bin"
            for path in (red_file, yellow_file, unknown_file):
                path.write_bytes(b"x")
            self.assertEqual(classify(str(red_file), rs.snapshot().rules).tier, Tier.RED)
            self.assertEqual(classify(str(yellow_file), rs.snapshot().rules).tier, Tier.YELLOW)
            self.assertEqual(classify(str(unknown_file), rs.snapshot().rules).tier, Tier.UNKNOWN)
            for path, code in (
                (red_file, "NOT_GREEN"),
                (yellow_file, "NOT_GREEN"),
                (unknown_file, "NOT_GREEN"),
            ):
                result = svc.quarantine_file(str(path), apply=True)
                self.assertEqual(result["status"], "rejected", path)
                self.assertEqual(result["code"], code, path)
                self.assertTrue(path.exists(), path)
            directory = cache / "dir.tmp"
            directory.mkdir()
            result = svc.quarantine_file(str(directory), apply=True)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "NOT_FILE")
            self.assertTrue(directory.is_dir())
            self.assertFalse(Path(svc.root).exists())

    def test_cross_volume_is_rejected_before_any_write(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "cross.tmp"
            src.write_bytes(b"x")
            cross_root = "C:\\p1q-cross-volume-" + uuid.uuid4().hex[:8]
            svc2 = QuarantineService(svc._rules, root=cross_root)
            result = svc2.quarantine_file(str(src), apply=True)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "CROSS_VOLUME")
            self.assertTrue(src.exists())
            self.assertFalse(Path(cross_root).exists())

    def test_cannot_quarantine_inside_quarantine(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "again.tmp"
            src.write_bytes(b"x")
            moved = svc.quarantine_file(str(src), apply=True)
            result = svc.quarantine_file(moved["entry"]["quarantine_path"], apply=True)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "IN_QUARANTINE")
            self.assertTrue(Path(moved["entry"]["quarantine_path"]).is_file())

    def test_reconcile_pending_upgrades_when_isolated_file_proves_intact(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "pending.tmp"
            src.write_bytes(b"pending")
            moved = svc.quarantine_file(str(src), apply=True)
            qpath = Path(moved["entry"]["quarantine_path"])
            batch = qpath.parent
            manifest = svc._load_manifest(batch)
            manifest["entries"][0]["status"] = "pending"
            manifest["entries"][0]["moved_at"] = ""
            manifest["entries"][0]["error"] = ""
            svc._write_manifest(batch, manifest)
            result = svc.reconcile()
            self.assertEqual(result["changed_entries"], 1)
            self.assertFalse(result["deleted_anything"])
            self.assertTrue(qpath.is_file())
            self.assertFalse(src.exists())
            reloaded = svc._load_manifest(batch)
            self.assertEqual(reloaded["entries"][0]["status"], "quarantined")
            self.assertEqual(reloaded["entries"][0]["error"], "")
            self.assertEqual(reloaded["entries"][0]["moved_at"], "")

    def test_reconcile_pending_with_bad_hash_is_needs_review(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "pending-bad.tmp"
            src.write_bytes(b"pending original")
            moved = svc.quarantine_file(str(src), apply=True)
            qpath = Path(moved["entry"]["quarantine_path"])
            batch = qpath.parent
            manifest = svc._load_manifest(batch)
            manifest["entries"][0]["status"] = "pending"
            manifest["entries"][0]["moved_at"] = ""
            manifest["entries"][0]["error"] = ""
            svc._write_manifest(batch, manifest)
            qpath.write_bytes(b"tampered bytes!!")
            os.utime(
                qpath,
                ns=(moved["entry"]["mtime_ns"], moved["entry"]["mtime_ns"]),
            )
            result = svc.reconcile()
            self.assertEqual(result["changed_entries"], 1)
            self.assertFalse(result["deleted_anything"])
            self.assertTrue(qpath.is_file())
            reloaded = svc._load_manifest(batch)
            self.assertEqual(reloaded["entries"][0]["status"], "needs_review")
            self.assertIn("HASH_MISMATCH", reloaded["entries"][0]["error"])

    def test_reconcile_pending_with_source_still_present_is_aborted(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "aborted.tmp"
            src.write_bytes(b"still here")
            moved = svc.quarantine_file(str(src), apply=True)
            qpath = Path(moved["entry"]["quarantine_path"])
            batch = qpath.parent
            manifest = svc._load_manifest(batch)
            manifest["entries"][0]["status"] = "pending"
            manifest["entries"][0]["moved_at"] = ""
            manifest["entries"][0]["error"] = ""
            svc._write_manifest(batch, manifest)
            qpath.unlink()
            src.write_bytes(b"still here")
            result = svc.reconcile()
            self.assertEqual(result["changed_entries"], 1)
            self.assertFalse(result["deleted_anything"])
            self.assertTrue(src.is_file())
            reloaded = svc._load_manifest(batch)
            self.assertEqual(reloaded["entries"][0]["status"], "aborted")
            listing = svc.list_entries(status="aborted")
            self.assertTrue(listing["entries"][0]["aborted_pending_confirmation"])
            plan = svc.confirm_aborted(moved["entry"]["entry_id"])
            self.assertEqual(plan["status"], "abort_planned")
            self.assertFalse(plan["deleted_anything"])
            confirmed = svc.confirm_aborted(moved["entry"]["entry_id"], apply=True)
            self.assertEqual(confirmed["status"], "aborted_confirmed")
            self.assertFalse(confirmed["deleted_anything"])
            self.assertFalse(svc.list_entries(status="aborted")["entries"][0][
                "aborted_pending_confirmation"
            ])

    def test_orphan_file_is_reported_not_deleted(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "orphan-source.tmp"
            src.write_bytes(b"x")
            moved = svc.quarantine_file(str(src), apply=True)
            qpath = Path(moved["entry"]["quarantine_path"])
            orphan = qpath.parent / "stray.bin"
            orphan.write_bytes(b"stray")
            result = svc.reconcile()
            self.assertEqual(result["orphan_count"], 1)
            self.assertIn(str(orphan), result["orphans"])
            self.assertTrue(orphan.is_file())
            self.assertFalse(result["deleted_anything"])

    def test_summary_and_invalid_status(self) -> None:
        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            src = cache / "summary.tmp"
            src.write_bytes(b"x" * 10)
            svc.quarantine_file(str(src), apply=True)
            listing = svc.list_entries(status="quarantined")
            self.assertEqual(listing["schema"], "cleantool.quarantine.list.v1")
            self.assertEqual(len(listing["entries"]), 1)
            self.assertTrue(listing["entries"][0]["can_restore"])
            self.assertFalse(listing["entries"][0]["deletable"])
            self.assertEqual(listing["summary"]["bytes_quarantined"], 10)
            with self.assertRaises(ValueError):
                svc.list_entries(status="deleted")

    def test_scan_service_exposes_explicit_quarantine_only(self) -> None:
        with _temp_dir() as td:
            cache = td / "cache"
            cache.mkdir()
            green = _rule("TEST-GREEN", Tier.GREEN, str(cache))
            rules = RuleService([green], [green], "test-v1")
            service = ScanService(
                rules,
                index_dir=str(td / "index"),
                cache_path=str(td / "cache.json"),
                quarantine_root=str(td / "quarantine"),
                load_cache=False,
            )
            caps = service.describe()["capabilities"]
            self.assertFalse(caps["read_only"])
            self.assertTrue(caps["scan_read_only"])
            self.assertFalse(caps["delete"])
            self.assertTrue(caps["quarantine"])
            self.assertTrue(caps["purge"])
            self.assertTrue(caps["restore"])
            src = cache / "service.tmp"
            src.write_bytes(b"service")
            planned = service.quarantine_file(str(src))
            self.assertEqual(planned["status"], "planned")
            moved = service.quarantine_file(str(src), apply=True)
            self.assertEqual(moved["status"], "quarantined")
            listing = service.quarantine_entries(status="quarantined")
            self.assertEqual(len(listing["entries"]), 1)
            restored = service.restore_quarantine(listing["entries"][0]["entry_id"], apply=True)
            self.assertEqual(restored["status"], "restored")
            self.assertTrue(src.is_file())
            self.assertFalse(service.classify(str(td / "quarantine" / "x"))["deletable"])

    def test_purge_shares_quarantine_lock_and_audit_fields_and_reconcile_preserves_error(self) -> None:
        from cleantool.purge import PurgeService

        with _temp_dir() as td:
            svc, cache, _ = _setup(td)
            purge = PurgeService(svc)
            self.assertIs(purge._lock, svc._lock)
            src = cache / "audit.tmp"
            src.write_bytes(b"hello")
            moved = svc.quarantine_file(str(src), apply=True)
            self.assertEqual(moved["status"], "quarantined")
            self.assertTrue(moved["rules_known"])
            # Mark needs_review with a custom error and ensure reconcile preserves it.
            batch_dir = Path(svc.root) / moved["batch_id"]
            manifest_path = batch_dir / "manifest.json"
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            data["entries"][0]["status"] = "needs_review"
            data["entries"][0]["error"] = "ENCRYPT_FAILED: volume unsupported"
            manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            rec = svc.reconcile()
            self.assertEqual(rec["changed_entries"], 0)
            after = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(after["entries"][0]["error"], "ENCRYPT_FAILED: volume unsupported")


if __name__ == "__main__":
    unittest.main()

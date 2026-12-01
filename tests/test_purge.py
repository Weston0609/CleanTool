from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

from cleantool.models import QUARANTINE_SCHEMA_V11, Rule, Tier
from cleantool.purge import PurgeService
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
    path = base / ("purge-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _setup(root: Path, *, retention_days: int = 0):
    cache = root / "cache"
    cache.mkdir()
    green = _rule("TEST-GREEN", Tier.GREEN, str(cache))
    rules = RuleService([green], green_rules=[green], version="test-v1")
    svc = QuarantineService(rules, root=str(root / "quarantine"), retention_days=retention_days)
    return svc, PurgeService(svc), cache


def _quarantine_one(svc: QuarantineService, cache: Path, *, data: bytes = b"purge me"):
    src = cache / "purge.tmp"
    src.write_bytes(data)
    moved = svc.quarantine_file(str(src), apply=True)
    entry = moved["entry"]
    return src, entry, Path(entry["quarantine_path"]), Path(entry["quarantine_path"]).parent


class PurgeTests(unittest.TestCase):
    def test_dry_run_never_deletes_and_manifest_stays_quarantined(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            src, entry, qpath, batch = _quarantine_one(svc, cache)
            result = purge.purge_entry(entry["entry_id"])
            self.assertEqual(result["status"], "purge_planned")
            self.assertEqual(result["code"], "OK")
            self.assertTrue(result["dry_run"])
            self.assertFalse(result["deleted_anything"])
            self.assertEqual(result["bytes_to_release"], 8)
            self.assertEqual(result["bytes_released"], 0)
            self.assertEqual(result["rules_version"], "test-v1")
            self.assertTrue(result["rules_hash"])
            self.assertTrue(result["rules_known"])
            self.assertEqual(result["entry"]["rules_version"], "test-v1")
            self.assertTrue(qpath.is_file())
            manifest = svc._load_manifest(batch)
            self.assertEqual(manifest["entries"][0]["status"], "quarantined")
            self.assertFalse(manifest["deleted_anything"])

    def test_apply_purges_marks_manifest_and_reports_released_bytes(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            src, entry, qpath, batch = _quarantine_one(svc, cache)
            result = purge.purge_entry(entry["entry_id"], apply=True)
            self.assertEqual(result["status"], "purged")
            self.assertEqual(result["code"], "OK")
            self.assertFalse(result["dry_run"])
            self.assertTrue(result["deleted_anything"])
            self.assertFalse(result["entry"]["deletable"])
            self.assertEqual(result["bytes_released"], 8)
            self.assertEqual(result["rules_version"], "test-v1")
            self.assertTrue(result["rules_hash"])
            self.assertTrue(result["rules_known"])
            self.assertFalse(qpath.exists())
            manifest = svc._load_manifest(batch)
            self.assertEqual(manifest["schema"], QUARANTINE_SCHEMA_V11)
            self.assertTrue(manifest["deleted_anything"])
            self.assertEqual(manifest["entries"][0]["status"], "purged")
            self.assertTrue(manifest["entries"][0]["purged_at"])
            summary = svc.summary()
            self.assertEqual(summary["counts"]["purged"], 1)
            self.assertEqual(summary["bytes_released"], 8)
            self.assertEqual(summary["bytes_quarantined"], 0)
            self.assertEqual(summary["bytes_on_disk"], 0)
            self.assertFalse(summary["deleted_anything"])
            schema = json.loads(
                (Path("schemas") / "quarantine.v1.1.schema.json").read_text(encoding="utf-8")
            )
            try:
                import jsonschema
            except ImportError:  # pragma: no cover - environment optional
                jsonschema = None
            if jsonschema is not None:
                jsonschema.validate(manifest, schema)

    def test_unknown_entry_id_is_rejected_without_deleting(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            _src, _entry, qpath, _batch = _quarantine_one(svc, cache)
            result = purge.purge_entry("no-such-entry", apply=True)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "ENTRY_NOT_FOUND")
            self.assertFalse(result["deleted_anything"])
            self.assertTrue(qpath.is_file())

    def test_non_quarantined_entry_is_rejected(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            _src, entry, qpath, batch = _quarantine_one(svc, cache)
            manifest = svc._load_manifest(batch)
            manifest["entries"][0]["status"] = "pending"
            svc._write_manifest(batch, manifest)
            with mock.patch("cleantool.purge.os.remove") as remove:
                result = purge.purge_entry(entry["entry_id"], apply=True)
            remove.assert_not_called()
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "NOT_QUARANTINED")
            self.assertTrue(qpath.is_file())

    def test_missing_quarantine_file_is_rejected(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            _src, entry, qpath, _batch = _quarantine_one(svc, cache)
            qpath.unlink()
            result = purge.purge_entry(entry["entry_id"], apply=True)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "QUARANTINE_FILE_MISSING")
            self.assertFalse(result["deleted_anything"])

    def test_retention_not_due_is_rejected(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td, retention_days=30)
            _src, entry, qpath, _batch = _quarantine_one(svc, cache)
            result = purge.purge_entry(entry["entry_id"], apply=True)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "RETENTION_NOT_DUE")
            self.assertTrue(qpath.is_file())
            self.assertFalse(result["deleted_anything"])

    def test_hash_mismatch_is_rejected_before_any_deletion(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            _src, entry, qpath, _batch = _quarantine_one(svc, cache, data=b"01234567")
            qpath.write_bytes(b"76543210")
            os.utime(qpath, ns=(entry["mtime_ns"], entry["mtime_ns"]))
            with mock.patch("cleantool.purge.os.remove") as remove:
                result = purge.purge_entry(entry["entry_id"], apply=True)
            remove.assert_not_called()
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "HASH_MISMATCH")
            self.assertTrue(qpath.is_file())

    def test_original_path_reappearing_blocks_purge(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            src, entry, qpath, _batch = _quarantine_one(svc, cache)
            src.write_bytes(b"same name again")
            with mock.patch("cleantool.purge.os.remove") as remove:
                result = purge.purge_entry(entry["entry_id"], apply=True)
            remove.assert_not_called()
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "ORIGINAL_REAPPEARED")
            self.assertTrue(qpath.is_file())
            self.assertTrue(src.is_file())

    def test_nested_quarantine_path_is_rejected_by_hard_guard(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            _src, entry, qpath, batch = _quarantine_one(svc, cache)
            nested = batch / "nested"
            nested.mkdir()
            nested_file = nested / "moved-by-hand.bin"
            nested_file.write_bytes(b"not direct")
            manifest = svc._load_manifest(batch)
            manifest["entries"][0]["quarantine_path"] = str(nested_file)
            svc._write_manifest(batch, manifest)
            with mock.patch("cleantool.purge.os.remove") as remove:
                result = purge.purge_entry(entry["entry_id"], apply=True)
            remove.assert_not_called()
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "BAD_QUARANTINE_PATH")
            self.assertTrue(nested_file.is_file())
            self.assertTrue(qpath.is_file())

    def test_delete_failure_keeps_file_and_quarantined_status(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            _src, entry, qpath, batch = _quarantine_one(svc, cache)
            with mock.patch(
                "cleantool.purge.os.remove", side_effect=OSError("locked by test")
            ):
                result = purge.purge_entry(entry["entry_id"], apply=True)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["code"], "PURGE_DELETE_FAILED")
            self.assertFalse(result["deleted_anything"])
            self.assertTrue(qpath.is_file())
            manifest = svc._load_manifest(batch)
            self.assertEqual(manifest["entries"][0]["status"], "quarantined")
            self.assertIn("PURGE_DELETE_FAILED", manifest["entries"][0]["error"])

    def test_old_v1_manifest_upgrades_without_fabricating_rules_metadata(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            _src, entry, _qpath, batch = _quarantine_one(svc, cache)
            manifest = svc._load_manifest(batch)
            manifest["schema"] = "cleantool.quarantine.v1"
            for key in ("rules_version", "rules_hash", "tool_version"):
                manifest.pop(key, None)
            # Write an actual legacy v1 document; the service writer upgrades
            # to v1.1, so this fixture must bypass it.
            (batch / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            listing = svc.list_entries(status="quarantined")
            self.assertFalse(listing["entries"][0]["rules_known"])
            result = purge.purge_entry(entry["entry_id"], apply=True)
            self.assertEqual(result["status"], "purged")
            self.assertEqual(result["rules_version"], "")
            self.assertEqual(result["rules_hash"], "")
            self.assertFalse(result["rules_known"])
            upgraded = svc._load_manifest(batch)
            self.assertEqual(upgraded["schema"], QUARANTINE_SCHEMA_V11)
            self.assertEqual(upgraded["rules_version"], "")
            self.assertEqual(upgraded["rules_hash"], "")
            self.assertEqual(upgraded["tool_version"], "")
            self.assertTrue(upgraded["deleted_anything"])

    def test_purge_result_matches_its_schema(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _setup(td)
            _src, entry, _qpath, _batch = _quarantine_one(svc, cache)
            planned = purge.purge_entry(entry["entry_id"])
            applied = purge.purge_entry(entry["entry_id"], apply=True)
            schema = json.loads(
                (Path("schemas") / "purge.result.v1.schema.json").read_text(encoding="utf-8")
            )
            try:
                import jsonschema
            except ImportError:  # pragma: no cover - environment optional
                jsonschema = None
            if jsonschema is not None:
                jsonschema.validate(planned, schema)
                jsonschema.validate(applied, schema)

    def test_cli_purge_is_dry_run_by_default_and_apply_deletes(self) -> None:
        with _temp_dir() as td:
            svc, _purge, cache = _setup(td)
            _src, entry, qpath, _batch = _quarantine_one(svc, cache)
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            base = [
                sys.executable,
                "main.py",
                "quarantine-purge",
                "--root",
                str(svc.root),
                "--retention-days",
                "0",
                "--entry",
                entry["entry_id"],
                "--json",
            ]
            planned = subprocess.run(
                base,
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(planned.returncode, 0, planned.stderr)
            payload = json.loads(planned.stdout)
            self.assertEqual(payload["status"], "purge_planned")
            self.assertFalse(payload["deleted_anything"])
            self.assertEqual(payload["rules_version"], "test-v1")
            self.assertTrue(payload["rules_known"])
            self.assertTrue(qpath.is_file())
            applied = subprocess.run(
                base + ["--apply"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                check=False,
            )
            self.assertEqual(applied.returncode, 0, applied.stderr)
            payload = json.loads(applied.stdout)
            self.assertEqual(payload["status"], "purged")
            self.assertTrue(payload["deleted_anything"])
            self.assertEqual(payload["rules_version"], "test-v1")
            self.assertTrue(payload["rules_hash"])
            self.assertFalse(qpath.exists())

    def test_summary_on_disk_bytes_reflects_actual_file(self) -> None:
        with _temp_dir() as td:
            svc, _purge, cache = _setup(td)
            _src, _entry, qpath, _batch = _quarantine_one(svc, cache, data=b"1234")
            with open(qpath, "ab") as handle:
                handle.write(b"changed outside the tool")
            summary = svc.summary()
            self.assertEqual(summary["bytes_on_disk"], len(qpath.read_bytes()))
            self.assertNotEqual(summary["bytes_on_disk"], 4)

    def test_scan_service_purge_is_busy_safe_and_reports_released_bytes(self) -> None:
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
                quarantine_retention_days=0,
                load_cache=False,
            )
            src = cache / "service-purge.tmp"
            src.write_bytes(b"1234567890")
            moved = service.quarantine_file(str(src), apply=True)
            entry_id = moved["entry"]["entry_id"]
            planned = service.purge_quarantine(entry_id)
            self.assertEqual(planned["status"], "purge_planned")
            self.assertFalse(planned["deleted_anything"])
            purged = service.purge_quarantine(entry_id, apply=True)
            self.assertEqual(purged["status"], "purged")
            self.assertTrue(purged["deleted_anything"])
            self.assertEqual(service.quarantine_summary()["bytes_released"], 10)
            self.assertTrue(service.describe()["capabilities"]["purge"])
            self.assertFalse(service.describe()["capabilities"]["delete"])

    def test_scan_service_rejects_purge_while_scanning(self) -> None:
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
                quarantine_retention_days=0,
                load_cache=False,
            )
            src = cache / "busy.tmp"
            src.write_bytes(b"busy")
            moved = service.quarantine_file(str(src), apply=True)
            with mock.patch.object(
                service._coordinator,
                "status",
                return_value={"busy": True, "scan_id": "scan-busy"},
            ):
                result = service.purge_quarantine(moved["entry"]["entry_id"], apply=True)
            self.assertEqual(result["schema"], "cleantool.purge.result.v1")
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "SCAN_IN_PROGRESS")
            self.assertFalse(result["deleted_anything"])
            self.assertTrue(Path(moved["entry"]["quarantine_path"]).is_file())


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

from cleantool.batch import BATCH_SCHEMA, MAX_BATCH_ITEMS, BatchService
from cleantool.models import Rule, Tier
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
    path = base / ("batch-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _setup(root: Path):
    cache = root / "cache"
    cache.mkdir()
    green = _rule("TEST-GREEN", Tier.GREEN, str(cache))
    rules = RuleService([green], green_rules=[green], version="test-v1")
    quarantine = QuarantineService(
        rules, root=str(root / "quarantine"), retention_days=0
    )
    return BatchService(quarantine, PurgeService(quarantine)), quarantine, cache


def _write(cache: Path, name: str, data: bytes = b"batch-data") -> Path:
    path = cache / name
    path.write_bytes(data)
    return path


def _schema(name: str) -> dict:
    return json.loads((Path("schemas") / name).read_text(encoding="utf-8"))


def _validate(payload: dict) -> None:
    try:
        import jsonschema
    except ImportError:  # pragma: no cover - environment optional
        return
    jsonschema.validate(payload, _schema("batch.result.v1.schema.json"))


class BatchQuarantineTests(unittest.TestCase):
    def test_dry_run_is_planned_and_does_not_create_quarantine_root(self) -> None:
        with _temp_dir() as td:
            batch, svc, cache = _setup(td)
            first = _write(cache, "a.tmp", b"a" * 10)
            second = _write(cache, "b.tmp", b"b" * 20)
            result = batch.quarantine_paths([str(first), str(second)])
            self.assertEqual(result["schema"], BATCH_SCHEMA)
            self.assertEqual(result["kind"], "quarantine")
            self.assertEqual(result["status"], "planned")
            self.assertTrue(result["dry_run"])
            self.assertFalse(result["deleted_anything"])
            self.assertEqual(result["requested"], 2)
            self.assertEqual(result["unique"], 2)
            self.assertEqual(result["summary"]["planned"], 2)
            self.assertEqual(result["summary"]["bytes_planned"], 30)
            self.assertEqual([item["item_index"] for item in result["items"]], [1, 2])
            self.assertTrue(first.is_file())
            self.assertTrue(second.is_file())
            self.assertFalse(Path(svc.root).exists())
            _validate(result)

    def test_apply_moves_each_file_and_keeps_deleted_anything_false(self) -> None:
        with _temp_dir() as td:
            batch, svc, cache = _setup(td)
            first = _write(cache, "a.tmp", b"a" * 10)
            second = _write(cache, "b.tmp", b"b" * 20)
            result = batch.quarantine_paths([str(first), str(second)], apply=True)
            self.assertEqual(result["status"], "completed")
            self.assertFalse(result["dry_run"])
            self.assertFalse(result["deleted_anything"])
            self.assertEqual(result["summary"]["succeeded"], 2)
            self.assertEqual(result["summary"]["bytes_moved"], 30)
            self.assertFalse(first.exists())
            self.assertFalse(second.exists())
            listed = svc.list_entries()
            self.assertEqual(len(listed["entries"]), 2)
            self.assertTrue(all(item["status"] == "quarantined" for item in listed["entries"]))
            _validate(result)

    def test_duplicate_paths_are_deduplicated_case_insensitively(self) -> None:
        with _temp_dir() as td:
            batch, _svc, cache = _setup(td)
            path = _write(cache, "a.tmp")
            result = batch.quarantine_paths([str(path), str(path).upper()])
            self.assertEqual(result["requested"], 2)
            self.assertEqual(result["unique"], 1)
            self.assertEqual(result["duplicates_removed"], 1)
            self.assertEqual(result["status"], "planned")
            self.assertEqual(len(result["items"]), 1)

    def test_empty_and_oversized_batches_are_rejected_before_any_call(self) -> None:
        with _temp_dir() as td:
            batch, _svc, cache = _setup(td)
            empty = batch.quarantine_paths([])
            self.assertEqual(empty["status"], "rejected")
            self.assertEqual(empty["code"], "EMPTY_BATCH")
            self.assertEqual(empty["items"], [])
            self.assertFalse(Path(_svc.root).exists())

            too_many = batch.quarantine_paths(
                [str(cache / f"missing-{i}.tmp") for i in range(MAX_BATCH_ITEMS + 1)]
            )
            self.assertEqual(too_many["status"], "rejected")
            self.assertEqual(too_many["code"], "BATCH_TOO_LARGE")
            self.assertEqual(too_many["items"], [])
            self.assertFalse(Path(_svc.root).exists())
            _validate(empty)
            _validate(too_many)

    def test_one_bad_path_does_not_stop_the_other_items(self) -> None:
        with _temp_dir() as td:
            batch, _svc, cache = _setup(td)
            first = _write(cache, "a.tmp")
            missing = cache / "missing.tmp"
            second = _write(cache, "b.tmp")
            result = batch.quarantine_paths(
                [str(first), str(missing), str(second)], apply=True
            )
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["summary"]["succeeded"], 2)
            self.assertEqual(result["summary"]["rejected"], 1)
            self.assertEqual([item["status"] for item in result["items"]], [
                "quarantined", "rejected", "quarantined"
            ])
            self.assertFalse(first.exists())
            self.assertFalse(second.exists())
            _validate(result)


class BatchRestorePurgeTests(unittest.TestCase):
    def _quarantine_two(self, batch: BatchService, cache: Path):
        first = _write(cache, "one.tmp", b"1" * 11)
        second = _write(cache, "two.tmp", b"2" * 13)
        moved = batch.quarantine_paths([str(first), str(second)], apply=True)
        self.assertEqual(moved["status"], "completed")
        return first, second, [item["entry"]["entry_id"] for item in moved["items"]]

    def test_restore_batch_restores_every_entry(self) -> None:
        with _temp_dir() as td:
            batch, svc, cache = _setup(td)
            first, second, entry_ids = self._quarantine_two(batch, cache)
            result = batch.restore_entries(entry_ids, apply=True)
            self.assertEqual(result["status"], "completed")
            self.assertFalse(result["deleted_anything"])
            self.assertEqual(result["summary"]["succeeded"], 2)
            self.assertEqual(result["summary"]["bytes_restored"], 24)
            self.assertEqual(first.read_bytes(), b"1" * 11)
            self.assertEqual(second.read_bytes(), b"2" * 13)
            self.assertTrue(all(item["status"] == "restored" for item in result["items"]))
            _validate(result)

    def test_purge_batch_dry_run_never_deletes(self) -> None:
        with _temp_dir() as td:
            batch, svc, cache = _setup(td)
            _first, _second, entry_ids = self._quarantine_two(batch, cache)
            with mock.patch("cleantool.purge.os.remove") as remove:
                result = batch.purge_entries(entry_ids)
            self.assertEqual(result["status"], "planned")
            self.assertEqual(result["summary"]["planned"], 2)
            self.assertEqual(result["summary"]["bytes_released"], 0)
            self.assertFalse(result["deleted_anything"])
            remove.assert_not_called()
            listed = svc.list_entries()
            self.assertTrue(all(item["status"] == "quarantined" for item in listed["entries"]))
            _validate(result)

    def test_purge_batch_apply_releases_only_valid_entries(self) -> None:
        with _temp_dir() as td:
            batch, svc, cache = _setup(td)
            first, second, entry_ids = self._quarantine_two(batch, cache)
            result = batch.purge_entries(entry_ids + ["no-such-entry"], apply=True)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["summary"]["succeeded"], 2)
            self.assertEqual(result["summary"]["rejected"], 1)
            self.assertEqual(result["summary"]["bytes_released"], 24)
            self.assertTrue(result["deleted_anything"])
            self.assertFalse(first.exists())
            self.assertFalse(second.exists())
            listed = svc.list_entries()
            self.assertEqual(listed["summary"]["counts"]["purged"], 2)
            _validate(result)

    def test_duplicate_entry_ids_are_only_purged_once(self) -> None:
        with _temp_dir() as td:
            batch, _svc, cache = _setup(td)
            first = _write(cache, "one.tmp")
            moved = batch.quarantine_paths([str(first)], apply=True)
            entry_id = moved["items"][0]["entry"]["entry_id"]
            result = batch.purge_entries([entry_id, entry_id], apply=True)
            self.assertEqual(result["requested"], 2)
            self.assertEqual(result["unique"], 1)
            self.assertEqual(result["duplicates_removed"], 1)
            self.assertEqual(result["summary"]["succeeded"], 1)
            self.assertEqual(result["summary"]["bytes_released"], len(b"batch-data"))


class BatchServiceTests(unittest.TestCase):
    def test_scan_service_rejects_whole_batch_while_scan_is_busy(self) -> None:
        with _temp_dir() as td:
            service = ScanService(
                index_dir=str(td / "index"),
                cache_path=str(td / "cache.json"),
                quarantine_root=str(td / "quarantine"),
                load_cache=False,
            )
            service._coordinator.status = lambda: {"busy": True, "state": "running"}
            with mock.patch.object(service._batch, "quarantine_paths") as call:
                result = service.quarantine_batch([str(td / "a.tmp")])
            call.assert_not_called()
            self.assertEqual(result["status"], "busy")
            self.assertEqual(result["code"], "SCAN_IN_PROGRESS")
            self.assertFalse(result["deleted_anything"])


class BatchCliTests(unittest.TestCase):
    def _run_main(self, argv: list[str], service) -> tuple[int, str]:
        from cleantool.cli import main

        buffer = io.StringIO()
        with mock.patch("cleantool.cli._quarantine_service", return_value=service), \
             contextlib.redirect_stdout(buffer):
            code = main(argv)
        return code, buffer.getvalue()

    def test_cli_from_file_dry_run_then_apply(self) -> None:
        with _temp_dir() as td:
            batch, svc, cache = _setup(td)
            first = _write(cache, "a.tmp")
            second = _write(cache, "b.tmp")
            listing = td / "paths.txt"
            listing.write_text(f"{first}\n{second}\n", encoding="utf-8-sig")
            base = [
                "quarantine-batch",
                "--from-file", str(listing),
                "--root", str(svc.root),
                "--retention-days", "0",
                "--json",
            ]
            code, output = self._run_main(base, svc)
            self.assertEqual(code, 0)
            planned = json.loads(output)
            self.assertEqual(planned["status"], "planned")
            self.assertTrue(planned["dry_run"])
            self.assertTrue(first.is_file())
            self.assertTrue(second.is_file())
            _validate(planned)

            code, output = self._run_main(base + ["--apply"], svc)
            self.assertEqual(code, 0)
            applied = json.loads(output)
            self.assertEqual(applied["status"], "completed")
            self.assertTrue(applied["dry_run"] is False)
            self.assertFalse(first.exists())
            self.assertFalse(second.exists())
            _validate(applied)

    def test_cli_rejects_empty_input_without_creating_root(self) -> None:
        with _temp_dir() as td:
            _batch, svc, _cache = _setup(td)
            code, output = self._run_main(
                ["quarantine-batch", "--root", str(svc.root), "--json"], svc
            )
            self.assertEqual(code, 1)
            rejected = json.loads(output)
            self.assertEqual(rejected["status"], "rejected")
            self.assertEqual(rejected["code"], "EMPTY_BATCH")
            self.assertFalse(Path(svc.root).exists())
            _validate(rejected)

    def test_real_cli_factory_passes_rule_service_not_raw_list(self) -> None:
        # Regression: _quarantine_service used to pass snapshot().rules (a list)
        # into QuarantineService, which calls .snapshot() itself. Mocking the
        # factory in the other CLI tests hid the resulting AttributeError.
        from cleantool.cli import main

        buffer = io.StringIO()
        local_appdata = os.environ.get("LOCALAPPDATA", r"C:\Users\demo\AppData\Local")
        target = rf"{local_appdata}\CleanToolSmoke\unknown.tmp"
        with contextlib.redirect_stdout(buffer):
            code = main(["quarantine-batch", "--path", target, "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["status"], "rejected")
        self.assertEqual(payload["items"][0]["status"], "rejected")
        self.assertNotEqual(payload["items"][0]["code"], "BATCH_ITEM_INTERNAL")
        self.assertFalse(payload["deleted_anything"])


if __name__ == "__main__":
    unittest.main()

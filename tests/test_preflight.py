from __future__ import annotations

import contextlib
import shutil
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from cleantool.models import Rule, Tier
from cleantool.preflight import (
    PREFLIGHT_SCHEMA,
    check_directory,
    run_data_dir_preflight,
)
from cleantool.service import RuleService, ScanService


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("pf-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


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


def _failed_preflight(**_: object) -> dict:
    return {
        "schema": PREFLIGHT_SCHEMA,
        "ok": False,
        "checked_at_utc": "",
        "checks": [],
        "message": "数据目录不可写：index=...（PermissionError: denied）",
        "deleted_anything": False,
    }


class PreflightTests(unittest.TestCase):
    def test_all_three_directories_are_writable(self) -> None:
        with _temp_dir() as td:
            index = Path(td) / "index"
            logs = Path(td) / "logs"
            quarantine = Path(td) / "quarantine"
            index.mkdir()
            logs.mkdir()
            result = run_data_dir_preflight(
                index_dir=index, logs_dir=logs, quarantine_root=quarantine
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["schema"], PREFLIGHT_SCHEMA)
            self.assertFalse(result["deleted_anything"])
            names = [item["name"] for item in result["checks"]]
            self.assertEqual(names, ["index", "logs", "quarantine"])
            quarantine_check = result["checks"][2]
            self.assertTrue(quarantine_check["ok"])
            self.assertTrue(quarantine_check["will_create"])
            self.assertFalse(quarantine.exists())

    def test_existing_file_is_not_a_directory(self) -> None:
        with _temp_dir() as td:
            target = Path(td) / "index"
            target.write_text("not a directory", encoding="utf-8")
            check = check_directory("index", target)
            self.assertFalse(check["ok"])
            self.assertEqual(check["code"], "NOT_A_DIRECTORY")
            self.assertEqual(check["path"], str(target))

    def test_unwritable_directory_reports_os_error(self) -> None:
        with _temp_dir() as td:
            with mock.patch(
                "cleantool.preflight.tempfile.NamedTemporaryFile",
                side_effect=PermissionError(13, "Permission denied"),
            ):
                check = check_directory("logs", td)
            self.assertFalse(check["ok"])
            self.assertEqual(check["code"], "UNWRITABLE")
            self.assertIn("PermissionError", check["message"])

    def test_blocked_probe_times_out_instead_of_hanging(self) -> None:
        with _temp_dir() as td:
            with mock.patch(
                "cleantool.preflight._probe_directory",
                side_effect=lambda *a, **k: time.sleep(0.5),
            ):
                started = time.monotonic()
                check = check_directory("quarantine", td, timeout_seconds=0.05)
                elapsed = time.monotonic() - started
            self.assertFalse(check["ok"])
            self.assertEqual(check["code"], "TIMEOUT")
            self.assertIn("检测超过", check["message"])
            self.assertLess(elapsed, 1.0)


class ScanServicePreflightTests(unittest.TestCase):
    def _service(self, td: Path, runner) -> ScanService:
        root = td / "green"
        root.mkdir()
        rule = _green("PF-GREEN", root)
        rules = RuleService([rule], [rule], "pf-v1")
        return ScanService(
            rules,
            index_dir=str(td / "index"),
            logs_dir=str(td / "logs"),
            cache_path=str(td / "cache.json"),
            quarantine_root=str(td / "quarantine"),
            load_cache=False,
            preflight_runner=runner,
        )

    def test_all_scan_entries_reject_when_preflight_fails(self) -> None:
        with _temp_dir() as td:
            service = self._service(td, _failed_preflight)
            candidate = service.start_candidate_scan()
            self.assertEqual(candidate["status"], "busy")
            self.assertEqual(candidate["code"], "DATA_DIR_UNWRITABLE")
            occupancy = service.start_occupancy_scan()
            self.assertEqual(occupancy["status"], "busy")
            self.assertEqual(occupancy["code"], "DATA_DIR_UNWRITABLE")
            p2 = service.p2_scan()
            self.assertEqual(p2["status"], "rejected")
            self.assertEqual(p2["code"], "DATA_DIR_UNWRITABLE")
            p321 = service.p321_scan()
            self.assertEqual(p321["status"], "busy")
            self.assertEqual(p321["code"], "DATA_DIR_UNWRITABLE")
            self.assertFalse(service.status()["busy"])
            self.assertFalse(candidate["deleted_anything"] if "deleted_anything" in candidate else False)

    def test_preflight_result_is_cached_until_refresh(self) -> None:
        with _temp_dir() as td:
            calls: list[int] = []

            def runner(**_: object) -> dict:
                calls.append(1)
                return {
                    "schema": PREFLIGHT_SCHEMA,
                    "ok": True,
                    "checked_at_utc": "",
                    "checks": [],
                    "message": "ok",
                    "deleted_anything": False,
                }

            service = self._service(td, runner)
            self.assertTrue(service.data_dir_preflight()["ok"])
            self.assertTrue(service.data_dir_preflight()["ok"])
            self.assertEqual(len(calls), 1)
            self.assertTrue(service.data_dir_preflight(refresh=True)["ok"])
            self.assertEqual(len(calls), 2)

    def test_timed_out_preflight_is_sticky(self) -> None:
        with _temp_dir() as td:
            calls: list[int] = []

            def runner(**_: object) -> dict:
                calls.append(1)
                return {
                    "schema": PREFLIGHT_SCHEMA,
                    "ok": False,
                    "checked_at_utc": "",
                    "checks": [
                        {
                            "name": "quarantine",
                            "path": "X",
                            "ok": False,
                            "code": "TIMEOUT",
                            "message": "blocked",
                        }
                    ],
                    "message": "数据目录不可写：quarantine=X（blocked）",
                    "deleted_anything": False,
                }

            service = self._service(td, runner)
            self.assertEqual(
                service.start_candidate_scan()["code"], "DATA_DIR_UNWRITABLE"
            )
            self.assertEqual(
                service.start_candidate_scan()["code"], "DATA_DIR_UNWRITABLE"
            )
            self.assertEqual(len(calls), 1)
            self.assertFalse(service.data_dir_preflight(refresh=True, force=True)["ok"])
            self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()

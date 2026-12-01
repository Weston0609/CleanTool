from __future__ import annotations

import contextlib
import shutil
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from cleantool.service import ScanService


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p32tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("s-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _inventory() -> dict:
    return {
        "schema": "cleantool.p3.yellow_inventory.v1",
        "scan_id": "20260101-000000-test",
        "status": "complete",
        "coverage": "complete",
        "rules_version": "test-v1",
        "rules_hash": "sha256:" + "a" * 64,
        "yellow_rules": 2,
        "items": [
            {
                "rule_id": "YELLOW-APP",
                "route": "app_cache",
                "coverage": "complete",
                "size_bytes": 1,
                "deletable": False,
                "auto_select": False,
            },
            {
                "rule_id": "YELLOW-LOG",
                "route": "observe",
                "coverage": "complete",
                "size_bytes": 2,
                "deletable": False,
                "auto_select": False,
            },
        ],
        "totals": {"bytes": 3, "files": 2, "dirs": 0, "denied": 0, "reparse_skipped": 0, "errors": 0, "overlap_deduped": True},
        "deleted_anything": False,
    }


class YellowServiceTests(unittest.TestCase):
    def _service(self, td: Path) -> ScanService:
        return ScanService(
            index_dir=str(td / "index"),
            cache_path=str(td / "cache.json"),
            quarantine_root=str(td / "quarantine"),
            p3_state_dir=str(td / "p3"),
            load_cache=False,
        )

    def test_scan_is_kept_in_memory_and_list_filters(self) -> None:
        with _temp_dir() as td:
            service = self._service(td)
            fixture = _inventory()
            with patch("cleantool.service.scan_yellow", return_value=fixture) as scan:
                result = service.p32_scan()
            scan.assert_called_once()
            self.assertEqual(result["scan_id"], fixture["scan_id"])
            self.assertIs(service.p32_last(), fixture)
            status = service.p32_status()
            self.assertTrue(status["has_last"])
            self.assertEqual(status["yellow_rules"], 2)
            listed = service.p32_list(route="observe")
            self.assertEqual(listed["status"], "ok")
            self.assertEqual(listed["total"], 1)
            self.assertEqual(listed["items"][0]["rule_id"], "YELLOW-LOG")
            empty = service.p32_list(route="official_system")
            self.assertEqual(empty["total"], 0)
            self.assertFalse(empty["deleted_anything"])

    def test_list_without_scan_does_not_fake_zero(self) -> None:
        with _temp_dir() as td:
            service = self._service(td)
            result = service.p32_list()
            self.assertEqual(result["status"], "empty")
            self.assertEqual(result["code"], "NO_INVENTORY")
            self.assertEqual(result["items"], [])
            self.assertIn("p32-list --in", result["message"])
            self.assertNotIn("请先运行 p32-scan", result["message"])

    def test_busy_returns_no_totals(self) -> None:
        with _temp_dir() as td:
            service = self._service(td)
            with patch.object(
                service._coordinator,
                "status",
                return_value={"busy": True, "cleanup_busy": False, "scan_id": "x"},
            ), patch("cleantool.service.scan_yellow") as scan:
                result = service.p32_scan()
            scan.assert_not_called()
            self.assertEqual(result["status"], "busy")
            self.assertEqual(result["code"], "SCAN_IN_PROGRESS")
            self.assertNotIn("totals", result)
            self.assertNotIn("items", result)
            self.assertFalse(result["deleted_anything"])

    def test_internal_error_releases_the_slot(self) -> None:
        with _temp_dir() as td:
            service = self._service(td)
            with patch("cleantool.service.scan_yellow", side_effect=RuntimeError("boom")):
                result = service.p32_scan()
            self.assertEqual(result["status"], "error")
            self.assertEqual(result["code"], "P32_INTERNAL")
            self.assertFalse(service.p32_status()["cleanup_busy"])


if __name__ == "__main__":
    unittest.main()

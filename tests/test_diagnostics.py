from __future__ import annotations

import json
import logging
import os
import shutil
import unittest
import uuid
from pathlib import Path
from unittest import mock

from cleantool import logs
from cleantool.diagnostics import (
    DIAGNOSTICS_SCHEMA,
    build_diagnostics,
    render_preview,
    write_diagnostics,
)

TMP_BASE = Path(__file__).resolve().parent / "_p24tmp"


class _FakeService:
    def __init__(self, home: str, username: str) -> None:
        self.home = home
        self.username = username

    def describe(self) -> dict:
        return {
            "schema": "cleantool.service.v1",
            "cache": {"path": str(Path(self.home) / "AppData" / "Local" / "CleanTool" / "cache")},
            "other_drive": str(Path("D:/data/sample.bin")),
            "profile": str(Path("C:/Users") / self.username / "secret.txt"),
            "environment": {
                "computer_name": "DESKTOP-PRIVATE",
                "user_domain": "PRIVATE-DOMAIN",
            },
            "events": [{"at": "2026-11-24T00:00:00+08:00", "event": "scan_complete"}],
        }


class LoggingTests(unittest.TestCase):
    def setUp(self) -> None:
        TMP_BASE.mkdir(parents=True, exist_ok=True)
        logs.reset_logging()
        self.tmp = TMP_BASE / ("tmp-" + uuid.uuid4().hex)
        self.tmp.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def tearDown(self) -> None:
        logs.reset_logging()

    def test_setup_is_idempotent_and_writes_a_file(self) -> None:
        first = logs.setup_logging(self.tmp)
        self.assertTrue(first["enabled"])
        second = logs.setup_logging(self.tmp)
        self.assertTrue(second["enabled"])
        managed = [
            handler
            for handler in logging.getLogger("cleantool").handlers
            if getattr(handler, "_cleantool_managed", False)
        ]
        self.assertEqual(len(managed), 1)
        logging.getLogger("cleantool.test").info("hello")
        status = logs.log_status(self.tmp)
        self.assertGreaterEqual(status["total_bytes"], 1)
        self.assertEqual(len(status["files"]), 1)
        self.assertEqual(status["max_files"], 5)

    def test_rotation_keeps_a_bounded_file_count(self) -> None:
        with mock.patch.object(logs, "LOG_MAX_BYTES", 512), mock.patch.object(
            logs, "LOG_BACKUP_COUNT", 2
        ):
            result = logs.setup_logging(self.tmp)
            self.assertTrue(result["enabled"])
            logger = logging.getLogger("cleantool.rotate")
            for index in range(200):
                logger.info("line %s %s", index, "x" * 40)
            status = logs.log_status(self.tmp)
            self.assertLessEqual(len(status["files"]), 3)
            self.assertLessEqual(status["total_bytes"], 3 * 512 + 1024)

    def test_unwritable_directory_does_not_raise(self) -> None:
        target = Path(self.tmp) / "not-a-directory"
        target.write_text("x", encoding="utf-8")
        result = logs.setup_logging(target)
        self.assertFalse(result["enabled"])
        self.assertTrue(result["error"])


class DiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        TMP_BASE.mkdir(parents=True, exist_ok=True)
        self.tmp = TMP_BASE / ("tmp-" + uuid.uuid4().hex)
        self.tmp.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(logs.reset_logging)
        self.home = os.environ.get("USERPROFILE", str(Path("C:/Users") / "tester"))
        self.username = os.environ.get("USERNAME", "tester")
        self.env = mock.patch.dict(
            os.environ,
            {
                "USERPROFILE": self.home,
                "USERNAME": self.username,
                "CLEANTOOL_LOG_DIR": str(Path(self.tmp) / "logs"),
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        logs.setup_logging()

    def test_default_preview_redacts_paths_and_has_no_file_contents(self) -> None:
        report = build_diagnostics(
            _FakeService(self.home, self.username), include_paths=False, log_lines=5
        )
        text = render_preview(report)
        self.assertEqual(report["schema"], DIAGNOSTICS_SCHEMA)
        self.assertFalse(report["deleted_anything"])
        self.assertFalse(report["includes_file_contents"])
        self.assertEqual(report["path_policy"], "paths redacted")
        self.assertNotIn(self.home, text)
        self.assertNotIn(str(Path("C:/Users")), text)
        self.assertIn("<path>", text)
        self.assertIn("%USERPROFILE%", text)
        self.assertNotIn("DESKTOP-PRIVATE", text)
        self.assertNotIn("PRIVATE-DOMAIN", text)
        self.assertEqual(report["service"]["environment"]["computer_name"], "<redacted>")
        self.assertEqual(report["service"]["environment"]["user_domain"], "<redacted>")
        self.assertEqual(report["log_lines_requested"], 5)

    def test_include_paths_keeps_paths_but_still_redacts_username(self) -> None:
        report = build_diagnostics(_FakeService(self.home, self.username), include_paths=True)
        text = render_preview(report)
        self.assertEqual(report["path_policy"], "full paths included by user choice")
        self.assertIn("%USERNAME%", text)
        self.assertNotIn(self.username, text)

    def test_write_is_atomic_and_valid_json(self) -> None:
        report = build_diagnostics(_FakeService(self.home, self.username), include_paths=False)
        target = Path(self.tmp) / "out" / "diag.json"
        written = write_diagnostics(report, target)
        self.assertEqual(written, target)
        loaded = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(loaded["schema"], DIAGNOSTICS_SCHEMA)
        self.assertEqual(list(target.parent.glob(".diagnostics-*.tmp")), [])


if __name__ == "__main__":
    unittest.main()

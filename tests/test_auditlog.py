import json
import unittest
from pathlib import Path
from unittest import mock

from cleantool import auditlog


class AuditLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path("build") / "test-auditlog" / "run"
        if self.base.exists():
            import shutil

            shutil.rmtree(self.base, ignore_errors=True)
        self.base.mkdir(parents=True, exist_ok=True)

    def test_appends_json_lines(self) -> None:
        path = self.base / "a.log"
        self.assertTrue(auditlog.append_json_line(path, {"b": 1, "a": 2}))
        self.assertTrue(auditlog.append_json_line(path, {"n": 3}))
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0]), {"a": 2, "b": 1})

    def test_rotates_when_over_limit(self) -> None:
        path = self.base / "b.log"
        with mock.patch.object(auditlog, "AUDIT_MAX_BYTES", 10):
            self.assertTrue(auditlog.append_json_line(path, {"x": "1"}))
            self.assertGreaterEqual(path.stat().st_size, 10)
            self.assertTrue(auditlog.append_json_line(path, {"x": "2"}))
        self.assertTrue(Path(f"{path}.1").exists())
        self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 1)
        self.assertIn('"x": "1"', Path(f"{path}.1").read_text(encoding="utf-8"))

    def test_rotation_keeps_single_backup(self) -> None:
        path = self.base / "c.log"
        with mock.patch.object(auditlog, "AUDIT_MAX_BYTES", 10):
            for value in ("1", "2", "3"):
                self.assertTrue(auditlog.append_json_line(path, {"x": value}))
        self.assertFalse(Path(f"{path}.2").exists())
        self.assertIn('"x": "2"', Path(f"{path}.1").read_text(encoding="utf-8"))
        self.assertIn('"x": "3"', path.read_text(encoding="utf-8"))

    def test_text_lines_are_trimmed(self) -> None:
        path = self.base / "d.log"
        self.assertTrue(auditlog.append_text_line(path, "hello\n"))
        self.assertEqual(path.read_text(encoding="utf-8"), "hello\n")

    def test_failure_returns_false_without_raising(self) -> None:
        blocker = self.base / "file"
        blocker.write_text("x", encoding="utf-8")
        self.assertFalse(auditlog.append_json_line(blocker / "sub" / "a.log", {"x": 1}))


if __name__ == "__main__":
    unittest.main()

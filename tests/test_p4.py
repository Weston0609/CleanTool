from __future__ import annotations

import contextlib
import json
import shutil
import tkinter as tk
import unittest
import uuid
from pathlib import Path

from cleantool.gui import CleanToolApp
from cleantool.p4 import (
    CRITICAL_MIN_BYTES,
    GIB,
    LOW_MIN_BYTES,
    P4_SNAPSHOT_SCHEMA,
    P4Service,
    P4_WATERMARK_SCHEMA,
    classify,
    format_gib,
    thresholds,
    waterline,
)

ROOT = Path(__file__).resolve().parent.parent


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p4tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("p4-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class _Reader:
    def __init__(self, total: int, free: int) -> None:
        self.total = total
        self.free = free
        self.calls = 0

    def __call__(self) -> tuple[int, int]:
        self.calls += 1
        return self.total, self.free


class ThresholdTest(unittest.TestCase):
    def test_ratio_rule_wins_on_large_volumes(self) -> None:
        total = 100 * GIB
        limits = thresholds(total)
        self.assertEqual(limits["low_bytes"], 10 * GIB)
        self.assertEqual(limits["critical_bytes"], 5 * GIB)

    def test_minimum_rule_wins_on_small_volumes(self) -> None:
        total = 16 * GIB
        limits = thresholds(total)
        self.assertEqual(limits["low_bytes"], LOW_MIN_BYTES)
        self.assertEqual(limits["critical_bytes"], CRITICAL_MIN_BYTES)

    def test_classify_boundaries(self) -> None:
        total = 100 * GIB
        self.assertEqual(classify(4 * GIB, total), "critical")
        self.assertEqual(classify(5 * GIB, total), "low")
        self.assertEqual(classify(10 * GIB, total), "healthy")
        self.assertEqual(classify(7 * GIB, total), "low")

    def test_waterline_reports_unknown_when_unreadable(self) -> None:
        body = waterline(None, None)
        self.assertEqual(body["status"], "unknown")
        self.assertIsNone(body["free_bytes"])
        self.assertIsNone(body["used_ratio"])

    def test_format_gib(self) -> None:
        self.assertEqual(format_gib(None), "未知")
        self.assertEqual(format_gib(5 * GIB), "5.0 GB")


class WatermarkServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = _temp_dir()
        self.state = self._ctx.__enter__()

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def test_watermark_reads_through_provider(self) -> None:
        reader = _Reader(100 * GIB, 9 * GIB)
        service = P4Service(state_dir=self.state, space_reader=reader)
        data = service.watermark()
        self.assertEqual(data["schema"], P4_WATERMARK_SCHEMA)
        self.assertEqual(data["status"], "low")
        self.assertEqual(data["free_bytes"], 9 * GIB)
        self.assertFalse(data["deleted_anything"])
        self.assertEqual(reader.calls, 1)

    def test_unreadable_space_is_not_faked_as_zero(self) -> None:
        def boom() -> tuple[int, int]:
            raise OSError("device not ready")

        service = P4Service(state_dir=self.state, space_reader=boom)
        data = service.watermark()
        self.assertEqual(data["status"], "unknown")
        self.assertIsNone(data["free_bytes"])
        self.assertIn("device not ready", data["error"])
        self.assertFalse(data["deleted_anything"])

    def test_snapshot_round_trip(self) -> None:
        reader = _Reader(100 * GIB, 40 * GIB)
        service = P4Service(state_dir=self.state, space_reader=reader)
        first = service.snapshot(label="one")
        self.assertEqual(first["status"], "recorded")
        self.assertEqual(first["entry"]["schema"], P4_SNAPSHOT_SCHEMA)
        service.snapshot(label="two", kind="manual")
        listing = service.snapshots(limit=10)
        self.assertEqual(listing["total"], 2)
        self.assertEqual([e["label"] for e in listing["entries"]], ["one", "two"])
        self.assertEqual(listing["skipped_lines"], 0)
        self.assertTrue(listing["path"].endswith("p4-snapshots.jsonl"))

    def test_corrupt_lines_are_skipped_with_count(self) -> None:
        service = P4Service(state_dir=self.state, space_reader=_Reader(100 * GIB, 50 * GIB))
        service.snapshot(label="ok")
        with service.snapshots_path.open("a", encoding="utf-8") as fh:
            fh.write("{not json}\n")
            fh.write(json.dumps({"snapshot_id": "x", "kind": "manual", "free_bytes": 1}) + "\n")
        listing = service.snapshots(limit=10)
        self.assertEqual(listing["total"], 2)
        self.assertEqual(listing["skipped_lines"], 1)

    def test_state_unwritable_is_rejected(self) -> None:
        blocker = self.state / "blocked"
        blocker.write_text("a file, not a directory", encoding="utf-8")
        service = P4Service(state_dir=blocker / "p4", space_reader=_Reader(100 * GIB, 50 * GIB))
        result = service.snapshot()
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "STATE_UNWRITABLE")
        self.assertFalse(result["deleted_anything"])


class UninstallBaselineTest(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = _temp_dir()
        self.state = self._ctx.__enter__()
        self.reader = _Reader(100 * GIB, 7 * GIB)
        self.service = P4Service(state_dir=self.state, space_reader=self.reader)

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def test_begin_end_cycle(self) -> None:
        begin = self.service.uninstall_begin("示例软件")
        self.assertEqual(begin["status"], "recorded")
        self.assertEqual(begin["code"], "BASELINE_RECORDED")
        baseline = begin["baseline"]
        self.assertEqual(baseline["kind"], "uninstall-begin")
        self.assertEqual(baseline["label"], "uninstall:示例软件")

        self.reader.free = 7 * GIB + 700 * 1024 * 1024
        end = self.service.uninstall_end()
        self.assertEqual(end["status"], "recorded")
        self.assertEqual(end["code"], "UNINSTALL_COMPARED")
        self.assertEqual(end["app"], "示例软件")
        self.assertEqual(end["free_delta"], 700 * 1024 * 1024)
        self.assertEqual(end["waterline_before"], "low")
        self.assertEqual(end["waterline_after"], "low")
        self.assertEqual(end["baseline"]["snapshot_id"], baseline["snapshot_id"])
        self.assertFalse(end["deleted_anything"])

        # A second end must not invent another comparison.
        again = self.service.uninstall_end()
        self.assertEqual(again["status"], "rejected")
        self.assertEqual(again["code"], "NO_OPEN_BASELINE")

    def test_second_begin_is_rejected_while_open(self) -> None:
        self.service.uninstall_begin("A")
        second = self.service.uninstall_begin("B")
        self.assertEqual(second["status"], "rejected")
        self.assertEqual(second["code"], "UNINSTALL_ALREADY_OPEN")
        self.service.uninstall_end()
        third = self.service.uninstall_begin("B")
        self.assertEqual(third["status"], "recorded")

    def test_blank_app_is_rejected(self) -> None:
        result = self.service.uninstall_begin("   ")
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "APP_REQUIRED")

    def test_delta_is_none_when_reading_fails(self) -> None:
        self.service.uninstall_begin("A")

        def boom() -> tuple[int, int]:
            raise OSError("gone")

        broken = P4Service(state_dir=self.state, space_reader=boom)
        end = broken.uninstall_end()
        self.assertEqual(end["status"], "recorded")
        self.assertIsNone(end["free_delta"])
        self.assertIn("无法比较", end["note"])


class P4SourceTest(unittest.TestCase):
    def test_module_has_no_delete_or_process_primitives(self) -> None:
        source = (ROOT / "cleantool" / "p4.py").read_text(encoding="utf-8")
        for forbidden in (
            "os.remove",
            "os.unlink",
            "os.rmdir",
            "os.rename",
            "os.replace",
            "shutil.rmtree",
            "shutil.move",
            "subprocess",
            "Popen",
            "DeleteFileW",
            "RemoveDirectoryW",
            "MoveFileExW",
            "ShellExecute",
        ):
            self.assertNotIn(forbidden, source, forbidden)

    def test_gui_registers_p4_tab(self) -> None:
        source = (ROOT / "cleantool" / "gui.py").read_text(encoding="utf-8")
        self.assertIn('self.notebook.add(self.tab_p4, text="容量水位（P4）")', source)
        self.assertIn("def _build_p4_tab(self)", source)
        self.assertIn('self.watermark_label = tk.Label(', source)
        self.assertIn('p4_mode_var', source)

    def test_cli_exposes_p4_commands(self) -> None:
        source = (ROOT / "cleantool" / "cli.py").read_text(encoding="utf-8")
        for command in (
            'sub.add_parser("p4-watermark"',
            'sub.add_parser("p4-snapshot"',
            'sub.add_parser("p4-snapshots"',
            'sub.add_parser("p4-uninstall-begin"',
            'sub.add_parser("p4-uninstall-end"',
            'sub.add_parser("p4-mode"',
        ):
            self.assertIn(command, source)


class _StubP4Service:
    def __init__(self, total: int = 100 * GIB, free: int = 7 * GIB) -> None:
        self.total = total
        self.free = free
        self.snapshots_taken = 0

    def p4_watermark(self) -> dict:
        return {
            "schema": P4_WATERMARK_SCHEMA,
            "taken_at": "2026-11-30T00:00:00Z",
            "tool_version": "test",
            "drive": "C:\\",
            **waterline(self.total, self.free),
            "deleted_anything": False,
        }

    def p4_snapshots(self, limit: int = 8) -> dict:
        return {
            "schema": "cleantool.p4.snapshots.v1",
            "entries": [
                {
                    "taken_at": "2026-11-30T00:00:00Z",
                    "kind": "manual",
                    "status": "low",
                    "free_bytes": self.free,
                    "label": "GUI",
                }
            ],
            "total": 1,
            "skipped_lines": 0,
            "path": "p4-snapshots.jsonl",
            "deleted_anything": False,
        }

    def p4_snapshot(self, label: str = "") -> dict:
        self.snapshots_taken += 1
        return {"status": "recorded", "entry": {"snapshot_id": "20261130-000000-abcdef12"}}

    def p4_uninstall_begin(self, app: str) -> dict:
        return {"status": "recorded", "baseline": {"free_bytes": self.free, "snapshot_id": "s1"}}

    def p4_uninstall_end(self) -> dict:
        return {
            "status": "recorded",
            "free_before": self.free,
            "free_after": self.free + GIB,
            "free_delta": GIB,
        }


class _P4LayoutApp:
    _button = CleanToolApp._button
    _make_text = CleanToolApp._make_text
    _set_text = CleanToolApp._set_text
    _refresh_p4 = CleanToolApp._refresh_p4
    _p4_refresh_list = CleanToolApp._p4_refresh_list
    _p4_snapshot = CleanToolApp._p4_snapshot
    _p4_uninstall_begin = CleanToolApp._p4_uninstall_begin
    _p4_uninstall_end = CleanToolApp._p4_uninstall_end
    _build_p4_tab = CleanToolApp._build_p4_tab

    def __init__(self, root, service) -> None:
        self.tab_p4 = tk.Frame(root)
        self.tab_p4.pack(fill="both", expand=True)
        self.service = service
        self.watermark_label = tk.Label(root)


class P4GuiTest(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:  # headless CI
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()

    def tearDown(self) -> None:
        with contextlib.suppress(Exception):
            self.root.destroy()

    def test_tab_renders_watermark_and_actions(self) -> None:
        app = _P4LayoutApp(self.root, _StubP4Service())
        app._build_p4_tab()
        self.assertIn("偏低", app.p4_status_label.cget("text"))
        self.assertIn("偏低", app.watermark_label.cget("text"))
        self.assertIn("100 GB", app.p4_detail_label.cget("text"))
        app._p4_snapshot()
        self.assertIn("已记录快照", app.p4_note_label.cget("text"))
        app.p4_app_var.set("示例软件")
        app._p4_uninstall_begin()
        self.assertIn("已记录卸载前基线", app.p4_note_label.cget("text"))
        app._p4_uninstall_end()
        self.assertIn("对比完成", app.p4_note_label.cget("text"))

    def test_unreadable_watermark_is_shown_as_unknown(self) -> None:
        class _Broken(_StubP4Service):
            def p4_watermark(self) -> dict:
                return {**waterline(None, None), "error": "boom"}

        app = _P4LayoutApp(self.root, _Broken())
        app._build_p4_tab()
        self.assertIn("无法读取", app.p4_status_label.cget("text"))


if __name__ == "__main__":
    unittest.main()

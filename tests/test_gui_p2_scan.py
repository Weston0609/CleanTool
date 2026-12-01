from __future__ import annotations

import unittest
from typing import Any

from cleantool.gui import CleanToolApp


class _FakeLabel:
    def __init__(self) -> None:
        self.options: dict[str, Any] = {}

    def configure(self, **kwargs: Any) -> None:
        self.options.update(kwargs)


class _FakeVar:
    def __init__(self) -> None:
        self.value = True

    def set(self, value: bool) -> None:
        self.value = value

    def get(self) -> bool:
        return self.value


class _FakeService:
    def __init__(self) -> None:
        self.attached = ""

    def p2_attach(self, scan_id: str) -> None:
        self.attached = scan_id


class _FakeApp:
    def __init__(self) -> None:
        self.service = _FakeService()
        self.p2_scan_info = _FakeLabel()
        self.p2_confirm_var = _FakeVar()
        self._p2_scan_pending = True
        self._p2_scan_id = ""
        self._p2_plan = {"plan_id": "old"}
        self._p2_last_run = {"run_id": "old"}
        self.loaded = False
        self.status = ""

    def _load_p2_candidates(self) -> None:
        self.loaded = True

    def _set_status(self, text: str, level: str = "info") -> None:
        self.status = f"{level}:{text}"


class P2ScanCompletionTests(unittest.TestCase):
    def test_clears_confirm_var_without_attribute_error(self) -> None:
        app = _FakeApp()
        CleanToolApp._on_p2_scan_done(
            app,  # type: ignore[arg-type]
            {"status": "complete", "scan_id": "scan-1", "coverage": "partial"},
        )
        self.assertEqual(app.service.attached, "scan-1")
        self.assertFalse(app.p2_confirm_var.get())
        self.assertIsNone(app._p2_plan)
        self.assertIsNone(app._p2_last_run)
        self.assertTrue(app.loaded)
        self.assertIn("扫描完成", app.status)


class _P2ApplyApp:
    def __init__(self) -> None:
        self.service = _FakeService()
        self.p2_apply_btn = _FakeLabel()
        self.p2_confirm_var = _FakeVar()
        self._p2_plan = {"status": "planned", "plan_id": "plan-1"}
        self._p2_last_run = None
        self.status = ""
        self.started_with = ""

    def _set_status(self, text: str, level: str = "info") -> None:
        self.status = f"{level}:{text}"

    def _run_p2_async(self, kind: str, fn) -> bool:
        self.started_with = kind
        return True

    def _p2_update_actions(self) -> None:
        raise AssertionError("should not be called when the run starts")


class _PagingService:
    def p2_candidates(self, **kwargs: Any):
        raise RuntimeError("no p2 scan")


class _PagingApp:
    def __init__(self) -> None:
        self.service = _PagingService()
        self.status = ""

    def _set_status(self, text: str, level: str = "info") -> None:
        self.status = f"{level}:{text}"


class P2ApplyAndPagingTests(unittest.TestCase):
    def test_apply_p2_plan_disables_the_real_button(self) -> None:
        app = _P2ApplyApp()
        CleanToolApp._apply_p2_plan(app)  # type: ignore[arg-type]
        self.assertEqual(app.p2_apply_btn.options.get("state"), "disabled")
        self.assertEqual(app.started_with, "quarantine")
        self.assertIn("隔离区", app.status)

    def test_p2_page_without_scan_reports_instead_of_raising(self) -> None:
        app = _PagingApp()
        CleanToolApp._p2_page(app, 1)  # type: ignore[arg-type]
        self.assertIn("P2 只读扫描", app.status)

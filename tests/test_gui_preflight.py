from __future__ import annotations

import unittest

from cleantool.gui import CleanToolApp


class _Widget:
    def __init__(self) -> None:
        self.state = "normal"
        self.text = ""
        self.bg = ""
        self.fg = ""

    def configure(self, **kwargs) -> None:
        if "state" in kwargs:
            self.state = kwargs["state"]
        if "text" in kwargs:
            self.text = kwargs["text"]
        if "bg" in kwargs:
            self.bg = kwargs["bg"]
        if "fg" in kwargs:
            self.fg = kwargs["fg"]


class _Service:
    def __init__(self) -> None:
        self.ok = False

    def data_dir_preflight(self, *, refresh: bool = False) -> dict:
        return {
            "ok": self.ok,
            "message": (
                "数据目录可写。"
                if self.ok
                else "数据目录不可写：index=C:/Users/u/AppData/Local/CleanTool/index（PermissionError: denied）"
            ),
            "checks": [],
        }


class _PreflightApp:
    _apply_preflight = CleanToolApp._apply_preflight
    _refresh_banner = CleanToolApp._refresh_banner

    def __init__(self) -> None:
        self.service = _Service()
        self._preflight = {}
        self._data_dir_ok = True
        self._summary = {}
        self.btn_rescan = _Widget()
        self.btn_occupancy = _Widget()
        self.p2_scan_btn = _Widget()
        self.p321_scan_btn = _Widget()
        self.cache_banner = _Widget()
        self.status: list[tuple[str, str]] = []

    def _set_status(self, text: str, level: str) -> None:
        self.status.append((text, level))


class PreflightGuiTests(unittest.TestCase):
    def test_failure_disables_all_scan_buttons_and_banner(self) -> None:
        app = _PreflightApp()
        self.assertFalse(app._apply_preflight())
        for button in (
            app.btn_rescan,
            app.btn_occupancy,
            app.p2_scan_btn,
            app.p321_scan_btn,
        ):
            self.assertEqual(button.state, "disabled")
        self.assertIn("数据目录不可写", app.status[-1][0])
        app._refresh_banner()
        self.assertIn("index=", app.cache_banner.text)
        self.assertEqual(app.cache_banner.bg, "#FEE2E2")

    def test_recovery_reenables_rescan_buttons(self) -> None:
        app = _PreflightApp()
        self.assertFalse(app._apply_preflight())
        app.service.ok = True
        self.assertTrue(app._apply_preflight())
        self.assertEqual(app.btn_rescan.state, "normal")
        self.assertEqual(app.btn_occupancy.state, "normal")


if __name__ == "__main__":
    unittest.main()

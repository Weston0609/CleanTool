"""Regression tests for the P3 bottom status bar.

The 0.10.0 GUI left the bottom bar at "已请求 UAC" after DISM had already
completed.  Keep the pure mapping in gui.py so this can be tested without Tk.
"""

import unittest

from cleantool.gui import CleanToolApp, p3_status_bar_text


class _FakeP3App:
    def __init__(self, state: str, previous: str) -> None:
        self.state = state
        self._p3_last_reported_state = previous
        self.messages = []
        self.service = self

    def p3_status(self) -> dict:
        return {"state": self.state, "running": self.state in ("starting", "running")}

    def _render_p3_status(self, status: dict) -> None:
        pass

    def _p3_update_button(self, status: dict) -> None:
        pass

    def _set_status(self, text: str, level: str = "info") -> None:
        self.messages.append((text, level))


class P3StatusBarTests(unittest.TestCase):
    def test_completed_does_not_say_uac_pending(self) -> None:
        text, level = p3_status_bar_text("completed")
        self.assertEqual(level, "ok")
        self.assertNotIn("已请求 UAC", text)
        self.assertIn("已完成", text)

    def test_running_is_warn(self) -> None:
        text, level = p3_status_bar_text("running")
        self.assertEqual(level, "warn")
        self.assertIn("正在运行", text)

    def test_cancelled_is_not_success(self) -> None:
        text, level = p3_status_bar_text("cancelled")
        self.assertEqual(level, "warn")
        self.assertIn("未启动", text)

    def test_failed_and_unknown_are_error_or_warn(self) -> None:
        self.assertEqual(p3_status_bar_text("failed")[1], "error")
        self.assertEqual(p3_status_bar_text("unknown")[1], "warn")

    def test_idle_has_no_message(self) -> None:
        self.assertEqual(p3_status_bar_text("idle"), ("", "info"))

    def test_runtime_transition_updates_status_bar_once(self) -> None:
        app = _FakeP3App("completed", "running")
        CleanToolApp._refresh_p3_runtime(app)
        self.assertEqual(len(app.messages), 1)
        self.assertEqual(app.messages[0][1], "ok")
        CleanToolApp._refresh_p3_runtime(app)
        self.assertEqual(len(app.messages), 1)

    def test_runtime_without_previous_state_does_not_overwrite(self) -> None:
        app = _FakeP3App("completed", "")
        CleanToolApp._refresh_p3_runtime(app)
        self.assertEqual(app.messages, [])
        self.assertEqual(app._p3_last_reported_state, "completed")


if __name__ == "__main__":
    unittest.main()

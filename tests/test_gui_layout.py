from __future__ import annotations

import tkinter as tk
import unittest
from tkinter import ttk
from typing import Any

from cleantool.gui import CleanToolApp, p32_status_note


class _LayoutApp:
    """Minimal receiver for CleanToolApp._build_clean_tab (no scans, no service)."""

    _button = CleanToolApp._button
    _make_text = CleanToolApp._make_text
    _make_tree = CleanToolApp._make_tree
    _set_text = CleanToolApp._set_text
    _p2_write = CleanToolApp._p2_write

    def __init__(self, root: tk.Tk) -> None:
        self.tab_clean = tk.Frame(root)
        self.tab_clean.pack(fill="both", expand=True)

    def _start_p2_scan(self) -> None:
        pass

    def _load_p2_candidates(self) -> None:
        pass

    def _p2_select_a_page(self) -> None:
        pass

    def _p2_clear_selection(self) -> None:
        pass

    def _p2_page(self, direction: int) -> None:
        pass

    def _p2_on_select(self, event: Any = None) -> None:
        pass

    def _make_p2_plan(self) -> None:
        pass

    def _apply_p2_plan(self) -> None:
        pass

    def _undo_p2_run(self) -> None:
        pass

    def _p2_update_actions(self) -> None:
        pass


class _P32LayoutApp:
    """Minimal receiver for CleanToolApp._build_p32_tab (no service)."""

    _make_tree = CleanToolApp._make_tree

    def __init__(self, root: tk.Tk) -> None:
        self.tab_p32 = tk.Frame(root)
        self.tab_p32.pack(fill="both", expand=True)

    def _p32_start(self) -> None:
        pass




class _P321LayoutApp:
    """Minimal receiver for CleanToolApp._build_p321_tab (no scans, no service)."""

    _button = CleanToolApp._button
    _make_text = CleanToolApp._make_text
    _make_tree = CleanToolApp._make_tree
    _set_text = CleanToolApp._set_text
    _p321_write = CleanToolApp._p321_write
    _refresh_p321_policy = CleanToolApp._refresh_p321_policy
    _p321_start_scan = CleanToolApp._p321_start_scan
    _p321_load_candidates = CleanToolApp._p321_load_candidates
    _p321_page = CleanToolApp._p321_page
    _p321_on_select = CleanToolApp._p321_on_select
    _p321_select_page = CleanToolApp._p321_select_page
    _p321_clear_selection = CleanToolApp._p321_clear_selection
    _p321_update_actions = CleanToolApp._p321_update_actions
    _p321_make_plan = CleanToolApp._p321_make_plan
    _p321_apply_plan = CleanToolApp._p321_apply_plan
    _p321_undo_run = CleanToolApp._p321_undo_run
    _p321_load_entries = CleanToolApp._p321_load_entries
    _p321_entry_on_select = CleanToolApp._p321_entry_on_select
    _p321_restore_selected = CleanToolApp._p321_restore_selected
    _p321_release_selected = CleanToolApp._p321_release_selected

    class _Service:
        def p321_status(self) -> dict:
            return {
                "policy": {
                    "enabled": True,
                    "version": "p3-yellow-1",
                    "entries": 4,
                    "policy_id": "p3-yellow-cache",
                    "rules_version": "p1.1-catalog-1",
                }
            }

    def __init__(self, root: tk.Tk) -> None:
        self.tab_p321 = tk.Frame(root)
        self.tab_p321.pack(fill="both", expand=True)
        self.service = self._Service()


class P321LayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - only on headless hosts
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_p321_tab_has_no_path_input_and_release_is_disabled(self) -> None:
        app = _P321LayoutApp(self.root)
        app._build_p321_tab = CleanToolApp._build_p321_tab.__get__(app)
        app._build_p321_tab()

        self.assertEqual(str(app.p321_notebook.tab(0, "text")), "候选与隔离")
        self.assertEqual(str(app.p321_notebook.tab(1, "text")), "黄色隔离区（回档/释放）")
        self.assertEqual(app.p321_scan_btn.cget("text"), "黄色只读扫描")
        self.assertEqual(str(app.p321_release_btn.cget("state")), "disabled")
        self.assertEqual(str(app.p321_restore_btn.cget("state")), "disabled")
        self.assertIn("path", app.p321_tree.cget("columns"))
        self.assertIn("entry", app.p321_entry_tree.cget("columns"))

        entries = []

        def walk(widget: Any) -> None:
            for child in widget.winfo_children():
                if isinstance(child, tk.Entry):
                    entries.append(child)
                walk(child)

        walk(app.tab_p321)
        self.assertEqual(len(entries), 1, "only the explicit release confirmation entry is allowed")


class _P322LayoutApp:
    """Minimal receiver for CleanToolApp._build_p322_tab (no Tk service)."""

    _button = CleanToolApp._button
    _make_text = CleanToolApp._make_text
    _set_text = CleanToolApp._set_text
    _refresh_p322 = CleanToolApp._refresh_p322
    _p322_sync_run_state = CleanToolApp._p322_sync_run_state
    _p322_preview = CleanToolApp._p322_preview
    _p322_run = CleanToolApp._p322_run

    class _Service:
        def __init__(self, *, available: bool = True, elevated: bool = False) -> None:
            self.available = available
            self.elevated = elevated

        def status(self) -> dict:
            return {
                "available": self.available,
                "elevated": self.elevated,
                "node_path": r"C:\node\node.exe" if self.available else "",
                "npm_cli_path": r"C:\node\npm-cli.js" if self.available else "",
                "cache_path": r"C:\Users\test\AppData\Local\npm-cache",
                "cache_exists": True,
                "reasons": [] if self.available else [{"code": "NODE_NOT_FOUND", "message": "missing"}],
            }

        def plan(self) -> dict:
            return {"status": "planned", "code": "OK", "message": "preview"}

    def __init__(self, root: tk.Tk, *, available: bool = True, elevated: bool = False) -> None:
        self.tab_p322 = tk.Frame(root)
        self.tab_p322.pack(fill="both", expand=True)
        self._p322_service = self._Service(available=available, elevated=elevated)
        self._p322_status: dict = {}
        self._p322_queue = None
        self._p322_thread = None


class P322LayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_p322_tab_has_no_path_input_and_requires_confirmation(self) -> None:
        app = _P322LayoutApp(self.root)
        app._build_p322_tab = CleanToolApp._build_p322_tab.__get__(app)
        app._build_p322_tab()

        self.assertTrue(app.p322_run_btn.cget("text") == "执行 npm 清理")
        self.assertFalse(bool(app.p322_confirm_var.get()))
        self.assertEqual(str(app.p322_run_btn.cget("state")), "disabled")
        app.p322_confirm_var.set(True)
        app._p322_sync_run_state()
        self.assertEqual(str(app.p322_run_btn.cget("state")), "normal")
        app.p322_confirm_var.set(False)
        app._p322_sync_run_state()
        self.assertEqual(str(app.p322_run_btn.cget("state")), "disabled")
        entries = []
        checks = []

        def walk(widget: Any) -> None:
            for child in widget.winfo_children():
                if isinstance(child, tk.Entry):
                    entries.append(child)
                if isinstance(child, tk.Checkbutton):
                    checks.append(child)
                walk(child)

        walk(app.tab_p322)
        self.assertEqual(entries, [], "P3.2.2 must not accept a path or free-form command")
        self.assertEqual(len(checks), 1)
        self.assertIn("npm", checks[0].cget("text"))

    def test_p322_tab_disables_when_node_is_missing(self) -> None:
        app = _P322LayoutApp(self.root, available=False)
        app._build_p322_tab = CleanToolApp._build_p322_tab.__get__(app)
        app._build_p322_tab()
        self.assertEqual(str(app.p322_run_btn.cget("state")), "disabled")
        self.assertIn("已禁用", app.p322_state_var.get())

    def test_p322_tab_disables_when_elevated(self) -> None:
        app = _P322LayoutApp(self.root, elevated=True)
        app._build_p322_tab = CleanToolApp._build_p322_tab.__get__(app)
        app._build_p322_tab()
        self.assertEqual(str(app.p322_run_btn.cget("state")), "disabled")
        self.assertIn("已提升", app.p322_state_var.get())


class _P322PipLayoutApp:
    """Minimal receiver for CleanToolApp._build_p322_pip_tab (no Tk service)."""

    _button = CleanToolApp._button
    _make_text = CleanToolApp._make_text
    _set_text = CleanToolApp._set_text
    _refresh_p322_pip = CleanToolApp._refresh_p322_pip
    _p322_pip_sync_run_state = CleanToolApp._p322_pip_sync_run_state
    _p322_pip_preview = CleanToolApp._p322_pip_preview
    _p322_pip_run = CleanToolApp._p322_pip_run

    class _Service:
        def __init__(self, *, available: bool = True, elevated: bool = False) -> None:
            self.available = available
            self.elevated = elevated

        def status(self) -> dict:
            return {
                "available": self.available,
                "elevated": self.elevated,
                "interpreter_path": r"C:\Windows\py.exe" if self.available else "",
                "launcher_kind": "py" if self.available else "",
                "pip_version": "24.2",
                "cache_path": r"C:\Users\test\AppData\Local\pip\cache",
                "cache_exists": True,
                "reasons": [] if self.available else [{"code": "PIP_NOT_FOUND", "message": "missing"}],
            }

        def plan(self) -> dict:
            return {"status": "planned", "code": "OK", "message": "preview"}

    def __init__(self, root: tk.Tk, *, available: bool = True, elevated: bool = False) -> None:
        self.tab_p322_pip = tk.Frame(root)
        self.tab_p322_pip.pack(fill="both", expand=True)
        self._p322_pip_service = self._Service(available=available, elevated=elevated)
        self._p322_pip_status: dict = {}
        self._p322_pip_queue = None
        self._p322_pip_thread = None


class P322PipLayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_p322_pip_tab_has_no_path_input_and_requires_confirmation(self) -> None:
        app = _P322PipLayoutApp(self.root)
        app._build_p322_pip_tab = CleanToolApp._build_p322_pip_tab.__get__(app)
        app._build_p322_pip_tab()

        self.assertEqual(app.p322_pip_run_btn.cget("text"), "执行 pip 清理")
        self.assertFalse(bool(app.p322_pip_confirm_var.get()))
        self.assertEqual(str(app.p322_pip_run_btn.cget("state")), "disabled")
        app.p322_pip_confirm_var.set(True)
        app._p322_pip_sync_run_state()
        self.assertEqual(str(app.p322_pip_run_btn.cget("state")), "normal")
        app.p322_pip_confirm_var.set(False)
        app._p322_pip_sync_run_state()
        self.assertEqual(str(app.p322_pip_run_btn.cget("state")), "disabled")
        entries = []
        checks = []

        def walk(widget: Any) -> None:
            for child in widget.winfo_children():
                if isinstance(child, tk.Entry):
                    entries.append(child)
                if isinstance(child, tk.Checkbutton):
                    checks.append(child)
                walk(child)

        walk(app.tab_p322_pip)
        self.assertEqual(entries, [], "P3.2.2 pip must not accept a path or free-form command")
        self.assertEqual(len(checks), 1)
        self.assertIn("pip", checks[0].cget("text"))

    def test_p322_pip_tab_disables_when_pip_is_missing(self) -> None:
        app = _P322PipLayoutApp(self.root, available=False)
        app._build_p322_pip_tab = CleanToolApp._build_p322_pip_tab.__get__(app)
        app._build_p322_pip_tab()
        self.assertEqual(str(app.p322_pip_run_btn.cget("state")), "disabled")
        self.assertIn("已禁用", app.p322_pip_state_var.get())

    def test_p322_pip_tab_disables_when_elevated(self) -> None:
        app = _P322PipLayoutApp(self.root, elevated=True)
        app._build_p322_pip_tab = CleanToolApp._build_p322_pip_tab.__get__(app)
        app._build_p322_pip_tab()
        self.assertEqual(str(app.p322_pip_run_btn.cget("state")), "disabled")
        self.assertIn("已提升", app.p322_pip_state_var.get())


class CleanupLayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - only on headless hosts
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def test_action_row_is_packed_before_the_plan_box(self) -> None:
        app = _LayoutApp(self.root)
        app._build_clean_tab = CleanToolApp._build_clean_tab.__get__(app)
        app._build_clean_tab()

        action = app.p2_plan_btn.master
        plan_frame = app.p2_plan_text.master
        children = list(app.tab_clean.pack_slaves())

        self.assertIn(action, children)
        self.assertIn(plan_frame, children)
        self.assertLess(
            children.index(action),
            children.index(plan_frame),
            "操作排必须在计划文本框之前布局，默认窗口高度下才不会被裁到状态栏后面",
        )
        self.assertEqual(int(app.p2_plan_text.cget("height")), 5)
        self.assertEqual(app.p2_plan_btn.winfo_manager(), "pack")
        self.assertEqual(app.p2_apply_btn.winfo_manager(), "pack")

    def test_p32_tab_is_read_only(self) -> None:
        app = _P32LayoutApp(self.root)
        app._build_p32_tab = CleanToolApp._build_p32_tab.__get__(app)
        app._build_p32_tab()

        self.assertEqual(app.p32_scan_btn.cget("text"), "生成谨慎区只读地图")
        self.assertIn("尚未生成", app.p32_summary_var.get())
        self.assertIn("path", app.p32_tree.cget("columns"))
        self.assertEqual(app.p32_footer.winfo_manager(), "pack")
        self.assertEqual(str(app.p32_footer.pack_info().get("side")), "bottom")
        texts = []
        buttons = []

        def walk(widget: Any) -> None:
            for child in widget.winfo_children():
                if isinstance(child, ttk.Button):
                    buttons.append(child.cget("text"))
                if isinstance(child, tk.Label):
                    texts.append(child.cget("text"))
                walk(child)

        walk(app.tab_p32)
        self.assertEqual(buttons, ["生成谨慎区只读地图"])
        self.assertNotIn("20 条黄色规则", "\n".join(texts))
        for text in buttons:
            for forbidden in ("清理", "删除", "隔离", "释放", "回档"):
                self.assertNotIn(forbidden, text)

    def test_p32_status_note_explains_incomplete_runs(self) -> None:
        self.assertEqual(p32_status_note("complete"), "")
        self.assertIn("超时", p32_status_note("timeout"))
        self.assertIn("取消", p32_status_note("cancelled"))
        self.assertIn("上限", p32_status_note("partial"))
        self.assertIn("失败", p32_status_note("error"))
        self.assertIn("未知", p32_status_note("unexpected"))


if __name__ == "__main__":
    unittest.main()

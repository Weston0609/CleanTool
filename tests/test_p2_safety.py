from __future__ import annotations

import ast
import contextlib
import shutil
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from cleantool import p2 as p2_module
from cleantool.models import Rule, Tier
from cleantool.p2 import load_policy
from cleantool.service import RuleService, ScanCoordinator

OK_ENV = {"ok": True, "issues": [], "warnings": [], "details": {}}

MOVE_FILE_NAMES = {"_MoveFileExW", "MoveFileExW", "MoveFileEx"}


def _has_movefile_call(tree: ast.AST) -> bool:
    """True when the module makes a real MoveFileEx* call.

    Both the local wrapper (_MoveFileExW(...)) and ctypes attribute calls
    (ctypes.windll.kernel32.MoveFileExW(...)) count.  String mentions do not.
    """
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in MOVE_FILE_NAMES:
            return True
        if isinstance(func, ast.Attribute) and func.attr in MOVE_FILE_NAMES:
            return True
    return False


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


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("p2safe-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class P2SafetyTests(unittest.TestCase):
    def test_release_allowlist_is_frozen_at_82_rules(self) -> None:
        snapshot = RuleService().snapshot()
        policy = load_policy(
            snapshot,
            path=str(Path(__file__).resolve().parent.parent / "release" / "p2_allowlist.json"),
            environment=OK_ENV,
        )
        self.assertTrue(policy.enabled, policy.message)
        self.assertEqual(policy.code, "OK")
        self.assertEqual(policy.version, "p2-release-3")
        self.assertEqual(len(policy.entries), 82)
        self.assertEqual(policy.status()["action_classes"], {"A": 10, "B": 72})
        self.assertTrue(policy.hash.startswith("sha256:"))

    def test_p2_and_gui_contain_no_movefile_call(self) -> None:
        package = Path(__file__).resolve().parent.parent / "cleantool"
        callers: list[str] = []
        string_mentions: list[str] = []
        for path in package.glob("*.py"):
            source = path.read_text(encoding="utf-8")
            if "MoveFileEx" in source:
                string_mentions.append(path.name)
            if _has_movefile_call(ast.parse(source)):
                callers.append(path.name)
        # gui.py only explains the mechanism in a string; that must not count.
        self.assertIn("gui.py", string_mentions)
        self.assertEqual(callers, ["quarantine.py"])

    def test_movefile_guard_detects_attribute_calls(self) -> None:
        # Reverse case required by P2_SPEC 6.6: a temporary module with a real
        # ctypes MoveFileExW call must be reported, even though the call is an
        # Attribute rather than a bare Name.
        with _temp_dir() as td:
            module = td / "reverse_movefile.py"
            module.write_text(
                "import ctypes\n"
                "ctypes.windll.kernel32.MoveFileExW('a', 'b', 0)\n",
                encoding="utf-8",
            )
            self.assertTrue(_has_movefile_call(ast.parse(module.read_text(encoding="utf-8"))))

    def test_vm_marker_is_an_issue_not_a_warning(self) -> None:
        class _WinVer:
            major = 10
            minor = 0
            build = 26200

        with (
            patch.object(p2_module.os, "name", "nt"),
            patch.object(p2_module.sys, "platform", "win32"),
            patch.object(p2_module.sys, "getwindowsversion", return_value=_WinVer()),
            patch.object(p2_module.platform, "machine", return_value="AMD64"),
            patch.object(p2_module, "_is_elevated", return_value=False),
            patch.object(p2_module, "_volume_fs", return_value="NTFS"),
            patch.object(p2_module, "_active_session_count", return_value=1),
            patch.object(p2_module, "_vm_hint", return_value="vmware"),
            patch.dict(
                p2_module.os.environ,
                {
                    "LOCALAPPDATA": "C:\\Users\\test\\AppData\\Local",
                    "USERDOMAIN": "HOST",
                    "COMPUTERNAME": "HOST",
                },
                clear=False,
            ),
        ):
            env = p2_module.inspect_environment()
        self.assertFalse(env["ok"])
        self.assertTrue(any("虚拟化" in issue for issue in env["issues"]), env)

    def test_p2_module_has_no_deletion_primitives(self) -> None:
        path = Path(__file__).resolve().parent.parent / "cleantool" / "p2.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        forbidden_attrs = {
            ("os", "remove"),
            ("os", "unlink"),
            ("shutil", "rmtree"),
            ("os", "rmdir"),
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = node.func.value
            if isinstance(owner, ast.Name):
                self.assertNotIn((owner.id, node.func.attr), forbidden_attrs)
        text = path.read_text(encoding="utf-8")
        for token in ("send2trash", "SHFileOperation", "DeleteFileW", "RemoveDirectoryW"):
            self.assertNotIn(token, text)

    def test_cleanup_slot_blocks_scans_and_reloads(self) -> None:
        with _temp_dir() as td:
            root = td / "cache"
            root.mkdir()
            rule = _green("GREEN-ONE", root)
            rules = RuleService([rule], [rule], "v1")
            coordinator = ScanCoordinator(rules)
            self.assertTrue(coordinator.begin_cleanup("quarantine"))
            busy = coordinator.start_candidate_scan()
            self.assertEqual(busy.status, "busy")
            rejected = coordinator.reload_rules([rule], [rule], "v2")
            self.assertEqual(rejected.status, "rejected")
            self.assertEqual(rejected.code, "CLEANUP_IN_PROGRESS")
            self.assertEqual(rejected.active_version, "v1")
            self.assertFalse(coordinator.begin_cleanup("undo"))
            coordinator.end_cleanup()
            self.assertFalse(coordinator.cleanup_busy())

    def test_scan_slot_blocks_cleanup_start(self) -> None:
        with _temp_dir() as td:
            root = td / "cache"
            root.mkdir()
            rule = _green("GREEN-ONE", root)
            rules = RuleService([rule], [rule], "v1")
            coordinator = ScanCoordinator(rules)
            entered = threading.Event()
            release = threading.Event()

            def fake_scan(**kwargs):
                entered.set()
                release.wait(10)
                return "FAKE"

            try:
                with patch("cleantool.service.scan_candidates", side_effect=fake_scan):
                    self.assertEqual(coordinator.start_candidate_scan().status, "started")
                    self.assertTrue(entered.wait(5))
                    self.assertFalse(coordinator.begin_cleanup("quarantine"))
                    rejected = coordinator.reload_rules([rule], [rule], "v2")
                    self.assertEqual(rejected.code, "SCAN_IN_PROGRESS")
                    release.set()
                    self.assertEqual(coordinator.wait(10), "FAKE")
            finally:
                release.set()
            self.assertFalse(coordinator.cleanup_busy())

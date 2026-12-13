from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from cleantool.consumer_gui import ConsumerCleanToolApp
from cleantool.models import Rule, Tier
from cleantool.ownership import (
    ACTION_LOCKED,
    ACTION_PERSONAL,
    ACTION_REVIEW,
    ACTION_SAFE_CACHE,
    describe_space_item,
)
from cleantool.service import RuleService, ScanService


@contextlib.contextmanager
def _temp_dir():
    with tempfile.TemporaryDirectory(prefix="cleantool-lens-") as td:
        yield Path(td)


def _rule(rule_id: str, tier: Tier, pattern: str, title: str = "") -> Rule:
    green = tier == Tier.GREEN
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match="subtree",
        category="system" if tier == Tier.RED else "temp",
        title=title or rule_id,
        explain=f"{title or rule_id} 说明",
        why="规则说明",
        auto_select=green,
        deletable=green,
        p0_actionable=green,
    )


def _build_service(td: Path):
    red_dir = td / "WindowsCore"
    red_dir.mkdir()
    green_dir = td / "SafeCache"
    green_dir.mkdir()
    r_red = _rule("TEST-RED", Tier.RED, str(red_dir), title="系统核心目录")
    r_green = _rule("TEST-GREEN", Tier.GREEN, str(green_dir), title="安全缓存")
    rules = RuleService([r_red, r_green], green_rules=[r_green], version="test-v1")
    svc = ScanService(
        rules=rules,
        index_dir=str(td / "index"),
        cache_path=str(td / "cache.json"),
        quarantine_root=str(td / "quarantine"),
        quarantine_yellow_root=str(td / "quarantine-yellow"),
        user_stash_root=str(td / "quarantine-user"),
        settings_path=str(td / "settings.json"),
        p4_state_dir=str(td / "p4"),
        load_cache=False,
    )
    return svc, red_dir, green_dir


class OwnershipCatalogTests(unittest.TestCase):
    def test_recognizes_common_ai_chinese_and_system_folders(self) -> None:
        cases = [
            (r"C:\Users\demo\.workbuddy", True, "WorkBuddy", ACTION_REVIEW),
            (r"C:\Users\demo\.coze", True, "扣子 Coze", ACTION_REVIEW),
            (r"C:\Users\demo\.codex", True, "OpenAI Codex", ACTION_REVIEW),
            (r"C:\Users\demo\WPSDrive", True, "WPS Office", ACTION_REVIEW),
            (r"C:\Users\demo\Documents", True, "你的个人文档", ACTION_PERSONAL),
            (r"C:\Users\demo\AppData\Local\Doubao", True, "豆包", ACTION_REVIEW),
            (r"C:\Users\demo\AppData\Local\NetEase", True, "网易", ACTION_PERSONAL),
            (r"C:\Users\demo\AppData\Local\CleanTool", True, "C 盘清理助手", ACTION_LOCKED),
            (r"C:\Windows", True, "Windows", ACTION_LOCKED),
        ]
        for path, is_dir, owner_substr, expected_action in cases:
            info = describe_space_item(path, is_dir=is_dir, size=500 * 1024**2)
            self.assertIn(owner_substr, info["owner"], f"path={path} got={info}")
            self.assertEqual(info["action_level"], expected_action, f"path={path} got={info}")
            self.assertEqual(info["locked"], expected_action == ACTION_LOCKED)
            self.assertTrue(info["what"])
            self.assertTrue(info["impact"])

    def test_top_children_breakdown_included_in_description(self) -> None:
        info = describe_space_item(
            r"C:\Users\demo\AppData\Local\Programs",
            is_dir=True,
            size=4 * 1024**3,
            top_children=[
                ("VS Code", 2 * 1024**3),
                ("WorkBuddyAI", int(1.3 * 1024**3)),
                ("Antigravity", 600 * 1024**2),
            ],
        )
        self.assertIn("VS Code 2.0G", info["what"])
        self.assertIn("WorkBuddyAI 1.3G", info["what"])
        self.assertIn("Antigravity 600M", info["what"])

    def test_large_file_extension_and_ancestor_owner_inference(self) -> None:
        info = describe_space_item(
            r"C:\Users\demo\Downloads\ubuntu-24.04.iso",
            is_dir=False,
            size=2 * 1024**3,
        )
        self.assertIn("浏览器下载目录", info["owner"])
        self.assertIn("镜像", info["what"])
        self.assertEqual(info["action_level"], ACTION_REVIEW)

        dmp = describe_space_item(r"C:\Users\demo\crash.dmp", is_dir=False, size=50 * 1024**2)
        self.assertEqual(dmp["action_level"], ACTION_SAFE_CACHE)


class UserStashAndSafePurgeTests(unittest.TestCase):
    def test_system_red_and_container_paths_are_strictly_blocked(self) -> None:
        with _temp_dir() as td:
            svc, red_dir, _ = _build_service(td)
            f = red_dir / "sys.dat"
            f.write_bytes(b"critical")

            res_red = svc.user_stash_items([str(red_dir)])
            self.assertEqual(res_red["stashed"], 0)
            self.assertEqual(res_red["failed"], 1)
            self.assertTrue(red_dir.is_dir())

            # Attempting to stash user profile root or C:\ must be rejected
            res_home = svc.user_stash_items([os.environ.get("USERPROFILE", r"C:\Users")])
            self.assertEqual(res_home["stashed"], 0)
            self.assertEqual(res_home["failed"], 1)

            # Attempting to stash CleanTool's own quarantine root or app root must be rejected
            res_self = svc.user_stash_items([str(td / "quarantine")])
            self.assertEqual(res_self["stashed"], 0)
            from cleantool.resources import app_root

            res_app = svc.user_stash_items([str(app_root())])
            self.assertEqual(res_app["stashed"], 0)

    def test_folder_stash_unified_list_and_one_click_restore(self) -> None:
        with _temp_dir() as td:
            svc, _, _ = _build_service(td)
            app_dir = td / ".coze"
            sub = app_dir / "nested"
            sub.mkdir(parents=True)
            (app_dir / "a.bin").write_bytes(b"aaaa")
            (sub / "b.bin").write_bytes(b"bbbbbb")

            staged = svc.user_stash_items([{"path": str(app_dir), "size": 10}])
            self.assertEqual(staged["status"], "completed", staged)
            self.assertEqual(staged["stashed"], 1)
            self.assertFalse(app_dir.exists())

            # Unified stash_list includes the staged folder
            listing = svc.stash_list()
            self.assertEqual(listing["total_count"], 1)
            item = listing["items"][0]
            self.assertEqual(item["bucket"], "user")
            self.assertEqual(item["kind"], "dir")
            self.assertIn("[文件夹] .coze", item["file_name"])
            self.assertEqual(item["rule_title"], "扣子 Coze")

            # One-click restore brings the whole folder tree back intact
            restored = svc.stash_restore([item["entry_id"]])
            self.assertEqual(restored["status"], "completed", restored)
            self.assertEqual(restored["restored"], 1)
            self.assertTrue((app_dir / "a.bin").is_file())
            self.assertEqual((sub / "b.bin").read_bytes(), b"bbbbbb")
            self.assertEqual(svc.stash_list()["total_count"], 0)

    def test_permanent_delete_folder_requires_confirmation_and_removes_tree(self) -> None:
        with _temp_dir() as td:
            svc, _, _ = _build_service(td)
            app_dir = td / "Doubao"
            (app_dir / "cache").mkdir(parents=True)
            (app_dir / "cache" / "blob.dat").write_bytes(b"x" * 2048)

            denied = svc.user_permanent_delete_items([str(app_dir)], confirm_permanent=False)
            self.assertEqual(denied["status"], "rejected")
            self.assertEqual(denied["code"], "CONFIRM_REQUIRED")
            self.assertTrue(app_dir.is_dir())

            ok = svc.user_permanent_delete_items([str(app_dir)], confirm_permanent=True)
            self.assertEqual(ok["status"], "completed", ok)
            self.assertEqual(ok["purged"], 1)
            self.assertTrue(ok["deleted_anything"])
            self.assertEqual(ok["bytes_released"], 2048)
            self.assertFalse(app_dir.exists())
            self.assertEqual(svc.stash_list()["total_count"], 0)


class SpaceLensUiTests(unittest.TestCase):
    def test_space_lens_home_renders_ownership_columns_and_drill_down(self) -> None:
        with _temp_dir() as td:
            svc, _, _ = _build_service(td)
            sample_dir = td / "Downloads"
            sample_dir.mkdir()
            (sample_dir / "installer.exe").write_bytes(b"z" * 4096)

            app = ConsumerCleanToolApp(service=svc, defer_probes=True)
            try:
                app.withdraw()
                app._lens_custom_path = str(sample_dir)
                app._refresh_overview_tables()
                app.update_idletasks()

                rows = app._lens_tree.get_children()
                self.assertEqual(len(rows), 1)
                vals = app._lens_tree.item(rows[0], "values")
                # Columns: checked, size, owner, name, what, advice
                self.assertEqual(vals[0], "☐")
                self.assertIn("KB", vals[1])
                self.assertIn("installer.exe", vals[3])
                self.assertTrue(bool(app._lens_crumb_bar.winfo_manager()))

                # Toggle selection updates selected count
                app._toggle_lens_iid(rows[0])
                self.assertIn("已选 1 项", app._lens_selected_label.cget("text"))
            finally:
                app._on_close()


if __name__ == "__main__":
    unittest.main()

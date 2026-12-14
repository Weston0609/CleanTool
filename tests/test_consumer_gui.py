from __future__ import annotations

import contextlib
import json
import shutil
import tkinter as tk
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cleantool.consumer_gui import (
    ConsumerCleanToolApp,
    PermanentDeleteDialog,
    format_bytes,
    friendly_category_label,
    friendly_status_for_tier,
)
from cleantool.indexer import ScanOptions, rules_fingerprint
from cleantool.models import Rule, Tier
from cleantool.p2 import P2_ALLOWLIST_SCHEMA, action_class_for, rule_fingerprint
from cleantool.service import RuleService, ScanService
from cleantool.settings import MAX_RETENTION_DAYS, RETENTION_CHOICES, normalize


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("consumer-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _make_rule(rule_id: str, tier: Tier, pattern: str, *, title: str = "") -> Rule:
    green = tier == Tier.GREEN
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match="subtree",
        category="temp" if green else ("system" if tier == Tier.RED else "app"),
        title=title or rule_id,
        explain=f"{title or rule_id} 的缓存文件",
        why="清理后软件下次启动会自动重新生成。",
        auto_select=green,
        deletable=green,
        p0_actionable=green,
    )


def _build_env(td: Path):
    cache_dir = td / "safe_cache"
    cache_dir.mkdir()
    red_dir = td / "system_core"
    red_dir.mkdir()
    green_rule = _make_rule("TEST-SAFE-CACHE", Tier.GREEN, str(cache_dir), title="测试缓存")
    red_rule = _make_rule("TEST-RED-CORE", Tier.RED, str(red_dir), title="系统核心目录")
    rules = RuleService([red_rule, green_rule], green_rules=[green_rule], version="test-v1")
    snapshot = rules.snapshot()

    allowlist = td / "p2_allowlist.json"
    allowlist.write_text(
        json.dumps(
            {
                "schema": P2_ALLOWLIST_SCHEMA,
                "version": "1.0-test",
                "created_at": "2026-12-01T00:00:00Z",
                "rules_version": snapshot.version,
                "rules_hash": snapshot.hash or rules_fingerprint(snapshot.rules),
                "entries": [
                    {
                        "rule_id": "TEST-SAFE-CACHE",
                        "action_class": action_class_for(green_rule),
                        "rule_fingerprint": rule_fingerprint(green_rule),
                        "note": "test safe cache",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    from unittest import mock

    clean_env = {"ok": True, "issues": [], "warnings": [], "details": {"test": True}}
    with mock.patch("cleantool.service.inspect_environment", return_value=clean_env):
        service = ScanService(
            rules=rules,
            index_dir=str(td / "index"),
            cache_path=str(td / "cache.json"),
            quarantine_root=str(td / "quarantine"),
            quarantine_yellow_root=str(td / "quarantine-yellow"),
            p2_allowlist_path=str(allowlist),
            settings_path=str(td / "settings.json"),
            p4_state_dir=str(td / "p4"),
            load_cache=False,
        )
    return service, cache_dir, red_dir


class RetentionCapTests(unittest.TestCase):
    def test_retention_choices_and_max_seven_days(self) -> None:
        self.assertEqual(RETENTION_CHOICES, (1, 3, 7))
        self.assertEqual(MAX_RETENTION_DAYS, 7)
        self.assertEqual(normalize({"retention_days": 1})["retention_days"], 1)
        self.assertEqual(normalize({"retention_days": 7})["retention_days"], 7)
        # Values above 7 fall back to default (3)
        self.assertEqual(normalize({"retention_days": 8})["retention_days"], 3)
        self.assertEqual(normalize({"retention_days": 30})["retention_days"], 3)

    def test_service_rejects_retention_above_seven_days(self) -> None:
        with _temp_dir() as td:
            service, _, _ = _build_env(td)
            service.update_quarantine_settings(retention_days=1)
            self.assertEqual(service.quarantine_settings()["retention_days"], 1)
            service.update_quarantine_settings(retention_days=7)
            self.assertEqual(service.quarantine_settings()["retention_days"], 7)
            with self.assertRaises(ValueError):
                service.update_quarantine_settings(retention_days=8)


class ConsumerBackendApiTests(unittest.TestCase):
    def test_explain_file_plain_chinese_for_safe_red_and_unknown(self) -> None:
        with _temp_dir() as td:
            service, cache_dir, red_dir = _build_env(td)
            safe_file = cache_dir / "a.tmp"
            safe_file.write_bytes(b"hello")
            red_file = red_dir / "kernel.sys"
            red_file.write_bytes(b"core")
            unknown_file = td / "my_notes.docx"
            unknown_file.write_bytes(b"doc")

            safe_exp = service.explain_file(str(safe_file))
            self.assertTrue(safe_exp["can_delete"])
            self.assertIn("可安全清理", safe_exp["safety_label"])
            self.assertTrue(safe_exp["what"])
            self.assertTrue(safe_exp["impact"])

            red_exp = service.explain_file(str(red_file))
            self.assertFalse(red_exp["can_delete"])
            self.assertIn("已保护", red_exp["safety_label"])

            unk_exp = service.explain_file(str(unknown_file))
            self.assertFalse(unk_exp["can_delete"])
            self.assertIn("已保护", unk_exp["safety_label"])

    def test_stash_restore_and_confirmed_early_permanent_delete(self) -> None:
        with _temp_dir() as td:
            service, cache_dir, _ = _build_env(td)
            f1 = cache_dir / "one.tmp"
            f2 = cache_dir / "two.tmp"
            f1.write_bytes(b"11111")
            f2.write_bytes(b"222222")

            m1 = service.quarantine_file(str(f1), apply=True)
            m2 = service.quarantine_file(str(f2), apply=True)
            self.assertEqual(m1["status"], "quarantined")
            self.assertEqual(m2["status"], "quarantined")
            eid1 = m1["entry"]["entry_id"]
            eid2 = m2["entry"]["entry_id"]

            listing = service.stash_list()
            self.assertEqual(listing["total_count"], 2)
            self.assertEqual(listing["total_bytes"], 11)
            self.assertEqual(listing["expired_count"], 0)

            # Without explicit confirmation, permanent delete is rejected
            rejected = service.stash_purge_permanent([eid1], confirm_permanent=False)
            self.assertEqual(rejected["status"], "rejected")
            self.assertEqual(rejected["code"], "CONFIRM_REQUIRED")
            self.assertFalse(rejected["deleted_anything"])

            # Restore f1 back to original path
            restored = service.stash_restore([eid1])
            self.assertEqual(restored["status"], "completed")
            self.assertEqual(restored["restored"], 1)
            self.assertTrue(f1.is_file())

            # Confirmed permanent delete of f2 immediately (even before 3-day expiry)
            purged = service.stash_purge_permanent([eid2], confirm_permanent=True)
            self.assertEqual(purged["status"], "completed", purged)
            self.assertEqual(purged["purged"], 1)
            self.assertEqual(purged["bytes_released"], 6)
            self.assertTrue(purged["deleted_anything"])
            self.assertFalse(f2.exists())
            self.assertEqual(service.stash_list()["total_count"], 0)

    def test_stash_purge_expired_only_deletes_expired_items(self) -> None:
        with _temp_dir() as td:
            service, cache_dir, _ = _build_env(td)
            old_file = cache_dir / "old.tmp"
            fresh_file = cache_dir / "fresh.tmp"
            old_file.write_bytes(b"old-bytes")
            fresh_file.write_bytes(b"fresh-bytes")

            r_old = service.quarantine_file(str(old_file), apply=True)
            r_fresh = service.quarantine_file(str(fresh_file), apply=True)
            old_eid = r_old["entry"]["entry_id"]
            fresh_eid = r_fresh["entry"]["entry_id"]

            # Backdate old_file's moved_at by 10 days in its manifest
            batch_dir, manifest, entry = service._quarantine._find_entry(old_eid)
            entry["moved_at"] = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
            service._quarantine._write_manifest(batch_dir, manifest)

            listing = service.stash_list()
            self.assertEqual(listing["total_count"], 2)
            self.assertEqual(listing["expired_count"], 1)
            self.assertEqual(listing["expired_bytes"], len(b"old-bytes"))

            res = service.stash_purge_expired(confirm_permanent=True)
            self.assertEqual(res["status"], "completed")
            self.assertEqual(res["purged"], 1)
            after = service.stash_list()
            self.assertEqual(after["total_count"], 1)
            self.assertEqual(after["items"][0]["entry_id"], fresh_eid)

    def test_direct_permanent_delete_uses_allowlist_and_requires_confirmation(self) -> None:
        with _temp_dir() as td:
            service, cache_dir, _ = _build_env(td)
            target = cache_dir / "dropme.tmp"
            target.write_bytes(b"abcdefghij")

            started = service.p2_scan(ScanOptions())
            self.assertEqual(started["status"], "started")
            service.wait_scan(timeout=10)
            cands = service.p2_candidates()
            self.assertEqual(len(cands["items"]), 1)
            rid = int(cands["items"][0]["record_id"])

            # Rejected without confirmation
            denied = service.direct_permanent_delete([rid], confirm_permanent=False)
            self.assertEqual(denied["status"], "rejected")
            self.assertTrue(target.is_file())

            # Succeeds with confirmation (and apps_closed for B-class rules) through quarantine -> purge
            ok = service.direct_permanent_delete(
                [rid], apps_closed=True, confirm_permanent=True
            )
            self.assertEqual(ok["status"], "completed", ok)
            self.assertEqual(ok["purged"], 1)
            self.assertEqual(ok["bytes_released"], 10)
            self.assertTrue(ok["deleted_anything"])
            self.assertFalse(target.exists())
            self.assertEqual(service.stash_list()["total_count"], 0)


class ConsumerGuiSafetyAndUiTests(unittest.TestCase):
    def test_consumer_gui_contains_no_deletion_or_move_primitives(self) -> None:
        src = (Path(__file__).resolve().parents[1] / "cleantool" / "consumer_gui.py").read_text(
            encoding="utf-8"
        )
        for forbidden in (
            "os.remove(",
            "os.unlink(",
            "shutil.rmtree(",
            "MoveFileExW",
            "send2trash",
            "SHFileOperation",
        ):
            self.assertNotIn(forbidden, src, f"consumer_gui.py must not call {forbidden}")

    def test_friendly_labels_contain_no_traffic_light_jargon(self) -> None:
        for tier in ("red", "yellow", "green", "unknown"):
            label = friendly_status_for_tier(tier, can_clean=(tier == "green"))
            for jargon in ("红区", "黄区", "绿区", "禁碰区"):
                self.assertNotIn(jargon, label)
        self.assertEqual(friendly_category_label("browser", "Edge 缓存"), "浏览器缓存")
        self.assertEqual(format_bytes(1536), "1.5 KB")

    def test_consumer_app_renders_four_sections_and_updates_explanations(self) -> None:
        with _temp_dir() as td:
            service, cache_dir, _ = _build_env(td)
            f = cache_dir / "sample.tmp"
            f.write_bytes(b"x" * 2048)
            service.p2_scan(ScanOptions())
            service.wait_scan(timeout=10)

            app = ConsumerCleanToolApp(service=service, defer_probes=True)
            try:
                app.withdraw()
                app.update_idletasks()
                self.assertEqual(list(app._pages.keys()), ["overview", "clean", "stash", "settings"])

                # Switch to clean section and select the scanned candidate
                app._select_section("clean")
                app.update_idletasks()
                children = app._clean_tree.get_children()
                self.assertEqual(len(children), 1)
                app._clean_tree.selection_set(children[0])
                app._on_clean_tree_select(None)
                self.assertIn("sample.tmp", app._exp_title_label.cget("text"))
                self.assertIn("可以安全清理", app._exp_can_var.get())

                # Verify expired banner appears in stash section when an expired item exists
                moved = service.quarantine_file(str(f), apply=True)
                eid = moved["entry"]["entry_id"]
                batch_dir, manifest, entry = service._quarantine._find_entry(eid)
                entry["moved_at"] = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
                service._quarantine._write_manifest(batch_dir, manifest)

                app._select_section("stash")
                app.update_idletasks()
                self.assertIn("恢复区 (1)", app._nav_buttons["stash"]["label"].cget("text"))
                self.assertIn("已超过", app._expired_banner_label.cget("text"))
                self.assertTrue(bool(app._expired_banner.winfo_manager()))
            finally:
                app._on_close()


if __name__ == "__main__":
    unittest.main()

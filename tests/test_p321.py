from __future__ import annotations

import contextlib
import json
import shutil
import unittest
import uuid
from pathlib import Path
from unittest import mock

from cleantool.models import QUARANTINE_SCHEMA_V12, Rule, Tier
from cleantool.purge import PurgeService
from cleantool.quarantine import QuarantineError, QuarantineService
from cleantool.service import RuleService
from cleantool.yellow_cleanup import (
    YELLOW_RULE_IDS,
    check_apps,
    default_yellow_allowlist_path,
    load_yellow_policy,
)


def _rule(rule_id: str, tier: Tier, pattern: str) -> Rule:
    green = tier == Tier.GREEN
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match="subtree",
        category="test",
        title=rule_id,
        explain="test",
        why="test",
        auto_select=green,
        deletable=green,
        p0_actionable=green,
    )


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p32tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("p321-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _yellow_service(root: Path):
    cache = root / "cache"
    cache.mkdir()
    rule = _rule("YELLOW-CHROME-AI-2", Tier.YELLOW, str(cache))
    green = _rule("TEST-GREEN", Tier.GREEN, str(root / "green"))
    rules = RuleService([green, rule], green_rules=[green], version="test-v1")
    svc = QuarantineService(
        rules,
        root=str(root / "quarantine-yellow"),
        retention_days=0,
        schema=QUARANTINE_SCHEMA_V12,
        tier="yellow",
        policy_id="p3-yellow-cache",
        policy_version="1",
        allowlist_version="p3-yellow-1",
        allowlist_hash="sha256:" + "a" * 64,
        allowed_rule_ids=[rule.id],
    )
    return svc, PurgeService(svc), cache


def _check() -> dict:
    return {
        "state": "closed",
        "checked_at": "2026-01-01T00:00:00+00:00",
        "process_names": [],
        "method": "toolhelp32",
    }


class YellowPolicyTests(unittest.TestCase):
    def test_release_allowlist_has_exactly_six_frozen_rules(self) -> None:
        from cleantool.service import RuleService

        policy = load_yellow_policy(RuleService().snapshot())
        self.assertTrue(policy.enabled)
        self.assertEqual(policy.code, "OK")
        self.assertEqual(set(policy.entries), set(YELLOW_RULE_IDS))
        self.assertEqual(policy.entries["YELLOW-CHROME-AI-1"]["requires_closed"], ["chrome.exe"])
        self.assertEqual(policy.entries["YELLOW-VSCODE-CACHEDDATA"]["requires_closed"], ["Code.exe"])
        self.assertEqual(policy.entries["YELLOW-VSCODE-LOGS"]["requires_closed"], ["Code.exe"])
        self.assertEqual(policy.entries["YELLOW-VSCODE-CRASHPAD"]["requires_closed"], ["Code.exe"])
        self.assertIn("6 条", policy.message)

    def test_allowlist_missing_new_rules_is_rejected(self) -> None:
        from cleantool.service import RuleService
        from cleantool.yellow_cleanup import _allowlist_hash

        source = json.loads(default_yellow_allowlist_path().read_text(encoding="utf-8"))
        source["version"] = "p3-yellow-1"
        source["entries"] = [
            entry
            for entry in source["entries"]
            if entry["rule_id"] not in ("YELLOW-VSCODE-LOGS", "YELLOW-VSCODE-CRASHPAD")
        ]
        source["allowlist_hash"] = _allowlist_hash(source)
        with _temp_dir() as td:
            target = td / "allowlist-v1.json"
            target.write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
            policy = load_yellow_policy(RuleService().snapshot(), path=str(target))
        self.assertFalse(policy.enabled)
        self.assertEqual(policy.code, "YELLOW_POLICY_DISABLED")
        self.assertIn("必须完整为 6 条", policy.message)

    def test_missing_allowlist_disables_policy(self) -> None:
        from cleantool.service import RuleService

        policy = load_yellow_policy(
            RuleService().snapshot(), path=str(Path("build") / "no-such-allowlist.json")
        )
        self.assertFalse(policy.enabled)
        self.assertEqual(policy.code, "YELLOW_POLICY_DISABLED")
        self.assertTrue(policy.message)

    def test_tampered_rules_hash_disables_policy(self) -> None:
        from cleantool.service import RuleService

        source = json.loads(default_yellow_allowlist_path().read_text(encoding="utf-8"))
        source["rules_hash"] = "sha256:" + "0" * 64
        with _temp_dir() as td:
            target = td / "allowlist.json"
            target.write_text(json.dumps(source), encoding="utf-8")
            policy = load_yellow_policy(RuleService().snapshot(), path=str(target))
        self.assertFalse(policy.enabled)
        self.assertEqual(policy.code, "RULES_CHANGED")




class YellowCleanupRoundTripTests(unittest.TestCase):
    def test_scan_plan_apply_restore_release_roundtrip(self) -> None:
        from cleantool.purge import PurgeService
        from cleantool.service import RuleService
        from cleantool.yellow_cleanup import (
            YellowCleanupService,
            YellowPolicy,
            rule_fingerprint,
        )

        with _temp_dir() as td:
            cache = td / "cache"
            cache.mkdir()
            target = cache / "model.bin"
            target.write_bytes(b"p321-synthetic-model")
            rule = _rule("YELLOW-CHROME-AI-2", Tier.YELLOW, str(cache))
            green = _rule("TEST-GREEN", Tier.GREEN, str(td / "green"))
            rules = RuleService([green, rule], green_rules=[green], version="test-v1")
            snapshot = rules.snapshot()
            policy = YellowPolicy(
                path=str(td / "yellow-allowlist.json"),
                version="p3-yellow-test",
                hash_value="sha256:" + "b" * 64,
                policy_id="p3-yellow-cache",
                policy_version="1",
                rules_version=snapshot.version,
                rules_hash=snapshot.hash,
                entries={
                    rule.id: {
                        "rule_id": rule.id,
                        "action_class": "yellow_app_cache",
                        "rule_fingerprint": rule_fingerprint(rule),
                        "requires_closed": ["chrome.exe"],
                    }
                },
                enabled=True,
                code="OK",
                message="test policy",
            )
            quarantine = QuarantineService(
                rules,
                root=str(td / "quarantine-yellow"),
                retention_days=0,
                schema=QUARANTINE_SCHEMA_V12,
                tier="yellow",
                policy_id=policy.policy_id,
                policy_version=policy.policy_version,
                allowlist_version=policy.version,
                allowlist_hash=policy.hash,
                allowed_rule_ids=[rule.id],
            )
            purge = PurgeService(quarantine)
            service = YellowCleanupService(
                rules,
                quarantine,
                purge,
                index_dir=str(td / "index"),
                allowlist_path=policy.path,
                policy_loader=lambda _snapshot, *, path: policy,
                app_checker=lambda _names: _check(),
            )
            with mock.patch("cleantool.yellow_cleanup.YELLOW_RULE_IDS", (rule.id,)):
                scan = service.scan(max_files=100, max_seconds=30)
                self.assertEqual(scan["status"], "complete", scan)
                self.assertEqual(scan["totals"]["candidate_files"], 1)
                page = service.candidates(scan_id=scan["scan_id"])
                self.assertEqual(page["total"], 1)
                record_id = int(page["items"][0]["record_id"])

                fresh = YellowCleanupService(
                    rules,
                    quarantine,
                    purge,
                    index_dir=str(td / "index"),
                    allowlist_path=policy.path,
                    policy_loader=lambda _snapshot, *, path: policy,
                    app_checker=lambda _names: _check(),
                )
                fresh_plan = fresh.plan(scan["scan_id"], [record_id])
                self.assertEqual(fresh_plan["status"], "planned", fresh_plan)
                fresh_preview = fresh.apply(fresh_plan["plan_id"], apply=False)
                self.assertEqual(fresh_preview["status"], "planned", fresh_preview)

                plan = service.plan(scan["scan_id"], [record_id])
                self.assertEqual(plan["status"], "planned", plan)
                applied = service.apply(plan["plan_id"], apply=True)
                self.assertEqual(applied["status"], "completed", applied)
                self.assertFalse(target.exists())
                self.assertEqual(applied["summary"]["succeeded"], 1)
                entry_id = applied["items"][0]["entry_id"]
                self.assertTrue(entry_id)

                entries = quarantine.list_entries("quarantined")
                self.assertEqual(entries["summary"]["counts"]["quarantined"], 1)
                restored = service.restore_entries([entry_id], apply=True)
                self.assertEqual(restored["summary"]["succeeded"], 1, restored)
                self.assertTrue(target.is_file())

                scan2 = service.scan(max_files=100, max_seconds=30)
                page2 = service.candidates(scan_id=scan2["scan_id"])
                record2 = int(page2["items"][0]["record_id"])
                plan2 = service.plan(scan2["scan_id"], [record2])
                applied2 = service.apply(plan2["plan_id"], apply=True)
                self.assertEqual(applied2["status"], "completed", applied2)
                entry2 = applied2["items"][0]["entry_id"]

                preview = service.release_entries([entry2], confirm="释放", apply=False)
                self.assertFalse(preview["deleted_anything"])
                self.assertTrue(target.exists() is False)
                released = service.release_entries([entry2], confirm="释放", apply=True)
                self.assertTrue(released["deleted_anything"], released)
                self.assertEqual(released["summary"]["succeeded"], 1, released)
                self.assertFalse(target.exists())
                after = quarantine.list_entries("purged")
                self.assertEqual(after["summary"]["counts"]["purged"], 1)


class AppCheckTests(unittest.TestCase):
    def test_running_closed_and_unknown_are_three_states(self) -> None:
        self.assertEqual(
            check_apps(["chrome.exe"], enumerator=lambda: ["chrome.exe", "explorer.exe"])["state"],
            "running",
        )
        self.assertEqual(
            check_apps(["chrome.exe"], enumerator=lambda: ["explorer.exe"])["state"],
            "closed",
        )

        def boom():
            raise OSError("snapshot failed")

        result = check_apps(["chrome.exe"], enumerator=boom)
        self.assertEqual(result["state"], "unknown")
        self.assertIn("snapshot failed", result["error"])


class YellowQuarantineTests(unittest.TestCase):
    def test_missing_metadata_is_rejected_before_any_move(self) -> None:
        with _temp_dir() as td:
            svc, _purge, cache = _yellow_service(td)
            src = cache / "model.tflite"
            src.write_bytes(b"yellow")
            planned = svc.plan_file(
                str(src), metadata={"action_class": "yellow_app_cache"}
            )
            self.assertEqual(planned["status"], "rejected")
            self.assertEqual(planned["code"], "APP_STATE_UNKNOWN")
            self.assertTrue(src.is_file())
            self.assertFalse((td / "quarantine-yellow").exists())

    def test_v12_roundtrip_manifest_and_explicit_purge(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _yellow_service(td)
            src = cache / "model.tflite"
            src.write_bytes(b"yellow-model")
            moved = svc.quarantine_file(
                str(src),
                apply=True,
                metadata={"action_class": "yellow_app_cache", "app_closed_check": _check()},
            )
            self.assertEqual(moved["status"], "quarantined", moved)
            entry = moved["entry"]
            self.assertEqual(entry["tier"], "yellow")
            self.assertEqual(entry["policy_id"], "p3-yellow-cache")
            self.assertEqual(entry["action_class"], "yellow_app_cache")
            self.assertEqual(entry["app_closed_check"]["state"], "closed")
            batch = Path(entry["quarantine_path"]).parent
            manifest = svc._load_manifest(batch)
            self.assertEqual(manifest["schema"], QUARANTINE_SCHEMA_V12)
            self.assertEqual(manifest["tier"], "yellow")
            self.assertEqual(manifest["policy_id"], "p3-yellow-cache")
            schema = json.loads(
                (Path("schemas") / "quarantine.v1.2.schema.json").read_text(encoding="utf-8")
            )
            try:
                import jsonschema
            except ImportError:  # pragma: no cover
                jsonschema = None
            if jsonschema is not None:
                jsonschema.validate(manifest, schema)
            planned = purge.purge_entry(entry["entry_id"])
            self.assertEqual(planned["status"], "purge_planned")
            self.assertEqual(planned["entry"]["tier"], "yellow")
            applied = purge.purge_entry(entry["entry_id"], apply=True)
            self.assertEqual(applied["status"], "purged")
            self.assertTrue(applied["deleted_anything"])
            manifest = svc._load_manifest(batch)
            self.assertEqual(manifest["schema"], QUARANTINE_SCHEMA_V12)
            self.assertEqual(manifest["entries"][0]["status"], "purged")
            self.assertFalse(Path(entry["quarantine_path"]).exists())

    def test_yellow_purge_allows_regenerated_original(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _yellow_service(td)
            src = cache / "model.tflite"
            src.write_bytes(b"old-yellow-model")
            moved = svc.quarantine_file(
                str(src),
                apply=True,
                metadata={"action_class": "yellow_app_cache", "app_closed_check": _check()},
            )
            entry = moved["entry"]
            qpath = Path(entry["quarantine_path"])
            self.assertFalse(src.exists())

            # Chrome/VS Code may regenerate the cache at the original path.
            src.write_bytes(b"new-yellow-model")
            planned = purge.purge_entry(entry["entry_id"])
            self.assertEqual(planned["status"], "purge_planned", planned)
            self.assertIn("原路径已重新生成", planned["message"])
            applied = purge.purge_entry(entry["entry_id"], apply=True)
            self.assertEqual(applied["status"], "purged", applied)
            self.assertTrue(applied["deleted_anything"])
            self.assertFalse(qpath.exists())
            self.assertEqual(src.read_bytes(), b"new-yellow-model")
            manifest = svc._load_manifest(qpath.parent)
            self.assertEqual(manifest["entries"][0]["status"], "purged")

    def test_yellow_reconcile_keeps_quarantined_when_original_regenerated(self) -> None:
        with _temp_dir() as td:
            svc, purge, cache = _yellow_service(td)
            src = cache / "model.tflite"
            src.write_bytes(b"old-yellow-model")
            moved = svc.quarantine_file(
                str(src),
                apply=True,
                metadata={"action_class": "yellow_app_cache", "app_closed_check": _check()},
            )
            entry = moved["entry"]
            qpath = Path(entry["quarantine_path"])

            # A startup/手动 reconcile must not turn a regenerated app cache
            # into needs_review: the yellow copy is still the only copy that
            # purge.py is allowed to release.
            src.write_bytes(b"new-yellow-model")
            result = svc.reconcile()
            self.assertFalse(result["deleted_anything"])
            manifest = svc._load_manifest(qpath.parent)
            self.assertEqual(manifest["entries"][0]["status"], "quarantined")
            applied = purge.purge_entry(entry["entry_id"], apply=True)
            self.assertEqual(applied["status"], "purged", applied)
            self.assertFalse(qpath.exists())
            self.assertEqual(src.read_bytes(), b"new-yellow-model")

    def test_yellow_restore_rejects_regenerated_original(self) -> None:
        with _temp_dir() as td:
            svc, _purge, cache = _yellow_service(td)
            src = cache / "model.tflite"
            src.write_bytes(b"old-yellow-model")
            moved = svc.quarantine_file(
                str(src),
                apply=True,
                metadata={"action_class": "yellow_app_cache", "app_closed_check": _check()},
            )
            entry = moved["entry"]
            qpath = Path(entry["quarantine_path"])
            src.write_bytes(b"new-yellow-model")

            result = svc.restore(entry["entry_id"], apply=True)
            self.assertEqual(result["status"], "rejected", result)
            self.assertEqual(result["code"], "RESTORE_TARGET_EXISTS")
            self.assertEqual(result.get("target_path", ""), "")
            self.assertEqual(src.read_bytes(), b"new-yellow-model")
            self.assertTrue(qpath.is_file())
            self.assertEqual(
                sorted(p.name for p in cache.iterdir()),
                ["model.tflite"],
            )

    def test_green_service_refuses_to_read_v12_manifest(self) -> None:
        with _temp_dir() as td:
            yellow, _purge, cache = _yellow_service(td)
            src = cache / "model.tflite"
            src.write_bytes(b"yellow")
            moved = yellow.quarantine_file(
                str(src),
                apply=True,
                metadata={"action_class": "yellow_app_cache", "app_closed_check": _check()},
            )
            batch = Path(moved["entry"]["quarantine_path"]).parent
            green_rule = _rule("TEST-GREEN", Tier.GREEN, str(cache))
            green_rules = RuleService([green_rule], green_rules=[green_rule], version="test-v1")
            green = QuarantineService(green_rules, root=str(td / "quarantine-yellow"))
            listed = green.list_entries()
            self.assertTrue(listed["errors"])
            with self.assertRaises(QuarantineError):
                green._load_manifest(batch)


if __name__ == "__main__":
    unittest.main()

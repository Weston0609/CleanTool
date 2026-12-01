from __future__ import annotations

import contextlib
import json
import shutil
import unittest
import uuid
from pathlib import Path

from cleantool.models import Rule, Tier
from cleantool.p2 import (
    P2_ALLOWLIST_SCHEMA,
    P2_EXCLUDED_RULES,
    load_policy,
    rule_fingerprint,
)
from cleantool.service import RuleService

OK_ENV = {"ok": True, "issues": [], "warnings": [], "details": {}}
BAD_ENV = {"ok": False, "issues": ["当前以管理员权限运行"], "warnings": [], "details": {}}


def _rule(rule_id: str, tier: Tier, pattern: str, *, deletable: bool = True) -> Rule:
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
        deletable=deletable,
        p0_actionable=green,
    )


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("p2pol-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _write_allowlist(path: Path, snapshot, entries: list[dict], *, version: str = "test-p2-1") -> Path:
    payload = {
        "schema": P2_ALLOWLIST_SCHEMA,
        "version": version,
        "created_at": "2026-11-24T00:00:00Z",
        "rules_version": snapshot.version,
        "rules_hash": snapshot.hash,
        "entries": entries,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class P2PolicyTests(unittest.TestCase):
    def _snapshot(self, td: Path, rules=None):
        if rules is None:
            rules = [_rule("TEST-GREEN", Tier.GREEN, str(td / "cache"))]
        return RuleService(rules, [r for r in rules if r.tier == Tier.GREEN], "test-v1").snapshot()

    def test_valid_subset_is_enabled_and_counts_classes(self) -> None:
        with _temp_dir() as td:
            snapshot = self._snapshot(td)
            rule = snapshot.rules[0]
            path = _write_allowlist(
                td / "allow.json",
                snapshot,
                [
                    {
                        "rule_id": rule.id,
                        "action_class": "B",
                        "rule_fingerprint": rule_fingerprint(rule),
                        "note": "test",
                    }
                ],
            )
            policy = load_policy(snapshot, path=str(path), environment=OK_ENV)
            self.assertTrue(policy.enabled, policy.errors)
            self.assertEqual(policy.code, "OK")
            self.assertEqual(len(policy.entries), 1)
            self.assertEqual(policy.status()["entries"], 1)
            self.assertEqual(policy.status()["action_classes"], {"A": 0, "B": 1})
            self.assertEqual(len(policy.green_rules(snapshot)), 1)

    def test_rule_not_in_allowlist_never_becomes_cleanable(self) -> None:
        with _temp_dir() as td:
            extra = _rule("TEST-OTHER", Tier.GREEN, str(td / "other"))
            snapshot = self._snapshot(td, [_rule("TEST-GREEN", Tier.GREEN, str(td / "cache")), extra])
            first = snapshot.rules[0]
            path = _write_allowlist(
                td / "allow.json",
                snapshot,
                [
                    {
                        "rule_id": first.id,
                        "action_class": "B",
                        "rule_fingerprint": rule_fingerprint(first),
                        "note": "test",
                    }
                ],
            )
            policy = load_policy(snapshot, path=str(path), environment=OK_ENV)
            self.assertTrue(policy.enabled, policy.errors)
            self.assertIsNotNone(policy.entry(first.id))
            self.assertIsNone(policy.entry("TEST-OTHER"))
            green_ids = [rule.id for rule in policy.green_rules(snapshot)]
            self.assertEqual(green_ids, [first.id])

    def test_rules_version_or_hash_mismatch_disables_cleanup(self) -> None:
        with _temp_dir() as td:
            snapshot = self._snapshot(td)
            rule = snapshot.rules[0]
            path = _write_allowlist(
                td / "allow.json",
                snapshot,
                [
                    {
                        "rule_id": rule.id,
                        "action_class": "A",
                        "rule_fingerprint": rule_fingerprint(rule),
                        "note": "test",
                    }
                ],
            )
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["rules_version"] = "other-rules"
            path.write_text(json.dumps(payload), encoding="utf-8")
            policy = load_policy(snapshot, path=str(path), environment=OK_ENV)
            self.assertFalse(policy.enabled)
            self.assertEqual(policy.code, "RULES_CHANGED")

            payload["rules_version"] = snapshot.version
            payload["rules_hash"] = "sha256:" + "0" * 64
            path.write_text(json.dumps(payload), encoding="utf-8")
            policy = load_policy(snapshot, path=str(path), environment=OK_ENV)
            self.assertFalse(policy.enabled)
            self.assertEqual(policy.code, "RULES_CHANGED")

    def test_rule_fingerprint_change_disables_whole_allowlist(self) -> None:
        with _temp_dir() as td:
            snapshot = self._snapshot(td)
            rule = snapshot.rules[0]
            path = _write_allowlist(
                td / "allow.json",
                snapshot,
                [
                    {
                        "rule_id": rule.id,
                        "action_class": "B",
                        "rule_fingerprint": "sha256:" + "1" * 64,
                        "note": "test",
                    }
                ],
            )
            policy = load_policy(snapshot, path=str(path), environment=OK_ENV)
            self.assertFalse(policy.enabled)
            self.assertEqual(policy.code, "ALLOWLIST_RULE_MISMATCH")
            self.assertTrue(policy.errors)

    def test_excluded_system_rules_are_rejected_even_if_listed(self) -> None:
        with _temp_dir() as td:
            excluded = sorted(P2_EXCLUDED_RULES)[0]
            snapshot = self._snapshot(td, [_rule(excluded, Tier.GREEN, str(td / "win"))])
            rule = snapshot.rules[0]
            path = _write_allowlist(
                td / "allow.json",
                snapshot,
                [
                    {
                        "rule_id": rule.id,
                        "action_class": "B",
                        "rule_fingerprint": rule_fingerprint(rule),
                        "note": "test",
                    }
                ],
            )
            policy = load_policy(snapshot, path=str(path), environment=OK_ENV)
            self.assertFalse(policy.enabled)
            self.assertEqual(policy.code, "ALLOWLIST_RULE_MISMATCH")

    def test_red_yellow_or_unknown_rules_cannot_enter_allowlist(self) -> None:
        with _temp_dir() as td:
            red = _rule("TEST-RED", Tier.RED, str(td / "red"), deletable=False)
            green = _rule("TEST-GREEN", Tier.GREEN, str(td / "cache"))
            snapshot = self._snapshot(td, [green, red])
            rule = next(item for item in snapshot.rules if item.id == "TEST-RED")
            path = _write_allowlist(
                td / "allow.json",
                snapshot,
                [
                    {
                        "rule_id": rule.id,
                        "action_class": "A",
                        "rule_fingerprint": rule_fingerprint(rule),
                        "note": "test",
                    }
                ],
            )
            policy = load_policy(snapshot, path=str(path), environment=OK_ENV)
            self.assertFalse(policy.enabled)
            self.assertEqual(policy.code, "ALLOWLIST_RULE_MISMATCH")

    def test_environment_issues_disable_cleanup(self) -> None:
        with _temp_dir() as td:
            snapshot = self._snapshot(td)
            rule = snapshot.rules[0]
            path = _write_allowlist(
                td / "allow.json",
                snapshot,
                [
                    {
                        "rule_id": rule.id,
                        "action_class": "A",
                        "rule_fingerprint": rule_fingerprint(rule),
                        "note": "test",
                    }
                ],
            )
            policy = load_policy(snapshot, path=str(path), environment=BAD_ENV)
            self.assertFalse(policy.enabled)
            self.assertEqual(policy.code, "ENVIRONMENT_UNSUPPORTED")
            self.assertEqual(policy.green_rules(snapshot), [])

    def test_missing_or_unknown_allowlist_fails_closed(self) -> None:
        with _temp_dir() as td:
            snapshot = self._snapshot(td)
            missing = load_policy(
                snapshot, path=str(td / "missing.json"), environment=OK_ENV
            )
            self.assertFalse(missing.enabled)
            self.assertEqual(missing.code, "ALLOWLIST_MISSING")

            path = td / "bad.json"
            path.write_text(json.dumps({"schema": "not-p2", "entries": []}), encoding="utf-8")
            bad = load_policy(snapshot, path=str(path), environment=OK_ENV)
            self.assertFalse(bad.enabled)
            self.assertEqual(bad.code, "ALLOWLIST_SCHEMA_UNKNOWN")

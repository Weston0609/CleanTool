from __future__ import annotations

import json
import unittest
from pathlib import Path

from cleantool.rulepack import (
    RULEPACK_SCHEMA,
    RulePackError,
    apply_overlay,
    clear_overlay,
    load_overlay,
    load_pack,
    payload_sha256,
    save_overlay,
    validate_pack,
)
from cleantool.service import RuleService


def _tmp(name: str) -> Path:
    base = Path.cwd() / "build" / "test-tmp-rulepack"
    base.mkdir(parents=True, exist_ok=True)
    target = base / name
    if target.exists():
        target.unlink()
    return target


def _pack(entries: list[dict], **extra) -> dict:
    payload = {"schema": RULEPACK_SCHEMA, "name": "t", "version": "1", "entries": entries}
    payload["payload_sha256"] = payload_sha256(entries)
    payload.update(extra)
    return payload


class ValidatePackTests(unittest.TestCase):
    def test_valid_pack_is_normalized_and_sorted(self) -> None:
        entries = [
            {"rule_id": "B", "title": "b"},
            {"rule_id": "A", "why": "a"},
        ]
        result = validate_pack(_pack(entries), {"A", "B"})
        self.assertEqual([entry["rule_id"] for entry in result], ["A", "B"])

    def test_bad_schema_is_rejected(self) -> None:
        with self.assertRaises(RulePackError) as ctx:
            validate_pack({"schema": "x", "entries": [{"rule_id": "A", "title": "t"}]}, {"A"})
        self.assertEqual(ctx.exception.code, "PACK_SCHEMA")

    def test_empty_entries_are_rejected(self) -> None:
        with self.assertRaises(RulePackError) as ctx:
            validate_pack({"schema": RULEPACK_SCHEMA, "entries": []}, {"A"})
        self.assertEqual(ctx.exception.code, "PACK_EMPTY")

    def test_unknown_rule_is_rejected(self) -> None:
        with self.assertRaises(RulePackError) as ctx:
            validate_pack(_pack([{"rule_id": "A", "title": "t"}]), {"B"})
        self.assertEqual(ctx.exception.code, "UNKNOWN_RULE")

    def test_duplicate_rule_is_rejected(self) -> None:
        entries = [{"rule_id": "A", "title": "t"}, {"rule_id": "A", "why": "w"}]
        with self.assertRaises(RulePackError) as ctx:
            validate_pack(_pack(entries), {"A"})
        self.assertEqual(ctx.exception.code, "DUPLICATE_RULE")

    def test_bad_field_type_is_rejected(self) -> None:
        with self.assertRaises(RulePackError) as ctx:
            validate_pack(_pack([{"rule_id": "A", "title": 5}]), {"A"})
        self.assertEqual(ctx.exception.code, "PACK_BAD_FIELD")

    def test_empty_entry_is_rejected(self) -> None:
        with self.assertRaises(RulePackError) as ctx:
            validate_pack(_pack([{"rule_id": "A"}]), {"A"})
        self.assertEqual(ctx.exception.code, "PACK_BAD_FIELD")

    def test_hash_mismatch_is_rejected(self) -> None:
        payload = _pack([{"rule_id": "A", "title": "t"}])
        payload["payload_sha256"] = "sha256:deadbeef"
        with self.assertRaises(RulePackError) as ctx:
            validate_pack(payload, {"A"})
        self.assertEqual(ctx.exception.code, "HASH_MISMATCH")

    def test_missing_hash_is_rejected_fail_closed(self) -> None:
        payload = {"schema": RULEPACK_SCHEMA, "name": "t", "version": "1", "entries": [{"rule_id": "A", "title": "t"}]}
        with self.assertRaises(RulePackError) as ctx:
            validate_pack(payload, {"A"})
        self.assertEqual(ctx.exception.code, "HASH_MISMATCH")


class RulepackStatusCommandTests(unittest.TestCase):
    def test_status_reports_exact_overlay_file(self) -> None:
        import argparse
        import contextlib
        import io

        from cleantool.cli import _cmd_rulepack_status

        path = _tmp("status-overlay.json")
        pack = {
            "name": "svc",
            "version": "1",
            "source": "unit",
            "applied_at": "now",
            "payload_sha256": "sha256:0",
            "entries": [{"rule_id": "A", "title": "t"}],
        }
        save_overlay(pack, path)
        args = argparse.Namespace(overlay_path=str(path), json=True)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = _cmd_rulepack_status(args)
        data = json.loads(buffer.getvalue())
        self.assertEqual(code, 0)
        self.assertTrue(data["active"])
        self.assertEqual(data["entries"], 1)
        self.assertEqual(data["overlay_path"], str(path))


class RulepackCliTests(unittest.TestCase):
    def test_cli_commands_are_registered(self) -> None:
        from cleantool.cli import build_parser

        text = build_parser().format_help()
        for name in ("rulepack-inspect", "rulepack-apply", "rulepack-status", "rulepack-clear"):
            self.assertIn(name, text)


class OverlayFileTests(unittest.TestCase):
    def test_overlay_roundtrip_and_clear(self) -> None:
        path = _tmp("overlay.json")
        pack = {
            "name": "t",
            "version": "1",
            "source": "x",
            "applied_at": "now",
            "payload_sha256": "sha256:0",
            "entries": [{"rule_id": "A", "title": "t"}],
        }
        save_overlay(pack, path)
        loaded = load_overlay(path)
        self.assertEqual(loaded["entries"][0]["rule_id"], "A")
        self.assertTrue(clear_overlay(path))
        self.assertFalse(clear_overlay(path))
        self.assertIsNone(load_overlay(path))

    def test_load_pack_reports_missing_file(self) -> None:
        with self.assertRaises(RulePackError) as ctx:
            load_pack(Path.cwd() / "build" / "no-such-pack.json", {"A"})
        self.assertEqual(ctx.exception.code, "PACK_NOT_FOUND")

    def test_apply_overlay_only_changes_text(self) -> None:
        rules = RuleService().snapshot().rules
        first = rules[0]
        overlay = {"entries": [{"rule_id": first.id, "why": "离线解释"}]}
        updated, changed = apply_overlay(rules, overlay)
        self.assertEqual(changed, 1)
        changed_rule = next(rule for rule in updated if rule.id == first.id)
        self.assertEqual(changed_rule.why, "离线解释")
        self.assertEqual(changed_rule.pattern, first.pattern)
        self.assertEqual(changed_rule.tier, first.tier)

    def test_rule_service_applies_overlay_file(self) -> None:
        path = _tmp("service-overlay.json")
        rules = RuleService().snapshot().rules
        target = rules[0]
        pack = {
            "name": "svc",
            "version": "1",
            "source": "x",
            "applied_at": "now",
            "payload_sha256": "sha256:0",
            "entries": [{"rule_id": target.id, "title": "离线标题"}],
        }
        save_overlay(pack, path)
        service = RuleService(overlay_path=str(path))
        updated = {rule.id: rule for rule in service.snapshot().rules}[target.id]
        self.assertEqual(updated.title, "离线标题")
        self.assertEqual(service.overlay_applied, 1)

    def test_overlay_does_not_break_p2_or_p321_rules_hash(self) -> None:
        from cleantool.p2 import load_policy
        from cleantool.yellow_cleanup import load_yellow_policy

        path = _tmp("coexist-overlay.json")
        base_rs = RuleService()
        base_hash = base_rs.snapshot().hash
        pack = {
            "name": "coexist",
            "version": "1",
            "source": "unit",
            "applied_at": "now",
            "payload_sha256": payload_sha256([{"rule_id": "GREEN-USER-TEMP", "explain": "更细的本地解释"}]),
            "entries": [{"rule_id": "GREEN-USER-TEMP", "explain": "更细的本地解释"}],
        }
        save_overlay(pack, path)
        rs_ov = RuleService(overlay_path=str(path))
        self.assertEqual(rs_ov.snapshot().hash, base_hash)
        updated = {r.id: r for r in rs_ov.snapshot().rules}["GREEN-USER-TEMP"]
        self.assertEqual(updated.explain, "更细的本地解释")
        p2 = load_policy(rs_ov.snapshot(), environment={"ok": True, "issues": [], "warnings": [], "details": {}})
        self.assertTrue(p2.enabled, p2.status())
        yp = load_yellow_policy(rs_ov.snapshot())
        self.assertTrue(yp.enabled, yp.status())


if __name__ == "__main__":
    unittest.main()

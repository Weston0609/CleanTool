from __future__ import annotations

import contextlib
import json
import os
import shutil
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

try:
    import jsonschema
except ImportError:  # pragma: no cover - optional test dependency
    jsonschema = None

from cleantool.catalog import YELLOW_RULES
from cleantool.cli import build_parser
from cleantool.models import Rule, Tier
from cleantool.paths import classify, try_normalize
from cleantool.yellowmap import (
    APP_CACHE_RULES,
    OBSERVE_RULES,
    _route_for,
    scan_yellow,
)


def _rule(rule_id: str, pattern: str, match: str = "subtree", tier: Tier = Tier.YELLOW) -> Rule:
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match=match,
        category="test",
        title=rule_id,
        explain="test",
        why="test",
    )


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p32tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("t-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield str(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _scan(rules, **kwargs):
    return scan_yellow(
        rules=rules,
        rules_version="test-v1",
        rules_hash="sha256:" + "a" * 64,
        max_seconds=kwargs.pop("max_seconds", 10.0),
        max_files=kwargs.pop("max_files", 200000),
        **kwargs,
    )


def _item(data, rule_id):
    matches = [item for item in data["items"] if item["rule_id"] == rule_id]
    assert len(matches) == 1, (rule_id, matches)
    return matches[0]


class YellowRouteTests(unittest.TestCase):
    def test_every_shipped_yellow_rule_has_a_route(self) -> None:
        self.assertEqual(len(YELLOW_RULES), 21)
        for rule in YELLOW_RULES:
            route, label, classified = _route_for(rule)
            self.assertTrue(classified, rule.id)
            self.assertIn(route, {"app_cache", "official_system", "package_manager", "observe"})
            self.assertTrue(label)
        app_cache = [r.id for r in YELLOW_RULES if _route_for(r)[0] == "app_cache"]
        self.assertEqual(
            set(app_cache),
            {"YELLOW-CHROME-AI-1", "YELLOW-CHROME-AI-2", "YELLOW-CHROME-AI-3", "YELLOW-VSCODE-CACHEDDATA"},
        )

    def test_unknown_yellow_rule_defaults_to_observe_and_unclassified(self) -> None:
        route, label, classified = _route_for(_rule("YELLOW-FUTURE-RULE", r"C:\nowhere"))
        self.assertEqual(route, "observe")
        self.assertFalse(classified)
        self.assertIn("未分类", label)

    def test_vscode_logs_and_crashpad_are_observe(self) -> None:
        self.assertIn("YELLOW-VSCODE-LOGS", OBSERVE_RULES)
        self.assertIn("YELLOW-VSCODE-CRASHPAD", OBSERVE_RULES)
        self.assertNotIn("YELLOW-VSCODE-LOGS", APP_CACHE_RULES)


class YellowScanTests(unittest.TestCase):
    def test_overlapping_rules_dedupe_totals_and_attribute_authoritative_rule(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            sub = root / "sub"
            sub.mkdir(parents=True)
            (sub / "one.bin").write_bytes(b"x" * 10)
            broad = _rule("YELLOW-BROAD", str(root))
            narrow = _rule("YELLOW-NARROW", str(sub))
            data = _scan([broad, narrow])
            self.assertEqual(data["status"], "complete")
            self.assertTrue(data["totals"]["overlap_deduped"])
            self.assertEqual(data["totals"]["bytes"], 10)
            self.assertEqual(data["totals"]["files"], 1)
            self.assertEqual(_item(data, "YELLOW-BROAD")["file_count"], 0)
            self.assertEqual(_item(data, "YELLOW-NARROW")["file_count"], 1)
            self.assertEqual(_item(data, "YELLOW-NARROW")["size_bytes"], 10)
            self.assertEqual(sum(item["size_bytes"] for item in data["items"]), 10)

    def test_missing_root_is_missing_not_zero_bytes(self) -> None:
        with _temp_dir() as td:
            rule = _rule("YELLOW-MISSING", str(Path(td) / "does-not-exist"))
            data = _scan([rule])
            item = _item(data, "YELLOW-MISSING")
            self.assertFalse(item["exists"])
            self.assertEqual(item["coverage"], "missing")
            self.assertEqual(item["size_bytes"], 0)
            self.assertEqual(data["totals"]["bytes"], 0)
            self.assertFalse(data["deleted_anything"])

    def test_permission_denied_root_is_partial_and_never_zero_filled(self) -> None:
        with _temp_dir() as td:
            rule = _rule("YELLOW-LOCKED", str(Path(td) / "locked"))
            with patch(
                "cleantool.yellowmap.os.stat",
                side_effect=PermissionError(13, "access denied"),
            ):
                data = _scan([rule])
            item = _item(data, "YELLOW-LOCKED")
            self.assertFalse(item["exists"])
            self.assertEqual(item["denied_count"], 1)
            self.assertEqual(item["error_count"], 0)
            self.assertEqual(item["coverage"], "partial")
            self.assertEqual(item["size_bytes"], 0)
            self.assertTrue(any("无法读取" in text for text in item["blockers"]))
            self.assertEqual(data["totals"]["denied"], 1)
            self.assertEqual(data["totals"]["errors"], 0)
            self.assertFalse(data["deleted_anything"])

    def test_red_child_is_not_counted_or_entered(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            secret = root / "secret"
            secret.mkdir(parents=True)
            (secret / "private.bin").write_bytes(b"x" * 999)
            (root / "normal.bin").write_bytes(b"x" * 7)
            yellow = _rule("YELLOW-ROOT", str(root))
            red = _rule("RED-SECRET", str(secret), tier=Tier.RED)
            data = _scan([yellow, red])
            self.assertEqual(data["totals"]["bytes"], 7)
            self.assertEqual(data["totals"]["files"], 1)
            self.assertEqual(_item(data, "YELLOW-ROOT")["size_bytes"], 7)

    def test_red_root_is_blocked_and_not_scanned(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "one.bin").write_bytes(b"x" * 5)
            yellow = _rule("YELLOW-ROOT", str(root))
            red = _rule("RED-ROOT", str(root), tier=Tier.RED)
            data = _scan([yellow, red])
            item = _item(data, "YELLOW-ROOT")
            self.assertEqual(item["coverage"], "blocked")
            self.assertEqual(item["size_bytes"], 0)
            self.assertEqual(data["totals"]["bytes"], 0)

    def test_totals_match_independent_naive_traversal(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            (root / "nested").mkdir(parents=True)
            for index, size in enumerate((3, 5, 7), start=1):
                (root / f"{index}.bin").write_bytes(b"x" * size)
            (root / "nested" / "four.bin").write_bytes(b"x" * 11)
            rule = _rule("YELLOW-ROOT", str(root))
            data = _scan([rule])

            seen: set[str] = set()
            expected_bytes = expected_files = expected_dirs = 0

            def count(path: str, is_dir: bool, size: int) -> None:
                nonlocal expected_bytes, expected_files, expected_dirs
                normalized, _ = try_normalize(path)
                verdict = classify(normalized, [rule], verify_reparse=False)
                if verdict.tier != Tier.YELLOW:
                    return
                key = normalized.replace("/", "\\").lower()
                if key in seen:
                    return
                seen.add(key)
                if is_dir:
                    expected_dirs += 1
                else:
                    expected_files += 1
                    expected_bytes += size

            for dirpath, dirnames, filenames in os.walk(root):
                count(dirpath, True, 0)
                for name in filenames:
                    path = os.path.join(dirpath, name)
                    count(path, False, os.stat(path).st_size)
            self.assertEqual(data["totals"]["bytes"], expected_bytes)
            self.assertEqual(data["totals"]["files"], expected_files)
            self.assertEqual(data["totals"]["dirs"], expected_dirs)

    def test_glob_expansion_skip_is_counted_once_not_once_per_root(self) -> None:
        with _temp_dir() as td:
            base = Path(td)
            (base / "a" / "cache").mkdir(parents=True)
            (base / "b" / "cache").mkdir(parents=True)
            (base / "a" / "cache" / "one.bin").write_bytes(b"x" * 4)
            (base / "b" / "cache" / "two.bin").write_bytes(b"x" * 6)
            (base / "skip").mkdir()
            rule = _rule("YELLOW-GLOB", str(base) + "\\*\\cache", match="glob_subtree")
            real = __import__("cleantool.yellowmap", fromlist=["is_reparse_point"]).is_reparse_point

            def fake(path: str) -> bool:
                if str(path).rstrip("\\").lower().endswith("\\skip"):
                    return True
                return real(path)

            with patch("cleantool.yellowmap.is_reparse_point", side_effect=fake):
                data = _scan([rule])
            self.assertEqual(len([i for i in data["items"] if i["rule_id"] == "YELLOW-GLOB"]), 2)
            self.assertEqual(data["totals"]["reparse_skipped"], 1)
            self.assertEqual(sum(i["reparse_skipped"] for i in data["items"]), 1)
            skipped = [i for i in data["items"] if i["reparse_skipped"]]
            self.assertEqual(len(skipped), 1)
            self.assertTrue(any("glob 展开阶段统计" in b for b in skipped[0]["blockers"]))

    def test_unknown_yellow_rule_in_scan_is_observe_unclassified(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "future"
            root.mkdir()
            rule = _rule("YELLOW-FUTURE-RULE", str(root))
            data = _scan([rule])
            item = _item(data, "YELLOW-FUTURE-RULE")
            self.assertEqual(item["route"], "observe")
            self.assertFalse(item["classified"])
            self.assertIn("未分类", item["route_label"])
            self.assertEqual(data["routes"]["unclassified"], 1)

    def test_limit_keeps_measured_lower_bound(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            for index in range(5):
                (root / f"{index}.bin").write_bytes(b"x" * 3)
            rule = _rule("YELLOW-ROOT", str(root))
            data = _scan([rule], max_files=1)
            self.assertEqual(data["status"], "partial")
            self.assertEqual(data["coverage"], "partial")
            self.assertGreaterEqual(data["totals"]["files"], 1)
            self.assertLessEqual(data["totals"]["files"], 5)

    def test_timeout_is_partial(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "one.bin").write_bytes(b"x" * 3)
            rule = _rule("YELLOW-ROOT", str(root))
            calls = {"n": 0}

            def fake_monotonic() -> float:
                calls["n"] += 1
                return 0.0 if calls["n"] == 1 else 100.0

            with patch("cleantool.yellowmap.time.monotonic", side_effect=fake_monotonic):
                data = _scan([rule], max_seconds=0.001)
            self.assertEqual(data["status"], "timeout")
            self.assertEqual(data["coverage"], "partial")

    def test_items_are_never_deletable(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "one.bin").write_bytes(b"x" * 3)
            rule = _rule("YELLOW-ROOT", str(root))
            data = _scan([rule])
            for item in data["items"]:
                self.assertFalse(item["deletable"])
                self.assertFalse(item["auto_select"])
            self.assertFalse(data["deleted_anything"])

    def test_scan_source_has_no_write_or_process_primitives(self) -> None:
        source = (Path(__file__).resolve().parent.parent / "cleantool" / "yellowmap.py").read_text(
            encoding="utf-8"
        )
        for forbidden in (
            "os.remove(",
            "os.unlink(",
            "os.rename(",
            "os.replace(",
            "os.rmdir(",
            "shutil.rmtree(",
            "subprocess",
            "ctypes",
            "open(",
            "MoveFileEx",
            "DeleteFileW",
            "RemoveDirectoryW",
            "SHFileOperation",
        ):
            self.assertNotIn(forbidden, source)

    @unittest.skipUnless(jsonschema is not None, "jsonschema is not installed")
    def test_output_matches_schema(self) -> None:
        schema_path = (
            Path(__file__).resolve().parent.parent / "schemas" / "p3.yellow_inventory.v1.schema.json"
        )
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "one.bin").write_bytes(b"x" * 3)
            data = _scan([_rule("YELLOW-ROOT", str(root))])
            validator.validate(data)
            self.assertEqual(data["schema"], "cleantool.p3.yellow_inventory.v1")


class YellowExportTests(unittest.TestCase):
    def test_export_redacts_user_paths(self) -> None:
        from cleantool.diagnostics import redact_for_export

        username = os.environ.get("USERNAME", "")
        home = os.environ.get("USERPROFILE", "")
        if not username or not home:
            self.skipTest("no USERNAME/USERPROFILE")
        original = home + "\\AppData\\Local\\example"
        export = redact_for_export({"items": [{"path": original}]}, include_paths=False)
        text = json.dumps(export, ensure_ascii=False)
        self.assertNotIn(username, text)
        self.assertNotIn(home, text)
        self.assertTrue("%USERPROFILE%" in text or "<path>" in text)


class YellowCliTests(unittest.TestCase):
    def test_p32_commands_are_registered(self) -> None:
        parser = build_parser()
        scan_args = parser.parse_args(["p32-scan", "--out", "build/x.json"])
        self.assertEqual(scan_args.command, "p32-scan")
        self.assertEqual(Path(scan_args.out), Path("build/x.json"))
        self.assertFalse(scan_args.include_paths)
        list_args = parser.parse_args(["p32-list", "--in", "build/x.json", "--route", "observe"])
        self.assertEqual(list_args.command, "p32-list")
        self.assertEqual(Path(list_args.input), Path("build/x.json"))
        self.assertEqual(list_args.route, "observe")


if __name__ == "__main__":
    unittest.main()

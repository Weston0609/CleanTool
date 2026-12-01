from __future__ import annotations

import contextlib
import json
import shutil
import threading
import unittest
import uuid
from pathlib import Path

from cleantool.catalog import GREEN_RULES, RED_RULES, YELLOW_RULES
from cleantool.indexer import ScanOptions, rules_fingerprint
from cleantool.models import Rule, Tier
from cleantool.rules_store import RuleLoadError, RuleLoader, load_default_package
from cleantool.service import RuleService, ScanCoordinator

ROOT = Path(__file__).resolve().parent.parent
RULES_DIR = ROOT / "rules"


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
def _package_copy():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    target = base / ("rules-" + uuid.uuid4().hex[:10])
    shutil.copytree(RULES_DIR, target)
    try:
        yield target
    finally:
        shutil.rmtree(target, ignore_errors=True)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _dump(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


class RulePackageTests(unittest.TestCase):
    def test_default_package_loads_and_matches_catalog(self) -> None:
        package = load_default_package(required=True)
        self.assertIsNotNone(package)
        self.assertEqual(package.counts, {"red": 66, "yellow": 21, "green": 97, "operations": 6})
        self.assertEqual(len(package.rules), 184)
        self.assertTrue(package.rules_hash.startswith("sha256:"))
        self.assertTrue(package.source)
        # The exported package must hash exactly like the built-in catalog.
        self.assertEqual(
            package.rules_hash,
            rules_fingerprint(RED_RULES + YELLOW_RULES + GREEN_RULES),
        )

    def test_missing_red_anchor_is_rejected(self) -> None:
        with _package_copy() as target:
            red = _load(target / "red.json")
            red["rules"] = [rule for rule in red["rules"] if rule["id"] != "RED-SYSTEM32"]
            _dump(target / "red.json", red)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("missing red anchor", str(caught.exception))

    def test_changed_red_anchor_is_rejected(self) -> None:
        with _package_copy() as target:
            red = _load(target / "red.json")
            for rule in red["rules"]:
                if rule["id"] == "RED-SYSTEM32":
                    rule["pattern"] = "C:/Windows/System32-not"
                    break
            _dump(target / "red.json", red)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("red anchor RED-SYSTEM32", str(caught.exception))

    def test_changed_green_anchor_is_rejected(self) -> None:
        with _package_copy() as target:
            green = _load(target / "green.json")
            green["rules"][0]["pattern"] = str(Path(green["rules"][0]["pattern"]).with_name("changed"))
            _dump(target / "green.json", green)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("green anchor", str(caught.exception))

    def test_missing_green_anchor_is_rejected(self) -> None:
        with _package_copy() as target:
            green = _load(target / "green.json")
            green["rules"] = [rule for rule in green["rules"] if rule["id"] != "GREEN-USER-TEMP"]
            _dump(target / "green.json", green)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("missing green anchor", str(caught.exception))

    def test_missing_yellow_anchor_is_rejected(self) -> None:
        with _package_copy() as target:
            yellow = _load(target / "yellow.json")
            yellow["rules"] = [rule for rule in yellow["rules"] if rule["id"] != "YELLOW-NPM-CACHE"]
            _dump(target / "yellow.json", yellow)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("missing yellow anchor", str(caught.exception))

    def test_new_green_rule_outside_safe_roots_is_rejected(self) -> None:
        with _package_copy() as target:
            green = _load(target / "green.json")
            extra = dict(green["rules"][0])
            extra["id"] = "GREEN-OUTSIDE-SAFE-ROOT"
            extra["pattern"] = "C:/"
            extra["match"] = "subtree"
            green["rules"].append(extra)
            _dump(target / "green.json", green)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("outside every built-in safe root", str(caught.exception))

    def test_red_anchor_excludes_tampering_is_rejected(self) -> None:
        with _package_copy() as target:
            red = _load(target / "red.json")
            for rule in red["rules"]:
                if rule["id"] == "RED-SYSTEM32":
                    rule["excludes"] = [r"%SystemRoot%\System32"]
                    break
            _dump(target / "red.json", red)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("excludes changed", str(caught.exception))

    def test_yellow_anchor_excludes_tampering_is_rejected(self) -> None:
        with _package_copy() as target:
            yellow = _load(target / "yellow.json")
            yellow["rules"][0]["excludes"] = [r"C:\**"]
            _dump(target / "yellow.json", yellow)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("excludes changed", str(caught.exception))

    def test_green_wildcard_sibling_escape_is_rejected(self) -> None:
        with _package_copy() as target:
            green = _load(target / "green.json")
            extra = dict(green["rules"][0])
            extra["id"] = "GREEN-SIBLING-ESCAPE"
            extra["pattern"] = r"%LOCALAPPDATA%\Temp**"
            extra["match"] = "glob_subtree"
            green["rules"].append(extra)
            _dump(target / "green.json", green)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("outside every built-in safe root", str(caught.exception))

    def test_builtin_operation_command_tampering_is_rejected(self) -> None:
        with _package_copy() as target:
            ops = _load(target / "operations.json")
            ops["operations"][0]["command"] = "cmd.exe /c whoami"
            _dump(target / "operations.json", ops)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("operation command changed", str(caught.exception))

    def test_hash_mismatch_is_rejected(self) -> None:
        with _package_copy() as target:
            manifest = _load(target / "manifest.json")
            manifest["rules_hash"] = "sha256:" + "0" * 64
            _dump(target / "manifest.json", manifest)
            with self.assertRaises(RuleLoadError) as caught:
                RuleLoader(target / "manifest.json").load()
            self.assertIn("manifest.rules_hash: mismatch", str(caught.exception))

    def test_invalid_manifest_reload_keeps_last_known_good(self) -> None:
        with _package_copy() as target:
            service = RuleService()
            before = service.snapshot()
            manifest = _load(target / "manifest.json")
            manifest["rules_hash"] = "sha256:" + "0" * 64
            _dump(target / "manifest.json", manifest)
            with self.assertRaises(RuleLoadError):
                service.reload_from_manifest(str(target / "manifest.json"))
            self.assertIs(service.snapshot(), before)


class CoordinatorRuleMetadataTests(unittest.TestCase):
    def test_scan_report_uses_active_snapshot_version_and_hash(self) -> None:
        base = Path(__file__).resolve().parent / "_p1tmp"
        base.mkdir(mode=0o777, exist_ok=True)
        td = base / ("scan-" + uuid.uuid4().hex[:10])
        td.mkdir()
        try:
            root = td / "cache"
            root.mkdir()
            rule = _green("ONE", root)
            service = RuleService([rule], [rule], "v-snapshot")
            coordinator = ScanCoordinator(service)
            started = coordinator.start_candidate_scan(
                ScanOptions(index_path=str(td / "real.sqlite"), max_seconds=10)
            )
            self.assertEqual(started.status, "started")
            report = coordinator.wait(15)
            self.assertIsNotNone(report)
            self.assertEqual(report.rules_version, "v-snapshot")
            self.assertEqual(report.rules_hash, service.snapshot().hash)
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_manifest_reload_replaces_snapshot_and_invalid_keeps_lkg(self) -> None:
        with _package_copy() as target:
            service = RuleService()
            before = service.snapshot()
            coordinator = ScanCoordinator(service)

            manifest = _load(target / "manifest.json")
            manifest["version"] = "p1.1-test-2"
            _dump(target / "manifest.json", manifest)
            good = coordinator.reload_rules_from_manifest(str(target / "manifest.json"))
            self.assertEqual(good.status, "reloaded")
            self.assertEqual(good.active_version, "p1.1-test-2")
            active = service.snapshot()
            self.assertEqual(active.version, "p1.1-test-2")
            self.assertNotEqual(active.version, before.version)

            manifest["rules_hash"] = "sha256:" + "0" * 64
            _dump(target / "manifest.json", manifest)
            bad = coordinator.reload_rules_from_manifest(str(target / "manifest.json"))
            self.assertEqual(bad.status, "rejected")
            self.assertEqual(bad.code, "INVALID_RULES")
            self.assertEqual(bad.active_version, "p1.1-test-2")
            self.assertIs(service.snapshot(), active)

    def test_manifest_reload_is_rejected_while_scanning(self) -> None:
        base = Path(__file__).resolve().parent / "_p1tmp"
        base.mkdir(mode=0o777, exist_ok=True)
        td = base / ("reload-" + uuid.uuid4().hex[:10])
        td.mkdir()
        try:
            root = td / "cache"
            root.mkdir()
            rule = _green("ONE", root)
            service = RuleService([rule], [rule], "v-before")
            coordinator = ScanCoordinator(service)
            # A real scan against an empty tree is too fast to race reliably;
            # this test only needs the single-slot state, not a full scan.
            from unittest.mock import patch

            entered = threading.Event()
            release = threading.Event()

            def fake_scan(**kwargs):
                entered.set()
                release.wait(5)
                return "FAKE"

            try:
                with patch("cleantool.service.scan_candidates", side_effect=fake_scan):
                    self.assertEqual(coordinator.start_candidate_scan().status, "started")
                    self.assertTrue(entered.wait(5))
                    result = coordinator.reload_rules_from_manifest(str(RULES_DIR / "manifest.json"))
                    self.assertEqual(result.status, "rejected")
                    self.assertEqual(result.code, "SCAN_IN_PROGRESS")
                    self.assertEqual(result.active_version, "v-before")
                    release.set()
                    coordinator.wait(5)
            finally:
                release.set()
        finally:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

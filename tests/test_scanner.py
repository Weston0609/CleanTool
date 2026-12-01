from __future__ import annotations

import os
import unittest
from pathlib import Path

from cleantool.models import Rule, Tier
from cleantool.paths import is_reparse_point
from cleantool.scanner import scan

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "scan"


def _green(rule_id: str, pattern: str, match: str = "subtree") -> Rule:
    return Rule(
        id=rule_id,
        tier=Tier.GREEN,
        pattern=pattern,
        match=match,
        category="test",
        title=rule_id,
        explain="test",
        why="test",
        auto_select=True,
        deletable=True,
        p0_actionable=True,
    )


class ScannerTests(unittest.TestCase):
    def test_subtree_counts_and_never_deletes(self) -> None:
        root = FIXTURES / "subtree"
        rule = _green("T-SUB", str(root))
        report = scan(rules=[rule], max_seconds=5, max_files_per_category=100)
        self.assertEqual(len(report.categories), 1)
        category = report.categories[0]
        self.assertEqual(category.files, 2)
        self.assertEqual(category.bytes, 15)
        self.assertFalse(report.deleted_anything)
        self.assertTrue((root / "a.txt").exists())
        self.assertTrue((root / "sub" / "b.txt").exists())

    def test_glob_filters_files(self) -> None:
        root = FIXTURES / "explorer"
        rule = _green("T-GLOB", str(root / "thumbcache_*.db"), "glob")
        report = scan(rules=[rule], max_seconds=5, max_files_per_category=100)
        category = report.categories[0]
        self.assertEqual(category.files, 1)
        self.assertEqual(category.bytes, 10)

    def test_glob_subtree_expands_profiles(self) -> None:
        base = FIXTURES / "profiles" / "User Data"
        rule = _green("T-PROFILE", str(base / "*" / "Cache"), "glob_subtree")
        report = scan(rules=[rule], max_seconds=5, max_files_per_category=100)
        category = report.categories[0]
        self.assertEqual(category.files, 2)
        self.assertEqual(category.bytes, 8)

    def test_exact_file(self) -> None:
        target = FIXTURES / "exact" / "MEMORY.DMP"
        rule = _green("T-EXACT", str(target), "exact")
        report = scan(rules=[rule], max_seconds=5, max_files_per_category=100)
        category = report.categories[0]
        self.assertEqual(category.files, 1)
        self.assertEqual(category.bytes, 7)

    def test_no_deletion_primitives_in_package(self) -> None:
        # P1.4b allows exactly one deletion primitive, in exactly one module:
        # cleantool/purge.py.  Every other module (P0 scanner included) must
        # stay free of deletion calls.
        forbidden = (
            "os.remove(",
            "os.unlink(",
            "shutil.rmtree(",
            "send2trash",
            "SHFileOperation",
            "DeleteFileW",
            "RemoveDirectoryW",
        )
        allowed = {"purge.py": frozenset({"os.remove("})}
        package = Path(__file__).resolve().parent.parent / "cleantool"
        for path in package.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            permitted = allowed.get(path.name, frozenset())
            for token in forbidden:
                if token in permitted:
                    continue
                self.assertNotIn(
                    token,
                    text,
                    f"only cleantool/purge.py may delete: {path} contains {token}",
                )

    def test_purge_module_is_the_only_deletion_owner(self) -> None:
        package = Path(__file__).resolve().parent.parent / "cleantool"
        purge_text = (package / "purge.py").read_text(encoding="utf-8")
        self.assertEqual(purge_text.count("os.remove("), 1)
        for token in ("os.unlink(", "shutil.rmtree(", "send2trash", "SHFileOperation"):
            self.assertNotIn(token, purge_text)
        owners = [
            path.name
            for path in package.glob("*.py")
            if "os.remove(" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(owners, ["purge.py"])

    def test_purge_api_never_accepts_a_path(self) -> None:
        import inspect

        from cleantool.purge import PurgeService

        signature = inspect.signature(PurgeService.purge_entry)
        self.assertEqual(list(signature.parameters), ["self", "entry_id", "apply"])

    def test_reparse_root_is_skipped(self) -> None:
        # C:\Users\All Users is a standard junction on Windows.  Scanning it
        # must not traverse into ProgramData or count its contents.
        root = r"C:\Users\All Users"
        if not os.path.isdir(root) or not is_reparse_point(root):
            self.skipTest("standard junction C:\\Users\\All Users not present")
        rule = _green("T-LINK", root)
        report = scan(rules=[rule], max_seconds=5, max_files_per_category=100)
        category = report.categories[0]
        self.assertEqual(category.files, 0)
        self.assertGreaterEqual(category.reparse_skipped, 1)


if __name__ == "__main__":
    unittest.main()

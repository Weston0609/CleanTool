from __future__ import annotations

import contextlib
import os
import shutil
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from cleantool.index import ScanIndex
from cleantool.indexer import ScanOptions, scan_candidates
from cleantool.models import Rule, Tier


def _rule(
    rule_id: str,
    tier: Tier,
    pattern: str,
    match: str = "subtree",
    excludes: tuple[str, ...] = (),
) -> Rule:
    green = tier == Tier.GREEN
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match=match,
        category="test",
        title=rule_id,
        explain="test",
        why="test",
        auto_select=green,
        deletable=green,
        p0_actionable=green,
        excludes=excludes,
    )


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("t-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield str(path)
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _scan(root: Path, rules: list[Rule], green: list[Rule], **options):
    index_path = root.parent / (root.name + "-index.sqlite")
    report = scan_candidates(
        rules=rules,
        green_rules=green,
        options=ScanOptions(index_path=str(index_path), max_seconds=10, **options),
    )
    return report, index_path


class IndexerTests(unittest.TestCase):
    def test_candidate_unknown_and_never_deletes(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "keep.tmp").write_bytes(b"x" * 10)
            (root / "random.bin").write_bytes(b"y" * 3)
            (root / "unknown").mkdir()
            (root / "unknown" / "secret.txt").write_bytes(b"z" * 5)
            rule = _rule(
                "T-CACHE",
                Tier.GREEN,
                str(root),
                excludes=(str(root / "random.bin"), str(root / "unknown")),
            )

            report, index_path = _scan(root, [rule], [rule])

            self.assertEqual(report.status, "complete")
            self.assertFalse(report.deleted_anything)
            self.assertTrue((root / "keep.tmp").exists())
            with ScanIndex(index_path) as index:
                page = index.page(files_only=True, limit=100)
                by_name = {Path(item["path"]).name: item for item in page["items"]}
                self.assertEqual(by_name["keep.tmp"]["status"], "candidate")
                self.assertFalse(by_name["keep.tmp"]["deletable"])
                self.assertEqual(by_name["random.bin"]["status"], "unknown")
                self.assertFalse(by_name["random.bin"]["deletable"])
                self.assertNotIn("secret.txt", by_name)
                dirs = index.page(files_only=False, limit=100)["items"]
                unknown_dir = next(item for item in dirs if item["path"] == str(root / "unknown"))
                self.assertTrue(unknown_dir["is_dir"])
                self.assertEqual(unknown_dir["status"], "unknown")

    def test_exact_file_is_indexed_once(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            target = root / "MEMORY.DMP"
            target.write_bytes(b"d" * 7)
            (root / "other.bin").write_bytes(b"o" * 2)
            rule = _rule("T-EXACT", Tier.GREEN, str(target), "exact")

            report, index_path = _scan(root, [rule], [rule])

            self.assertEqual(report.status, "complete")
            with ScanIndex(index_path) as index:
                page = index.page(files_only=True, limit=10)
                self.assertEqual(page["total"], 1)
                self.assertEqual(page["items"][0]["path"], str(target))
                self.assertEqual(page["items"][0]["size"], 7)
                self.assertEqual(page["items"][0]["status"], "candidate")

    def test_glob_and_glob_subtree(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "thumbcache_1.db").write_bytes(b"a" * 4)
            (root / "thumbcache_2.db").write_bytes(b"b" * 6)
            (root / "keep.txt").write_bytes(b"c" * 8)
            glob_rule = _rule("T-GLOB", Tier.GREEN, str(root / "thumbcache_*.db"), "glob")

            report, index_path = _scan(root, [glob_rule], [glob_rule])
            self.assertEqual(report.status, "complete")
            with ScanIndex(index_path) as index:
                self.assertEqual(index.page(files_only=True, limit=10)["total"], 2)

        with _temp_dir() as td:
            base = Path(td) / "User Data"
            cache = base / "Default" / "Cache"
            cache.mkdir(parents=True)
            (cache / "data_1").write_bytes(b"d" * 9)
            rule = _rule("T-PROFILE", Tier.GREEN, str(base / "*" / "Cache"), "glob_subtree")

            report, index_path = _scan(base, [rule], [rule])
            self.assertEqual(report.status, "complete")
            with ScanIndex(index_path) as index:
                page = index.page(files_only=True, limit=10)
                self.assertEqual(page["total"], 1)
                self.assertEqual(page["items"][0]["size"], 9)

    def test_red_and_yellow_beat_green(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "ok.tmp").write_bytes(b"a" * 1)
            red_dir = root / "red"
            red_dir.mkdir()
            (red_dir / "secret.bin").write_bytes(b"b" * 2)
            yellow_dir = root / "yellow"
            yellow_dir.mkdir()
            (yellow_dir / "note.txt").write_bytes(b"c" * 3)
            danger = root / "danger.txt"
            danger.write_bytes(b"d" * 4)

            green = _rule("T-CACHE", Tier.GREEN, str(root))
            red = _rule("T-RED-DIR", Tier.RED, str(red_dir))
            yellow = _rule("T-YELLOW-DIR", Tier.YELLOW, str(yellow_dir))
            red_file = _rule("T-RED-FILE", Tier.RED, str(danger), "exact")

            report, index_path = _scan(root, [green, red, yellow, red_file], [green])

            self.assertEqual(report.status, "complete")
            with ScanIndex(index_path) as index:
                rows = {item["path"]: item for item in index.page(files_only=False, limit=100)["items"]}
                self.assertEqual(rows[str(red_dir)]["status"], "protected_red")
                self.assertEqual(rows[str(yellow_dir)]["status"], "protected_yellow")
                self.assertEqual(rows[str(danger)]["status"], "protected_red")
                self.assertNotIn(str(red_dir / "secret.bin"), rows)
                self.assertNotIn(str(yellow_dir / "note.txt"), rows)
                for row in rows.values():
                    self.assertFalse(row["deletable"])
                    self.assertFalse(row["auto_select"])

    def test_denied_directory_is_visible_and_incomplete(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            denied = root / "denied"
            denied.mkdir()
            (denied / "hidden.bin").write_bytes(b"x")
            (root / "ok.tmp").write_bytes(b"y")
            rule = _rule("T-CACHE", Tier.GREEN, str(root))
            real_scandir = os.scandir
            denied_key = os.path.normcase(str(denied))

            def fake_scandir(path):
                if os.path.normcase(str(path)) == denied_key:
                    raise PermissionError("denied by test")
                return real_scandir(path)

            with patch("cleantool.indexer.os.scandir", side_effect=fake_scandir):
                report, index_path = _scan(root, [rule], [rule])

            self.assertEqual(report.status, "complete")
            self.assertEqual(report.coverage, "partial")
            self.assertFalse(report.complete)
            self.assertFalse(report.index_complete)
            self.assertFalse(report.deleted_anything)
            with ScanIndex(index_path) as index:
                rows = {item["path"]: item for item in index.page(files_only=False, limit=100)["items"]}
                self.assertEqual(rows[str(denied)]["status"], "skipped_denied")
                self.assertTrue(rows[str(denied)]["is_dir"])
                self.assertNotIn(str(denied / "hidden.bin"), rows)
                self.assertGreaterEqual(report.totals["denied_dirs"], 1)
                category = report.categories[0]
                self.assertFalse(category.complete)

    def test_reparse_root_is_not_followed(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "secret.bin").write_bytes(b"x")
            rule = _rule("T-CACHE", Tier.GREEN, str(root))

            with patch("cleantool.indexer.is_reparse_point", return_value=True), patch(
                "cleantool.indexer.traverses_reparse", return_value=False
            ):
                report, index_path = _scan(root, [rule], [rule])

            self.assertEqual(report.status, "partial")
            self.assertFalse(report.deleted_anything)
            with ScanIndex(index_path) as index:
                rows = index.page(files_only=False, limit=10)["items"]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["status"], "skipped_reparse")
                self.assertTrue(rows[0]["is_reparse"])
                self.assertFalse((root / "secret.bin").stat().st_size == 0)

    def test_cancel_and_max_files_are_partial(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            for i in range(4):
                (root / f"f{i}.tmp").write_bytes(b"x" * (i + 1))
            rule = _rule("T-CACHE", Tier.GREEN, str(root))
            cancel = threading.Event()
            cancel.set()
            index_path = Path(td) / "cancel.sqlite"
            report = scan_candidates(
                rules=[rule],
                green_rules=[rule],
                options=ScanOptions(index_path=str(index_path)),
                cancel_event=cancel,
            )
            self.assertEqual(report.status, "cancelled")
            self.assertFalse(report.deleted_anything)
            self.assertEqual(report.index_file_rows, 0)

        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            for i in range(4):
                (root / f"f{i}.tmp").write_bytes(b"x" * 10)
            rule = _rule("T-CACHE", Tier.GREEN, str(root))
            report, index_path = _scan(root, [rule], [rule], max_files=1)
            self.assertEqual(report.status, "partial")
            self.assertTrue(report.truncated)
            self.assertFalse(report.index_complete)
            with ScanIndex(index_path) as index:
                self.assertEqual(index.page(files_only=True, limit=10)["total"], 1)

    def test_by_tier_schema_has_dirs_for_every_tier(self) -> None:
        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "a.tmp").write_bytes(b"x")
            rule = _rule("T-CACHE", Tier.GREEN, str(root))
            report, _ = _scan(root, [rule], [rule])
            for tier in ("red", "yellow", "green", "unknown"):
                self.assertIn("dirs", report.by_tier[tier])
                self.assertIn("files", report.by_tier[tier])
                self.assertIn("bytes", report.by_tier[tier])

    def test_colocated_flat_glob_rules_both_scanned(self) -> None:
        with _temp_dir() as td:
            explorer = Path(td) / "Explorer"
            explorer.mkdir()
            (explorer / "thumbcache_32.db").write_bytes(b"a" * 16)
            (explorer / "iconcache_32.db").write_bytes(b"b" * 24)
            r_thumb = _rule("T-THUMB", Tier.GREEN, str(explorer / "thumbcache_*.db"), match="glob")
            r_icon = _rule("T-ICON", Tier.GREEN, str(explorer / "iconcache_*.db"), match="glob")
            report, index_path = _scan(explorer, [r_thumb, r_icon], [r_thumb, r_icon])
            self.assertEqual(report.status, "complete")
            with ScanIndex(index_path) as index:
                rows = index.page(files_only=True, limit=20)["items"]
            names = {Path(row["path"]).name for row in rows}
            self.assertEqual(names, {"thumbcache_32.db", "iconcache_32.db"})


if __name__ == "__main__":
    unittest.main()

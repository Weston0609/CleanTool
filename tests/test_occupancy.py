from __future__ import annotations

import contextlib
import os
import shutil
import stat
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cleantool.occupancy import OccupancyIndex, OccupancyOptions, scan_occupancy
from cleantool.paths import FILE_ATTRIBUTE_REPARSE_POINT
from cleantool.service import RuleService


class _FakeScandir:
    def __init__(self, entries):
        self._entries = list(entries)

    def __enter__(self):
        return self

    def __iter__(self):
        return iter(self._entries)

    def __exit__(self, *exc):
        return False


class _FakeEntry:
    def __init__(self, name, parent, *, mode=0, size=0, attrs=0, stat_error=None):
        self.name = name
        self.path = os.path.join(parent, name)
        self._mode = mode
        self._size = size
        self._attrs = attrs
        self._stat_error = stat_error

    def stat(self, follow_symlinks=False):
        if self._stat_error is not None:
            raise self._stat_error
        return SimpleNamespace(
            st_mode=self._mode,
            st_size=self._size,
            st_mtime_ns=123456789,
            st_file_attributes=self._attrs,
        )


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("occ-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _snapshot():
    return RuleService().snapshot()


def _scan(root: Path, **options):
    snap = _snapshot()
    return scan_occupancy(
        scan_id="occ-" + uuid.uuid4().hex[:8],
        rules=snap.rules,
        rules_version=snap.version,
        rules_hash=snap.hash,
        options=OccupancyOptions(root=str(root), max_seconds=30, **options),
    )


class OccupancyTests(unittest.TestCase):
    def test_ancestor_chain_for_nested_denied_file_denied_and_reparse(self) -> None:
        with _temp_dir() as td:
            root = td / "root"
            root.mkdir()
            (root / "ok.bin").write_bytes(b"o" * 10)

            nested = root / "nested"
            leaf = nested / "leaf"
            denied = leaf / "denied"
            denied.mkdir(parents=True)

            filedenied = root / "filedenied"
            filedenied.mkdir()
            (filedenied / "blocked.bin").write_bytes(b"b" * 20)

            reparse_parent = root / "reparse_parent"
            reparse_parent.mkdir()

            real_scandir = os.scandir

            def fake_scandir(path):
                key = os.path.normcase(os.path.abspath(path))
                if key == os.path.normcase(os.path.abspath(denied)):
                    raise PermissionError("denied by test")
                if key == os.path.normcase(os.path.abspath(filedenied)):
                    return _FakeScandir(
                        [_FakeEntry("blocked.bin", str(filedenied),
                                    mode=stat.S_IFREG, size=20,
                                    stat_error=PermissionError("metadata denied"))]
                    )
                if key == os.path.normcase(os.path.abspath(reparse_parent)):
                    return _FakeScandir(
                        [_FakeEntry("link", str(reparse_parent),
                                    mode=stat.S_IFDIR,
                                    attrs=FILE_ATTRIBUTE_REPARSE_POINT | 0x10)]
                    )
                return real_scandir(path)

            with patch("cleantool.occupancy.os.scandir", side_effect=fake_scandir):
                report = _scan(root, index_dir=str(root / "_idx"))

            self.assertEqual(report.status, "complete")
            self.assertEqual(report.coverage, "partial")
            self.assertFalse(report.index_complete)
            self.assertFalse(report.deleted_anything)
            self.assertFalse(report.complete)
            self.assertEqual(report.totals["denied_dirs"], 1)
            self.assertEqual(report.totals["denied_files"], 1)
            # Permission failures are denied, not tool errors.
            self.assertEqual(report.totals["errors"], 0)

            with OccupancyIndex(report.index_path) as index:
                denied_row = index.get(str(denied))
                self.assertIsNotNone(denied_row)
                self.assertTrue(denied_row["denied_self"])
                self.assertFalse(denied_row["denied_descendants"])
                self.assertFalse(denied_row["complete"])

                # The whole chain from the failure point up to the scan root is
                # degraded, and the denied directory is counted once at each level.
                for path in (leaf, nested, root):
                    row = index.get(str(path))
                    self.assertIsNotNone(row, path)
                    self.assertFalse(row["complete"], path)
                    self.assertTrue(row["denied_descendants"], path)
                    self.assertEqual(row["denied_dirs"], 1, path)

                file_parent = index.get(str(filedenied))
                self.assertTrue(file_parent["denied_descendants"])
                self.assertEqual(file_parent["denied_files"], 1)
                self.assertFalse(file_parent["complete"])

                reparse_row = index.get(str(reparse_parent))
                self.assertTrue(reparse_row["reparse_descendants"])
                self.assertEqual(reparse_row["reparse_dirs"], 1)
                self.assertFalse(reparse_row["complete"])

                root_row = index.get(str(root))
                self.assertTrue(root_row["reparse_descendants"])
                self.assertTrue(root_row["denied_descendants"])
                self.assertFalse(root_row["complete"])
                self.assertEqual(root_row["denied_files"], 1)
                self.assertEqual(root_row["reparse_dirs"], 1)

                # Directory tree is single-level and marks the parent as ">= size".
                tree = index.tree(str(nested), 10)
                self.assertEqual(tree["total"], 1)
                self.assertEqual(tree["items"][0]["path"], str(leaf))
                self.assertFalse(tree["items"][0]["complete"])

                # Reparse children are never descended into and never appear in Top.
                top_paths = {item["path"] for item in index.top(50)}
                self.assertNotIn(str(reparse_parent / "link"), top_paths)
                self.assertTrue(all(item["deletable"] is False for item in index.top(50)))

    def test_tool_index_is_not_counted_as_user_occupancy(self) -> None:
        with _temp_dir() as td:
            root = td / "root"
            root.mkdir()
            (root / "z.bin").write_bytes(b"z" * 3000)
            (root / "a").mkdir()
            (root / "a" / "x.bin").write_bytes(b"x" * 1000)

            report = _scan(root, index_dir=str(root / "_idx"))

            self.assertEqual(report.status, "complete")
            self.assertEqual(report.coverage, "complete")
            self.assertTrue(report.complete)
            self.assertEqual(report.totals["bytes"], 4000)
            self.assertEqual(report.totals["files"], 2)
            top_paths = [item.path for item in report.top_files]
            self.assertFalse(any("_idx" in p or p.endswith(".sqlite") for p in top_paths))
            self.assertTrue(all(item.deletable is False for item in report.top_files))
            with OccupancyIndex(report.index_path) as index:
                self.assertIsNone(index.get(str(root / "_idx")))
                self.assertEqual(index.top(50)[0]["path"], str(root / "z.bin"))

    def test_top_is_bounded_and_sorted(self) -> None:
        with _temp_dir() as td:
            root = td / "root"
            root.mkdir()
            for i in range(6):
                (root / f"f{i}.bin").write_bytes(b"x" * (i + 1))
            report = _scan(root, index_dir=str(td / "_idx"), top_limit=3)
            self.assertEqual(len(report.top_files), 3)
            self.assertEqual([item.size for item in report.top_files], [6, 5, 4])
            with OccupancyIndex(report.index_path) as index:
                self.assertEqual(len(index.top(50)), 3)
                self.assertEqual(index.summary_meta()["top_rows"], 3)

    def test_max_files_stops_inside_one_large_directory(self) -> None:
        with _temp_dir() as td:
            root = td / "root"
            root.mkdir()
            for i in range(8):
                (root / f"f{i}.bin").write_bytes(b"x" * (i + 1))
            index_dir = td / "idx"
            report = _scan(
                root,
                index_dir=str(index_dir),
                max_files=3,
            )
            self.assertEqual(report.status, "partial")
            self.assertEqual(report.coverage, "partial")
            self.assertFalse(report.complete)
            self.assertFalse(report.index_complete)
            self.assertEqual(report.totals["files"], 3)
            self.assertTrue(report.truncated)
            self.assertFalse(any(index_dir.glob("*.sqlite")))

    def test_cancelled_scan_does_not_publish_index(self) -> None:
        with _temp_dir() as td:
            root = td / "root"
            root.mkdir()
            for i in range(20):
                (root / f"f{i}.bin").write_bytes(b"x" * 10)
            index_dir = td / "idx"

            class Cancel:
                def __init__(self):
                    self.calls = 0

                def is_set(self):
                    self.calls += 1
                    return self.calls > 0

            # A pre-set cancellation stops before walking; no index is published.
            snap = _snapshot()
            cancel = Cancel()
            report = scan_occupancy(
                scan_id="cancel-" + uuid.uuid4().hex[:8],
                rules=snap.rules,
                rules_version=snap.version,
                rules_hash=snap.hash,
                options=OccupancyOptions(root=str(root), max_seconds=30,
                                         index_dir=str(index_dir)),
                cancel_event=cancel,
            )
            self.assertEqual(report.status, "cancelled")
            self.assertFalse(report.index_complete)
            self.assertFalse(report.complete)
            self.assertFalse(report.deleted_anything)
            self.assertFalse(any(index_dir.glob("*.sqlite")))


if __name__ == "__main__":
    unittest.main()

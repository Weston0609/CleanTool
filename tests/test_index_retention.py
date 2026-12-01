from __future__ import annotations

import contextlib
import os
import shutil
import unittest
import uuid
from pathlib import Path

from cleantool.index import prune_index_dir


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("prune-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _touch(path: Path, mtime: float) -> None:
    path.write_bytes(b"x")
    os.utime(path, (mtime, mtime))


class IndexRetentionTests(unittest.TestCase):
    def test_keeps_newest_per_kind_and_protects_current(self) -> None:
        with _temp_dir() as td:
            for i in range(5):
                _touch(td / f"scan{i}.sqlite", 1000 + i)
                _touch(td / f"scan{i}.occupancy.sqlite", 1000 + i)
            # Non-matching names and staging files must never be candidates.
            _touch(td / "notes.txt", 1)
            _touch(td / "scan0.sqlite.staging-abc", 1)
            (td / "subdir.sqlite").mkdir()

            result = prune_index_dir(td, keep=2, protect={"scan0"})

            self.assertEqual(result["keep"], 2)
            self.assertEqual(len(result["errors"]), 0)
            # scan0 is protected, so it is not in the candidate groups at all.
            regular = sorted(
                p.name
                for p in td.glob("scan*.sqlite")
                if not p.name.endswith(".occupancy.sqlite")
            )
            self.assertEqual(regular, ["scan0.sqlite", "scan3.sqlite", "scan4.sqlite"])
            self.assertEqual(
                sorted(p.name for p in td.glob("scan*.occupancy.sqlite")),
                [
                    "scan0.occupancy.sqlite",
                    "scan3.occupancy.sqlite",
                    "scan4.occupancy.sqlite",
                ],
            )
            self.assertTrue((td / "notes.txt").exists())
            self.assertTrue((td / "scan0.sqlite.staging-abc").exists())
            self.assertTrue((td / "subdir.sqlite").exists())

    def test_dry_run_removes_nothing(self) -> None:
        with _temp_dir() as td:
            for i in range(4):
                _touch(td / f"scan{i}.sqlite", 1000 + i)
            before = sorted(p.name for p in td.iterdir())
            result = prune_index_dir(td, keep=1, dry_run=True)
            self.assertEqual(len(result["errors"]), 0)
            self.assertEqual(len(result["removed"]), 3)
            self.assertEqual(sorted(p.name for p in td.iterdir()), before)

    def test_missing_directory_is_reported_not_created(self) -> None:
        with _temp_dir() as td:
            missing = td / "no-such-dir"
            result = prune_index_dir(missing, keep=3)
            self.assertFalse(missing.exists())
            self.assertEqual(len(result["errors"]), 1)
            self.assertIn("not found", result["errors"][0])

    def test_keep_zero_is_rejected(self) -> None:
        with _temp_dir() as td:
            with self.assertRaises(ValueError):
                prune_index_dir(td, keep=0)

    def test_symlink_is_never_followed(self) -> None:
        with _temp_dir() as td:
            outside = td / "outside"
            outside.mkdir()
            target = outside / "victim.sqlite"
            _touch(target, 1)
            link = td / "scan-link.sqlite"
            try:
                os.symlink(target, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation is not permitted")
            result = prune_index_dir(td, keep=1)
            self.assertEqual(result["removed"], [])
            self.assertTrue(target.exists())
            self.assertTrue(link.exists())


if __name__ == "__main__":
    unittest.main()

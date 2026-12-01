from __future__ import annotations

import contextlib
import json
import shutil
import unittest
import uuid
from pathlib import Path

try:
    import jsonschema
except ImportError:  # pragma: no cover - optional test dependency
    jsonschema = None

from cleantool.indexer import ScanOptions, scan_candidates
from cleantool.models import Rule, Tier
from cleantool.occupancy import OccupancyOptions, scan_occupancy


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


@unittest.skipUnless(jsonschema is not None, "jsonschema is not installed")
class SchemaTests(unittest.TestCase):
    def test_scan_v2_output_matches_schema(self) -> None:
        schema_path = Path(__file__).resolve().parent.parent / "schemas" / "scan.v2.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)

        with _temp_dir() as td:
            root = Path(td) / "cache"
            root.mkdir()
            (root / "one.tmp").write_bytes(b"x" * 11)
            rule = Rule(
                id="SCHEMA-GREEN",
                tier=Tier.GREEN,
                pattern=str(root),
                match="subtree",
                category="test",
                title="schema",
                explain="test",
                why="test",
                auto_select=True,
                deletable=True,
                p0_actionable=True,
            )
            report = scan_candidates(
                rules=[rule],
                green_rules=[rule],
                options=ScanOptions(index_path=str(Path(td) / "schema.sqlite"), max_seconds=10),
            )
            data = report.to_dict()
            validator.validate(data)
            self.assertEqual(data["schema"], "cleantool.scan.v2")
            self.assertFalse(data["deleted_anything"])
            self.assertEqual(data["totals"]["candidate_files"], 1)

            tampered = report.to_dict()
            tampered["deleted_anything"] = True
            with self.assertRaises(jsonschema.ValidationError):
                validator.validate(tampered)

    def test_occupancy_v1_output_matches_schema(self) -> None:
        schema_path = (
            Path(__file__).resolve().parent.parent
            / "schemas"
            / "occupancy.v1.schema.json"
        )
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)

        with _temp_dir() as td:
            root = Path(td) / "volume"
            root.mkdir()
            (root / "big.bin").write_bytes(b"x" * 64)
            (root / "sub").mkdir()
            (root / "sub" / "small.bin").write_bytes(b"y" * 8)
            rule = Rule(
                id="SCHEMA-GREEN",
                tier=Tier.GREEN,
                pattern=str(root),
                match="subtree",
                category="test",
                title="schema",
                explain="test",
                why="test",
                auto_select=True,
                deletable=True,
                p0_actionable=True,
            )
            report = scan_occupancy(
                scan_id="schema-occ",
                rules=[rule],
                rules_version="schema",
                rules_hash="sha256:schema",
                options=OccupancyOptions(
                    root=str(root),
                    max_seconds=10,
                    index_dir=str(Path(td) / "idx"),
                ),
            )
            data = report.to_dict()
            validator.validate(data)
            self.assertEqual(data["schema"], "cleantool.occupancy.v1")
            self.assertFalse(data["deleted_anything"])
            self.assertTrue(data["index"]["complete"])
            self.assertTrue(all(item["deletable"] is False for item in data["top"]["files"]))

            tampered = report.to_dict()
            tampered["top"]["files"][0]["deletable"] = True
            with self.assertRaises(jsonschema.ValidationError):
                validator.validate(tampered)


if __name__ == "__main__":
    unittest.main()

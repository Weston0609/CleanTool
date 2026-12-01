"""Export the built-in catalog to a validated JSON rule package.

The built-in Python catalog stays the canonical source of truth.  This script
serializes it, validates the result through the same loader used at runtime,
and only then replaces the live files (manifest last).  A crash in the middle
leaves a manifest/hash mismatch, which the loader rejects fail-closed.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cleantool.catalog import GREEN_RULES, OPERATIONS, RED_RULES, YELLOW_RULES  # noqa: E402
from cleantool.indexer import rules_fingerprint  # noqa: E402
from cleantool.rules_store import (  # noqa: E402
    PACKAGE_NAME,
    PACKAGE_SCHEMA_VERSION,
    RuleLoader,
)

DEFAULT_OUT = ROOT / "rules"
DEFAULT_VERSION = "p1.1-catalog-1"


def build_payloads(version: str, generated_at: str) -> tuple[dict[str, dict], str]:
    groups = {
        "red": ("red", RED_RULES),
        "yellow": ("yellow", YELLOW_RULES),
        "green": ("green", GREEN_RULES),
    }
    files: dict[str, dict] = {}
    for key, (tier, rules) in groups.items():
        files[key] = {
            "schema_version": PACKAGE_SCHEMA_VERSION,
            "tier": tier,
            "rules": [rule.to_dict() for rule in rules],
        }
    files["operations"] = {
        "schema_version": PACKAGE_SCHEMA_VERSION,
        "operations": [operation.to_dict() for operation in OPERATIONS],
    }

    rules_hash = rules_fingerprint(RED_RULES + YELLOW_RULES + GREEN_RULES)
    manifest = {
        "schema_version": PACKAGE_SCHEMA_VERSION,
        "package": PACKAGE_NAME,
        "version": version,
        "generated_at": generated_at,
        "source": "cleantool/catalog.py",
        "rules_hash": rules_hash,
        "files": {
            "red": "red.json",
            "yellow": "yellow.json",
            "green": "green.json",
            "operations": "operations.json",
        },
        "counts": {
            "red": len(RED_RULES),
            "yellow": len(YELLOW_RULES),
            "green": len(GREEN_RULES),
            "operations": len(OPERATIONS),
        },
    }
    return {"manifest": manifest, **files}, rules_hash


def _write_json(path: Path, payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")


def export(out_dir: Path, version: str, generated_at: str) -> tuple[str, dict[str, int]]:
    payloads, rules_hash = build_payloads(version, generated_at)
    out_dir.mkdir(parents=True, exist_ok=True)
    temp_dir = out_dir / (".export-" + uuid.uuid4().hex[:12])
    temp_dir.mkdir()
    try:
        for name, payload in payloads.items():
            _write_json(temp_dir / (name + ".json"), payload)

        package = RuleLoader(temp_dir / "manifest.json").load()
        if package.rules_hash != rules_hash:
            raise RuntimeError("exported rule hash changed during validation")

        # Replace data files first, manifest last.  The old manifest then fails
        # its hash check if the process dies mid-update; it never silently
        # activates a mixed package.
        for name in ("red", "yellow", "green", "operations"):
            os.replace(temp_dir / (name + ".json"), out_dir / (name + ".json"))
        os.replace(temp_dir / "manifest.json", out_dir / "manifest.json")
        return rules_hash, dict(package.counts)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Export built-in rules to JSON")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="target rule directory")
    parser.add_argument("--version", default=DEFAULT_VERSION, help="rule package version")
    parser.add_argument("--generated-at", default=None, help="ISO timestamp with timezone")
    args = parser.parse_args()

    generated_at = args.generated_at or datetime.now().astimezone().isoformat(timespec="seconds")
    rules_hash, counts = export(args.out, args.version, generated_at)
    print(f"exported {counts} to {args.out}")
    print(f"version={args.version} rules_hash={rules_hash}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

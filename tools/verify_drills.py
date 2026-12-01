"""Verify the P2.4 three-machine drill gate.

A drill report is evidence only when it:
  * is a cleantool.p2.drill.v1 report with pass=true;
  * carries the exact tool_version selected by --expected-version;
  * used simulated_due=true / retention_days=0;
  * completed the release step with deleted_anything=true.

The gate additionally requires at least three reports from three distinct
machine_label values AND three distinct host_fingerprint values.  One machine
can never satisfy the gate by itself.  --expected-version defaults to this
build's TOOL_VERSION, so a stale 0.9.1 report cannot silently satisfy a 0.9.2
gate; pass an older value explicitly only when verifying archived evidence.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cleantool.version import TOOL_VERSION  # noqa: E402

DRILL_SCHEMA = "cleantool.p2.drill.v1"


def _step_ok(report: dict[str, Any], name: str) -> bool:
    for step in report.get("steps", []) or []:
        if step.get("name") == name and step.get("ok") is True:
            return True
    return False


def inspect_report(
    path: Path, *, expected_version: str | None = None
) -> tuple[bool, str, dict[str, Any] | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return False, f"unreadable: {exc}", None
    if not isinstance(data, dict):
        return False, "not a JSON object", None
    if data.get("schema") != DRILL_SCHEMA:
        return False, f"wrong schema: {data.get('schema')!r}", None
    if expected_version is not None:
        actual_version = str(data.get("tool_version", ""))
        if actual_version != expected_version:
            return (
                False,
                f"tool_version mismatch: {actual_version!r} != {expected_version!r}",
                data,
            )
    if data.get("pass") is not True:
        return False, f"pass is not true: {data.get('failure')!r}", None
    if data.get("simulated_due") is not True or data.get("retention_days") != 0:
        return False, "not a simulated-due drill report", None
    if not _step_ok(data, "p2_release_apply") or data.get("deleted_anything") is not True:
        return False, "release step missing or deleted_anything is false", None
    for field in ("machine_label", "host_fingerprint"):
        if not str(data.get(field, "")).strip():
            return False, f"empty {field}", None
    return True, "ok", data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify P2.4 drill gate")
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "reports" / "drills",
    )
    parser.add_argument("--require", type=int, default=3)
    parser.add_argument(
        "--expected-version",
        default=TOOL_VERSION,
        help=(
            "exact tool_version every report must carry; defaults to this "
            "build's TOOL_VERSION"
        ),
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    expected_version = str(args.expected_version).strip()
    if not expected_version:
        parser.error("--expected-version must not be empty")

    reports_dir = args.dir
    if not reports_dir.is_dir():
        output = {
            "schema": "cleantool.p2.drill_gate.v1",
            "required": args.require,
            "expected_version": expected_version,
            "accepted": 0,
            "distinct_labels": 0,
            "distinct_fingerprints": 0,
            "passed": False,
            "message": f"reports directory not found: {reports_dir}",
            "entries": [],
        }
        print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True) if args.json else output["message"])
        return 1

    entries: list[dict[str, Any]] = []
    labels: set[str] = set()
    fingerprints: set[str] = set()
    for path in sorted(reports_dir.glob("*.json")):
        ok, reason, data = inspect_report(path, expected_version=expected_version)
        entry = {"file": path.name, "ok": ok, "reason": reason}
        if data is not None:
            entry["tool_version"] = data.get("tool_version", "")
            entry["machine_label"] = data.get("machine_label", "")
            entry["host_fingerprint"] = data.get("host_fingerprint", "")
            entry["run_id"] = data.get("run_id", "")
        entries.append(entry)
        if ok and data is not None:
            labels.add(str(data.get("machine_label", "")))
            fingerprints.add(str(data.get("host_fingerprint", "")))

    accepted = sum(1 for entry in entries if entry["ok"])
    passed = (
        accepted >= args.require
        and len(labels) >= args.require
        and len(fingerprints) >= args.require
    )
    if passed:
        message = f"{accepted}/{args.require} machines passed; three distinct labels and fingerprints present"
    elif accepted == 0:
        message = (
            f"0/{args.require}; no accepted drill report for "
            f"expected version {expected_version}"
        )
    else:
        message = (
            f"{accepted}/{args.require} accepted reports; "
            f"distinct labels={len(labels)}, distinct fingerprints={len(fingerprints)}; "
            "the gate needs three distinct machines"
        )
    output = {
        "schema": "cleantool.p2.drill_gate.v1",
        "required": args.require,
        "expected_version": expected_version,
        "accepted": accepted,
        "distinct_labels": len(labels),
        "distinct_fingerprints": len(fingerprints),
        "passed": passed,
        "message": message,
        "entries": entries,
    }
    if args.json:
        print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(message)
        for entry in entries:
            print(f"  {'OK ' if entry['ok'] else 'NO '} {entry['file']}: {entry['reason']}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

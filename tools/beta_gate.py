"""Evaluate the P2.5 external beta gate from an offline participant ledger.

This tool is operator-side only: it reads a JSON ledger that the beta operator
maintains by hand, validates it, and reports whether the acceptance gate in
docs/P2_SPEC.md 8.3 is satisfied.  It never inspects a user's disk, never
contacts the network, and never deletes or moves anything.

The ledger is a record of evidence, not a substitute for it.  A ledger can be
filled in wrongly; the operator must keep the underlying reports and review
stop conditions manually.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cleantool.version import TOOL_VERSION  # noqa: E402

LEDGER_SCHEMA = "cleantool.p2.beta_ledger.v1"
GATE_SCHEMA = "cleantool.p2.beta_gate.v1"

# Fixed P2.5 thresholds.  The ledger may not lower them: otherwise an operator
# could write target_participants=1 and pass the gate with one participant.
BETA_TARGET_PARTICIPANTS = 20
BETA_TARGET_DAYS = 21
BETA_HARD_CAP = 30

PARTICIPANT_STATUSES = {"active", "completed", "withdrawn"}
RESTORE_DRILL_VALUES = {"pass", "fail", "not_done"}
INCIDENT_SEVERITIES = {"P0", "P1", "P2"}
INCIDENT_CATEGORIES = {
    "red_yellow_unknown",
    "data_loss",
    "auto_purge",
    "manifest",
    "network",
    "admin",
    "av",
    "ui",
    "other",
}
INCIDENT_STATUSES = {"open", "closed"}
METRIC_KEYS = (
    "auto_purge",
    "unrecoverable_loss",
    "red_yellow_unknown_ops",
    "network_events",
    "admin_requests",
)
# Categories that are stop-condition-shaped even if the operator forgot to set
# stop_condition=true.  Fail closed: any incident in one of these blocks the
# gate, even if the operator marked it closed; closing is a review outcome, not
# permission to erase the evidence.
HARD_CATEGORIES = {
    "red_yellow_unknown",
    "data_loss",
    "auto_purge",
    "manifest",
    "network",
    "admin",
    "av",
}


class LedgerError(ValueError):
    """Raised when the ledger cannot be trusted as evidence."""


def _need_dict(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise LedgerError(f"{field} must be an object")
    return value


def _need_str(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise LedgerError(f"{field} must be a string")
    text = value.strip()
    if not text and not allow_empty:
        raise LedgerError(f"{field} must not be empty")
    return text


def _need_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise LedgerError(f"{field} must be a boolean")
    return value


def _need_int(value: Any, field: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LedgerError(f"{field} must be an integer")
    if value < minimum:
        raise LedgerError(f"{field} must be >= {minimum}")
    return value


def _parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise LedgerError(f"{field} must be YYYY-MM-DD: {value!r}") from exc


def validate_ledger(data: Any) -> dict[str, Any]:
    """Validate shape and return the normalized ledger.

    Unknown keys are rejected so a typo in a field name cannot silently turn
    into missing evidence.
    """
    ledger = _need_dict(data, "ledger")
    allowed_top = {"schema", "beta", "participants", "incidents", "metrics"}
    extra = set(ledger) - allowed_top
    if extra:
        raise LedgerError(f"unknown top-level keys: {sorted(extra)}")
    if ledger.get("schema") != LEDGER_SCHEMA:
        raise LedgerError(f"schema must be {LEDGER_SCHEMA!r}")

    beta = _need_dict(ledger.get("beta"), "beta")
    allowed_beta = {
        "started_on",
        "target_days",
        "target_participants",
        "hard_cap",
        "tool_version",
    }
    extra = set(beta) - allowed_beta
    if extra:
        raise LedgerError(f"unknown beta keys: {sorted(extra)}")
    started_on = _need_str(beta.get("started_on"), "beta.started_on")
    _parse_date(started_on, "beta.started_on")
    target_days = _need_int(beta.get("target_days"), "beta.target_days", minimum=1)
    target_participants = _need_int(
        beta.get("target_participants"), "beta.target_participants", minimum=1
    )
    hard_cap = _need_int(beta.get("hard_cap"), "beta.hard_cap", minimum=1)
    if target_days != BETA_TARGET_DAYS:
        raise LedgerError(
            f"beta.target_days must be {BETA_TARGET_DAYS} per the P2.5 spec; got {target_days}"
        )
    if target_participants != BETA_TARGET_PARTICIPANTS:
        raise LedgerError(
            "beta.target_participants must be "
            f"{BETA_TARGET_PARTICIPANTS} per the P2.5 spec; got {target_participants}"
        )
    if hard_cap != BETA_HARD_CAP:
        raise LedgerError(
            f"beta.hard_cap must be {BETA_HARD_CAP} per the P2.5 spec; got {hard_cap}"
        )
    tool_version = _need_str(beta.get("tool_version"), "beta.tool_version")

    participants_raw = ledger.get("participants")
    if not isinstance(participants_raw, list):
        raise LedgerError("participants must be an array")
    participants: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    allowed_participant = {
        "id",
        "external",
        "consent",
        "status",
        "readonly_scan",
        "restore_drill",
        "understands_quarantine_not_free",
        "notes",
    }
    for index, item in enumerate(participants_raw):
        prefix = f"participants[{index}]"
        participant = _need_dict(item, prefix)
        extra = set(participant) - allowed_participant
        if extra:
            raise LedgerError(f"{prefix} unknown keys: {sorted(extra)}")
        pid = _need_str(participant.get("id"), f"{prefix}.id")
        if pid in seen_ids:
            raise LedgerError(f"duplicate participant id: {pid}")
        seen_ids.add(pid)
        status = _need_str(participant.get("status"), f"{prefix}.status")
        if status not in PARTICIPANT_STATUSES:
            raise LedgerError(f"{prefix}.status must be one of {sorted(PARTICIPANT_STATUSES)}")
        restore = _need_str(participant.get("restore_drill"), f"{prefix}.restore_drill")
        if restore not in RESTORE_DRILL_VALUES:
            raise LedgerError(
                f"{prefix}.restore_drill must be one of {sorted(RESTORE_DRILL_VALUES)}"
            )
        notes = participant.get("notes", "")
        if not isinstance(notes, str):
            raise LedgerError(f"{prefix}.notes must be a string")
        participants.append(
            {
                "id": pid,
                "external": _need_bool(participant.get("external"), f"{prefix}.external"),
                "consent": _need_bool(participant.get("consent"), f"{prefix}.consent"),
                "status": status,
                "readonly_scan": _need_bool(
                    participant.get("readonly_scan"), f"{prefix}.readonly_scan"
                ),
                "restore_drill": restore,
                "understands_quarantine_not_free": _need_bool(
                    participant.get("understands_quarantine_not_free"),
                    f"{prefix}.understands_quarantine_not_free",
                ),
                "notes": notes,
            }
        )

    incidents_raw = ledger.get("incidents")
    if not isinstance(incidents_raw, list):
        raise LedgerError("incidents must be an array")
    incidents: list[dict[str, Any]] = []
    seen_incident_ids: set[str] = set()
    known_ids = {p["id"] for p in participants}
    allowed_incident = {
        "id",
        "participant_id",
        "severity",
        "category",
        "stop_condition",
        "status",
        "summary",
    }
    for index, item in enumerate(incidents_raw):
        prefix = f"incidents[{index}]"
        incident = _need_dict(item, prefix)
        extra = set(incident) - allowed_incident
        if extra:
            raise LedgerError(f"{prefix} unknown keys: {sorted(extra)}")
        iid = _need_str(incident.get("id"), f"{prefix}.id")
        if iid in seen_incident_ids:
            raise LedgerError(f"duplicate incident id: {iid}")
        seen_incident_ids.add(iid)
        participant_id = _need_str(
            incident.get("participant_id"), f"{prefix}.participant_id", allow_empty=True
        )
        if participant_id and participant_id not in known_ids:
            raise LedgerError(f"{prefix}.participant_id is not in participants: {participant_id}")
        severity = _need_str(incident.get("severity"), f"{prefix}.severity")
        if severity not in INCIDENT_SEVERITIES:
            raise LedgerError(f"{prefix}.severity must be one of {sorted(INCIDENT_SEVERITIES)}")
        category = _need_str(incident.get("category"), f"{prefix}.category")
        if category not in INCIDENT_CATEGORIES:
            raise LedgerError(f"{prefix}.category must be one of {sorted(INCIDENT_CATEGORIES)}")
        status = _need_str(incident.get("status"), f"{prefix}.status")
        if status not in INCIDENT_STATUSES:
            raise LedgerError(f"{prefix}.status must be one of {sorted(INCIDENT_STATUSES)}")
        summary = incident.get("summary", "")
        if not isinstance(summary, str):
            raise LedgerError(f"{prefix}.summary must be a string")
        incidents.append(
            {
                "id": iid,
                "participant_id": participant_id,
                "severity": severity,
                "category": category,
                "stop_condition": _need_bool(
                    incident.get("stop_condition"), f"{prefix}.stop_condition"
                ),
                "status": status,
                "summary": summary,
            }
        )

    metrics = _need_dict(ledger.get("metrics"), "metrics")
    extra = set(metrics) - set(METRIC_KEYS)
    if extra:
        raise LedgerError(f"unknown metrics keys: {sorted(extra)}")
    normalized_metrics: dict[str, int] = {}
    for key in METRIC_KEYS:
        normalized_metrics[key] = _need_int(metrics.get(key), f"metrics.{key}")

    return {
        "schema": LEDGER_SCHEMA,
        "beta": {
            "started_on": started_on,
            "target_days": target_days,
            "target_participants": target_participants,
            "hard_cap": hard_cap,
            "tool_version": tool_version,
        },
        "participants": participants,
        "incidents": incidents,
        "metrics": normalized_metrics,
    }


def _criterion(cid: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"id": cid, "ok": bool(ok), "detail": detail}


def evaluate_ledger(
    ledger: dict[str, Any],
    *,
    as_of: date | None = None,
    expected_version: str | None = None,
) -> dict[str, Any]:
    """Evaluate the beta gate.  Call validate_ledger() first."""
    beta = ledger["beta"]
    participants = ledger["participants"]
    incidents = ledger["incidents"]
    metrics = ledger["metrics"]
    as_of_date = as_of or date.today()
    expected = (expected_version or TOOL_VERSION).strip()
    if not expected:
        raise LedgerError("expected_version must not be empty")

    started = _parse_date(beta["started_on"], "beta.started_on")
    days_elapsed = (as_of_date - started).days

    external = [p for p in participants if p["external"] and p["consent"]]
    counted = [p for p in external if p["status"] in {"active", "completed"}]
    withdrawn = [p for p in external if p["status"] == "withdrawn"]
    enrolled = len(external)

    restore_pass = sum(1 for p in counted if p["restore_drill"] == "pass")
    restore_fail = sum(1 for p in counted if p["restore_drill"] == "fail")
    restore_not_done = sum(1 for p in counted if p["restore_drill"] == "not_done")
    readonly_done = sum(1 for p in counted if p["readonly_scan"])
    understood = sum(1 for p in counted if p["understands_quarantine_not_free"])

    stop_like = [
        i
        for i in incidents
        if i["stop_condition"]
        or i["severity"] == "P0"
        or i["category"] in HARD_CATEGORIES
    ]
    open_incidents = [i for i in incidents if i["status"] == "open"]
    external_restore_fail = [p for p in external if p["restore_drill"] == "fail"]
    nonzero_metrics = {k: v for k, v in metrics.items() if v != 0}

    criteria = [
        _criterion(
            "version",
            beta["tool_version"] == expected,
            f"ledger={beta['tool_version']!r}, expected={expected!r}",
        ),
        _criterion(
            "enrollment",
            len(counted) >= beta["target_participants"],
            f"{len(counted)} active/completed external participants; target {beta['target_participants']}",
        ),
        _criterion(
            "hard_cap",
            enrolled <= beta["hard_cap"],
            f"{enrolled} external consented participants; hard cap {beta['hard_cap']}",
        ),
        _criterion(
            "duration",
            days_elapsed >= beta["target_days"],
            f"{days_elapsed} days elapsed; target {beta['target_days']}",
        ),
        _criterion(
            "onboarding",
            len(counted) > 0
            and readonly_done == len(counted)
            and restore_pass == len(counted)
            and not external_restore_fail,
            (
                f"readonly_scan {readonly_done}/{len(counted)}; "
                f"restore_drill pass {restore_pass}/{len(counted)} "
                f"(fail {restore_fail}, not_done {restore_not_done}); "
                f"external restore failures {len(external_restore_fail)}"
            ),
        ),
        _criterion(
            "stop_conditions",
            not stop_like,
            (
                "no stop-condition incidents"
                if not stop_like
                else f"{len(stop_like)} stop-condition incident(s); open={len(open_incidents)}"
            ),
        ),
        _criterion(
            "metrics",
            not nonzero_metrics,
            "all hard metrics are zero" if not nonzero_metrics else f"nonzero: {nonzero_metrics}",
        ),
    ]
    blocking = [c["id"] for c in criteria if not c["ok"]]
    passed = not blocking

    if passed:
        message = (
            f"{len(counted)}/{beta['target_participants']} participants, "
            f"{days_elapsed}/{beta['target_days']} days, no stop condition; beta gate passed"
        )
    else:
        message = f"beta gate not passed; blocking: {', '.join(blocking)}"

    return {
        "schema": GATE_SCHEMA,
        "tool_version": expected,
        "as_of": as_of_date.isoformat(),
        "days_elapsed": days_elapsed,
        "participants": {
            "enrolled": enrolled,
            "counted": len(counted),
            "active": sum(1 for p in external if p["status"] == "active"),
            "completed": sum(1 for p in external if p["status"] == "completed"),
            "withdrawn": len(withdrawn),
            "target": beta["target_participants"],
            "hard_cap": beta["hard_cap"],
        },
        "restore_drill": {
            "pass": restore_pass,
            "fail": restore_fail,
            "not_done": restore_not_done,
        },
        "survey": {
            "answered": understood,
            "counted": len(counted),
            "understood_ratio": (understood / len(counted)) if counted else 0.0,
        },
        "incidents": {
            "total": len(incidents),
            "open": len(open_incidents),
            "stop_conditions": len(stop_like),
            "by_severity": {
                severity: sum(1 for i in incidents if i["severity"] == severity)
                for severity in sorted(INCIDENT_SEVERITIES)
            },
        },
        "metrics": metrics,
        "criteria": criteria,
        "blocking": blocking,
        "passed": passed,
        "message": message,
    }


def inspect_ledger(
    path: Path,
    *,
    as_of: date | None = None,
    expected_version: str | None = None,
) -> dict[str, Any]:
    """Read + validate + evaluate one ledger path.  Never raises for bad input."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ledger = validate_ledger(data)
        return evaluate_ledger(ledger, as_of=as_of, expected_version=expected_version)
    except FileNotFoundError:
        return {
            "schema": GATE_SCHEMA,
            "passed": False,
            "message": f"ledger not found: {path}",
            "blocking": ["ledger"],
            "criteria": [],
        }
    except (OSError, json.JSONDecodeError, LedgerError) as exc:
        return {
            "schema": GATE_SCHEMA,
            "passed": False,
            "message": f"ledger invalid: {exc}",
            "blocking": ["ledger"],
            "criteria": [],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the P2.5 external beta gate")
    parser.add_argument(
        "--ledger",
        type=Path,
        default=ROOT / "reports" / "beta" / "ledger.json",
    )
    parser.add_argument("--as-of", default="", help="YYYY-MM-DD; defaults to today")
    parser.add_argument(
        "--expected-version",
        default=TOOL_VERSION,
        help="exact beta package version; defaults to this build's TOOL_VERSION",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    as_of: date | None = None
    if args.as_of:
        try:
            as_of = date.fromisoformat(args.as_of)
        except ValueError:
            parser.error("--as-of must be YYYY-MM-DD")
    expected = str(args.expected_version).strip()
    if not expected:
        parser.error("--expected-version must not be empty")

    result = inspect_ledger(args.ledger, as_of=as_of, expected_version=expected)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(result["message"])
        for criterion in result.get("criteria", []):
            print(
                f"  {'OK ' if criterion['ok'] else 'NO '} "
                f"{criterion['id']}: {criterion['detail']}"
            )
    return 0 if result.get("passed") else 1


if __name__ == "__main__":
    raise SystemExit(main())

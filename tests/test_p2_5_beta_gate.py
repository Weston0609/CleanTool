from __future__ import annotations

import contextlib
import copy
import io
import json
import shutil
import unittest
import uuid
from datetime import date
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.beta_gate import (  # noqa: E402
    GATE_SCHEMA,
    LEDGER_SCHEMA,
    LedgerError,
    evaluate_ledger,
    inspect_ledger,
    main,
    validate_ledger,
)

STARTED = "2026-11-25"
AS_OF = date(2026, 12, 16)
VERSION = "0.9.4-p2.4"


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("b-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def make_ledger(
    *,
    count: int = 20,
    started_on: str = STARTED,
    target_days: int = 21,
    hard_cap: int = 30,
    restore_drill: str = "pass",
    readonly_scan: bool = True,
    metric_name: str = "auto_purge",
    metric_value: int = 0,
    version: str = VERSION,
    incident: dict | None = None,
) -> dict:
    participants = []
    for index in range(1, count + 1):
        participants.append(
            {
                "id": f"p{index:02d}",
                "external": True,
                "consent": True,
                "status": "active",
                "readonly_scan": readonly_scan,
                "restore_drill": restore_drill,
                "understands_quarantine_not_free": True,
                "notes": "",
            }
        )
    metrics = {
        "auto_purge": 0,
        "unrecoverable_loss": 0,
        "red_yellow_unknown_ops": 0,
        "network_events": 0,
        "admin_requests": 0,
    }
    metrics[metric_name] = metric_value
    return {
        "schema": LEDGER_SCHEMA,
        "beta": {
            "started_on": started_on,
            "target_days": target_days,
            "target_participants": 20,
            "hard_cap": hard_cap,
            "tool_version": version,
        },
        "participants": participants,
        "incidents": [incident] if incident else [],
        "metrics": metrics,
    }


class BetaGateTests(unittest.TestCase):
    def test_complete_ledger_passes(self) -> None:
        ledger = validate_ledger(make_ledger())
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertEqual(result["schema"], GATE_SCHEMA)
        self.assertTrue(result["passed"], result["blocking"])
        self.assertEqual(result["days_elapsed"], 21)
        self.assertEqual(result["participants"]["counted"], 20)
        self.assertEqual(result["survey"]["understood_ratio"], 1.0)

    def test_cli_passes_on_valid_ledger(self) -> None:
        with _temp_dir() as tmp:
            path = tmp / "ledger.json"
            path.write_text(json.dumps(make_ledger()), encoding="utf-8")
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = main(
                    [
                        "--ledger",
                        str(path),
                        "--as-of",
                        "2026-12-16",
                        "--expected-version",
                        VERSION,
                    ]
                )
        self.assertEqual(code, 0, buffer.getvalue())
        self.assertIn("beta gate passed", buffer.getvalue())

    def test_nineteen_participants_do_not_pass(self) -> None:
        ledger = validate_ledger(make_ledger(count=19))
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("enrollment", result["blocking"])

    def test_twenty_days_do_not_pass(self) -> None:
        ledger = validate_ledger(make_ledger(started_on="2026-11-26"))
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("duration", result["blocking"])

    def test_failed_restore_drill_blocks_gate(self) -> None:
        ledger = validate_ledger(make_ledger(restore_drill="fail"))
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("onboarding", result["blocking"])

    def test_stop_condition_blocks_even_when_closed(self) -> None:
        incident = {
            "id": "i01",
            "participant_id": "p01",
            "severity": "P0",
            "category": "red_yellow_unknown",
            "stop_condition": True,
            "status": "closed",
            "summary": "red file was moved",
        }
        ledger = validate_ledger(make_ledger(incident=incident))
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("stop_conditions", result["blocking"])

    def test_open_hard_category_blocks_even_without_stop_flag(self) -> None:
        incident = {
            "id": "i01",
            "participant_id": "p01",
            "severity": "P1",
            "category": "data_loss",
            "stop_condition": False,
            "status": "open",
            "summary": "unclear loss",
        }
        ledger = validate_ledger(make_ledger(incident=incident))
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("stop_conditions", result["blocking"])

    def test_closed_hard_category_still_blocks(self) -> None:
        incident = {
            "id": "i01",
            "participant_id": "p01",
            "severity": "P1",
            "category": "data_loss",
            "stop_condition": False,
            "status": "closed",
            "summary": "reviewed but still evidence",
        }
        ledger = validate_ledger(make_ledger(incident=incident))
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("stop_conditions", result["blocking"])

    def test_withdrawn_participant_restore_failure_still_blocks(self) -> None:
        data = make_ledger(count=20)
        data["participants"][0]["status"] = "withdrawn"
        data["participants"][0]["restore_drill"] = "fail"
        ledger = validate_ledger(data)
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("onboarding", result["blocking"])

    def test_thresholds_cannot_be_lowered(self) -> None:
        data = make_ledger(count=1)
        data["beta"]["target_participants"] = 1
        data["beta"]["target_days"] = 1
        with self.assertRaises(LedgerError):
            validate_ledger(data)

    def test_nonzero_metric_blocks_gate(self) -> None:
        ledger = validate_ledger(make_ledger(metric_value=1))
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("metrics", result["blocking"])

    def test_version_mismatch_blocks_gate(self) -> None:
        ledger = validate_ledger(make_ledger(version="0.9.1-p2.4"))
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("version", result["blocking"])

    def test_hard_cap_is_enforced(self) -> None:
        ledger = validate_ledger(make_ledger(count=31, hard_cap=30))
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("hard_cap", result["blocking"])

    def test_unknown_field_is_rejected(self) -> None:
        data = make_ledger()
        data["participants"][0]["restore_drils"] = "pass"
        with self.assertRaises(LedgerError):
            validate_ledger(data)

    def test_duplicate_participant_is_rejected(self) -> None:
        data = make_ledger(count=2)
        data["participants"][1]["id"] = data["participants"][0]["id"]
        with self.assertRaises(LedgerError):
            validate_ledger(data)

    def test_missing_ledger_returns_failed_result(self) -> None:
        with _temp_dir() as tmp:
            result = inspect_ledger(tmp / "missing.json", as_of=AS_OF)
        self.assertFalse(result["passed"])
        self.assertEqual(result["blocking"], ["ledger"])

    def test_bad_json_returns_failed_result(self) -> None:
        with _temp_dir() as tmp:
            path = tmp / "ledger.json"
            path.write_text("{not json", encoding="utf-8")
            result = inspect_ledger(path, as_of=AS_OF)
        self.assertFalse(result["passed"])
        self.assertIn("ledger invalid", result["message"])

    def test_all_participants_must_be_counted(self) -> None:
        data = make_ledger()
        data["participants"][0]["status"] = "withdrawn"
        ledger = validate_ledger(data)
        result = evaluate_ledger(ledger, as_of=AS_OF, expected_version=VERSION)
        self.assertFalse(result["passed"])
        self.assertIn("enrollment", result["blocking"])

    def test_valid_ledger_is_serializable(self) -> None:
        data = make_ledger()
        json.dumps(data, ensure_ascii=False)
        self.assertEqual(copy.deepcopy(data), data)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import unittest
import uuid
from pathlib import Path
from unittest import mock

from cleantool.version import TOOL_VERSION
from tools.run_drill import ROOT as DRILL_ROOT
from tools.run_drill import sanitize_report
from tools.verify_drills import main as verify_main

TMP_BASE = Path(__file__).resolve().parent / "_p24tmp"


def make_report(
    path: Path,
    *,
    label: str,
    fingerprint: str,
    ok: bool = True,
    version: str = TOOL_VERSION,
) -> None:
    data = {
        "schema": "cleantool.p2.drill.v1",
        "tool_version": version,
        "machine_label": label,
        "host_fingerprint": fingerprint,
        "run_id": "run-" + label,
        "pass": ok,
        "simulated_due": True,
        "retention_days": 0,
        "deleted_anything": True,
        "steps": [{"name": "p2_release_apply", "ok": True}],
    }
    path.write_text(json.dumps(data), encoding="utf-8")


class DrillGateTests(unittest.TestCase):
    def setUp(self) -> None:
        TMP_BASE.mkdir(parents=True, exist_ok=True)
        self.tmp = TMP_BASE / ("tmp-" + uuid.uuid4().hex)
        self.tmp.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _run(self, *extra: str) -> tuple[int, dict]:
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            code = verify_main(
                ["--dir", str(self.tmp), "--require", "3", "--json", *extra]
            )
        return code, json.loads(stream.getvalue())

    def test_three_distinct_machines_pass(self) -> None:
        for index in range(3):
            make_report(
                self.tmp / f"machine-{index}.json",
                label=f"machine-{index}",
                fingerprint=f"fingerprint-{index}",
            )
        code, output = self._run()
        self.assertEqual(code, 0)
        self.assertTrue(output["passed"])
        self.assertEqual(output["accepted"], 3)
        self.assertEqual(output["distinct_fingerprints"], 3)

    def test_duplicate_machine_does_not_pass(self) -> None:
        for index in range(3):
            make_report(
                self.tmp / f"machine-{index}.json",
                label=f"machine-{index}",
                fingerprint="same-fingerprint",
            )
        code, output = self._run()
        self.assertEqual(code, 1)
        self.assertFalse(output["passed"])
        self.assertEqual(output["accepted"], 3)
        self.assertEqual(output["distinct_fingerprints"], 1)

    def test_failed_report_is_not_accepted(self) -> None:
        make_report(self.tmp / "bad.json", label="machine-x", fingerprint="fp-x", ok=False)
        code, output = self._run()
        self.assertEqual(code, 1)
        self.assertEqual(output["accepted"], 0)

    def test_version_mismatch_is_rejected(self) -> None:
        for index in range(3):
            make_report(
                self.tmp / f"old-{index}.json",
                label=f"machine-{index}",
                fingerprint=f"fingerprint-{index}",
                version="0.9.1-p2.4",
            )
        code, output = self._run("--expected-version", "0.9.2-p2.4")
        self.assertEqual(code, 1)
        self.assertFalse(output["passed"])
        self.assertEqual(output["expected_version"], "0.9.2-p2.4")
        self.assertEqual(output["accepted"], 0)
        self.assertIn("tool_version mismatch", output["entries"][0]["reason"])
        self.assertEqual(output["entries"][0]["tool_version"], "0.9.1-p2.4")

    def test_expected_version_defaults_to_current_build(self) -> None:
        for index in range(3):
            make_report(
                self.tmp / f"old-{index}.json",
                label=f"machine-{index}",
                fingerprint=f"fingerprint-{index}",
                version="0.9.1-p2.4",
            )
        code, output = self._run()
        self.assertEqual(code, 1)
        self.assertEqual(output["expected_version"], TOOL_VERSION)
        self.assertEqual(output["accepted"], 0)

    def test_expected_version_override_allows_archived_reports(self) -> None:
        for index in range(3):
            make_report(
                self.tmp / f"old-{index}.json",
                label=f"machine-{index}",
                fingerprint=f"fingerprint-{index}",
                version="0.9.1-p2.4",
            )
        code, output = self._run("--expected-version", "0.9.1-p2.4")
        self.assertEqual(code, 0)
        self.assertTrue(output["passed"])
        self.assertEqual(output["accepted"], 3)


class DrillReportSanitizationTests(unittest.TestCase):
    def test_policy_path_under_package_becomes_placeholder(self) -> None:
        raw = DRILL_ROOT / "release" / "p2_allowlist.json"
        output = sanitize_report(
            {"policy": {"path": str(raw), "version": "p2-release-1"}}
        )
        self.assertEqual(
            output["policy"]["path"], "<package>\\release\\p2_allowlist.json"
        )
        self.assertNotIn(str(DRILL_ROOT), json.dumps(output))

    def test_policy_environment_localappdata_is_always_a_placeholder(self) -> None:
        raw = str(DRILL_ROOT / "release" / "p2_allowlist.json")
        output = sanitize_report(
            {
                "policy": {
                    "path": raw,
                    "environment": {
                        "details": {
                            "localappdata": r"C:\Users\alice\AppData\Local\Temp\x"
                        }
                    },
                }
            }
        )
        self.assertEqual(
            output["policy"]["environment"]["details"]["localappdata"],
            "%LOCALAPPDATA%",
        )

    def test_external_policy_path_does_not_leak_wechat_profile(self) -> None:
        raw = (
            r"D:\xwechat_files\wxid_secret\msg\file\CleanTool"
            r"\release\p2_allowlist.json"
        )
        output = sanitize_report({"policy": {"path": raw}})
        self.assertEqual(output["policy"]["path"], "<package>\\p2_allowlist.json")
        rendered = json.dumps(output)
        self.assertNotIn("xwechat", rendered)
        self.assertNotIn("wxid_secret", rendered)

    def test_mixed_separator_localappdata_is_still_replaced(self) -> None:
        env = {
            "LOCALAPPDATA": "C:/Users/alice/AppData/Local",
            "USERPROFILE": "C:/Users/alice",
            "USERNAME": "alice",
        }
        payload = {"control_root": r"C:\Users\alice\AppData\Local\Temp\run"}
        with mock.patch.dict(os.environ, env, clear=False):
            output = sanitize_report(payload)
        self.assertEqual(output["control_root"], r"%LOCALAPPDATA%\Temp\run")

    def test_user_paths_and_sensitive_keys_are_redacted(self) -> None:
        env = {
            "LOCALAPPDATA": r"C:\Users\alice\AppData\Local",
            "USERPROFILE": r"C:\Users\alice",
            "USERNAME": "alice",
        }
        payload = {
            "control_root": r"C:\Users\alice\AppData\Local\Temp\CleanTool-Drill\run",
            "profile_file": r"C:\Users\alice\Documents\notes.txt",
            "custom_root": r"D:\alice\tools\CleanTool\release\p2_allowlist.json",
            "host_fingerprint": "a" * 64,
            "computer_name": "PC-ALICE",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            output = sanitize_report(payload)
        self.assertEqual(
            output["control_root"], r"%LOCALAPPDATA%\Temp\CleanTool-Drill\run"
        )
        self.assertEqual(output["profile_file"], r"%USERPROFILE%\Documents\notes.txt")
        self.assertEqual(
            output["custom_root"],
            r"D:\%USERNAME%\tools\CleanTool\release\p2_allowlist.json",
        )
        self.assertEqual(output["host_fingerprint"], "a" * 64)
        self.assertEqual(output["computer_name"], "<redacted>")


if __name__ == "__main__":
    unittest.main()

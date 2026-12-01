from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import shutil
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from cleantool.p323 import (
    P323_ARGUMENTS,
    P323_OPERATION_ID,
    P323_PREVIEW_SCHEMA,
    P323_STATE_SCHEMA,
    P323Service,
    _environment,
    system_drive_root,
)
from cleantool.service import ScanService


def _env_ok() -> dict:
    return {
        "elevated": False,
        "powershell_path": r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        "cmdlet_available": True,
        "can_run": True,
        "reasons": [],
    }


class P323ServiceTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows API drive derivation")
    def test_system_drive_ignores_writable_systemdrive(self) -> None:
        expected = Path(os.environ.get("SystemRoot", r"C:\Windows")).drive + "\\"
        with patch.dict(os.environ, {"SystemDrive": "Z:"}):
            self.assertEqual(system_drive_root(), expected)

    def setUp(self) -> None:
        self.base = Path("build") / f"_p323test_{uuid.uuid4().hex[:8]}"
        self.state_dir = self.base / "state"
        self.base.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.base, ignore_errors=True)

    def _service(self, launcher=None, free_space=None) -> P323Service:
        return P323Service(
            state_dir=self.state_dir,
            launcher=launcher or (lambda _op: {"status": "completed", "exit_code": 0}),
            probe=lambda: True,
            free_space=free_space or (lambda: 1000),
        )

    def test_preview_is_fixed_and_read_only(self) -> None:
        preview = self._service().preview()
        self.assertEqual(preview["schema"], P323_PREVIEW_SCHEMA)
        self.assertEqual(preview["operation"]["id"], P323_OPERATION_ID)
        self.assertIn("Delete-DeliveryOptimizationCache -Force", preview["operation"]["arguments"])
        self.assertIn("DeliveryOptimization\\Delete-DeliveryOptimizationCache -Force", preview["operation"]["arguments"])
        self.assertIn("PSModulePath", preview["operation"]["arguments"])
        self.assertNotIn("IncludePinnedFiles", preview["operation"]["arguments"])
        self.assertEqual(preview["operation"]["arguments"], " ".join(P323_ARGUMENTS))
        self.assertFalse(preview["can_rollback"])
        self.assertFalse(preview["cancel_supported"])
        self.assertFalse(preview["deleted_anything"])

    def test_start_rejects_unknown_operation_and_missing_confirmation(self) -> None:
        service = self._service()
        self.assertEqual(service.start("OTHER", confirmed=True)["code"], "UNKNOWN_OPERATION")
        self.assertEqual(service.start(P323_OPERATION_ID, confirmed=False)["code"], "CONFIRMATION_REQUIRED")

    @patch("cleantool.p323._environment", return_value=_env_ok())
    def test_completed_state_is_persisted_without_deleted_anything(self, _env) -> None:
        calls = []
        service = self._service(
            launcher=lambda op: (calls.append(dict(op)) or {"status": "completed", "exit_code": 0})
        )
        result = service.start(P323_OPERATION_ID, confirmed=True)
        self.assertEqual(result["status"], "started")
        service.wait(5)
        status = service.status()
        self.assertEqual(status["state"], "completed")
        self.assertFalse(status["last"]["deleted_anything"])
        self.assertEqual(calls[0]["arguments"], " ".join(P323_ARGUMENTS))
        saved = json.loads((self.state_dir / "p323-state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["schema"], P323_STATE_SCHEMA)
        self.assertEqual(saved["status"], "completed")
        self.assertTrue((self.state_dir / "p323-history.jsonl").is_file())

    @patch("cleantool.p323._environment", return_value=_env_ok())
    def test_nonzero_exit_is_failure(self, _env) -> None:
        service = self._service(launcher=lambda _op: {"status": "completed", "exit_code": 5})
        service.start(P323_OPERATION_ID, confirmed=True)
        service.wait(5)
        status = service.status()
        self.assertEqual(status["state"], "failed")
        self.assertIn("5", status["last"]["message"])

    @patch("cleantool.p323._environment", return_value=_env_ok())
    def test_uac_cancel_is_not_success(self, _env) -> None:
        service = self._service(launcher=lambda _op: {"status": "cancelled", "exit_code": None})
        service.start(P323_OPERATION_ID, confirmed=True)
        service.wait(5)
        status = service.status()
        self.assertEqual(status["state"], "cancelled")
        self.assertIsNone(status["last"]["exit_code"])
        self.assertFalse(status["last"]["deleted_anything"])

    def test_reconcile_turns_stale_starting_into_unknown(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        stale = {
            "schema": P323_STATE_SCHEMA,
            "status": "running",
            "run_id": "run-old",
            "started_at": "2026-01-01T00:00:00Z",
        }
        (self.state_dir / "p323-state.json").write_text(json.dumps(stale), encoding="utf-8")
        service = self._service()
        status = service.status()
        self.assertEqual(status["state"], "unknown")
        self.assertIn("结果未知", status["last"]["message"])
        self.assertFalse(status["last"]["deleted_anything"])

    def test_unwritable_state_directory_rejects_before_launch(self) -> None:
        blocker = self.base / "not-a-dir"
        blocker.write_text("x", encoding="utf-8")
        service = P323Service(state_dir=blocker, launcher=lambda _op: {"status": "completed", "exit_code": 0})
        with patch("cleantool.p323._environment", return_value=_env_ok()):
            result = service.start(P323_OPERATION_ID, confirmed=True)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "STATE_UNWRITABLE")

    def test_environment_reports_elevated_as_unsupported(self) -> None:
        with patch("cleantool.p323.is_elevated", return_value=True):
            env = _environment(probe=lambda: True)
        self.assertFalse(env["can_run"])
        self.assertIn("ALREADY_ELEVATED", [item["code"] for item in env["reasons"]])

    def _environment_with_policy(self, policy: tuple[bool, str]) -> dict:
        fake = self.base / "powershell.exe"
        fake.write_bytes(b"")
        with patch("cleantool.p323.is_elevated", return_value=False):
            with patch("cleantool.p323.powershell_path", return_value=fake):
                with patch("cleantool.p323.uac_prompt_policy", return_value=policy):
                    return _environment(probe=lambda: True)

    def test_environment_blocks_when_uac_is_disabled(self) -> None:
        env = self._environment_with_policy((False, "UAC_DISABLED"))
        self.assertFalse(env["can_run"])
        self.assertIn("UAC_DISABLED", [item["code"] for item in env["reasons"]])

    def test_environment_blocks_when_admin_prompt_is_disabled(self) -> None:
        env = self._environment_with_policy((False, "UAC_PROMPT_DISABLED"))
        self.assertFalse(env["can_run"])
        self.assertIn("UAC_PROMPT_DISABLED", [item["code"] for item in env["reasons"]])

    def test_environment_blocks_when_cmdlet_is_unavailable(self) -> None:
        fake = self.base / "powershell.exe"
        fake.write_bytes(b"")
        with patch("cleantool.p323.is_elevated", return_value=False):
            with patch("cleantool.p323.powershell_path", return_value=fake):
                with patch("cleantool.p323.uac_prompt_policy", return_value=(True, "")):
                    env = _environment(probe=lambda: False)
        self.assertFalse(env["can_run"])
        self.assertIn("CMDLET_UNAVAILABLE", [item["code"] for item in env["reasons"]])

    def test_environment_allows_when_everything_is_available(self) -> None:
        env = self._environment_with_policy((True, ""))
        self.assertTrue(env["can_run"])
        self.assertEqual(env["reasons"], [])


    @patch("cleantool.p323._environment")
    def test_unsupported_environment_is_rejected_before_launch(self, env_mock) -> None:
        env_mock.return_value = {
            "elevated": False,
            "powershell_path": "powershell.exe",
            "cmdlet_available": True,
            "can_run": False,
            "reasons": [{"code": "UAC_PROMPT_DISABLED", "message": "blocked"}],
        }
        calls = []
        service = self._service(launcher=lambda op: calls.append(op))
        result = service.start(P323_OPERATION_ID, confirmed=True)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "ENVIRONMENT_UNSUPPORTED")
        self.assertEqual(calls, [])


class P323SchemaTest(unittest.TestCase):
    def test_preview_state_and_operation_results_match_schemas(self) -> None:
        import jsonschema

        base = Path("build") / f"_p323schema_{uuid.uuid4().hex[:8]}"
        base.mkdir(parents=True, exist_ok=True)
        try:
            service = P323Service(
                state_dir=base / "state",
                probe=lambda: True,
                free_space=lambda: 1,
                launcher=lambda _op: {"status": "completed", "exit_code": 0},
            )
            with patch("cleantool.p323._environment", return_value=_env_ok()):
                started = service.start(P323_OPERATION_ID, confirmed=True)
            service.wait(5)
            result = {
                "schema": "cleantool.p323.preview.v1",
                "operation": service.preview()["operation"],
                "environment": _env_ok(),
                "free_bytes": 1,
                "requires_admin": True,
                "can_rollback": False,
                "cancel_supported": False,
                "deleted_anything": False,
            }
            checks = [
                ("schemas/p323.preview.v1.schema.json", result),
                ("schemas/p323.state.v1.schema.json", service.status()),
                ("schemas/p323.operation.v1.schema.json", started),
            ]
            for path, payload in checks:
                schema = json.loads(Path(path).read_text(encoding="utf-8"))
                jsonschema.validate(payload, schema)
        finally:
            shutil.rmtree(base, ignore_errors=True)


class P323SafetyTest(unittest.TestCase):
    def test_p323_module_has_no_delete_or_move_primitives(self) -> None:
        source = Path("cleantool/p323.py").read_text(encoding="utf-8")
        for token in (
            "os.remove(",
            "os.unlink(",
            "shutil.rmtree(",
            "DeleteFileW",
            "RemoveDirectoryW",
            "MoveFileExW",
            "shell=True",
            "os.system(",
        ):
            self.assertNotIn(token, source)
        tree = ast.parse(source)
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
        run_calls = [
            node
            for node in calls
            if isinstance(node.func, ast.Attribute) and node.func.attr == "run"
        ]
        self.assertEqual(len(run_calls), 1)

    def test_p323_cli_exposes_only_the_fixed_operation(self) -> None:
        from cleantool.cli import build_parser

        parser = build_parser()
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["p323-clean", "--operation", "OTHER"])
        args = parser.parse_args(["p323-clean"])
        self.assertEqual(args.operation, P323_OPERATION_ID)
        self.assertFalse(args.apply)

    def test_p323_cli_requires_exact_confirmation(self) -> None:
        from cleantool.cli import main

        base = Path("build") / f"_p323cli_{uuid.uuid4().hex[:8]}"
        base.mkdir(parents=True, exist_ok=True)
        try:
            out = io.StringIO()
            with patch("cleantool.p323._environment", return_value=_env_ok()):
                with contextlib.redirect_stdout(out):
                    code = main(["p323-clean", "--apply", "--state-dir", str(base)])
            self.assertEqual(code, 1)
            self.assertIn("CONFIRMATION_REQUIRED", out.getvalue())
        finally:
            shutil.rmtree(base, ignore_errors=True)


class P323ScanServiceIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path("build") / f"_p323svc_{uuid.uuid4().hex[:8]}"
        self.base.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.base, ignore_errors=True)

    @patch("cleantool.p323._environment", return_value=_env_ok())
    def test_service_reserves_cleanup_slot_and_releases_it(self, _env) -> None:
        service = ScanService(
            index_dir=str(self.base / "index"),
            quarantine_root=str(self.base / "quarantine"),
            load_cache=False,
            p323_state_dir=str(self.base / "p323"),
            p323_launcher=lambda _op: {"status": "completed", "exit_code": 0},
            p323_probe=lambda: True,
        )
        self.assertTrue(service.p323_status()["can_start"])
        result = service.p323_start(P323_OPERATION_ID, confirmed=True)
        self.assertEqual(result["status"], "started")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if not service.p323_status()["running"]:
                break
            time.sleep(0.02)
        status = service.p323_status()
        self.assertEqual(status["state"], "completed")
        self.assertFalse(status["cleanup_busy"])
        self.assertFalse(status["deleted_anything"])

    @patch("cleantool.p323._environment", return_value=_env_ok())
    def test_missing_confirmation_does_not_hold_the_slot(self, _env) -> None:
        service = ScanService(
            index_dir=str(self.base / "index"),
            quarantine_root=str(self.base / "quarantine"),
            load_cache=False,
            p323_state_dir=str(self.base / "p323"),
            p323_probe=lambda: True,
        )
        result = service.p323_start(P323_OPERATION_ID, confirmed=False)
        self.assertEqual(result["code"], "CONFIRMATION_REQUIRED")
        self.assertFalse(service.p323_status()["cleanup_busy"])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import shutil
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from cleantool.p3 import (
    P3_OPERATION_ID,
    P3Service,
    P3_STATE_SCHEMA,
    _environment,
    dism_path,
    system32_dir,
)
from cleantool.service import ScanService


def _env_ok() -> dict:
    return {
        "elevated": False,
        "dism_path": r"C:\Windows\System32\dism.exe",
        "can_run": True,
        "reasons": [],
    }


class P3ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path("build") / f"_p3test_{uuid.uuid4().hex[:8]}"
        self.state_dir = self.base / "state"
        self.base.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.base, ignore_errors=True)

    def _service(self, launcher=None, free_space=None) -> P3Service:
        return P3Service(
            state_dir=self.state_dir,
            launcher=launcher or (lambda _op: {"status": "completed", "exit_code": 0}),
            free_space=free_space or (lambda: 1000),
        )

    def test_preview_is_fixed_and_read_only(self) -> None:
        preview = self._service().preview()
        self.assertEqual(preview["operation"]["id"], P3_OPERATION_ID)
        self.assertEqual(preview["operation"]["arguments"], "/Online /Cleanup-Image /StartComponentCleanup")
        self.assertFalse(preview["can_rollback"])
        self.assertFalse(preview["cancel_supported"])
        self.assertFalse(preview["deleted_anything"])

    def test_start_rejects_unknown_operation_and_missing_confirmation(self) -> None:
        service = self._service()
        self.assertEqual(service.start("OTHER", confirmed=True)["code"], "UNKNOWN_OPERATION")
        self.assertEqual(service.start(P3_OPERATION_ID, confirmed=False)["code"], "CONFIRMATION_REQUIRED")

    @patch("cleantool.p3._environment", return_value=_env_ok())
    def test_completed_state_is_persisted_without_deleted_anything(self, _env) -> None:
        calls = []
        service = self._service(
            launcher=lambda op: (calls.append(dict(op)) or {"status": "completed", "exit_code": 0})
        )
        result = service.start(P3_OPERATION_ID, confirmed=True)
        self.assertEqual(result["status"], "started")
        service.wait(5)
        status = service.status()
        self.assertEqual(status["state"], "completed")
        self.assertFalse(status["last"]["reboot_required"])
        self.assertFalse(status["last"]["deleted_anything"])
        self.assertEqual(calls[0]["arguments"], "/Online /Cleanup-Image /StartComponentCleanup")
        saved = json.loads((self.state_dir / "p3-state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["schema"], P3_STATE_SCHEMA)
        self.assertEqual(saved["status"], "completed")
        self.assertTrue((self.state_dir / "p3-history.jsonl").is_file())

    @patch("cleantool.p3._environment", return_value=_env_ok())
    def test_reboot_exit_code_is_completed_but_not_success_without_flag(self, _env) -> None:
        service = self._service(launcher=lambda _op: {"status": "completed", "exit_code": 3010})
        service.start(P3_OPERATION_ID, confirmed=True)
        service.wait(5)
        status = service.status()
        self.assertEqual(status["state"], "completed")
        self.assertTrue(status["last"]["reboot_required"])
        self.assertEqual(status["last"]["exit_code"], 3010)

    @patch("cleantool.p3._environment", return_value=_env_ok())
    def test_nonzero_exit_is_failure(self, _env) -> None:
        service = self._service(launcher=lambda _op: {"status": "completed", "exit_code": 5})
        service.start(P3_OPERATION_ID, confirmed=True)
        service.wait(5)
        status = service.status()
        self.assertEqual(status["state"], "failed")
        self.assertFalse(status["last"]["reboot_required"])
        self.assertIn("5", status["last"]["message"])

    @patch("cleantool.p3._environment", return_value=_env_ok())
    def test_uac_cancel_is_not_success(self, _env) -> None:
        service = self._service(launcher=lambda _op: {"status": "cancelled", "exit_code": None})
        service.start(P3_OPERATION_ID, confirmed=True)
        service.wait(5)
        status = service.status()
        self.assertEqual(status["state"], "cancelled")
        self.assertIsNone(status["last"]["exit_code"])
        self.assertFalse(status["last"]["deleted_anything"])

    def test_reconcile_turns_stale_starting_into_unknown(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        stale = {
            "schema": P3_STATE_SCHEMA,
            "status": "running",
            "run_id": "run-old",
            "started_at": "2026-01-01T00:00:00Z",
        }
        (self.state_dir / "p3-state.json").write_text(json.dumps(stale), encoding="utf-8")
        service = self._service()
        status = service.status()
        self.assertEqual(status["state"], "unknown")
        self.assertIn("结果未知", status["last"]["message"])
        self.assertFalse(status["last"]["deleted_anything"])

    def test_unwritable_state_directory_rejects_before_launch(self) -> None:
        blocker = self.base / "not-a-dir"
        blocker.write_text("x", encoding="utf-8")
        service = P3Service(state_dir=blocker, launcher=lambda _op: {"status": "completed", "exit_code": 0})
        with patch("cleantool.p3._environment", return_value=_env_ok()):
            result = service.start(P3_OPERATION_ID, confirmed=True)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "STATE_UNWRITABLE")

    def test_environment_reports_elevated_as_unsupported(self) -> None:
        with patch("cleantool.p3.is_elevated", return_value=True):
            env = _environment()
        self.assertFalse(env["can_run"])
        self.assertIn("ALREADY_ELEVATED", [item["code"] for item in env["reasons"]])

    def _environment_with_policy(self, policy: tuple[bool, str]) -> dict:
        fake_dism = self.base / "dism.exe"
        fake_dism.write_bytes(b"")
        with patch("cleantool.p3.is_elevated", return_value=False):
            with patch("cleantool.p3.dism_path", return_value=fake_dism):
                with patch("cleantool.p3.uac_prompt_policy", return_value=policy):
                    return _environment()

    def test_environment_blocks_when_uac_is_disabled(self) -> None:
        env = self._environment_with_policy((False, "UAC_DISABLED"))
        self.assertFalse(env["can_run"])
        self.assertIn("UAC_DISABLED", [item["code"] for item in env["reasons"]])

    def test_environment_blocks_when_admin_prompt_is_disabled(self) -> None:
        env = self._environment_with_policy((False, "UAC_PROMPT_DISABLED"))
        self.assertFalse(env["can_run"])
        self.assertIn("UAC_PROMPT_DISABLED", [item["code"] for item in env["reasons"]])

    def test_environment_fails_closed_when_uac_policy_is_unknown(self) -> None:
        env = self._environment_with_policy((False, "UAC_POLICY_UNKNOWN"))
        self.assertFalse(env["can_run"])
        self.assertIn("UAC_POLICY_UNKNOWN", [item["code"] for item in env["reasons"]])

    def test_environment_allows_when_uac_prompt_is_available(self) -> None:
        env = self._environment_with_policy((True, ""))
        self.assertTrue(env["can_run"])
        self.assertEqual(env["reasons"], [])

    def test_dism_path_ignores_a_changed_systemroot_environment(self) -> None:
        with patch.dict(os.environ, {"SystemRoot": r"C:\Users\Public\evil"}):
            path = dism_path()
        self.assertEqual(path, system32_dir() / "dism.exe")
        self.assertNotIn("evil", str(path).lower())


class P3SafetyTest(unittest.TestCase):
    def test_p3_module_has_no_delete_move_or_shell_primitives(self) -> None:
        source = Path("cleantool/p3.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        banned_names = {
            "remove",
            "unlink",
            "rmtree",
            "move",
            "movefileexw",
            "deletefilew",
            "removedirectoryw",
            "system",
            "popen",
            "run",
            "call",
            "check_call",
            "check_output",
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = ""
                if isinstance(func, ast.Attribute):
                    name = func.attr
                elif isinstance(func, ast.Name):
                    name = func.id
                self.assertNotIn(name.lower(), banned_names, f"forbidden call in p3.py: {name}")
        self.assertNotIn("shell=True", source)
        self.assertNotIn("subprocess", source)

    def test_p3_cli_exposes_only_fixed_operation(self) -> None:
        from cleantool.cli import build_parser

        parser = build_parser()
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["p3-dism", "--operation", "anything"])
        args = parser.parse_args(["p3-dism", "--apply"])
        self.assertEqual(args.operation, P3_OPERATION_ID)

    def test_cli_apply_without_confirm_rejects_without_launching(self) -> None:
        from cleantool.cli import main

        base = Path("build") / f"_p3cli_{uuid.uuid4().hex[:8]}"
        base.mkdir(parents=True, exist_ok=True)
        try:
            out = io.StringIO()
            with patch("cleantool.p3._environment", return_value=_env_ok()):
                with contextlib.redirect_stdout(out):
                    code = main(["p3-dism", "--apply", "--state-dir", str(base)])
            self.assertEqual(code, 1)
            self.assertIn("CONFIRMATION_REQUIRED", out.getvalue())
        finally:
            shutil.rmtree(base, ignore_errors=True)


class P3ScanServiceIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path("build") / f"_p3svc_{uuid.uuid4().hex[:8]}"
        self.base.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.base, ignore_errors=True)

    @patch("cleantool.p3._environment", return_value=_env_ok())
    def test_service_reserves_cleanup_slot_and_releases_it(self, _env) -> None:
        service = ScanService(
            index_dir=str(self.base / "index"),
            quarantine_root=str(self.base / "quarantine"),
            load_cache=False,
            p3_state_dir=str(self.base / "p3"),
            p3_launcher=lambda _op: {"status": "completed", "exit_code": 0},
        )
        self.assertTrue(service.p3_status()["can_start"])
        result = service.p3_start(P3_OPERATION_ID, confirmed=True)
        self.assertEqual(result["status"], "started")
        deadline = __import__("time").monotonic() + 5
        while __import__("time").monotonic() < deadline:
            if not service.p3_status()["running"]:
                break
            __import__("time").sleep(0.02)
        status = service.p3_status()
        self.assertEqual(status["state"], "completed")
        self.assertFalse(status["cleanup_busy"])
        self.assertFalse(status["deleted_anything"])


if __name__ == "__main__":
    unittest.main()

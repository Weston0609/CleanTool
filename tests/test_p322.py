from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cleantool.p322 import NpmCacheService, P322_OPERATION_ID


class FakeRunner:
    def __init__(self, *, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.calls: list[tuple[list[str], dict]] = []
        self.exc: Exception | None = None

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr=self.stderr)


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p322tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("p322-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class NpmCacheServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = _temp_dir()
        self.root = self._ctx.__enter__()
        self.node = self.root / "node.exe"
        self.npm = self.root / "node_modules" / "npm" / "bin" / "npm-cli.js"
        self.npm.parent.mkdir(parents=True)
        self.node.write_text("", encoding="utf-8")
        self.npm.write_text("", encoding="utf-8")
        self.cache = self.root / "npm-cache"
        self.cache.mkdir()
        self.env = {
            "LOCALAPPDATA": str(self.root),
            "APPDATA": str(self.root),
            "npm_config_cache": str(self.cache),
        }

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def _service(self, runner=None, *, elevated=False, **kwargs) -> NpmCacheService:
        return NpmCacheService(
            env=self.env,
            node_exe=str(self.node),
            npm_cli=str(self.npm),
            runner=runner or FakeRunner(),
            elevated=lambda: elevated,
            **kwargs,
        )

    def test_status_reports_available_and_fixed_argv(self) -> None:
        runner = FakeRunner()
        status = self._service(runner).status()
        self.assertTrue(status["available"])
        self.assertEqual(status["operation_id"], P322_OPERATION_ID)
        self.assertEqual(status["argv"][2:], ["cache", "clean", "--force"])
        self.assertEqual(status["cache_path"], str(self.cache))
        self.assertFalse(status["deleted_anything"])
        self.assertEqual(runner.calls, [])

    def test_plan_does_not_run_the_runner(self) -> None:
        runner = FakeRunner()
        result = self._service(runner).plan()
        self.assertEqual(result["status"], "planned")
        self.assertFalse(result["external_command"])
        self.assertEqual(runner.calls, [])

    def test_apply_requires_confirmation(self) -> None:
        runner = FakeRunner()
        result = self._service(runner).clean(apply=True, confirmed=False)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "CONFIRMATION_REQUIRED")
        self.assertEqual(runner.calls, [])

    def test_apply_runs_fixed_argv_without_shell(self) -> None:
        runner = FakeRunner(stdout="cleaned")
        result = self._service(runner).clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["external_command"])
        self.assertFalse(result["deleted_anything"])
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(len(runner.calls), 1)
        argv, kwargs = runner.calls[0]
        self.assertEqual(argv[0], str(self.node))
        self.assertEqual(argv[1], str(self.npm))
        self.assertEqual(argv[2:], ["cache", "clean", "--force"])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["cwd"], str(self.node.parent))
        self.assertEqual(kwargs["env"]["npm_config_cache"], str(self.cache))
        self.assertEqual(kwargs["env"]["CLEANTOOL_NODE_EXE"], str(self.node))

    def test_apply_strips_node_injection_environment(self) -> None:
        self.env["node_options"] = "--require evil.js"
        self.env["NODE_PATH"] = str(self.root / "evil-modules")
        runner = FakeRunner(stdout="cleaned")
        result = self._service(runner).clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "completed")
        _, kwargs = runner.calls[0]
        child_env = {str(key).upper() for key in kwargs["env"]}
        self.assertNotIn("NODE_OPTIONS", child_env)
        self.assertNotIn("NODE_PATH", child_env)

    def test_nonzero_exit_fails_without_retry(self) -> None:
        runner = FakeRunner(returncode=2, stderr="bad")
        result = self._service(runner).clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["code"], "NPM_EXIT_NONZERO")
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(len(runner.calls), 1)

    def test_timeout_fails_without_retry(self) -> None:
        runner = FakeRunner()
        runner.exc = subprocess.TimeoutExpired(["node"], 1)
        result = self._service(runner).clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["code"], "TIMEOUT")
        self.assertEqual(len(runner.calls), 1)

    def test_elevated_is_rejected_before_running(self) -> None:
        runner = FakeRunner()
        result = self._service(runner, elevated=True).clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "ELEVATED")
        self.assertEqual(runner.calls, [])

    def test_missing_node_disables_the_operation(self) -> None:
        service = NpmCacheService(
            env={"LOCALAPPDATA": str(self.root)},
            node_exe=str(self.root / "missing.exe"),
            npm_cli=str(self.npm),
            runner=FakeRunner(),
            elevated=lambda: False,
        )
        with mock.patch("cleantool.p322.shutil.which", return_value=None):
            status = service.status()
        self.assertFalse(status["available"])
        self.assertEqual(status["node_path"], "")
        self.assertIn("NODE_NOT_FOUND", [reason["code"] for reason in status["reasons"]])

    def test_long_output_is_truncated_to_tail(self) -> None:
        runner = FakeRunner(stdout="x" * 5000, stderr="y" * 5000)
        result = self._service(runner).clean(apply=True, confirmed=True)
        self.assertEqual(len(result["stdout_tail"]), 4000)
        self.assertTrue(result["stdout_truncated"])
        self.assertEqual(len(result["stderr_tail"]), 4000)
        self.assertTrue(result["stderr_truncated"])

    def test_audit_log_is_jsonl(self) -> None:
        log_dir = self.root / "state"
        runner = FakeRunner()
        self._service(runner, state_dir=log_dir).clean(apply=True, confirmed=True)
        lines = (log_dir / "p322.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["schema"], "cleantool.p322.npm_clean.v1")
        self.assertFalse(record["deleted_anything"])


class P322SchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        import jsonschema

        self.jsonschema = jsonschema
        root = Path(__file__).resolve().parent.parent
        self.status_schema = json.loads(
            (root / "schemas" / "p322.status.v1.schema.json").read_text(encoding="utf-8")
        )
        self.result_schema = json.loads(
            (root / "schemas" / "p322.npm_clean.v1.schema.json").read_text(encoding="utf-8")
        )
        self._ctx = _temp_dir()
        self.root = self._ctx.__enter__()
        self.node = self.root / "node.exe"
        self.npm = self.root / "node_modules" / "npm" / "bin" / "npm-cli.js"
        self.npm.parent.mkdir(parents=True)
        self.node.write_text("", encoding="utf-8")
        self.npm.write_text("", encoding="utf-8")
        self.cache = self.root / "npm-cache"
        self.cache.mkdir()
        self.env = {
            "LOCALAPPDATA": str(self.root),
            "APPDATA": str(self.root),
            "npm_config_cache": str(self.cache),
        }

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def _service(self, runner=None, *, elevated=False) -> NpmCacheService:
        return NpmCacheService(
            env=self.env,
            node_exe=str(self.node),
            npm_cli=str(self.npm),
            runner=runner or FakeRunner(),
            elevated=lambda: elevated,
        )

    def test_status_and_results_match_schemas(self) -> None:
        status = self._service().status()
        self.jsonschema.validate(status, self.status_schema)
        planned = self._service().plan()
        self.jsonschema.validate(planned, self.result_schema)
        completed = self._service(FakeRunner(stdout="ok")).clean(apply=True, confirmed=True)
        self.jsonschema.validate(completed, self.result_schema)
        rejected = self._service(elevated=True).plan()
        self.jsonschema.validate(rejected, self.result_schema)
        self.assertEqual(rejected["status"], "rejected")


if __name__ == "__main__":
    unittest.main()

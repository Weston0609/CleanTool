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

from cleantool.p322_pip import PIP_OPERATION_ID, PipCacheService, _decode_output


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


class ProbeRunner:
    def __init__(
        self,
        *,
        version_returncode: int = 0,
        version_stdout: str = "pip 24.0 from C:\\Python\\Lib\\site-packages\\pip (python 3.12)",
        cache_returncode: int = 0,
        cache_stdout: str = "",
        exc: Exception | None = None,
    ) -> None:
        self.version_returncode = version_returncode
        self.version_stdout = version_stdout
        self.cache_returncode = cache_returncode
        self.cache_stdout = cache_stdout
        self.exc = exc
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        if self.exc is not None:
            raise self.exc
        if "--version" in argv:
            return SimpleNamespace(returncode=self.version_returncode, stdout=self.version_stdout, stderr="")
        if "dir" in argv:
            return SimpleNamespace(returncode=self.cache_returncode, stdout=self.cache_stdout, stderr="")
        raise AssertionError(f"unexpected probe argv: {argv}")


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p322piptmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("pip-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class PipCacheServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = _temp_dir()
        self.root = self._ctx.__enter__()
        self.python = self.root / "python.exe"
        self.python.write_text("", encoding="utf-8")
        self.cache = self.root / "pip-cache"
        self.cache.mkdir()
        self.env = {"PATH": str(self.root)}

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def _service(self, *, runner=None, probe=None, elevated=False, **kwargs) -> PipCacheService:
        return PipCacheService(
            env=self.env,
            python_exe=str(self.python),
            runner=runner or FakeRunner(),
            probe_runner=probe or ProbeRunner(cache_stdout=str(self.cache)),
            elevated=lambda: elevated,
            **kwargs,
        )

    def test_status_uses_python_without_launcher_flag(self) -> None:
        status = self._service().status()
        self.assertTrue(status["available"])
        self.assertEqual(status["operation_id"], PIP_OPERATION_ID)
        self.assertEqual(status["launcher_kind"], "python")
        self.assertEqual(status["argv"][:2], [str(self.python), "-m"])
        self.assertNotIn("-3", status["argv"])
        self.assertEqual(status["pip_version"], "24.0")
        self.assertEqual(status["cache_path"], str(self.cache))
        self.assertFalse(status["deleted_anything"])

    def test_py_launcher_uses_fixed_dash_three(self) -> None:
        py = self.root / "py.exe"
        py.write_text("", encoding="utf-8")
        service = PipCacheService(
            env=self.env,
            python_exe=str(py),
            runner=FakeRunner(),
            probe_runner=ProbeRunner(cache_stdout=str(self.cache)),
            elevated=lambda: False,
        )
        status = service.status()
        self.assertEqual(status["launcher_kind"], "py")
        self.assertEqual(status["argv"][:3], [str(py), "-3", "-m"])
        self.assertEqual(status["argv"][-2:], ["cache", "purge"])

    def test_missing_python_disables_operation(self) -> None:
        service = PipCacheService(
            env={"PATH": str(self.root / "empty")},
            python_exe=str(self.root / "missing.exe"),
            runner=FakeRunner(),
            probe_runner=ProbeRunner(),
            elevated=lambda: False,
        )
        with mock.patch("cleantool.p322_pip.shutil.which", return_value=None):
            status = service.status()
        self.assertFalse(status["available"])
        self.assertEqual(status["interpreter_path"], "")
        self.assertIn("PYTHON_NOT_FOUND", [reason["code"] for reason in status["reasons"]])

    def test_missing_pip_disables_operation(self) -> None:
        probe = ProbeRunner(version_returncode=1, version_stdout="", cache_stdout=str(self.cache))
        status = self._service(probe=probe).status()
        self.assertFalse(status["available"])
        self.assertIn("PIP_NOT_AVAILABLE", [reason["code"] for reason in status["reasons"]])

    def test_probe_timeout_disables_operation(self) -> None:
        probe = ProbeRunner(exc=subprocess.TimeoutExpired(["py"], 1))
        status = self._service(probe=probe).status()
        self.assertFalse(status["available"])
        self.assertIn("PIP_PROBE_TIMEOUT", [reason["code"] for reason in status["reasons"]])

    def test_elevated_is_rejected_before_probe_or_run(self) -> None:
        runner = FakeRunner()
        probe = ProbeRunner(cache_stdout=str(self.cache))
        service = self._service(runner=runner, probe=probe, elevated=True)
        status = service.status()
        self.assertFalse(status["available"])
        self.assertTrue(status["elevated"])
        self.assertEqual(probe.calls, [])
        result = service.clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "ELEVATED")
        self.assertEqual(runner.calls, [])

    def test_plan_does_not_run_purge(self) -> None:
        runner = FakeRunner()
        result = self._service(runner=runner).plan()
        self.assertEqual(result["status"], "planned")
        self.assertFalse(result["external_command"])
        self.assertEqual(runner.calls, [])

    def test_apply_requires_confirmation(self) -> None:
        runner = FakeRunner()
        result = self._service(runner=runner).clean(apply=True, confirmed=False)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["code"], "CONFIRMATION_REQUIRED")
        self.assertEqual(runner.calls, [])

    def test_apply_runs_fixed_argv_without_shell(self) -> None:
        runner = FakeRunner(stdout="Files removed: 1")
        result = self._service(runner=runner).clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["external_command"])
        self.assertFalse(result["deleted_anything"])
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(len(runner.calls), 1)
        argv, kwargs = runner.calls[0]
        self.assertEqual(argv[:2], [str(self.python), "-m"])
        self.assertEqual(argv[-2:], ["cache", "purge"])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["cwd"], str(self.python.parent))
        self.assertEqual(kwargs["env"]["PIP_DISABLE_PIP_VERSION_CHECK"], "1")
        self.assertEqual(kwargs["env"]["PIP_NO_INPUT"], "1")

    def test_apply_strips_python_injection_environment(self) -> None:
        self.env["PYTHONPATH"] = str(self.root / "evil-modules")
        self.env["pythonhome"] = str(self.root / "fake-python")
        self.env["PYTHONSTARTUP"] = str(self.root / "startup.py")
        runner = FakeRunner(stdout="Files removed: 1")
        result = self._service(runner=runner).clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "completed")
        _, kwargs = runner.calls[0]
        child_env = {str(key).upper() for key in kwargs["env"]}
        self.assertNotIn("PYTHONPATH", child_env)
        self.assertNotIn("PYTHONHOME", child_env)
        self.assertNotIn("PYTHONSTARTUP", child_env)

    def test_nonzero_exit_fails_without_retry(self) -> None:
        runner = FakeRunner(returncode=2, stderr="bad")
        result = self._service(runner=runner).clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["code"], "PIP_EXIT_NONZERO")
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(len(runner.calls), 1)

    def test_timeout_fails_without_retry(self) -> None:
        runner = FakeRunner()
        runner.exc = subprocess.TimeoutExpired(["pip"], 1)
        result = self._service(runner=runner).clean(apply=True, confirmed=True)
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["code"], "TIMEOUT")
        self.assertEqual(len(runner.calls), 1)

    def test_long_output_is_truncated_to_tail(self) -> None:
        runner = FakeRunner(stdout="x" * 5000, stderr="y" * 5000)
        result = self._service(runner=runner).clean(apply=True, confirmed=True)
        self.assertEqual(len(result["stdout_tail"]), 4000)
        self.assertTrue(result["stdout_truncated"])
        self.assertEqual(len(result["stderr_tail"]), 4000)
        self.assertTrue(result["stderr_truncated"])

    def test_audit_log_is_jsonl(self) -> None:
        log_dir = self.root / "state"
        runner = FakeRunner()
        self._service(runner=runner, state_dir=log_dir).clean(apply=True, confirmed=True)
        lines = (log_dir / "p322-pip.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["schema"], "cleantool.p322.pip_clean.v1")
        self.assertFalse(record["deleted_anything"])


class P322PipSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        import jsonschema

        self.jsonschema = jsonschema
        root = Path(__file__).resolve().parent.parent
        self.status_schema = json.loads(
            (root / "schemas" / "p322.pip_status.v1.schema.json").read_text(encoding="utf-8")
        )
        self.result_schema = json.loads(
            (root / "schemas" / "p322.pip_clean.v1.schema.json").read_text(encoding="utf-8")
        )
        self._ctx = _temp_dir()
        self.root = self._ctx.__enter__()
        self.python = self.root / "python.exe"
        self.python.write_text("", encoding="utf-8")
        self.cache = self.root / "pip-cache"
        self.cache.mkdir()

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def _service(self, *, runner=None, elevated=False) -> PipCacheService:
        return PipCacheService(
            env={"PATH": str(self.root)},
            python_exe=str(self.python),
            runner=runner or FakeRunner(),
            probe_runner=ProbeRunner(cache_stdout=str(self.cache)),
            elevated=lambda: elevated,
        )


    def test_output_decoder_accepts_gbk_and_utf8(self) -> None:
        text = r"d:\清理工具\build\pip-e2e\cache"
        self.assertEqual(_decode_output(text.encode("gbk")), text)
        self.assertEqual(_decode_output(text.encode("utf-8")), text)
        self.assertEqual(_decode_output(text), text)
        self.assertEqual(_decode_output(b"\xff"), "\ufffd")

    def test_status_and_results_match_schemas(self) -> None:
        status = self._service().status()
        self.jsonschema.validate(status, self.status_schema)
        planned = self._service().plan()
        self.jsonschema.validate(planned, self.result_schema)
        completed = self._service(runner=FakeRunner(stdout="ok")).clean(apply=True, confirmed=True)
        self.jsonschema.validate(completed, self.result_schema)
        rejected = self._service(elevated=True).plan()
        self.jsonschema.validate(rejected, self.result_schema)
        self.assertEqual(rejected["status"], "rejected")


if __name__ == "__main__":
    unittest.main()

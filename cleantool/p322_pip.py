"""P3.2.2 第二个增量：只调用 pip 官方 cache purge。

边界与 npm 增量相同：固定解释器解析、固定 argv、无 shell、无路径输入、
默认预览、显式确认、非提权、超时不重试、输出截断、deleted_anything=false。
额外约束：只接受 py.exe -3 或 PATH 上的 python.exe/python3.exe；不扫描注册表，
不递归搜索磁盘，不自动安装 pip，不把 pip 缓存写入隔离区。
"""
from __future__ import annotations

import json
import locale
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .auditlog import append_json_line
from .p3 import is_elevated
from .paths import is_reparse_point, normalize_path
from .version import TOOL_VERSION

PIP_OPERATION_ID = "PIP_CACHE_PURGE"
PIP_RESULT_SCHEMA = "cleantool.p322.pip_clean.v1"
PIP_STATUS_SCHEMA = "cleantool.p322.pip_status.v1"
PIP_LOG_SCHEMA = "cleantool.p322.pip_log.v1"
PIP_ARGUMENTS: tuple[str, ...] = (
    "-m",
    "pip",
    "--disable-pip-version-check",
    "--no-input",
    "cache",
    "purge",
)
# The interpreter would import modules supplied by these variables before
# ``-m pip``; a cleaner must not let the caller's environment replace pip.
_CHILD_ENV_DENY = frozenset({"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE"})
DEFAULT_TIMEOUT_SECONDS = 300
PROBE_TIMEOUT_SECONDS = 15
MAX_OUTPUT_CHARS = 4000
_LAUNCHER_ARGS: tuple[str, ...] = ("-3",)
_PIP_GLOBAL_ARGS: tuple[str, ...] = ("--disable-pip-version-check", "--no-input")

Runner = Callable[..., subprocess.CompletedProcess[str]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _decode_output(value: object) -> str:
    """Decode subprocess output without trusting one code page.

    pip writes Chinese paths in the console code page (cp936 on this host) when
    stdout is a pipe; decoding those bytes as UTF-8 used to turn the path into
    replacement characters. Try UTF-8 first, then the active locale and mbcs.
    Fake runners in tests may return str, which is passed through unchanged.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if not isinstance(value, (bytes, bytearray)):
        return str(value)
    data = bytes(value)
    encodings = ["utf-8", "gb18030", locale.getpreferredencoding(False)]
    seen: set[str] = set()
    for encoding in encodings:
        key = encoding.lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", "replace")


def _tail(text: str, limit: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    value = text or ""
    if len(value) <= limit:
        return value, False
    return value[-limit:], True


def _env_value(env: Mapping[str, str], key: str) -> str:
    direct = env.get(key)
    if direct is not None:
        return direct
    lowered = key.lower()
    for name, value in env.items():
        if str(name).lower() == lowered:
            return str(value)
    return ""


def _interpreter_candidates(env: Mapping[str, str]) -> list[tuple[Path, str]]:
    values: list[tuple[Path, str]] = []
    override = _env_value(env, "CLEANTOOL_PIP_PYTHON")
    if override:
        path = Path(override)
        values.append((path, "py" if path.name.lower() == "py.exe" else "python"))
    system_root = _env_value(env, "SystemRoot") or _env_value(env, "WINDIR")
    if system_root:
        values.append((Path(system_root) / "py.exe", "py"))
    path_value = _env_value(env, "PATH")
    for name in ("py.exe", "python.exe", "python3.exe"):
        found = shutil.which(name, path=path_value)
        if found:
            kind = "py" if name.lower() == "py.exe" else "python"
            values.append((Path(found), kind))
    result: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for candidate, kind in values:
        try:
            normalized = Path(normalize_path(str(candidate)))
        except Exception:  # noqa: BLE001 - malformed env is not fatal
            continue
        key = os.path.normcase(str(normalized))
        if key in seen:
            continue
        seen.add(key)
        result.append((normalized, kind))
    return result


def _regular_file(path: Path) -> bool:
    try:
        return path.is_file() and not is_reparse_point(str(path))
    except OSError:
        return False


def _base_argv(path: Path, kind: str) -> list[str]:
    argv = [str(path)]
    if kind == "py":
        argv.extend(_LAUNCHER_ARGS)
    argv.extend(("-m", "pip"))
    argv.extend(_PIP_GLOBAL_ARGS)
    return argv


class PipCacheService:
    """固定 pip 命令的预览/执行/审计包装。"""

    def __init__(
        self,
        *,
        env: Optional[Mapping[str, str]] = None,
        python_exe: Optional[str] = None,
        runner: Optional[Runner] = None,
        probe_runner: Optional[Runner] = None,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        probe_timeout_seconds: int = PROBE_TIMEOUT_SECONDS,
        state_dir: Optional[os.PathLike[str] | str] = None,
        elevated: Optional[Callable[[], bool]] = None,
    ) -> None:
        base_env = dict(os.environ if env is None else env)
        if python_exe:
            base_env["CLEANTOOL_PIP_PYTHON"] = str(python_exe)
        self._env = base_env
        self._runner = runner or subprocess.run
        self._probe_runner = probe_runner or self._runner
        self._timeout = max(1, int(timeout_seconds))
        self._probe_timeout = max(1, int(probe_timeout_seconds))
        self._state_dir = Path(state_dir) if state_dir else None
        self._elevated = elevated or is_elevated

    def _runner_env(self) -> dict[str, str]:
        env = {
            str(key): str(value)
            for key, value in self._env.items()
            if str(key).upper() not in _CHILD_ENV_DENY
        }
        env.setdefault("PIP_DISABLE_PIP_VERSION_CHECK", "1")
        env.setdefault("PIP_NO_INPUT", "1")
        env.setdefault("NO_COLOR", "1")
        return env

    def _run_probe(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        return self._probe_runner(
            argv,
            timeout=self._probe_timeout,
            env=self._runner_env(),
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            text=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def _probe(self, path: Path, kind: str) -> dict[str, Any]:
        base = _base_argv(path, kind)
        version_argv = [*base, "--version"]
        cache_argv = [*base, "cache", "dir"]
        try:
            version = self._run_probe(version_argv, path.parent)
        except subprocess.TimeoutExpired:
            return {
                "available": False,
                "pip_version": "",
                "cache_path": "",
                "cache_exists": False,
                "reasons": [{"code": "PIP_PROBE_TIMEOUT", "message": f"pip 探测超过 {self._probe_timeout} 秒；已停止等待。"}],
                "probe_argv": version_argv,
            }
        except OSError as exc:
            return {
                "available": False,
                "pip_version": "",
                "cache_path": "",
                "cache_exists": False,
                "reasons": [{"code": "PIP_PROBE_FAILED", "message": f"无法启动 pip 探测：{type(exc).__name__}: {exc}"}],
                "probe_argv": version_argv,
            }
        version_stdout = _decode_output(version.stdout)
        version_stderr = _decode_output(version.stderr)
        if version.returncode != 0:
            detail = _tail(version_stderr or version_stdout or "")[0].strip()
            return {
                "available": False,
                "pip_version": "",
                "cache_path": "",
                "cache_exists": False,
                "reasons": [{"code": "PIP_NOT_AVAILABLE", "message": "该 Python 没有可用的 pip。" + (f" {detail}" if detail else "")}],
                "probe_argv": version_argv,
            }
        match = re.search(r"pip\s+([0-9][^\s]*)", version_stdout)
        pip_version = match.group(1) if match else ""
        try:
            cache = self._run_probe(cache_argv, path.parent)
        except subprocess.TimeoutExpired:
            return {
                "available": False,
                "pip_version": pip_version,
                "cache_path": "",
                "cache_exists": False,
                "reasons": [{"code": "PIP_CACHE_DIR_TIMEOUT", "message": f"pip cache dir 超过 {self._probe_timeout} 秒；已停止等待。"}],
                "probe_argv": cache_argv,
            }
        except OSError as exc:
            return {
                "available": False,
                "pip_version": pip_version,
                "cache_path": "",
                "cache_exists": False,
                "reasons": [{"code": "PIP_CACHE_DIR_FAILED", "message": f"无法读取 pip 缓存目录：{type(exc).__name__}: {exc}"}],
                "probe_argv": cache_argv,
            }
        cache_stdout = _decode_output(cache.stdout)
        cache_stderr = _decode_output(cache.stderr)
        cache_path = ""
        for line in cache_stdout.splitlines():
            if line.strip():
                cache_path = line.strip()
                break
        if cache.returncode != 0 or not cache_path:
            detail = _tail(cache_stderr or cache_stdout or "")[0].strip()
            return {
                "available": False,
                "pip_version": pip_version,
                "cache_path": "",
                "cache_exists": False,
                "reasons": [{"code": "PIP_CACHE_DIR_UNAVAILABLE", "message": "pip 没有返回缓存目录。" + (f" {detail}" if detail else "")}],
                "probe_argv": cache_argv,
            }
        try:
            cache_exists = Path(cache_path).is_dir()
        except OSError:
            cache_exists = False
        return {
            "available": True,
            "pip_version": pip_version,
            "cache_path": cache_path,
            "cache_exists": cache_exists,
            "reasons": [],
            "probe_argv": cache_argv,
        }

    # -- discovery ----------------------------------------------------
    def resolve(self) -> dict[str, Any]:
        reasons: list[dict[str, str]] = []
        selected: Optional[Path] = None
        kind = ""
        for candidate, candidate_kind in _interpreter_candidates(self._env):
            if _regular_file(candidate):
                selected = candidate
                kind = candidate_kind
                break
        if selected is None:
            reasons.append(
                {
                    "code": "PYTHON_NOT_FOUND",
                    "message": "找不到 py.exe 或 python.exe；请安装 Python 3，或设置 CLEANTOOL_PIP_PYTHON。",
                }
            )
            return {
                "available": False,
                "interpreter_path": "",
                "launcher_kind": "",
                "pip_version": "",
                "cache_path": "",
                "cache_exists": False,
                "argv": [],
                "probe_argv": [],
                "elevated": bool(self._elevated()),
                "reasons": reasons,
            }
        base = _base_argv(selected, kind)
        command_argv = [*base, "cache", "purge"]
        elevated = bool(self._elevated())
        if elevated:
            reasons.append({"code": "ELEVATED", "message": "当前进程已提升；P3.2.2 不会在管理员进程中运行 pip。"})
            return {
                "available": False,
                "interpreter_path": str(selected),
                "launcher_kind": kind,
                "pip_version": "",
                "cache_path": "",
                "cache_exists": False,
                "argv": command_argv,
                "probe_argv": [],
                "elevated": True,
                "reasons": reasons,
            }
        probe = self._probe(selected, kind)
        return {
            "available": bool(probe["available"]),
            "interpreter_path": str(selected),
            "launcher_kind": kind,
            "pip_version": probe.get("pip_version", ""),
            "cache_path": probe.get("cache_path", ""),
            "cache_exists": bool(probe.get("cache_exists")),
            "argv": command_argv,
            "probe_argv": list(probe.get("probe_argv") or []),
            "elevated": False,
            "reasons": list(probe.get("reasons") or []),
        }

    def status(self) -> dict[str, Any]:
        resolved = self.resolve()
        return {
            "schema": PIP_STATUS_SCHEMA,
            "tool_version": TOOL_VERSION,
            "operation_id": PIP_OPERATION_ID,
            **resolved,
            "timeout_seconds": self._timeout,
            "probe_timeout_seconds": self._probe_timeout,
            "deleted_anything": False,
        }

    # -- preview / execute -------------------------------------------
    def _result(self, status: str, code: str, message: str, resolved: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema": PIP_RESULT_SCHEMA,
            "tool_version": TOOL_VERSION,
            "operation_id": PIP_OPERATION_ID,
            "status": status,
            "code": code,
            "message": message,
            "applied": False,
            "argv": list(resolved.get("argv") or []),
            "probe_argv": list(resolved.get("probe_argv") or []),
            "interpreter_path": resolved.get("interpreter_path", ""),
            "launcher_kind": resolved.get("launcher_kind", ""),
            "pip_version": resolved.get("pip_version", ""),
            "cache_path": resolved.get("cache_path", ""),
            "cache_exists": bool(resolved.get("cache_exists")),
            "elevated": bool(resolved.get("elevated")),
            "exit_code": None,
            "duration_ms": None,
            "stdout_tail": "",
            "stderr_tail": "",
            "stdout_truncated": False,
            "stderr_truncated": False,
            "timeout_seconds": self._timeout,
            "probe_timeout_seconds": self._probe_timeout,
            "external_command": False,
            "deleted_anything": False,
        }

    def plan(self) -> dict[str, Any]:
        resolved = self.resolve()
        if resolved["elevated"]:
            return self._result(
                "rejected",
                "ELEVATED",
                "当前进程已提升；P3.2.2 不请求管理员权限，也不会在提升进程中运行 pip。",
                resolved,
            )
        if not resolved["available"]:
            reasons = resolved.get("reasons") or []
            code = str(reasons[0].get("code")) if reasons else "PIP_NOT_AVAILABLE"
            message = str(reasons[0].get("message")) if reasons else "未找到可用的 pip；不会猜测或下载。"
            return self._result("rejected", code, message, resolved)
        return self._result(
            "planned",
            "OK",
            "将运行 pip 官方 cache purge；不会直接删除文件。",
            resolved,
        )

    def clean(self, *, apply: bool = False, confirmed: bool = False) -> dict[str, Any]:
        planned = self.plan()
        if planned["status"] != "planned":
            return planned
        if apply and not confirmed:
            return self._result(
                "rejected",
                "CONFIRMATION_REQUIRED",
                "执行 pip 缓存清理需要显式确认。",
                self.resolve(),
            )
        if not apply:
            return planned

        resolved = self.resolve()
        if not resolved["available"]:
            return self._result("rejected", "PIP_NOT_AVAILABLE", "pip 在执行前变得不可用；未执行。", resolved)
        started = time.monotonic()
        started_at = _utc_now()
        try:
            completed = self._runner(
                list(resolved["argv"]),
                timeout=self._timeout,
                env=self._runner_env(),
                cwd=str(Path(resolved["interpreter_path"]).parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                text=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            result = self._result(
                "timeout",
                "TIMEOUT",
                f"pip 命令超过 {self._timeout} 秒，已停止等待；不会重试。",
                resolved,
            )
            result.update(
                {
                    "applied": True,
                    "external_command": True,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "stdout_tail": _tail(_decode_output(exc.stdout))[0],
                    "stderr_tail": _tail(_decode_output(exc.stderr))[0],
                }
            )
            self._log(result)
            return result
        except OSError as exc:
            result = self._result(
                "failed",
                "LAUNCH_FAILED",
                f"无法启动 pip 命令：{type(exc).__name__}: {exc}",
                resolved,
            )
            result.update({"applied": True, "external_command": True})
            self._log(result)
            return result

        stdout_tail, stdout_cut = _tail(_decode_output(completed.stdout))
        stderr_tail, stderr_cut = _tail(_decode_output(completed.stderr))
        ok = completed.returncode == 0
        result = self._result(
            "completed" if ok else "failed",
            "OK" if ok else "PIP_EXIT_NONZERO",
            "pip cache purge 已完成。" if ok else f"pip 命令退出码 {completed.returncode}；不会重试。",
            resolved,
        )
        result.update(
            {
                "applied": True,
                "external_command": True,
                "started_at": started_at,
                "finished_at": _utc_now(),
                "exit_code": completed.returncode,
                "duration_ms": int((time.monotonic() - started) * 1000),
                "stdout_tail": stdout_tail,
                "stderr_tail": stderr_tail,
                "stdout_truncated": stdout_cut,
                "stderr_truncated": stderr_cut,
            }
        )
        self._log(result)
        return result

    # -- audit --------------------------------------------------------
    def _log(self, result: dict[str, Any]) -> None:
        if self._state_dir is None:
            return
        try:
            append_json_line(self._state_dir / "p322-pip.log", result)
        except OSError:
            # Audit failure must not change the command outcome.
            return

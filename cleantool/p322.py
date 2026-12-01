"""P3.2.2 第一个增量：只调用 npm 官方 cache clean。

设计边界（与 P3.2 规格一致）：
- 只解析 node.exe 与 npm-cli.js，不经过 shell，不接受用户输入拼接参数。
- 固定 argv：node.exe npm-cli.js cache clean --force；没有路径参数。
- 默认只预览；显式 apply + confirmed 才执行。
- 以管理员身份运行、找不到 node/npm、超时或不确认时一律拒绝执行。
- 不重试；stdout/stderr 只保留末尾片段；deleted_anything 恒为 false。
- npm 可能删除它自己的缓存，因此结果用 external_command 标注“外部命令已执行”，
  不把 npm 内部行为计入本工具的文件删除入口。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from .auditlog import append_json_line
from .p3 import is_elevated
from .paths import is_reparse_point, normalize_path
from .version import TOOL_VERSION

P322_OPERATION_ID = "NPM_CACHE_CLEAN"
P322_RESULT_SCHEMA = "cleantool.p322.npm_clean.v1"
P322_STATUS_SCHEMA = "cleantool.p322.status.v1"
P322_LOG_SCHEMA = "cleantool.p322.log.v1"
NPM_ARGUMENTS: tuple[str, ...] = ("cache", "clean", "--force")
DEFAULT_TIMEOUT_SECONDS = 300
MAX_OUTPUT_CHARS = 4000
# Node honours these variables before npm-cli.js runs.  A cleaner must not
# execute arbitrary JavaScript supplied by the caller's environment; the
# fixed command line is only as fixed as the process that interprets it.
_CHILD_ENV_DENY = frozenset({"NODE_OPTIONS", "NODE_PATH"})

Runner = Callable[..., subprocess.CompletedProcess[str]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tail(text: str, limit: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    value = text or ""
    if len(value) <= limit:
        return value, False
    return value[-limit:], True


def _cache_candidates(env: Mapping[str, str]) -> list[Path]:
    values: list[Path] = []
    for key in ("npm_config_cache", "NPM_CONFIG_CACHE"):
        raw = env.get(key)
        if raw:
            values.append(Path(raw))
    local = env.get("LOCALAPPDATA")
    roaming = env.get("APPDATA")
    if local:
        values.append(Path(local) / "npm-cache")
    if roaming:
        values.append(Path(roaming) / "npm-cache")
    result: list[Path] = []
    seen: set[str] = set()
    for value in values:
        try:
            normalized = Path(normalize_path(str(value)))
        except Exception:  # noqa: BLE001 - malformed cache config is not fatal
            continue
        key = os.path.normcase(str(normalized))
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def _node_candidates(env: Mapping[str, str]) -> list[Path]:
    values: list[Path] = []
    override = env.get("CLEANTOOL_NODE_EXE")
    if override:
        values.append(Path(override))
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        base = env.get(key)
        if base:
            values.append(Path(base) / "nodejs" / "node.exe")
    local = env.get("LOCALAPPDATA")
    if local:
        values.append(Path(local) / "Programs" / "nodejs" / "node.exe")
    path_value = env.get("PATH")
    found = shutil.which("node.exe", path=path_value) or shutil.which("node", path=path_value)
    if found:
        values.append(Path(found))
    result: list[Path] = []
    seen: set[str] = set()
    for value in values:
        try:
            normalized = Path(normalize_path(str(value)))
        except Exception:  # noqa: BLE001
            continue
        key = os.path.normcase(str(normalized))
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def _npm_cli_candidates(node: Optional[Path], env: Mapping[str, str]) -> list[Path]:
    values: list[Path] = []
    override = env.get("CLEANTOOL_NPM_CLI")
    if override:
        values.append(Path(override))
    if node is not None:
        values.append(node.parent / "node_modules" / "npm" / "bin" / "npm-cli.js")
        values.append(node.parent / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js")
    local = env.get("LOCALAPPDATA")
    roaming = env.get("APPDATA")
    if local:
        values.append(local + r"\Programs\nodejs\node_modules\npm\bin\npm-cli.js")
    if roaming:
        values.append(roaming + r"\npm\node_modules\npm\bin\npm-cli.js")
    result: list[Path] = []
    seen: set[str] = set()
    for value in values:
        try:
            normalized = Path(normalize_path(str(value)))
        except Exception:  # noqa: BLE001
            continue
        key = os.path.normcase(str(normalized))
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
    return result


def _regular_file(path: Path) -> bool:
    try:
        return path.is_file() and not is_reparse_point(str(path))
    except OSError:
        return False


class NpmCacheService:
    """固定 npm 命令的预览/执行/审计包装。"""

    def __init__(
        self,
        *,
        env: Optional[Mapping[str, str]] = None,
        node_exe: Optional[str] = None,
        npm_cli: Optional[str] = None,
        runner: Optional[Runner] = None,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        state_dir: Optional[os.PathLike[str] | str] = None,
        elevated: Optional[Callable[[], bool]] = None,
    ) -> None:
        base_env = dict(os.environ if env is None else env)
        if node_exe:
            base_env["CLEANTOOL_NODE_EXE"] = str(node_exe)
        if npm_cli:
            base_env["CLEANTOOL_NPM_CLI"] = str(npm_cli)
        self._env = base_env
        self._runner = runner or subprocess.run
        self._timeout = max(1, int(timeout_seconds))
        self._state_dir = Path(state_dir) if state_dir else None
        self._elevated = elevated or is_elevated

    def _runner_env(self) -> dict[str, str]:
        env = {
            str(key): str(value)
            for key, value in self._env.items()
            if str(key).upper() not in _CHILD_ENV_DENY
        }
        # Keep the official command offline-ish and quiet: no update check,
        # no funding/audit network calls, and stable non-colour output.
        env.setdefault("npm_config_update_notifier", "false")
        env.setdefault("npm_config_fund", "false")
        env.setdefault("npm_config_audit", "false")
        env.setdefault("NO_COLOR", "1")
        return env

    # -- discovery ----------------------------------------------------
    def resolve(self) -> dict[str, Any]:
        reasons: list[dict[str, str]] = []
        node: Optional[Path] = None
        for candidate in _node_candidates(self._env):
            if _regular_file(candidate):
                node = candidate
                break
        if node is None:
            reasons.append(
                {
                    "code": "NODE_NOT_FOUND",
                    "message": "找不到 node.exe；请安装 Node.js 或设置 CLEANTOOL_NODE_EXE。",
                }
            )
        npm_cli: Optional[Path] = None
        for candidate in _npm_cli_candidates(node, self._env):
            if _regular_file(candidate):
                npm_cli = candidate
                break
        if npm_cli is None:
            reasons.append(
                {
                    "code": "NPM_CLI_NOT_FOUND",
                    "message": "找不到 npm-cli.js；请安装 npm 或设置 CLEANTOOL_NPM_CLI。",
                }
            )
        cache_path = ""
        for candidate in _cache_candidates(self._env):
            if cache_path == "":
                cache_path = str(candidate)
            try:
                if candidate.is_dir():
                    cache_path = str(candidate)
                    break
            except OSError:
                continue
        cache_exists = False
        if cache_path:
            try:
                cache_exists = Path(cache_path).is_dir()
            except OSError:
                cache_exists = False
        return {
            "available": node is not None and npm_cli is not None,
            "node_path": str(node) if node else "",
            "npm_cli_path": str(npm_cli) if npm_cli else "",
            "cache_path": cache_path,
            "cache_exists": cache_exists,
            "elevated": bool(self._elevated()),
            "argv": [str(node), str(npm_cli), *NPM_ARGUMENTS] if node and npm_cli else [],
            "reasons": reasons,
        }

    def status(self) -> dict[str, Any]:
        resolved = self.resolve()
        return {
            "schema": P322_STATUS_SCHEMA,
            "tool_version": TOOL_VERSION,
            "operation_id": P322_OPERATION_ID,
            **resolved,
            "timeout_seconds": self._timeout,
            "deleted_anything": False,
        }

    # -- preview / execute -------------------------------------------
    def _result(self, status: str, code: str, message: str, resolved: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema": P322_RESULT_SCHEMA,
            "tool_version": TOOL_VERSION,
            "operation_id": P322_OPERATION_ID,
            "status": status,
            "code": code,
            "message": message,
            "applied": False,
            "argv": list(resolved.get("argv") or []),
            "node_path": resolved.get("node_path", ""),
            "npm_cli_path": resolved.get("npm_cli_path", ""),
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
            "external_command": False,
            "deleted_anything": False,
        }

    def plan(self) -> dict[str, Any]:
        resolved = self.resolve()
        if not resolved["available"]:
            return self._result(
                "rejected",
                "NPM_NOT_AVAILABLE",
                "未找到 node.exe 或 npm-cli.js；P3.2.2 不会猜测或下载 npm。",
                resolved,
            )
        if resolved["elevated"]:
            return self._result(
                "rejected",
                "ELEVATED",
                "当前进程已提升；P3.2.2 不请求管理员权限，也不会在提升进程中运行 npm。",
                resolved,
            )
        result = self._result(
            "planned",
            "OK",
            "将运行 npm 官方 cache clean --force；不会直接删除文件。",
            resolved,
        )
        result["argv"] = list(resolved["argv"])
        return result

    def clean(self, *, apply: bool = False, confirmed: bool = False) -> dict[str, Any]:
        planned = self.plan()
        if planned["status"] != "planned":
            return planned
        if apply and not confirmed:
            return self._result(
                "rejected",
                "CONFIRMATION_REQUIRED",
                "执行 npm 缓存清理需要显式确认。",
                self.resolve(),
            )
        if not apply:
            return planned

        resolved = self.resolve()
        if not resolved["available"]:
            return self._result(
                "rejected",
                "NPM_NOT_AVAILABLE",
                "未找到 node.exe 或 npm-cli.js；P3.2.2 不会猜测或下载 npm。",
                resolved,
            )
        if resolved["elevated"]:
            return self._result(
                "rejected",
                "ELEVATED",
                "当前进程已提升；P3.2.2 不请求管理员权限，也不会在提升进程中运行 npm。",
                resolved,
            )
        started = time.monotonic()
        started_at = _utc_now()
        try:
            completed = self._runner(
                list(resolved["argv"]),
                timeout=self._timeout,
                env=self._runner_env(),
                cwd=str(Path(resolved["node_path"]).parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            result = self._result(
                "timeout",
                "TIMEOUT",
                f"npm 命令超过 {self._timeout} 秒，已停止等待；不会重试。",
                resolved,
            )
            result.update(
                {
                    "applied": True,
                    "external_command": True,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "stdout_tail": _tail(str(exc.stdout or ""))[0],
                    "stderr_tail": _tail(str(exc.stderr or ""))[0],
                }
            )
            self._log(result)
            return result
        except OSError as exc:
            result = self._result(
                "failed",
                "LAUNCH_FAILED",
                f"无法启动 npm 命令：{type(exc).__name__}: {exc}",
                resolved,
            )
            result.update({"applied": True, "external_command": True})
            self._log(result)
            return result

        stdout_tail, stdout_cut = _tail(completed.stdout or "")
        stderr_tail, stderr_cut = _tail(completed.stderr or "")
        ok = completed.returncode == 0
        result = self._result(
            "completed" if ok else "failed",
            "OK" if ok else "NPM_EXIT_NONZERO",
            "npm cache clean 已完成。" if ok else f"npm 命令退出码 {completed.returncode}；不会重试。",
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
            append_json_line(self._state_dir / "p322.log", result)
        except OSError:
            # Audit failure must not change the command outcome.
            return

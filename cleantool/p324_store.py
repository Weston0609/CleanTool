"""P3.4：开发包管理器缓存入口（scoop / yarn / pnpm）与剩余黄色规则只读路线页。

设计边界（沿用 P3.2.2）：
- 固定 argv，不经过 shell，不接受用户输入拼接参数。
- 默认只预览；`--apply --confirm <TOKEN>` 才执行；不重试。
- 拒绝管理员进程；固定超时；stdout/stderr 只保留末尾片段。
- `deleted_anything` 恒为 false，结果用 `external_command=true` 标注第三方命令。
- 找不到可执行文件/脚本时返回 unavailable，不猜路径、不下载任何东西。
- 只读路线页（PackageRouteMap）只统计大小，不删除、不隔离、不写 manifest。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from .auditlog import append_json_line
from .p3 import is_elevated
from .paths import is_reparse_point
from .version import TOOL_VERSION

P324_STATUS_SCHEMA = "cleantool.p324.status.v1"
P324_RESULT_SCHEMA = "cleantool.p324.store_clean.v1"
P324_ROUTE_SCHEMA = "cleantool.p324.route_map.v1"
P324_COVERAGE_SCHEMA = "cleantool.p324.coverage.v1"
P324_LOG_SCHEMA = "cleantool.p324.log.v1"
DEFAULT_TIMEOUT_SECONDS = 300
MAX_OUTPUT_CHARS = 4000
MAX_MEASURE_FILES = 20000
MEASURE_SECONDS = 2.0
_CHILD_ENV_DENY = frozenset({"NODE_OPTIONS", "NODE_PATH", "PSMODULEPATH"})

MANAGERS: dict[str, dict[str, Any]] = {
    "scoop": {
        "operation_id": "SCOOP_CACHE_CLEAN",
        "title": "Scoop 下载缓存",
        "arguments": ("cache", "rm", "*"),
    },
    "yarn": {
        "operation_id": "YARN_CACHE_CLEAN",
        "title": "Yarn 全局缓存",
        "arguments": ("cache", "clean"),
    },
    "pnpm": {
        "operation_id": "PNPM_STORE_PRUNE",
        "title": "pnpm 内容寻址存储",
        "arguments": ("store", "prune"),
    },
}

Runner = Callable[..., subprocess.CompletedProcess[str]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tail(text: str, limit: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    value = text or ""
    if len(value) <= limit:
        return value, False
    return value[-limit:], True


_ENV_TOKEN = re.compile(r"%([A-Za-z0-9_]+)%")


def _expand(value: str, env: Mapping[str, str]) -> str:
    by_upper = {str(key).upper(): str(raw) for key, raw in env.items()}

    def _replace(match: "re.Match[str]") -> str:
        name = match.group(1).upper()
        if name in by_upper:
            return by_upper[name]
        if name in {"SYSTEMDRIVE", "HOMEDRIVE"}:
            base = by_upper.get("SYSTEMROOT") or by_upper.get("WINDIR") or by_upper.get("USERPROFILE") or ""
            drive = os.path.splitdrive(base)[0] or os.path.splitdrive(os.path.abspath(base))[0]
            if drive:
                return drive
        return match.group(0)

    return _ENV_TOKEN.sub(_replace, str(value))


def _path_candidates(raw: list[str], env: Mapping[str, str]) -> list[Path]:
    result: list[Path] = []
    seen: set[str] = set()
    for item in raw:
        if not item:
            continue
        expanded = _expand(item, env)
        if "%" in expanded:
            continue
        try:
            path = Path(os.path.expanduser(expanded))
        except (OSError, ValueError):
            continue
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return result


def _regular_file(path: Path) -> bool:
    try:
        return path.is_file() and not is_reparse_point(str(path))
    except OSError:
        return False


def _path_dirs(env: Mapping[str, str]) -> list[Path]:
    dirs: list[Path] = []
    for raw in str(env.get("PATH", "") or "").split(os.pathsep):
        raw = raw.strip().strip('"')
        if not raw:
            continue
        try:
            dirs.append(Path(raw))
        except (OSError, ValueError):
            continue
    return dirs


def _find_on_path(name: str, env: Mapping[str, str], suffixes: tuple[str, ...]) -> Optional[Path]:
    for directory in _path_dirs(env):
        for suffix in suffixes:
            candidate = directory / f"{name}{suffix}"
            if _regular_file(candidate):
                return candidate
    return None


def _node_path(env: Mapping[str, str]) -> Optional[Path]:
    explicit = str(env.get("CLEANTOOL_NODE_EXE", "") or "")
    if explicit:
        candidate = Path(explicit)
        if _regular_file(candidate):
            return candidate
    return _find_on_path("node", env, (".exe", ""))


def _powershell_path(env: Mapping[str, str]) -> Optional[Path]:
    explicit = str(env.get("CLEANTOOL_POWERSHELL_EXE", "") or "")
    if explicit:
        candidate = Path(explicit)
        if _regular_file(candidate):
            return candidate
    system_root = str(env.get("SystemRoot", "") or r"C:\Windows")
    candidate = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if _regular_file(candidate):
        return candidate
    return _find_on_path("powershell", env, (".exe",))


def measure_tree(path: Path, *, max_files: int = MAX_MEASURE_FILES, seconds: float = MEASURE_SECONDS) -> tuple[int, int, bool]:
    """有界只读统计；返回 (bytes, files, truncated)。失败按 0 处理。"""
    started = time.monotonic()
    total_bytes = 0
    total_files = 0
    truncated = False
    stack = [path]
    while stack:
        if total_files >= max_files or (time.monotonic() - started) > seconds:
            truncated = True
            break
        current = stack.pop()
        try:
            with os.scandir(current) as iterator:
                for entry in iterator:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                            total_files += 1
                    except OSError:
                        continue
                    if total_files >= max_files or (time.monotonic() - started) > seconds:
                        truncated = True
                        break
        except OSError:
            continue
    return total_bytes, total_files, truncated


class StoreCacheService:
    """单类覆盖 scoop / yarn / pnpm 三个固定官方命令。"""

    def __init__(
        self,
        manager: str,
        *,
        env: Optional[Mapping[str, str]] = None,
        runner: Optional[Runner] = None,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        state_dir: Optional[os.PathLike[str] | str] = None,
        elevated: Optional[Callable[[], bool]] = None,
        node_exe: Optional[str] = None,
        script: Optional[str] = None,
    ) -> None:
        key = str(manager).strip().lower()
        if key not in MANAGERS:
            raise ValueError(f"unknown manager: {manager!r}")
        self.manager = key
        base_env = dict(os.environ if env is None else env)
        if node_exe:
            base_env["CLEANTOOL_NODE_EXE"] = str(node_exe)
        if script:
            base_env["CLEANTOOL_P324_SCRIPT"] = str(script)
        self._env = base_env
        self._runner = runner or subprocess.run
        self._timeout = max(1, int(timeout_seconds))
        self._state_dir = Path(state_dir) if state_dir else None
        self._elevated = elevated or is_elevated

    # -- discovery ----------------------------------------------------
    @property
    def operation_id(self) -> str:
        return str(MANAGERS[self.manager]["operation_id"])

    @property
    def title(self) -> str:
        return str(MANAGERS[self.manager]["title"])

    def _script_candidates(self) -> list[Path]:
        env = self._env
        explicit = str(env.get("CLEANTOOL_P324_SCRIPT", "") or "")
        if self.manager == "scoop":
            raw = [
                explicit,
                "%SCOOP%\\apps\\scoop\\current\\bin\\scoop.ps1",
                "%USERPROFILE%\\scoop\\apps\\scoop\\current\\bin\\scoop.ps1",
                "%USERPROFILE%\\scoop\\shims\\..\\apps\\scoop\\current\\bin\\scoop.ps1",
            ]
        elif self.manager == "yarn":
            raw = [
                explicit,
                "%LOCALAPPDATA%\\Yarn\\bin\\yarn.js",
                "%APPDATA%\\npm\\node_modules\\yarn\\bin\\yarn.js",
                "%ProgramFiles%\\nodejs\\node_modules\\yarn\\bin\\yarn.js",
                "%ProgramFiles%\\nodejs\\node_modules\\corepack\\shims\\yarn.js",
            ]
        else:  # pnpm
            raw = [
                explicit,
                "%APPDATA%\\npm\\node_modules\\pnpm\\bin\\pnpm.cjs",
                "%APPDATA%\\npm\\node_modules\\pnpm\\bin\\pnpm.mjs",
                "%LOCALAPPDATA%\\pnpm\\pnpm.cjs",
                "%LOCALAPPDATA%\\pnpm\\pnpm.mjs",
                "%ProgramFiles%\\nodejs\\node_modules\\pnpm\\bin\\pnpm.cjs",
            ]
        return _path_candidates(raw, env)

    def _cache_candidates(self) -> list[Path]:
        env = self._env
        if self.manager == "scoop":
            raw = ["%SCOOP_CACHE%", "%SCOOP%\\cache", "%USERPROFILE%\\scoop\\cache"]
        elif self.manager == "yarn":
            raw = ["%YARN_CACHE_FOLDER%", "%LOCALAPPDATA%\\Yarn\\Cache"]
        else:
            # pnpm 的 store 位置由它自己解析（可能是项目内 .pnpm-store），
            # 本工具不猜；只有显式设置 PNPM_STORE_PATH 时才展示。
            raw = ["%PNPM_STORE_PATH%"]
        return _path_candidates(raw, env)

    def resolve(self) -> dict[str, Any]:
        reasons: list[dict[str, str]] = []
        env = self._env
        argv: list[str] = []
        node_path = ""
        script_path = ""
        if self.manager == "scoop":
            powershell = _powershell_path(env)
            script = next((p for p in self._script_candidates() if _regular_file(p)), None)
            if powershell is None:
                reasons.append({"code": "POWERSHELL_NOT_FOUND", "message": "找不到 powershell.exe。"})
            if script is None:
                reasons.append({"code": "SCOOP_NOT_FOUND", "message": "找不到 scoop.ps1；请先安装 scoop。"})
            if powershell is not None and script is not None:
                raw_script = str(script)
                if any(ch in raw_script for ch in ("\r", "\n", "\x00")):
                    reasons.append({"code": "INVALID_SCRIPT_PATH", "message": "scoop.ps1 路径包含非法控制字符。"})
                else:
                    # PowerShell single-quoted string escapes literal ' as ''
                    escaped = raw_script.replace("'", "''")
                    command = f"& '{escaped}' cache rm '*'"
                    argv = [
                        str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command,
                    ]
                    script_path = raw_script
        else:
            node = _node_path(env)
            script = next((p for p in self._script_candidates() if _regular_file(p)), None)
            if node is None:
                reasons.append({"code": "NODE_NOT_FOUND", "message": "找不到 node.exe；请安装 Node.js。"})
            if script is None:
                label = "yarn.js" if self.manager == "yarn" else "pnpm 的 cjs/mjs 入口"
                reasons.append({"code": "SCRIPT_NOT_FOUND", "message": f"找不到 {label}；请先安装 {self.manager}。"})
            if node is not None and script is not None:
                argv = [str(node), str(script), *MANAGERS[self.manager]["arguments"]]
                node_path = str(node)
                script_path = str(script)

        cache_path = ""
        cache_exists = False
        for candidate in self._cache_candidates():
            if cache_path == "":
                cache_path = str(candidate)
            try:
                if candidate.is_dir():
                    cache_path = str(candidate)
                    cache_exists = True
                    break
            except OSError:
                continue
        cache_note = ""
        if self.manager == "pnpm" and not cache_path:
            cache_note = "store 位置由 pnpm 自己决定（可用 pnpm store path 查看），本工具不猜。"
        return {
            "manager": self.manager,
            "available": bool(argv),
            "node_path": node_path,
            "script_path": script_path,
            "cache_path": cache_path,
            "cache_exists": cache_exists,
            "cache_note": cache_note,
            "elevated": bool(self._elevated()),
            "argv": argv,
            "reasons": reasons,
        }

    def status(self) -> dict[str, Any]:
        resolved = self.resolve()
        cache_bytes, cache_files, truncated = (0, 0, False)
        if resolved["cache_exists"] and resolved["cache_path"]:
            cache_bytes, cache_files, truncated = measure_tree(Path(resolved["cache_path"]))
        return {
            "schema": P324_STATUS_SCHEMA,
            "tool_version": TOOL_VERSION,
            "operation_id": self.operation_id,
            **resolved,
            "cache_bytes": cache_bytes,
            "cache_files": cache_files,
            "cache_measured_truncated": truncated,
            "timeout_seconds": self._timeout,
            "deleted_anything": False,
        }

    # -- preview / execute -------------------------------------------
    def _result(self, status: str, code: str, message: str, resolved: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema": P324_RESULT_SCHEMA,
            "tool_version": TOOL_VERSION,
            "manager": self.manager,
            "operation_id": self.operation_id,
            "status": status,
            "code": code,
            "message": message,
            "applied": False,
            "argv": list(resolved.get("argv") or []),
            "node_path": resolved.get("node_path", ""),
            "script_path": resolved.get("script_path", ""),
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
                "STORE_NOT_AVAILABLE",
                f"未找到 {self.manager} 的官方命令；P3.4 不会猜测路径或下载工具。",
                resolved,
            )
        if resolved["elevated"]:
            return self._result(
                "rejected",
                "ELEVATED",
                "当前进程已提升；P3.4 不请求管理员权限，也不会在提升进程中运行包管理器。",
                resolved,
            )
        return self._result(
            "planned",
            "OK",
            f"将运行 {self.manager} 官方缓存命令；不会直接删除文件。",
            resolved,
        )

    def _runner_env(self) -> dict[str, str]:
        env = {
            str(key): str(value)
            for key, value in self._env.items()
            if str(key).upper() not in _CHILD_ENV_DENY
        }
        env.setdefault("NO_COLOR", "1")
        env.setdefault("CI", "1")
        return env

    def clean(self, *, apply: bool = False, confirmed: bool = False) -> dict[str, Any]:
        planned = self.plan()
        if planned["status"] != "planned":
            return planned
        if apply and not confirmed:
            return self._result(
                "rejected",
                "CONFIRMATION_REQUIRED",
                f"执行 {self.title} 清理需要显式确认（--confirm {self.operation_id}）。",
                self.resolve(),
            )
        if not apply:
            return planned

        resolved = self.resolve()
        if not resolved["available"]:
            return self._result(
                "rejected",
                "STORE_NOT_AVAILABLE",
                f"未找到 {self.manager} 的官方命令；P3.4 不会猜测路径或下载工具。",
                resolved,
            )
        if resolved["elevated"]:
            return self._result(
                "rejected",
                "ELEVATED",
                "当前进程已提升；P3.4 不请求管理员权限，也不会在提升进程中运行包管理器。",
                resolved,
            )
        started = time.monotonic()
        started_at = _utc_now()
        try:
            completed = self._runner(
                list(resolved["argv"]),
                timeout=self._timeout,
                env=self._runner_env(),
                cwd=str(Path(resolved["script_path"]).parent),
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
                f"{self.manager} 命令超过 {self._timeout} 秒，已停止等待；不会重试。",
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
                f"无法启动 {self.manager} 命令：{type(exc).__name__}: {exc}",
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
            "OK" if ok else "EXIT_NONZERO",
            f"{self.manager} 缓存命令已完成。" if ok else f"{self.manager} 命令退出码 {completed.returncode}；不会重试。",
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

    def _log(self, result: dict[str, Any]) -> None:
        if self._state_dir is None:
            return
        try:
            append_json_line(self._state_dir / "p324.log", result)
        except OSError:
            return



# 20 条黄色规则的唯一归属账本：每条要么有可执行入口，要么有只读路线。
# kind 取值：p321_quarantine（隔离/回档）、p322_command（npm/pip 官方命令）、
# p324_command（scoop/yarn/pnpm 官方命令）、p3_cmdlet（DO 固定 cmdlet）、read_only_route（只展示）。
YELLOW_RULE_COVERAGE: dict[str, dict[str, str]] = {
    "YELLOW-CHROME-AI-1": {"kind": "p321_quarantine", "entry": "p321-clean / 谨慎区清理（P3.2.1）"},
    "YELLOW-CHROME-AI-2": {"kind": "p321_quarantine", "entry": "p321-clean / 谨慎区清理（P3.2.1）"},
    "YELLOW-CHROME-AI-3": {"kind": "p321_quarantine", "entry": "p321-clean / 谨慎区清理（P3.2.1）"},
    "YELLOW-VSCODE-CACHEDDATA": {"kind": "p321_quarantine", "entry": "p321-clean / 谨慎区清理（P3.2.1）"},
    "YELLOW-VSCODE-LOGS": {"kind": "p321_quarantine", "entry": "p321-clean / 谨慎区清理（P3.2.1）"},
    "YELLOW-VSCODE-CRASHPAD": {"kind": "p321_quarantine", "entry": "p321-clean / 谨慎区清理（P3.2.1）"},
    "YELLOW-NPM-CACHE": {"kind": "p322_command", "entry": "p322-clean --confirm NPM_CACHE_CLEAN / npm 缓存页"},
    "YELLOW-PIP-CACHE": {"kind": "p322_command", "entry": "p322-pip-clean --confirm PIP_CACHE_PURGE / pip 缓存页"},
    "YELLOW-SCOOP-CACHE": {"kind": "p324_command", "entry": "p324-clean --manager scoop --confirm SCOOP_CACHE_CLEAN / 开发缓存页"},
    "YELLOW-YARN-CACHE": {"kind": "p324_command", "entry": "p324-clean --manager yarn --confirm YARN_CACHE_CLEAN / 开发缓存页"},
    "YELLOW-PNPM-STORE": {"kind": "p324_command", "entry": "p324-clean --manager pnpm --confirm PNPM_STORE_PRUNE / 开发缓存页"},
    "YELLOW-DELIVERY-OPT": {"kind": "p3_cmdlet", "entry": "p323-clean --confirm DELIVERY_OPTIMIZATION_CACHE / DO 缓存页"},
    "YELLOW-WU-DOWNLOAD": {"kind": "read_only_route", "entry": "p324-map / 开发缓存页只读路线"},
    "YELLOW-DELIVERY-OPT-NET": {"kind": "read_only_route", "entry": "p324-map / 开发缓存页只读路线"},
    "YELLOW-WU-LOG": {"kind": "read_only_route", "entry": "p324-map / 开发缓存页只读路线"},
    "YELLOW-CBS-LOG": {"kind": "read_only_route", "entry": "p324-map / 开发缓存页只读路线"},
    "YELLOW-DISM-LOG": {"kind": "read_only_route", "entry": "p324-map / 开发缓存页只读路线"},
    "YELLOW-WINDOWS-OLD": {"kind": "read_only_route", "entry": "p324-map / 开发缓存页只读路线"},
    "YELLOW-OLD-APP-LOCAL": {"kind": "read_only_route", "entry": "p324-map / 开发缓存页只读路线"},
    "YELLOW-OLD-APP-ROAMING": {"kind": "read_only_route", "entry": "p324-map / 开发缓存页只读路线"},
    "YELLOW-SPOTIFY-STORAGE": {"kind": "read_only_route", "entry": "p324-map / 开发缓存页只读路线"},
}

COVERAGE_KINDS = ("p321_quarantine", "p322_command", "p324_command", "p3_cmdlet", "read_only_route")


def coverage() -> dict[str, Any]:
    """返回全部黄色规则的归属账本；未知/缺项都显式列出，不静默。"""
    counts = {kind: 0 for kind in COVERAGE_KINDS}
    rules: list[dict[str, str]] = []
    for rule_id, item in YELLOW_RULE_COVERAGE.items():
        kind = item["kind"]
        counts[kind] = counts.get(kind, 0) + 1
        rules.append({"rule_id": rule_id, "kind": kind, "entry": item["entry"]})
    return {
        "schema": P324_COVERAGE_SCHEMA,
        "tool_version": TOOL_VERSION,
        "total": len(YELLOW_RULE_COVERAGE),
        "counts": counts,
        "rules": rules,
        "deleted_anything": False,
    }


def coverage_gaps(yellow_rule_ids: Iterable[str]) -> list[str]:
    """有规则却没登记归属，或登记了不存在的规则，都算缺口。"""
    known = set(YELLOW_RULE_COVERAGE)
    return sorted(set(yellow_rule_ids) ^ known)


ROUTE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "rules": ["YELLOW-WU-DOWNLOAD", "YELLOW-DELIVERY-OPT-NET"],
        "title": "Windows 更新下载缓存",
        "paths": ["%SystemRoot%\\SoftwareDistribution\\Download"],
        "why": "当前没有经本项目验证的官方 CLI；Delivery Optimization 走 P3.2.3 的固定 cmdlet。",
        "advice": "设置 → 系统 → 存储 → 临时文件 → Windows 更新清理；DO 缓存用 DO 页签。",
        "executable": False,
    },
    {
        "rules": ["YELLOW-WU-LOG", "YELLOW-CBS-LOG", "YELLOW-DISM-LOG"],
        "title": "Windows 组件与更新日志",
        "paths": ["%SystemRoot%\\Logs\\WindowsUpdate", "%SystemRoot%\\Logs\\CBS", "%SystemRoot%\\Logs\\DISM"],
        "why": "日志被服务占用，删除需要提权且可能影响排障；本工具只展示大小。",
        "advice": "需要空间时用 cleanmgr 的“Windows 更新清理”，不要手工删 CBS/DISM 日志。",
        "executable": False,
    },
    {
        "rules": ["YELLOW-WINDOWS-OLD"],
        "title": "旧 Windows 安装（Windows.old）",
        "paths": ["%SystemDrive%\\Windows.old"],
        "why": "删除会失去回退到上一版本的能力，且有 10 天保留窗口；本工具不提供入口。",
        "advice": "设置 → 系统 → 存储 → 清理建议 → 以前的 Windows 安装。",
        "executable": False,
    },
    {
        "rules": ["YELLOW-OLD-APP-LOCAL", "YELLOW-OLD-APP-ROAMING"],
        "title": "疑似卸载残留的应用数据",
        "paths": ["%LOCALAPPDATA%", "%APPDATA%"],
        "measure": False,
        "why": "无法可靠判断哪个目录属于已卸载应用；误删会丢失配置或登录状态。",
        "advice": "先在“应用和功能”确认已卸载，再按目录名人工核对后自行处理。",
        "executable": False,
    },
    {
        "rules": [
            "YELLOW-SPOTIFY-STORAGE",
        ],
        "title": "Spotify 离线与音频缓存（只读）",
        "paths": [
            r"%LOCALAPPDATA%\Spotify\Storage",
        ],
        "why": "Spotify 离线歌曲分片与音频缓存由应用自身管理，直接删除可能导致离线内容异常；本工具只统计大小。",
        "advice": "在 Spotify 设置 → 存储 中执行“清除缓存”。",
        "executable": False,
    },
)


def route_map(*, env: Optional[Mapping[str, str]] = None, measure: bool = True) -> dict[str, Any]:
    """剩余黄色规则的只读路线页。只统计大小，不删除任何东西。"""
    base_env = dict(os.environ if env is None else env)
    routes: list[dict[str, Any]] = []
    for definition in ROUTE_DEFINITIONS:
        paths: list[dict[str, Any]] = []
        for raw in definition["paths"]:
            resolved = _expand(raw, base_env)
            exists = False
            size_bytes = 0
            files = 0
            truncated = False
            if "%" not in resolved:
                candidate = Path(resolved)
                try:
                    exists = candidate.exists()
                except OSError:
                    exists = False
                if exists and measure and definition.get("measure", True):
                    try:
                        size_bytes, files, truncated = measure_tree(candidate)
                    except OSError:
                        pass
            paths.append(
                {
                    "path": resolved,
                    "exists": exists,
                    "bytes": size_bytes,
                    "files": files,
                    "measured_truncated": truncated,
                }
            )
        routes.append(
            {
                "rules": list(definition["rules"]),
                "title": definition["title"],
                "paths": paths,
                "why": definition["why"],
                "advice": definition["advice"],
                "executable": bool(definition["executable"]),
            }
        )
    return {
        "schema": P324_ROUTE_SCHEMA,
        "tool_version": TOOL_VERSION,
        "routes": routes,
        "coverage": coverage(),
        "measured": bool(measure),
        "deleted_anything": False,
    }

"""P3.2.3 Delivery Optimization cache cleanup via a fixed Microsoft cmdlet.

Hard boundaries:
- The only files deleted are Delivery Optimization cache entries managed by
  Microsoft's DeliveryOptimization PowerShell module.  The main GUI and scan
  code stay non-elevated and never touch a cache path directly.
- The fixed script is a constant.  No path, FileId, glob, or user-supplied
  argument is accepted; the operation id is a closed set of one value.
- Only an elevated Microsoft-signed powershell.exe is launched, through the
  Windows "runas" verb, one UAC prompt per operation.  This module has no
  delete/move primitive of its own.
- Pinned files are intentionally left alone.  Deletion cannot be undone and
  the result is never part of the four quarantine byte counters.
- DRY-RUN is the default at the CLI; a separate exact confirmation is required.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .auditlog import append_text_line
from .logs import default_data_dir
from .p3 import is_elevated, system32_dir, system_drive_root, uac_prompt_policy
from .version import TOOL_VERSION

P323_OPERATION_ID = "DELIVERY_OPTIMIZATION_CACHE"
P323_STATE_SCHEMA = "cleantool.p323.state.v1"
P323_PREVIEW_SCHEMA = "cleantool.p323.preview.v1"
P323_RESULT_SCHEMA = "cleantool.p323.operation.v1"
P323_STATE_DIR_NAME = "p323"

P323_PROBE_SCRIPT = (
    "$env:PSModulePath=\"$env:SystemRoot\\System32\\WindowsPowerShell\\v1.0\\Modules\"; "
    "if (Get-Command DeliveryOptimization\\Delete-DeliveryOptimizationCache -ErrorAction SilentlyContinue) "
    "{ 'AVAILABLE' } else { 'MISSING' }"
)
P323_CLEAN_SCRIPT = (
    "$ErrorActionPreference='Stop'; "
    "$env:PSModulePath=\"$env:SystemRoot\\System32\\WindowsPowerShell\\v1.0\\Modules\"; "
    "Import-Module \"$env:SystemRoot\\System32\\WindowsPowerShell\\v1.0\\Modules\\DeliveryOptimization\" -ErrorAction Stop; "
    "DeliveryOptimization\\Delete-DeliveryOptimizationCache -Force"
)
P323_ARGUMENTS = (
    "-NoLogo",
    "-NoProfile",
    "-NonInteractive",
    "-Command",
    P323_CLEAN_SCRIPT,
)
P323_OPERATION = {
    "id": P323_OPERATION_ID,
    "title": "Delivery Optimization 缓存清理（官方 cmdlet）",
    "exe_name": "powershell.exe",
    "arguments": " ".join(P323_ARGUMENTS),
    "estimated_minutes": "1–5",
    "requires_admin": True,
    "can_rollback": False,
    "cancel_supported": False,
    "official_only": True,
    "impact": "只删除未固定的 Delivery Optimization 缓存；固定文件保留；Windows 可能在需要时重新下载；删除不可回档。",
}

_UAC_CANCELLED = 1223
_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SW_SHOWNORMAL = 1
_WAIT_INFINITE = 0xFFFFFFFF
_PROBE_TIMEOUT_SECONDS = 20
_UAC_REASON_MESSAGES = {
    "UAC_DISABLED": "Windows UAC 已禁用（EnableLUA != 1）；P3.2.3 要求每次操作单独 UAC 确认，已禁用。",
    "UAC_PROMPT_DISABLED": "Windows 设置为不提示管理员提权（ConsentPromptBehaviorAdmin=0）；无法保证每次操作单独 UAC 确认，已禁用。",
    "UAC_POLICY_UNKNOWN": "无法读取 Windows UAC 策略；按 fail-closed 禁用。",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def default_state_dir() -> Path:
    return default_data_dir() / P323_STATE_DIR_NAME


def powershell_path() -> Path:
    return system32_dir() / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def free_space_bytes() -> Optional[int]:
    try:
        return int(shutil.disk_usage(system_drive_root()).free)
    except OSError:
        return None


def _powershell_arguments(script: str) -> tuple[str, ...]:
    return ("-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script)


def _decode_output(value: bytes) -> str:
    for encoding in ("utf-8", "mbcs"):
        try:
            return value.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return value.decode("utf-8", errors="replace")


def _run_probe() -> bool:
    """Read-only cmdlet availability probe.  It never deletes anything."""
    if os.name != "nt":
        return False
    path = powershell_path()
    if not path.is_file():
        return False
    clean_env = {
        k: v for k, v in os.environ.items() if str(k).upper() != "PSMODULEPATH"
    }
    try:
        completed = subprocess.run(
            [str(path), *_powershell_arguments(P323_PROBE_SCRIPT)],
            env=clean_env,
            cwd=str(system32_dir()),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError, TimeoutError):
        return False
    lines = [line.strip() for line in _decode_output(completed.stdout).splitlines()]
    return "AVAILABLE" in lines


def _environment(
    *, probe: Optional[Callable[[], bool]] = None
) -> dict[str, Any]:
    elevated = is_elevated()
    powershell = powershell_path()
    reasons: list[dict[str, str]] = []
    cmdlet_available = False
    if os.name != "nt":
        reasons.append({"code": "NOT_WINDOWS", "message": "P3.2.3 仅支持 Windows。"})
    if not powershell.is_file():
        reasons.append(
            {"code": "POWERSHELL_NOT_FOUND", "message": f"找不到 Windows PowerShell：{powershell}"}
        )
    if elevated:
        reasons.append(
            {
                "code": "ALREADY_ELEVATED",
                "message": "当前进程已提升；请用普通权限启动清理助手，再通过 UAC 单独运行 DO 清理。",
            }
        )
    if os.name == "nt":
        prompt_available, policy_code = uac_prompt_policy()
        if not prompt_available:
            reasons.append(
                {
                    "code": policy_code,
                    "message": _UAC_REASON_MESSAGES.get(policy_code, _UAC_REASON_MESSAGES["UAC_POLICY_UNKNOWN"]),
                }
            )
    checker = probe or _run_probe
    try:
        cmdlet_available = bool(checker())
    except Exception:  # noqa: BLE001 - a failed probe is unavailable, fail-closed
        cmdlet_available = False
    if not cmdlet_available:
        reasons.append(
            {
                "code": "CMDLET_UNAVAILABLE",
                "message": "找不到 Delete-DeliveryOptimizationCache（DeliveryOptimization 模块）；此功能已禁用。",
            }
        )
    return {
        "elevated": elevated,
        "powershell_path": str(powershell),
        "cmdlet_available": cmdlet_available,
        "can_run": not reasons,
        "reasons": reasons,
    }


def _shell_execute_runas(operation: dict[str, Any]) -> dict[str, Any]:
    """Launch the fixed powershell.exe via ShellExecuteExW(runas) and wait."""
    if os.name != "nt":
        return {"status": "failed", "exit_code": None, "message": "NOT_WINDOWS"}
    path = powershell_path()
    if not path.is_file():
        return {"status": "failed", "exit_code": None, "message": "POWERSHELL_NOT_FOUND"}
    try:
        from ctypes import wintypes
    except Exception:  # noqa: BLE001
        return {"status": "failed", "exit_code": None, "message": "CTYPES_UNAVAILABLE"}

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", ctypes.c_ulong),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    sei.fMask = _SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = str(path)
    sei.lpParameters = operation["arguments"]
    sei.lpDirectory = str(system32_dir())
    sei.nShow = _SW_SHOWNORMAL
    sei.hProcess = None
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        ok = shell32.ShellExecuteExW(ctypes.byref(sei))
    except Exception as exc:  # noqa: BLE001
        return {"status": "failed", "exit_code": None, "message": f"LAUNCH_FAILED: {exc}"}
    if not ok:
        err = int(ctypes.get_last_error())
        if err == _UAC_CANCELLED:
            return {"status": "cancelled", "exit_code": None, "message": "用户取消了 UAC 提权。"}
        return {"status": "failed", "exit_code": None, "message": f"LAUNCH_FAILED: Win32 error {err}"}
    handle = sei.hProcess
    if not handle:
        return {"status": "failed", "exit_code": None, "message": "LAUNCH_FAILED: 没有进程句柄。"}
    try:
        wait = kernel32.WaitForSingleObject(handle, _WAIT_INFINITE)
        if wait != 0:
            return {"status": "failed", "exit_code": None, "message": f"WAIT_FAILED: {wait}"}
        code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return {"status": "failed", "exit_code": None, "message": "EXIT_CODE_UNAVAILABLE"}
        return {"status": "completed", "exit_code": int(code.value), "message": "DO 清理命令已结束。"}
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            pass


class P323Service:
    """Stateful wrapper around the fixed Delivery Optimization operation."""

    def __init__(
        self,
        *,
        state_dir: Optional[os.PathLike[str] | str] = None,
        launcher: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        probe: Optional[Callable[[], bool]] = None,
        free_space: Optional[Callable[[], Optional[int]]] = None,
        on_finish: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self.state_dir = Path(state_dir) if state_dir else default_state_dir()
        self.state_path = self.state_dir / "p323-state.json"
        self.history_path = self.state_dir / "p323-history.jsonl"
        self.log_path = self.state_dir / "p323.log"
        self._launcher = launcher or _shell_execute_runas
        self._probe = probe or _run_probe
        self._free_space = free_space or free_space_bytes
        self._on_finish = on_finish
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._state = "idle"
        self._last: dict[str, Any] = {}
        self._reconcile()

    # -- persistence -------------------------------------------------
    def _read_json(self, path: Path) -> Optional[dict[str, Any]]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    def _write_json(self, path: Path, data: dict[str, Any]) -> bool:
        tmp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex[:8])
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with tmp.open("w", encoding="utf-8", newline="\n") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def _append_history(self, data: dict[str, Any]) -> bool:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with self.history_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            return True
        except OSError:
            return False

    def _append_log(self, text: str) -> None:
        append_text_line(self.log_path, f"{_utc_now()} {text}")

    def _persist(self, data: dict[str, Any]) -> bool:
        data.setdefault("schema", P323_STATE_SCHEMA)
        data.setdefault("tool_version", TOOL_VERSION)
        data.setdefault("deleted_anything", False)
        data.setdefault("official_maintenance", True)
        ok = self._write_json(self.state_path, data)
        data["state_saved"] = ok
        return ok

    # -- lifecycle ---------------------------------------------------
    def _reconcile(self) -> None:
        last = self._read_json(self.state_path)
        if last is None:
            return
        self._last = last
        status = str(last.get("status") or "")
        if status in ("starting", "running"):
            last = dict(last)
            last["status"] = "unknown"
            last["message"] = (
                "上次 DO 清理没有可确认的完成记录；结果未知，不会自动重试。"
                "请自行检查 Delivery Optimization 状态后再决定是否重新运行。"
            )
            last["finished_at"] = _utc_now()
            last["free_after"] = None
            last["free_delta"] = None
            last["reconciled_at"] = _utc_now()
            self._last = last
            self._state = "unknown"
            self._persist(last)
            self._append_history(last)
        elif status in ("completed", "failed", "cancelled", "unknown"):
            self._state = status
        else:
            self._state = "idle"

    # -- public API --------------------------------------------------
    def preview(self) -> dict[str, Any]:
        env = _environment(probe=self._probe)
        return {
            "schema": P323_PREVIEW_SCHEMA,
            "operation": dict(P323_OPERATION),
            "environment": env,
            "free_bytes": self._free_space(),
            "requires_admin": True,
            "can_rollback": False,
            "cancel_supported": False,
            "deleted_anything": False,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = bool(self._thread and self._thread.is_alive())
            return {
                "schema": P323_STATE_SCHEMA,
                "state": self._state,
                "running": running,
                "can_start": not running,
                "operation": dict(P323_OPERATION),
                "last": dict(self._last),
                "log_path": str(self.log_path),
                "deleted_anything": False,
            }

    def wait(self, timeout: Optional[float] = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def start(self, operation_id: str, *, confirmed: bool) -> dict[str, Any]:
        if operation_id != P323_OPERATION_ID:
            return self._reject("UNKNOWN_OPERATION", "只接受固定的 DELIVERY_OPTIMIZATION_CACHE 操作。")
        if not confirmed:
            return self._reject("CONFIRMATION_REQUIRED", "需要显式确认后才能运行 DO 清理。")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._reject("BUSY", "DO 清理正在进行中。")
            env = _environment(probe=self._probe)
            if not env["can_run"]:
                return {
                    "schema": P323_RESULT_SCHEMA,
                    "status": "rejected",
                    "code": "ENVIRONMENT_UNSUPPORTED",
                    "message": "当前环境不满足 P3.2.3 DO 清理条件。",
                    "environment": env,
                    "deleted_anything": False,
                }
            run_id = _new_run_id()
            free_before = self._free_space()
            state = {
                "schema": P323_STATE_SCHEMA,
                "status": "starting",
                "operation_id": P323_OPERATION_ID,
                "run_id": run_id,
                "tool_version": TOOL_VERSION,
                "started_at": _utc_now(),
                "finished_at": None,
                "free_before": free_before,
                "free_after": None,
                "free_delta": None,
                "exit_code": None,
                "message": "正在请求管理员权限并启动 DO 清理。",
                "log_path": str(self.log_path),
                "deleted_anything": False,
                "official_maintenance": True,
            }
            if not self._persist(state):
                return self._reject(
                    "STATE_UNWRITABLE",
                    f"无法写入状态目录 {self.state_dir}；未启动 DO 清理。",
                )
            self._state = "starting"
            self._last = dict(state)
            self._append_log(f"intent run_id={run_id} operation={P323_OPERATION_ID}")
            try:
                self._thread = threading.Thread(
                    target=self._run,
                    args=(dict(state),),
                    name="cleantool-p323-do",
                    daemon=True,
                )
                self._thread.start()
            except Exception as exc:  # noqa: BLE001
                failure = dict(state)
                failure.update(
                    {
                        "status": "failed",
                        "finished_at": _utc_now(),
                        "message": f"启动线程失败：{exc}",
                    }
                )
                self._state = "failed"
                self._last = dict(failure)
                self._persist(failure)
                self._append_history(failure)
                return {
                    "schema": P323_RESULT_SCHEMA,
                    "status": "failed",
                    "code": "THREAD_START_FAILED",
                    "message": failure["message"],
                    "run_id": run_id,
                    "deleted_anything": False,
                }
            return {
                "schema": P323_RESULT_SCHEMA,
                "status": "started",
                "code": "STARTED",
                "message": "已请求 UAC；请在 Windows 提示中确认。",
                "run_id": run_id,
                "operation_id": P323_OPERATION_ID,
                "free_before": free_before,
                "deleted_anything": False,
            }

    # -- worker ------------------------------------------------------
    def _run(self, state: dict[str, Any]) -> None:
        run_id = str(state.get("run_id") or "")
        with self._lock:
            state["status"] = "running"
            state["message"] = "DO 清理正在运行；请不要关闭窗口或关机。"
            self._state = "running"
            self._last = dict(state)
            self._persist(state)
            self._append_log(f"running run_id={run_id}")
        result: dict[str, Any]
        try:
            result = self._launcher(dict(P323_OPERATION))
        except Exception as exc:  # noqa: BLE001
            result = {"status": "failed", "exit_code": None, "message": f"LAUNCH_FAILED: {exc}"}
        if not isinstance(result, dict):
            result = {"status": "failed", "exit_code": None, "message": "LAUNCH_FAILED: 启动器返回格式错误"}

        status = str(result.get("status") or "failed")
        exit_code = result.get("exit_code")
        try:
            exit_code = int(exit_code) if exit_code is not None else None
        except (TypeError, ValueError):
            exit_code = None
        free_after = self._free_space()
        free_before = state.get("free_before")
        free_delta = None
        if isinstance(free_before, int) and isinstance(free_after, int):
            free_delta = free_after - free_before

        if status == "cancelled":
            final_status = "cancelled"
            message = str(result.get("message") or "用户取消了 UAC 提权。")
        elif status == "completed" and exit_code == 0:
            final_status = "completed"
            message = "DO 缓存清理命令已完成；pinned 文件保留。"
        elif status == "completed":
            final_status = "failed"
            message = f"DO 清理命令返回退出码 {exit_code}；未视为成功。"
        else:
            final_status = "failed"
            message = str(result.get("message") or "DO 清理启动或执行失败。")

        final = dict(state)
        final.update(
            {
                "status": final_status,
                "finished_at": _utc_now(),
                "exit_code": exit_code,
                "free_after": free_after,
                "free_delta": free_delta,
                "message": message,
                "deleted_anything": False,
            }
        )
        with self._lock:
            self._state = final_status
            self._last = dict(final)
            self._persist(final)
            self._append_history(final)
            self._append_log(
                f"finished run_id={run_id} status={final_status} exit={exit_code} "
                f"free_delta={free_delta}"
            )
        if self._on_finish is not None:
            try:
                self._on_finish(dict(final))
            except Exception:  # noqa: BLE001 - callback must not lose the result
                pass

    def _reject(self, code: str, message: str) -> dict[str, Any]:
        return {
            "schema": P323_RESULT_SCHEMA,
            "status": "rejected",
            "code": code,
            "message": message,
            "deleted_anything": False,
        }

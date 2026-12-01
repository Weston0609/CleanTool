"""P3.1 official DISM maintenance (StartComponentCleanup) — fixed action only.

Hard boundaries:
- The main GUI/scan/classify/quarantine/purge code stays non-elevated.
- The only elevated process is Microsoft-signed dism.exe, launched with a fixed
  executable and fixed arguments through the Windows "runas" verb.
- This module has no delete/move primitive and accepts no paths, globs or
  command lines from callers.  The operation id is a closed enum of one value.
- DISM is not cancellable from this process.  Exit code 0 means success;
  3010/1641 mean success with a required reboot; anything else is a failure.
- Results are an independent official-maintenance block, never part of the
  four quarantine byte counters.  deleted_anything is always false here.
- The UAC policy is checked read-only before every preview/start.  If UAC is
  disabled or administrators can elevate without a prompt, P3 is disabled
  (fail-closed), because the "one confirmation per operation" guarantee would
  otherwise be false.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .auditlog import append_text_line
from .logs import default_data_dir
from .version import TOOL_VERSION

P3_OPERATION_ID = "DISM_START_COMPONENT_CLEANUP"
P3_STATE_SCHEMA = "cleantool.p3.state.v1"
P3_PREVIEW_SCHEMA = "cleantool.p3.preview.v1"
P3_RESULT_SCHEMA = "cleantool.p3.operation.v1"
P3_STATE_DIR_NAME = "p3"

P3_OPERATION = {
    "id": P3_OPERATION_ID,
    "title": "DISM 组件清理（StartComponentCleanup）",
    "exe_name": "dism.exe",
    "arguments": "/Online /Cleanup-Image /StartComponentCleanup",
    "estimated_minutes": "1–30",
    "requires_admin": True,
    "can_rollback": False,
    "cancel_supported": False,
    "official_only": True,
    "impact": "清理 WinSxS 中已取代的组件版本；可能需要重启，且无法回档。",
}

P3_REBOOT_EXIT_CODES = (3010, 1641)
_UAC_CANCELLED = 1223
_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SW_SHOWNORMAL = 1
_WAIT_INFINITE = 0xFFFFFFFF


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def default_state_dir() -> Path:
    return default_data_dir() / P3_STATE_DIR_NAME


def system_drive_root() -> str:
    """Return the volume that contains the Windows directory.

    ``%SystemDrive%`` is user-writable in the non-elevated process that shows
    the free-space figure, so it must not decide which volume is observed.
    The Windows directory comes from the API; if that fails, C: is the only
    conservative fallback (never a caller-supplied drive).
    """
    if os.name == "nt":
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetWindowsDirectoryW(buffer, len(buffer))
            if length:
                drive = Path(buffer.value).drive
                if drive:
                    return drive + "\\"
        except Exception:
            pass
    return "C:\\"


def system32_dir() -> Path:
    """Resolve System32 through the Windows API, not an environment variable.

    %SystemRoot% can be changed by the user who starts the non-elevated GUI;
    using it to choose the executable that is later launched with ``runas``
    would turn a writable environment variable into an elevation primitive.
    """
    if os.name == "nt":
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            length = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
            if 0 < length < len(buffer):
                return Path(buffer.value)
        except Exception:  # noqa: BLE001 - fall back only to the fixed drive path
            pass
    return Path(r"C:\Windows\System32")


def dism_path() -> Path:
    return system32_dir() / "dism.exe"


def is_elevated() -> bool:
    """Return whether this process currently has an elevated token."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001 - absence means not elevated
        return False


_UAC_REASON_MESSAGES = {
    "UAC_DISABLED": "Windows UAC 已禁用（EnableLUA != 1）；P3 要求每次操作单独 UAC 确认，已禁用官方维护。",
    "UAC_PROMPT_DISABLED": "Windows 设置为不提示管理员提权（ConsentPromptBehaviorAdmin=0）；无法保证每次操作单独 UAC 确认，已禁用官方维护。",
    "UAC_POLICY_UNKNOWN": "无法读取 Windows UAC 策略；按 fail-closed 禁用官方维护。",
}


def uac_prompt_policy() -> tuple[bool, str]:
    """Return whether a separate UAC prompt is actually available.

    P3's safety model relies on one UAC confirmation per operation.  When UAC
    is disabled, or administrators are configured to elevate without a prompt,
    ``runas`` would silently start an elevated dism.exe.  Reading the policy is
    read-only; any uncertainty is fail-closed.
    """
    if os.name != "nt":
        return False, "UAC_POLICY_UNKNOWN"
    try:
        import winreg

        access = winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System",
            0,
            access,
        ) as key:
            enable_lua, _ = winreg.QueryValueEx(key, "EnableLUA")
            consent_admin, _ = winreg.QueryValueEx(key, "ConsentPromptBehaviorAdmin")
    except (OSError, ValueError, TypeError):
        return False, "UAC_POLICY_UNKNOWN"
    try:
        if int(enable_lua) != 1:
            return False, "UAC_DISABLED"
        if int(consent_admin) == 0:
            return False, "UAC_PROMPT_DISABLED"
    except (TypeError, ValueError):
        return False, "UAC_POLICY_UNKNOWN"
    return True, ""


def free_space_bytes() -> Optional[int]:
    try:
        return int(shutil.disk_usage(system_drive_root()).free)
    except OSError:
        return None


def _environment() -> dict[str, Any]:
    elevated = is_elevated()
    path = dism_path()
    reasons: list[dict[str, str]] = []
    if os.name != "nt":
        reasons.append({"code": "NOT_WINDOWS", "message": "P3 官方维护仅支持 Windows。"})
    if not path.is_file():
        reasons.append({"code": "DISM_NOT_FOUND", "message": f"找不到系统 DISM：{path}"})
    if elevated:
        reasons.append(
            {
                "code": "ALREADY_ELEVATED",
                "message": "当前进程已提升；请用普通权限启动清理助手，再通过 UAC 单独运行 DISM。",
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
    return {
        "elevated": elevated,
        "dism_path": str(path),
        "can_run": not reasons,
        "reasons": reasons,
    }


def _shell_execute_runas(operation: dict[str, Any]) -> dict[str, Any]:
    """Launch the fixed dism.exe via ShellExecuteExW(runas) and wait for it."""
    if os.name != "nt":
        return {"status": "failed", "exit_code": None, "message": "NOT_WINDOWS"}
    path = dism_path()
    if not path.is_file():
        return {"status": "failed", "exit_code": None, "message": "DISM_NOT_FOUND"}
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
        return {"status": "completed", "exit_code": int(code.value), "message": "DISM 已结束。"}
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            pass


class P3Service:
    """Stateful wrapper around the fixed DISM operation.

    The service never accepts a path or a command line.  It records an
    intent before launching anything, so a crash leaves an explicit
    "unknown" record instead of a silent success.
    """

    def __init__(
        self,
        *,
        state_dir: Optional[os.PathLike[str] | str] = None,
        launcher: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        free_space: Optional[Callable[[], Optional[int]]] = None,
        on_finish: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self.state_dir = Path(state_dir) if state_dir else default_state_dir()
        self.state_path = self.state_dir / "p3-state.json"
        self.history_path = self.state_dir / "p3-history.jsonl"
        self.log_path = self.state_dir / "p3.log"
        self._launcher = launcher or _shell_execute_runas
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
            # No delete primitive here.  A failed temp file is left in the
            # tool's own state directory; it contains no user data.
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
        try:
            append_text_line(self.log_path, f"{_utc_now()} {text}")
        except OSError:
            pass

    def _persist(self, data: dict[str, Any]) -> bool:
        data.setdefault("schema", P3_STATE_SCHEMA)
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
                "上次 DISM 操作没有可确认的完成记录；结果未知，不会自动重试。"
                "请自行检查 Windows 更新/组件存储状态后再决定是否重新运行。"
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
        env = _environment()
        return {
            "schema": P3_PREVIEW_SCHEMA,
            "operation": dict(P3_OPERATION),
            "environment": env,
            "free_bytes": self._free_space(),
            "log_path": str(self.log_path),
            "state_path": str(self.state_path),
            "requires_admin": True,
            "can_rollback": False,
            "cancel_supported": False,
            "deleted_anything": False,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = bool(self._thread and self._thread.is_alive())
            return {
                "schema": P3_STATE_SCHEMA,
                "state": self._state,
                "running": running,
                "can_start": not running,
                "operation": dict(P3_OPERATION),
                "last": dict(self._last),
                "log_path": str(self.log_path),
                "deleted_anything": False,
            }

    def wait(self, timeout: Optional[float] = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def start(self, operation_id: str, *, confirmed: bool) -> dict[str, Any]:
        if operation_id != P3_OPERATION_ID:
            return self._reject("UNKNOWN_OPERATION", "只接受固定的 DISM_START_COMPONENT_CLEANUP 操作。")
        if not confirmed:
            return self._reject("CONFIRMATION_REQUIRED", "需要显式确认后才能运行官方维护。")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._reject("BUSY", "DISM 操作正在进行中。")
            env = _environment()
            if not env["can_run"]:
                return {
                    "schema": P3_RESULT_SCHEMA,
                    "status": "rejected",
                    "code": "ENVIRONMENT_UNSUPPORTED",
                    "message": "当前环境不满足 P3 官方维护条件。",
                    "environment": env,
                    "deleted_anything": False,
                }
            run_id = _new_run_id()
            free_before = self._free_space()
            state = {
                "schema": P3_STATE_SCHEMA,
                "status": "starting",
                "operation_id": P3_OPERATION_ID,
                "run_id": run_id,
                "tool_version": TOOL_VERSION,
                "started_at": _utc_now(),
                "finished_at": None,
                "free_before": free_before,
                "free_after": None,
                "free_delta": None,
                "exit_code": None,
                "reboot_required": False,
                "message": "正在请求管理员权限并启动 DISM。",
                "log_path": str(self.log_path),
                "deleted_anything": False,
                "official_maintenance": True,
            }
            if not self._persist(state):
                return self._reject(
                    "STATE_UNWRITABLE",
                    f"无法写入状态目录 {self.state_dir}；未启动 DISM。",
                )
            self._state = "starting"
            self._last = dict(state)
            self._append_log(f"intent run_id={run_id} operation={P3_OPERATION_ID}")
            try:
                self._thread = threading.Thread(
                    target=self._run,
                    args=(dict(state),),
                    name="cleantool-p3-dism",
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
                    "schema": P3_RESULT_SCHEMA,
                    "status": "failed",
                    "code": "THREAD_START_FAILED",
                    "message": failure["message"],
                    "run_id": run_id,
                    "deleted_anything": False,
                }
            return {
                "schema": P3_RESULT_SCHEMA,
                "status": "started",
                "code": "STARTED",
                "message": "已请求 UAC；请在 Windows 提示中确认。",
                "run_id": run_id,
                "operation_id": P3_OPERATION_ID,
                "free_before": free_before,
                "deleted_anything": False,
            }

    # -- worker ------------------------------------------------------
    def _run(self, state: dict[str, Any]) -> None:
        run_id = str(state.get("run_id") or "")
        with self._lock:
            state["status"] = "running"
            state["message"] = "DISM 正在运行；请不要关闭窗口或关机。"
            self._state = "running"
            self._last = dict(state)
            self._persist(state)
            self._append_log(f"running run_id={run_id}")
        result: dict[str, Any]
        try:
            result = self._launcher(dict(P3_OPERATION))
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
        reboot_required = exit_code in P3_REBOOT_EXIT_CODES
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
            message = "DISM 组件清理已完成。"
        elif status == "completed" and reboot_required:
            final_status = "completed"
            message = f"DISM 已完成（退出码 {exit_code}），需要重启才能完成。"
        elif status == "completed":
            final_status = "failed"
            message = f"DISM 返回退出码 {exit_code}；未视为成功。"
        else:
            final_status = "failed"
            message = str(result.get("message") or "DISM 启动或执行失败。")

        final = dict(state)
        final.update(
            {
                "status": final_status,
                "finished_at": _utc_now(),
                "exit_code": exit_code,
                "reboot_required": reboot_required,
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
            "schema": P3_RESULT_SCHEMA,
            "status": "rejected",
            "code": code,
            "message": message,
            "deleted_anything": False,
        }

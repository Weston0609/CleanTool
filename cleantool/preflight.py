"""Read-only startup preflight for the tool own data directories.

The GUI and every index-writing scan need a writable index directory, a
writable logs directory and a creatable quarantine root.  A failed probe is
fail-closed: the caller must not start a scan and must show the concrete path
and OS error.  The preflight never changes a user file and never falls back to
another data directory.
"""
from __future__ import annotations

import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

PREFLIGHT_SCHEMA = "cleantool.preflight.v1"
PREFLIGHT_PREFIX = ".cleantool-preflight-"
PREFLIGHT_PAYLOAD = b"cleantool preflight\n"
# A directory on a dead network share or behind a blocking filter driver can
# make os.open() hang instead of returning an error.  The GUI must never hang
# at startup, so every probe gets a hard deadline and fails closed on timeout.
PREFLIGHT_CHECK_TIMEOUT_SECONDS = 3.0


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _existing_probe_target(path: Path) -> tuple[Path, bool] | None:
    """Return the nearest existing path and whether the target must be created."""
    target = path
    while True:
        if target.exists():
            return target, target != path
        parent = target.parent
        if parent == target:
            return None
        target = parent


def _probe_directory(name: str, path: str | Path) -> dict[str, Any]:
    """Create and remove one probe file in the nearest existing ancestor."""
    raw = Path(path)
    check: dict[str, Any] = {
        "name": str(name),
        "path": str(raw),
        "exists": False,
        "will_create": False,
        "probe_path": "",
        "ok": False,
        "code": "INTERNAL",
        "message": "",
    }
    try:
        if raw.exists() and not raw.is_dir():
            check.update(code="NOT_A_DIRECTORY", message="路径存在但不是目录。")
            return check
        found = _existing_probe_target(raw)
        if found is None:
            check.update(
                code="NO_EXISTING_ANCESTOR",
                message="目标目录及其任何祖先都不存在。",
            )
            return check
        target, will_create = found
        check["exists"] = raw.exists()
        check["will_create"] = bool(will_create)
        check["probe_path"] = str(target)
        if not target.is_dir():
            check.update(code="NOT_A_DIRECTORY", message="最近的已存在路径不是目录。")
            return check
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(target),
            prefix=PREFLIGHT_PREFIX,
            delete=True,
        ) as handle:
            handle.write(PREFLIGHT_PAYLOAD)
            handle.flush()
            os.fsync(handle.fileno())
        check.update(ok=True, code="OK", message="可写。")
    except OSError as exc:
        check.update(
            ok=False,
            code="UNWRITABLE",
            message=f"{type(exc).__name__}: {exc}",
        )
    except Exception as exc:  # noqa: BLE001 - preflight must never crash the caller
        check.update(
            ok=False,
            code="INTERNAL",
            message=f"{type(exc).__name__}: {exc}",
        )
    return check


def _timeout_check(name: str, path: str | Path, timeout: float) -> dict[str, Any]:
    return {
        "name": str(name),
        "path": str(path),
        "exists": False,
        "will_create": False,
        "probe_path": "",
        "ok": False,
        "code": "TIMEOUT",
        "message": f"检测超过 {timeout:g} 秒未返回；路径可能被安全软件、网络位置或权限过滤驱动阻塞。",
    }


def check_directory(
    name: str,
    path: str | Path,
    *,
    timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """Probe one data directory; never block longer than the timeout."""
    timeout = (
        PREFLIGHT_CHECK_TIMEOUT_SECONDS
        if timeout_seconds is None
        else max(0.01, float(timeout_seconds))
    )
    outcome: dict[str, Any] = {}

    def worker() -> None:
        try:
            outcome["check"] = _probe_directory(name, path)
        except BaseException as exc:  # noqa: BLE001 - report, never kill the app
            outcome["error"] = exc

    thread = threading.Thread(
        target=worker,
        name=f"cleantool-preflight-{name}",
        daemon=True,
    )
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        # The daemon thread is abandoned on purpose: there is no portable way
        # to cancel a blocked os.open(), and waiting for it would hang the UI.
        return _timeout_check(name, path, timeout)
    if "error" in outcome:
        return {
            "name": str(name),
            "path": str(path),
            "exists": False,
            "will_create": False,
            "probe_path": "",
            "ok": False,
            "code": "INTERNAL",
            "message": f"{type(outcome['error']).__name__}: {outcome['error']}",
        }
    result = outcome.get("check")
    if not isinstance(result, dict):
        return {
            "name": str(name),
            "path": str(path),
            "exists": False,
            "will_create": False,
            "probe_path": "",
            "ok": False,
            "code": "INTERNAL",
            "message": "预检没有返回结果。",
        }
    return result


def _summary_message(checks: Iterable[dict[str, Any]]) -> str:
    failed = [item for item in checks if not item.get("ok")]
    if not failed:
        return "数据目录可写：index、logs、quarantine。"
    parts = [f"{item['name']}={item['path']}（{item['message']}）" for item in failed]
    return "数据目录不可写：" + "；".join(parts) + "。请确认当前账户有写权限，并从资源管理器双击 启动.bat。"


def run_data_dir_preflight(
    *,
    index_dir: str | Path,
    logs_dir: str | Path,
    quarantine_root: str | Path,
) -> dict[str, Any]:
    """Check all three data directories; every check runs even after a failure."""
    checks = [
        check_directory("index", index_dir),
        check_directory("logs", logs_dir),
        check_directory("quarantine", quarantine_root),
    ]
    ok = all(bool(item.get("ok")) for item in checks)
    return {
        "schema": PREFLIGHT_SCHEMA,
        "ok": ok,
        "checked_at_utc": _utc_now(),
        "checks": checks,
        "message": _summary_message(checks),
        "deleted_anything": False,
    }

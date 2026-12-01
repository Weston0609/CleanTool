"""User-initiated diagnostics export (P2.4).

The export is local-only and never uploaded.  Paths are redacted by default;
including full paths is an explicit opt-in.  File contents are never included.
"""
from __future__ import annotations

import json
import os
import platform
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .logs import default_data_dir, log_status
from .version import TOOL_VERSION

DIAGNOSTICS_SCHEMA = "cleantool.diagnostics.v1"
MAX_LOG_TAIL_LINES = 200
MAX_LOG_TAIL_BYTES = 256 * 1024
_DRIVE_PATH = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\[^\r\n\t\"']+", re.IGNORECASE)


def _read_tail(path: Path, *, max_bytes: int, max_lines: int = MAX_LOG_TAIL_LINES) -> tuple[str, bool]:
    try:
        stat = path.stat()
    except OSError:
        return "", False
    size = int(stat.st_size)
    start = max(0, size - max_bytes)
    try:
        with path.open("rb") as handle:
            handle.seek(start)
            data = handle.read(max_bytes)
    except OSError:
        return "", False
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    truncated = start > 0
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
        truncated = True
    return "\n".join(lines), truncated


def _redact_string(
    value: str,
    *,
    username: str,
    home: str,
    include_paths: bool,
) -> str:
    text = value
    if include_paths:
        # Full paths are opt-in; still remove the account name from the path.
        if username:
            text = re.sub(
                re.escape("\\Users\\" + username),
                lambda _match: r"\Users\%USERNAME%",
                text,
                flags=re.IGNORECASE,
            )
        return text
    # In redacted mode the home prefix is the strongest, shortest substitution.
    if home:
        text = re.sub(re.escape(home), "%USERPROFILE%", text, flags=re.IGNORECASE)
    if username:
        text = re.sub(
            re.escape("\\Users\\" + username),
            lambda _match: r"\Users\%USERNAME%",
            text,
            flags=re.IGNORECASE,
        )
    return _DRIVE_PATH.sub("<path>", text)


_SENSITIVE_KEYS = {"computer_name", "user_domain", "username", "user_name", "hostname"}


def _redact(value: Any, *, username: str, home: str, include_paths: bool) -> Any:
    if isinstance(value, str):
        return _redact_string(value, username=username, home=home, include_paths=include_paths)
    if isinstance(value, list):
        return [_redact(item, username=username, home=home, include_paths=include_paths) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text.lower() in _SENSITIVE_KEYS:
                result[key_text] = "<redacted>"
            else:
                result[key_text] = _redact(
                    item, username=username, home=home, include_paths=include_paths
                )
        return result
    return value


def redact_for_export(data: Any, *, include_paths: bool = False) -> Any:
    """Apply the same path redaction used by diagnostics to any JSON data.

    Export reports can contain local paths and account names.  Redaction is the
    default; callers must opt in explicitly to keep full paths.
    """
    username = os.environ.get("USERNAME", "") or ""
    home = os.environ.get("USERPROFILE", "") or ""
    return _redact(data, username=username, home=home, include_paths=include_paths)


def build_diagnostics(
    service: Any,
    *,
    include_paths: bool = False,
    log_lines: int = MAX_LOG_TAIL_LINES,
) -> dict[str, Any]:
    """Build a JSON-ready diagnostics report without touching user files."""
    username = os.environ.get("USERNAME", "") or ""
    home = os.environ.get("USERPROFILE", "") or ""
    logs = log_status()
    requested_lines = max(1, min(int(log_lines), MAX_LOG_TAIL_LINES))
    tail, tail_truncated = _read_tail(
        Path(logs["file"]), max_bytes=MAX_LOG_TAIL_BYTES, max_lines=requested_lines
    )
    raw = {
        "schema": DIAGNOSTICS_SCHEMA,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
        "tool_version": TOOL_VERSION,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "data_dir": str(default_data_dir()),
        "logs": {**logs, "tail": tail, "tail_truncated": tail_truncated},
        "service": service.describe() if service is not None else {},
        "path_policy": "full paths included by user choice" if include_paths else "paths redacted",
        "includes_file_contents": False,
        "read_only": True,
        "deleted_anything": False,
    }
    report = _redact(raw, username=username, home=home, include_paths=include_paths)
    report["log_lines_requested"] = requested_lines
    return report


def render_preview(report: dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)


def write_diagnostics(report: dict[str, Any], out_path: str | Path) -> Path:
    """Atomically write a diagnostics report to an explicit user path."""
    target = Path(os.path.expandvars(os.path.expanduser(str(out_path))))
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".diagnostics-", suffix=".tmp", dir=str(target.parent)
    )
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_name, target)
    return target

"""Bounded append-only audit logs.

Only the tool's own audit files are rotated; user files are never touched.
Rotation renames the current file to ``<name>.1`` (overwriting the previous
backup) before the new line is appended, so a full run never needs a delete
primitive and the newest record is always in the live file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

AUDIT_MAX_BYTES = 512 * 1024
AUDIT_BACKUPS = 1


def _rotate(path: Path) -> None:
    if AUDIT_BACKUPS < 1:
        return
    for index in range(AUDIT_BACKUPS, 0, -1):
        source = path if index == 1 else Path(f"{path}.{index - 1}")
        target = Path(f"{path}.{index}")
        if source.exists():
            os.replace(source, target)


def _append(path: Path, text: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            too_big = path.exists() and path.stat().st_size >= AUDIT_MAX_BYTES
        except OSError:
            too_big = False
        if too_big:
            _rotate(path)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except OSError:
        return False


def append_json_line(path: Path, data: Any) -> bool:
    """Append one JSON object line; failures never change the command outcome."""
    return _append(path, json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n")


def append_text_line(path: Path, text: str) -> bool:
    return _append(path, text.rstrip("\n") + "\n")

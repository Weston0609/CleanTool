"""User-level quarantine policy settings (retention, staging cap, encryption).

The settings file only stores two integers plus one boolean and is never
consulted for a destructive decision on its own: retention changes when an
entry becomes "releasable" (a display/policy value), the quota refuses new
moves, and encryption only affects the at-rest form of quarantined copies.
Values are validated and clamped; a missing or corrupt file falls back to the
defaults instead of failing a scan.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Optional

from .logs import default_data_dir

SETTINGS_SCHEMA = "cleantool.settings.v1"
SETTINGS_FILE_NAME = "settings.json"

DEFAULT_RETENTION_DAYS = 3
RETENTION_CHOICES = (1, 3, 7)
MAX_RETENTION_DAYS = 7

# 0 means "no cap".  The default cap keeps the staging area from growing
# without bound while still allowing a full green/yellow batch.
DEFAULT_QUOTA_BYTES = 5 * 1024**3
MIB = 1024**2
GIB = 1024**3
QUOTA_CHOICES = (0, 512 * MIB, 1 * GIB, 2 * GIB, 5 * GIB, 10 * GIB)

# EFS encryption of quarantined copies is opt-in and off by default: it adds
# no deletion power, but a lost key would make the copies unreadable.
DEFAULT_ENCRYPT_QUARANTINE = False

# How an uninstall is tracked (P4).  "baseline" only records the pre-uninstall
# snapshot, "compare" adds the after snapshot plus the delta, "report" also
# asks the GUI/CLI to write the full report right away.
UNINSTALL_MODES = ("baseline", "compare", "report")
DEFAULT_UNINSTALL_MODE = "compare"

UPDATE_CHANNELS = ("stable", "beta", "canary")
DEFAULT_UPDATE_CHANNEL = "stable"
DEFAULT_UPDATE_URL = ""


def settings_path(path: Optional[str] = None) -> Path:
    if path:
        return Path(path)
    return default_data_dir() / SETTINGS_FILE_NAME


def default_settings() -> dict:
    return {
        "schema": SETTINGS_SCHEMA,
        "retention_days": DEFAULT_RETENTION_DAYS,
        "quota_bytes": DEFAULT_QUOTA_BYTES,
        "encrypt_quarantine": DEFAULT_ENCRYPT_QUARANTINE,
        "uninstall_mode": DEFAULT_UNINSTALL_MODE,
        "update_channel": DEFAULT_UPDATE_CHANNEL,
        "update_url": DEFAULT_UPDATE_URL,
        "updated_at": "",
    }


def _clean_int(value: object, fallback: int, *, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    if number < minimum or number > maximum:
        return fallback
    return number


def normalize(data: object) -> dict:
    """Return a validated settings dict; invalid fields fall back to defaults."""
    base = default_settings()
    if not isinstance(data, dict):
        return base
    retention = _clean_int(
        data.get("retention_days"),
        base["retention_days"],
        minimum=0,
        maximum=MAX_RETENTION_DAYS,
    )
    quota = _clean_int(
        data.get("quota_bytes"),
        base["quota_bytes"],
        minimum=0,
        maximum=1 << 50,
    )
    encrypt = data.get("encrypt_quarantine")
    base["retention_days"] = retention
    base["quota_bytes"] = quota
    base["encrypt_quarantine"] = encrypt if isinstance(encrypt, bool) else DEFAULT_ENCRYPT_QUARANTINE
    mode = str(data.get("uninstall_mode", "") or "").strip().lower()
    base["uninstall_mode"] = mode if mode in UNINSTALL_MODES else DEFAULT_UNINSTALL_MODE
    ch = str(data.get("update_channel", "") or "").strip().lower()
    base["update_channel"] = ch if ch in UPDATE_CHANNELS else DEFAULT_UPDATE_CHANNEL
    raw_url = str(data.get("update_url", "") or "").strip()
    base["update_url"] = raw_url[:512]
    base["updated_at"] = str(data.get("updated_at", "") or "")
    if data.get("schema") == SETTINGS_SCHEMA:
        base["schema"] = SETTINGS_SCHEMA
    return base


def load_settings(path: Optional[str] = None) -> dict:
    target = settings_path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except OSError:
        return default_settings()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return default_settings()
    return normalize(payload)


def save_settings(data: dict, path: Optional[str] = None) -> Path:
    target = settings_path(path)
    payload = normalize(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return target

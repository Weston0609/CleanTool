"""Local rolling logs and data-directory helpers.

P2.4 keeps logs local and bounded: the product never uploads them.  The
default location is %LOCALAPPDATA%\\CleanTool\\logs, with five 2 MiB files
in total (one current file plus four rotations).
"""
from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

LOG_FILE_NAME = "cleantool.log"
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 4  # current + 4 rotations = five files, five * 2 MiB
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
_MANAGED = "_cleantool_managed"


def default_data_dir() -> Path:
    """Return the per-user data directory used by cache/index/quarantine/logs."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
    return Path(base) / "CleanTool"


def default_log_dir() -> Path:
    override = os.environ.get("CLEANTOOL_LOG_DIR")
    if override:
        return Path(override)
    return default_data_dir() / "logs"


def _file_rows(directory: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not directory.is_dir():
        return rows
    try:
        paths = sorted(
            (p for p in directory.iterdir() if p.is_file() and p.name.startswith("cleantool.log")),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            reverse=True,
        )
    except OSError:
        return rows
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            continue
        rows.append(
            {
                "name": path.name,
                "bytes": int(stat.st_size),
                "mtime": int(stat.st_mtime),
            }
        )
    return rows


def log_status(log_dir: str | Path | None = None) -> dict[str, Any]:
    """Describe where logs live without reading their contents."""
    directory = Path(log_dir) if log_dir else default_log_dir()
    rows = _file_rows(directory)
    return {
        "dir": str(directory),
        "file": str(directory / LOG_FILE_NAME),
        "max_bytes": LOG_MAX_BYTES,
        "backup_count": LOG_BACKUP_COUNT,
        "max_files": LOG_BACKUP_COUNT + 1,
        "files": rows,
        "total_bytes": sum(int(row["bytes"]) for row in rows),
    }


def setup_logging(
    log_dir: str | Path | None = None,
    *,
    level: int = logging.INFO,
) -> dict[str, Any]:
    """Install a bounded local file handler on the cleantool logger.

    Idempotent: a second call replaces only the handler installed by this
    module, never a caller's handler.  If the directory cannot be created the
    app keeps working and returns enabled=False; logging must never block a
    cleanup or a restore.
    """
    directory = Path(log_dir) if log_dir else default_log_dir()
    logger = logging.getLogger("cleantool")
    logger.setLevel(level)
    for handler in list(logger.handlers):
        if getattr(handler, _MANAGED, False):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # noqa: BLE001 - closing a log handler is best effort
                pass
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            directory / LOG_FILE_NAME,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
            delay=False,
        )
        handler.setLevel(level)
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        setattr(handler, _MANAGED, True)
        logger.addHandler(handler)
        logger.propagate = False
        return {
            "enabled": True,
            **log_status(directory),
            "error": "",
        }
    except Exception as exc:  # noqa: BLE001 - logs must never block the app
        return {
            "enabled": False,
            "dir": str(directory),
            "file": str(directory / LOG_FILE_NAME),
            "max_bytes": LOG_MAX_BYTES,
            "backup_count": LOG_BACKUP_COUNT,
            "max_files": LOG_BACKUP_COUNT + 1,
            "files": [],
            "total_bytes": 0,
            "error": f"{type(exc).__name__}: {exc}",
        }


def reset_logging() -> None:
    """Remove the module's handler (used by tests)."""
    logger = logging.getLogger("cleantool")
    for handler in list(logger.handlers):
        if getattr(handler, _MANAGED, False):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # noqa: BLE001
                pass

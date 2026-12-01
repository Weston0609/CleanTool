from __future__ import annotations

import heapq
import os
import shutil
import sqlite3
import stat
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import quote

from .index import (
    IndexError_,
    IndexExists,
    IndexNotFound,
    IndexSchemaMismatch,
    default_index_dir,
    discard_index,
    publish_index,
    staging_path,
)
from .models import DirRecord, OccupancyReport, Rule, TopFile, Verdict
from .paths import (
    FILE_ATTRIBUTE_REPARSE_POINT,
    classify,
    is_reparse_point,
    is_under,
    normalize_path,
    traverses_reparse,
)

OCCUPANCY_SCHEMA_VERSION = 1
OCCUPANCY_TOP_LIMIT = 1000
_DIR_BATCH = 500
_STOP_CHECK_FILES = 256
_PROGRESS_INTERVAL_S = 0.2

OCCUPANCY_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dirs (
    record_id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id TEXT NOT NULL,
    path TEXT NOT NULL,
    path_key TEXT NOT NULL,
    parent_path TEXT NOT NULL,
    parent_key TEXT NOT NULL,
    name TEXT NOT NULL,
    depth INTEGER NOT NULL,
    tier TEXT NOT NULL,
    rule_id TEXT NOT NULL DEFAULT '',
    category_id TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL,
    files INTEGER NOT NULL,
    dirs INTEGER NOT NULL,
    own_bytes INTEGER NOT NULL,
    own_files INTEGER NOT NULL,
    own_dirs INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    complete INTEGER NOT NULL,
    denied_self INTEGER NOT NULL,
    denied_descendants INTEGER NOT NULL,
    denied_dirs INTEGER NOT NULL,
    denied_files INTEGER NOT NULL,
    truncated_self INTEGER NOT NULL,
    truncated_descendants INTEGER NOT NULL,
    error_self INTEGER NOT NULL,
    error_descendants INTEGER NOT NULL,
    error_dirs INTEGER NOT NULL,
    error_files INTEGER NOT NULL,
    is_reparse INTEGER NOT NULL,
    reparse_descendants INTEGER NOT NULL,
    reparse_dirs INTEGER NOT NULL,
    deletable INTEGER NOT NULL DEFAULT 0,
    UNIQUE(path_key)
);
CREATE INDEX IF NOT EXISTS idx_dirs_parent ON dirs(parent_key);
CREATE INDEX IF NOT EXISTS idx_dirs_tier ON dirs(tier);
CREATE INDEX IF NOT EXISTS idx_dirs_size ON dirs(size DESC);
CREATE TABLE IF NOT EXISTS top_files (
    record_id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id TEXT NOT NULL,
    path TEXT NOT NULL,
    path_key TEXT NOT NULL,
    parent_path TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    tier TEXT NOT NULL,
    rule_id TEXT NOT NULL DEFAULT '',
    category_id TEXT NOT NULL DEFAULT '',
    deletable INTEGER NOT NULL DEFAULT 0,
    UNIQUE(path_key)
);
CREATE INDEX IF NOT EXISTS idx_top_size ON top_files(size DESC);
"""

_TIERS = {"red", "yellow", "green", "unknown"}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _path_key(path: str) -> str:
    return path.replace("/", "\\").lower()


def _as_bytes(value: int) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def occupancy_index_path(index_dir: str | Path, scan_id: str) -> Path:
    return Path(index_dir) / f"{scan_id}.occupancy.sqlite"


class OccupancyIndex:
    """SQLite directory-aggregate index for one read-only occupancy scan.

    The index is tool-owned.  It never contains a delete entry point and every
    row is written with deletable=0.  Queries are read-only connections.
    """

    def __init__(
        self, path: str | Path, scan_id: Optional[str] = None, *, create: bool = False
    ) -> None:
        self.path = Path(path)
        self.scan_id = scan_id or ""
        self._closed = False
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists():
                raise IndexExists(f"occupancy index already exists: {self.path}")
            self._conn = sqlite3.connect(str(self.path))
            self._conn.row_factory = sqlite3.Row
            self._conn.executescript(OCCUPANCY_SCHEMA)
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                (str(OCCUPANCY_SCHEMA_VERSION),),
            )
            self._conn.commit()
        else:
            if not self.path.is_file():
                raise IndexNotFound(f"occupancy index not found: {self.path}")
            uri = "file:" + quote(self.path.as_posix(), safe="/:") + "?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA query_only=ON")
            self._check_schema()
            if not self.scan_id:
                row = self._conn.execute(
                    "SELECT value FROM meta WHERE key='scan_id'"
                ).fetchone()
                if row is not None:
                    self.scan_id = str(row["value"])

    def _check_schema(self) -> None:
        try:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'"
            ).fetchone()
        except sqlite3.DatabaseError as exc:
            raise IndexSchemaMismatch(
                f"not a CleanTool occupancy index: {self.path}: {exc}"
            ) from exc
        if row is None:
            raise IndexSchemaMismatch(f"occupancy index has no schema_version: {self.path}")
        if str(row["value"]) != str(OCCUPANCY_SCHEMA_VERSION):
            raise IndexSchemaMismatch(
                f"unsupported occupancy index schema {row['value']!r}; "
                f"expected {OCCUPANCY_SCHEMA_VERSION}"
            )

    # -- metadata ---------------------------------------------------------
    def set_meta(self, key: str, value: Any) -> None:
        if self._closed:
            raise IndexError_("occupancy index is closed")
        import json

        text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        self._conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, text)
        )
        self._conn.commit()

    def set_meta_many(self, values: dict[str, Any]) -> None:
        if self._closed:
            raise IndexError_("occupancy index is closed")
        import json

        rows = []
        for key, value in values.items():
            text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
            rows.append((str(key), text))
        self._conn.executemany(
            "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", rows
        )
        self._conn.commit()

    def meta(self) -> dict[str, str]:
        return {
            str(row["key"]): str(row["value"])
            for row in self._conn.execute("SELECT key, value FROM meta ORDER BY key")
        }

    def summary_meta(self) -> dict[str, Any]:
        import json

        data: dict[str, Any] = {}
        for key, value in self.meta().items():
            try:
                data[key] = json.loads(value)
            except Exception:  # noqa: BLE001
                data[key] = value
        return data

    # -- writes (scanner only) -------------------------------------------
    _INSERT_DIR_SQL = """
        INSERT OR IGNORE INTO dirs(
            scan_id, path, path_key, parent_path, parent_key, name, depth,
            tier, rule_id, category_id, size, files, dirs,
            own_bytes, own_files, own_dirs, mtime_ns, complete,
            denied_self, denied_descendants, denied_dirs, denied_files,
            truncated_self, truncated_descendants,
            error_self, error_descendants, error_dirs, error_files,
            is_reparse, reparse_descendants, reparse_dirs, deletable
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    def _dir_values(self, record: DirRecord) -> tuple[Any, ...]:
        if record.tier not in _TIERS:
            raise ValueError(f"bad tier: {record.tier!r}")
        return (
            record.scan_id,
            record.path,
            _path_key(record.path),
            record.parent_path,
            _path_key(record.parent_path) if record.parent_path else "",
            record.name,
            int(record.depth),
            record.tier,
            record.rule_id,
            record.category_id,
            _as_bytes(record.size),
            int(record.files),
            int(record.dirs),
            _as_bytes(record.own_bytes),
            int(record.own_files),
            int(record.own_dirs),
            int(record.mtime_ns),
            int(bool(record.complete)),
            int(bool(record.denied_self)),
            int(bool(record.denied_descendants)),
            int(record.denied_dirs),
            int(record.denied_files),
            int(bool(record.truncated_self)),
            int(bool(record.truncated_descendants)),
            int(bool(record.error_self)),
            int(bool(record.error_descendants)),
            int(record.error_dirs),
            int(record.error_files),
            int(bool(record.is_reparse)),
            int(bool(record.reparse_descendants)),
            int(record.reparse_dirs),
            int(bool(record.deletable)),
        )

    def add_dirs(self, records: Iterable[DirRecord], *, commit: bool = True) -> int:
        if self._closed:
            raise IndexError_("occupancy index is closed")
        rows = [self._dir_values(record) for record in records]
        if not rows:
            return 0
        before = int(self._conn.execute("SELECT COUNT(*) AS n FROM dirs").fetchone()["n"])
        self._conn.executemany(self._INSERT_DIR_SQL, rows)
        if commit:
            self._conn.commit()
        after = int(self._conn.execute("SELECT COUNT(*) AS n FROM dirs").fetchone()["n"])
        return after - before

    def add_top(self, records: Iterable[TopFile]) -> int:
        if self._closed:
            raise IndexError_("occupancy index is closed")
        rows = [
            (
                record.scan_id,
                record.path,
                _path_key(record.path),
                record.parent_path,
                _as_bytes(record.size),
                int(record.mtime_ns),
                record.tier,
                record.rule_id,
                record.category_id,
                0,
            )
            for record in records
        ]
        if not rows:
            return 0
        before = int(self._conn.execute("SELECT COUNT(*) AS n FROM top_files").fetchone()["n"])
        self._conn.executemany(
            "INSERT OR IGNORE INTO top_files("
            "scan_id, path, path_key, parent_path, size, mtime_ns, tier, "
            "rule_id, category_id, deletable) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        self._conn.commit()
        after = int(self._conn.execute("SELECT COUNT(*) AS n FROM top_files").fetchone()["n"])
        return after - before

    def finalize(self, values: dict[str, Any]) -> None:
        values = dict(values)
        values.setdefault("schema_version", str(OCCUPANCY_SCHEMA_VERSION))
        values.setdefault("scan_id", self.scan_id)
        values.setdefault("deleted_anything", False)
        values["dir_rows"] = self.count_dirs()
        values["top_rows"] = self.count_top()
        self.set_meta_many(values)

    def count_dirs(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) AS n FROM dirs").fetchone()["n"])

    def count_top(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) AS n FROM top_files").fetchone()["n"])

    # -- read queries -----------------------------------------------------
    def _row_to_dir(self, row: sqlite3.Row) -> DirRecord:
        return DirRecord(
            record_id=int(row["record_id"]),
            scan_id=str(row["scan_id"]),
            path=str(row["path"]),
            parent_path=str(row["parent_path"]),
            name=str(row["name"]),
            depth=int(row["depth"]),
            tier=str(row["tier"]),
            rule_id=str(row["rule_id"]),
            category_id=str(row["category_id"]),
            size=int(row["size"]),
            files=int(row["files"]),
            dirs=int(row["dirs"]),
            own_bytes=int(row["own_bytes"]),
            own_files=int(row["own_files"]),
            own_dirs=int(row["own_dirs"]),
            mtime_ns=int(row["mtime_ns"]),
            complete=bool(row["complete"]),
            denied_self=bool(row["denied_self"]),
            denied_descendants=bool(row["denied_descendants"]),
            denied_dirs=int(row["denied_dirs"]),
            denied_files=int(row["denied_files"]),
            truncated_self=bool(row["truncated_self"]),
            truncated_descendants=bool(row["truncated_descendants"]),
            error_self=bool(row["error_self"]),
            error_descendants=bool(row["error_descendants"]),
            error_dirs=int(row["error_dirs"]),
            error_files=int(row["error_files"]),
            is_reparse=bool(row["is_reparse"]),
            reparse_descendants=bool(row["reparse_descendants"]),
            reparse_dirs=int(row["reparse_dirs"]),
            deletable=False,
        )

    def get(self, path: str) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT * FROM dirs WHERE path_key = ?", (_path_key(path),)
        ).fetchone()
        return self._row_to_dir(row).to_dict() if row is not None else None

    def tree(self, parent: str = "", limit: int = 500) -> dict:
        if not (1 <= limit <= 1000):
            raise ValueError("limit must be between 1 and 1000")
        parent_key = _path_key(parent) if parent else ""
        total = int(
            self._conn.execute(
                "SELECT COUNT(*) AS n FROM dirs WHERE parent_key = ?", (parent_key,)
            ).fetchone()["n"]
        )
        rows = self._conn.execute(
            "SELECT * FROM dirs WHERE parent_key = ? "
            "ORDER BY size DESC, lower(path) ASC LIMIT ?",
            (parent_key, limit),
        ).fetchall()
        return {
            "schema": "cleantool.tree.v1",
            "scan_id": self.scan_id,
            "parent": parent,
            "parent_key": parent_key,
            "total": total,
            "limit": limit,
            "truncated": total > limit,
            "items": [self._row_to_dir(row).to_dict() for row in rows],
        }

    def top(self, limit: int = 50) -> list[dict]:
        if not (1 <= limit <= 1000):
            raise ValueError("limit must be between 1 and 1000")
        rows = self._conn.execute(
            "SELECT * FROM top_files ORDER BY size DESC, lower(path) ASC LIMIT ?",
            (limit,),
        ).fetchall()
        items = []
        for row in rows:
            items.append(
                TopFile(
                    record_id=int(row["record_id"]),
                    scan_id=str(row["scan_id"]),
                    path=str(row["path"]),
                    parent_path=str(row["parent_path"]),
                    size=int(row["size"]),
                    mtime_ns=int(row["mtime_ns"]),
                    tier=str(row["tier"]),
                    rule_id=str(row["rule_id"]),
                    category_id=str(row["category_id"]),
                    deletable=False,
                ).to_dict()
            )
        return items

    def close(self) -> None:
        if not self._closed:
            self._conn.close()
            self._closed = True

    def __enter__(self) -> "OccupancyIndex":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


@dataclass
class OccupancyOptions:
    root: str = "C:\\"
    max_seconds: float = 600.0
    max_files: int = 2000000
    index_dir: Optional[str] = None
    index_path: Optional[str] = None
    publish: bool = True
    top_limit: int = OCCUPANCY_TOP_LIMIT
    exclude_roots: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.max_seconds <= 0:
            raise ValueError("max_seconds must be > 0")
        if self.max_files < 1:
            raise ValueError("max_files must be >= 1")
        if not (1 <= self.top_limit <= 5000):
            raise ValueError("top_limit must be between 1 and 5000")


@dataclass(frozen=True)
class OccupancyProgress:
    phase: str
    files: int
    dirs: int
    bytes: int
    denied: int
    errors: int
    current: str
    elapsed_s: float
    truncated: bool
    status: str

    def to_dict(self) -> dict:
        return {
            "phase": self.phase,
            "roots_total": 1,
            "roots_done": 1 if self.phase == "done" else 0,
            "files": self.files,
            "dirs": self.dirs,
            "bytes": self.bytes,
            "denied": self.denied,
            "errors": self.errors,
            "current": self.current,
            "elapsed_s": round(self.elapsed_s, 3),
            "truncated": self.truncated,
            "status": self.status,
        }


@dataclass
class _Frame:
    path: str
    parent_path: str
    name: str
    depth: int
    mtime_ns: int = 0
    tier: str = "unknown"
    rule_id: str = ""
    category_id: str = ""
    own_bytes: int = 0
    own_files: int = 0
    own_dirs: int = 0
    size: int = 0
    files: int = 0
    dirs: int = 0
    complete: bool = True
    denied_self: bool = False
    denied_descendants: bool = False
    denied_dirs: int = 0
    denied_files: int = 0
    truncated_self: bool = False
    truncated_descendants: bool = False
    error_self: bool = False
    error_descendants: bool = False
    error_dirs: int = 0
    error_files: int = 0
    is_reparse: bool = False
    reparse_descendants: bool = False
    reparse_dirs: int = 0
    children: list["_Frame"] = field(default_factory=list)


class _Ctx:
    def __init__(
        self,
        *,
        scan_id: str,
        rules: tuple[Rule, ...],
        options: OccupancyOptions,
        index: OccupancyIndex,
        progress: Optional[Callable[[OccupancyProgress], None]],
        cancel_event: Optional[object],
        excluded: tuple[str, ...] = (),
    ) -> None:
        self.scan_id = scan_id
        self.rules = rules
        self.options = options
        self.index = index
        self.progress = progress
        self.cancel_event = cancel_event
        self.excluded = excluded
        self.deadline = time.monotonic() + options.max_seconds
        self.started = time.monotonic()
        self.files = 0
        self.entries = 0
        self.dirs = 0
        self.bytes = 0
        self.denied = 0
        self.errors = 0
        self.truncated = False
        self.stopped = ""  # cancelled | timeout | limit | error
        self.current = ""
        self.error_messages: list[str] = []
        self.top_heap: list[tuple[int, str, TopFile]] = []
        self.dir_batch: list[DirRecord] = []
        self._last_progress = 0.0
        self._last_stop_check = 0.0

    def is_excluded(self, path: str) -> bool:
        return any(is_under(path, root) for root in self.excluded)

    def check_stop(self, *, force: bool = False) -> Optional[str]:
        now = time.monotonic()
        if not force and now - self._last_stop_check < 0.1:
            return None
        self._last_stop_check = now
        if self.cancel_event is not None and getattr(
            self.cancel_event, "is_set", lambda: False
        )():
            self.stopped = "cancelled"
            self.truncated = True
            return "cancelled"
        if now >= self.deadline:
            self.stopped = "timeout"
            self.truncated = True
            return "timeout"
        return None

    def note_error(self, text: str, *, denied: bool = False) -> None:
        # Permission failures are a separate counter; they are not tool errors.
        if not denied:
            self.errors += 1
        if len(self.error_messages) < 100:
            self.error_messages.append(text)

    def emit(self, *, force: bool = False) -> None:
        if self.progress is None:
            return
        now = time.monotonic()
        if not force and now - self._last_progress < _PROGRESS_INTERVAL_S:
            return
        self._last_progress = now
        try:
            self.progress(
                OccupancyProgress(
                    phase="occupancy" if not self.stopped else "stopping",
                    files=self.files,
                    dirs=self.dirs,
                    bytes=self.bytes,
                    denied=self.denied,
                    errors=self.errors,
                    current=self.current,
                    elapsed_s=now - self.started,
                    truncated=self.truncated,
                    status=self.stopped or "running",
                )
            )
        except Exception:  # noqa: BLE001 - UI callback must never abort scan
            pass

    def offer_top(self, path: str, parent_path: str, size: int, mtime_ns: int) -> None:
        if size <= 0:
            return
        if len(self.top_heap) >= self.options.top_limit and size <= self.top_heap[0][0]:
            return
        verdict = classify(path, self.rules, verify_reparse=False)
        record = TopFile(
            record_id=0,
            scan_id=self.scan_id,
            path=path,
            parent_path=parent_path,
            size=size,
            mtime_ns=mtime_ns,
            tier=verdict.tier.value,
            rule_id=verdict.rule_id or "",
            category_id=verdict.category or "",
            deletable=False,
        )
        heapq.heappush(self.top_heap, (size, _path_key(path), path, record))
        if len(self.top_heap) > self.options.top_limit:
            heapq.heappop(self.top_heap)

    def add_dir(self, record: DirRecord) -> None:
        self.dir_batch.append(record)
        if len(self.dir_batch) >= _DIR_BATCH:
            self.flush()

    def flush(self) -> None:
        if self.dir_batch:
            self.index.add_dirs(self.dir_batch)
            self.dir_batch.clear()


def _classify_dir(ctx: _Ctx, path: str) -> tuple[str, str, str]:
    verdict: Verdict = classify(path, ctx.rules, verify_reparse=False)
    return verdict.tier.value, verdict.rule_id or "", verdict.category or ""


def _new_frame(ctx: _Ctx, path: str, parent_path: str, name: str, depth: int,
               mtime_ns: int = 0, *, is_reparse: bool = False) -> _Frame:
    tier, rule_id, category_id = _classify_dir(ctx, path)
    frame = _Frame(
        path=path,
        parent_path=parent_path,
        name=name,
        depth=depth,
        mtime_ns=int(mtime_ns),
        tier=tier,
        rule_id=rule_id,
        category_id=category_id,
        is_reparse=is_reparse,
        complete=not is_reparse,
    )
    if is_reparse:
        frame.reparse_dirs = 1
    return frame


def _list_dir(ctx: _Ctx, frame: _Frame) -> None:
    ctx.current = frame.path
    try:
        iterator = os.scandir(frame.path)
    except PermissionError as exc:
        frame.denied_self = True
        frame.complete = False
        frame.denied_dirs = 1
        ctx.denied += 1
        ctx.note_error(f"denied: {frame.path}: {exc}", denied=True)
        return
    except OSError as exc:
        frame.error_self = True
        frame.complete = False
        frame.error_dirs = 1
        ctx.note_error(f"{_error_text(exc)} @ {frame.path}")
        return

    with iterator:
        for entry in iterator:
            entry_path = os.path.join(frame.path, entry.name)
            if ctx.is_excluded(entry_path):
                continue
            ctx.entries += 1
            if ctx.entries % _STOP_CHECK_FILES == 0:
                stop = ctx.check_stop(force=True)
                if stop is not None:
                    frame.truncated_self = True
                    frame.complete = False
                    return
                ctx.emit()
            try:
                st = entry.stat(follow_symlinks=False)
            except PermissionError as exc:
                frame.denied_files += 1
                frame.complete = False
                ctx.denied += 1
                ctx.note_error(f"denied metadata: {entry.path}: {exc}", denied=True)
                continue
            except OSError as exc:
                frame.error_files += 1
                frame.complete = False
                ctx.note_error(f"{_error_text(exc)} @ {entry.path}")
                continue

            attrs = getattr(st, "st_file_attributes", 0)
            is_reparse = bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT) or stat.S_ISLNK(
                st.st_mode
            )
            is_dir = stat.S_ISDIR(st.st_mode)
            if is_dir:
                frame.own_dirs += 1
                child = _new_frame(
                    ctx,
                    os.path.join(frame.path, entry.name),
                    frame.path,
                    entry.name,
                    frame.depth + 1,
                    int(getattr(st, "st_mtime_ns", 0)),
                    is_reparse=is_reparse,
                )
                if is_reparse:
                    frame.reparse_descendants = True
                    frame.complete = False
                frame.children.append(child)
                ctx.dirs += 1
                continue

            size = 0 if is_reparse else _as_bytes(getattr(st, "st_size", 0))
            frame.own_files += 1
            frame.own_bytes += size
            ctx.files += 1
            ctx.bytes += size
            if is_reparse:
                frame.reparse_descendants = True
                frame.complete = False
                continue
            ctx.offer_top(
                entry.path,
                frame.path,
                size,
                int(getattr(st, "st_mtime_ns", 0)),
            )
            if ctx.files >= ctx.options.max_files:
                # A single huge directory must not overrun max_files before
                # the loop ends; stop at the exact boundary and mark the
                # branch partial.
                ctx.stopped = "limit"
                ctx.truncated = True
                frame.truncated_self = True
                frame.complete = False
                return

    if ctx.files >= ctx.options.max_files:
        ctx.stopped = "limit"
        ctx.truncated = True
        frame.truncated_self = True
        frame.complete = False


def _finalize(ctx: _Ctx, frame: _Frame) -> None:
    frame.size = frame.own_bytes + sum(child.size for child in frame.children)
    frame.files = frame.own_files + sum(child.files for child in frame.children)
    frame.dirs = frame.own_dirs + sum(child.dirs for child in frame.children)
    frame.denied_dirs = (1 if frame.denied_self else 0) + sum(
        child.denied_dirs for child in frame.children
    )
    frame.denied_files = frame.denied_files + sum(
        child.denied_files for child in frame.children
    )
    frame.error_dirs = (1 if frame.error_self else 0) + sum(
        child.error_dirs for child in frame.children
    )
    frame.error_files = frame.error_files + sum(
        child.error_files for child in frame.children
    )
    frame.reparse_dirs = (1 if frame.is_reparse else 0) + sum(
        child.reparse_dirs for child in frame.children
    )
    frame.denied_descendants = (
        frame.denied_files > 0
        or any(
            child.denied_self or child.denied_descendants for child in frame.children
        )
    )
    frame.truncated_descendants = any(
        child.truncated_self or child.truncated_descendants for child in frame.children
    )
    frame.error_descendants = (
        frame.error_files > 0
        or any(
            child.error_self or child.error_descendants for child in frame.children
        )
    )
    frame.reparse_descendants = frame.reparse_descendants or any(
        child.is_reparse or child.reparse_descendants for child in frame.children
    )
    frame.complete = (
        not frame.denied_self
        and not frame.truncated_self
        and not frame.error_self
        and not frame.is_reparse
        and frame.denied_files == 0
        and frame.error_files == 0
        and all(child.complete for child in frame.children)
    )
    record = DirRecord(
        record_id=0,
        scan_id=ctx.scan_id,
        path=frame.path,
        parent_path=frame.parent_path,
        name=frame.name,
        depth=frame.depth,
        tier=frame.tier,
        rule_id=frame.rule_id,
        category_id=frame.category_id,
        size=frame.size,
        files=frame.files,
        dirs=frame.dirs,
        own_bytes=frame.own_bytes,
        own_files=frame.own_files,
        own_dirs=frame.own_dirs,
        mtime_ns=frame.mtime_ns,
        complete=frame.complete,
        denied_self=frame.denied_self,
        denied_descendants=frame.denied_descendants,
        denied_dirs=frame.denied_dirs,
        denied_files=frame.denied_files,
        truncated_self=frame.truncated_self,
        truncated_descendants=frame.truncated_descendants,
        error_self=frame.error_self,
        error_descendants=frame.error_descendants,
        error_dirs=frame.error_dirs,
        error_files=frame.error_files,
        is_reparse=frame.is_reparse,
        reparse_descendants=frame.reparse_descendants,
        reparse_dirs=frame.reparse_dirs,
        deletable=False,
    )
    ctx.add_dir(record)
    frame.children.clear()
    ctx.emit()


def _unwind(ctx: _Ctx, stack: list[tuple[str, _Frame]], current: _Frame) -> None:
    """Finalize the partially walked branch so a cancelled/timeout report is coherent."""
    _finalize(ctx, current)
    while stack:
        action, pending = stack.pop()
        if action == "close":
            _finalize(ctx, pending)


def _walk(ctx: _Ctx, root: _Frame) -> _Frame:
    stack: list[tuple[str, _Frame]] = [("open", root)]
    while stack:
        action, frame = stack.pop()
        if action == "close":
            _finalize(ctx, frame)
            continue

        if frame.is_reparse:
            stack.append(("close", frame))
            continue
        stop = ctx.check_stop(force=True)
        if stop is not None:
            frame.truncated_self = True
            frame.complete = False
            ctx.truncated = True
            _unwind(ctx, stack, frame)
            return root
        _list_dir(ctx, frame)
        if ctx.stopped:
            _unwind(ctx, stack, frame)
            return root
        stack.append(("close", frame))
        for child in reversed(frame.children):
            stack.append(("open", child))
    return root


def _top_files(ctx: _Ctx) -> list[TopFile]:
    ordered = sorted(ctx.top_heap, key=lambda item: (-item[3].size, item[3].path))
    return [item[3] for item in ordered]


def _top_by_tier(records: Iterable[TopFile]) -> dict[str, dict[str, int]]:
    out = {tier: {"files": 0, "bytes": 0} for tier in ("red", "yellow", "green", "unknown")}
    for record in records:
        if record.tier in out:
            out[record.tier]["files"] += 1
            out[record.tier]["bytes"] += int(record.size)
    return out


def scan_occupancy(
    *,
    scan_id: Optional[str] = None,
    rules: Iterable[Rule],
    rules_version: str,
    rules_hash: str,
    options: Optional[OccupancyOptions] = None,
    progress: Optional[Callable[[OccupancyProgress], None]] = None,
    cancel_event: Optional[object] = None,
) -> OccupancyReport:
    """Read-only full-volume metadata scan.

    Only directory aggregates and a bounded Top list are persisted.  No file
    content is read, no FileRecord is written, and every row is non-deletable.
    """
    from .indexer import TOOL_VERSION

    opts = options or OccupancyOptions()
    scan_id = scan_id or (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
    started_at = _now_iso()
    started = time.monotonic()
    root = normalize_path(opts.root)
    if not os.path.isdir(root):
        raise ValueError(f"root is not a directory: {root}")
    if traverses_reparse(root):
        raise ValueError(f"refusing to index a reparse-point root: {root}")
    try:
        st = os.stat(root, follow_symlinks=False)
    except OSError as exc:
        raise ValueError(f"cannot stat root {root}: {_error_text(exc)}") from exc

    drive_path = os.path.splitdrive(root)[0] + "\\"
    try:
        usage = shutil.disk_usage(root)
        drive_total, drive_used, drive_free = usage.total, usage.used, usage.free
    except OSError:
        drive_total = drive_used = drive_free = 0

    if opts.index_path:
        final_path = Path(opts.index_path)
        index_dir = final_path.parent
        exclude_index_dir = False
    else:
        index_dir = Path(opts.index_dir) if opts.index_dir else default_index_dir()
        final_path = occupancy_index_path(index_dir, scan_id)
        exclude_index_dir = True
    staging = staging_path(final_path)
    normal_index_dir = normalize_path(str(index_dir))
    if exclude_index_dir and is_under(root, normal_index_dir):
        raise ValueError(
            f"index_dir must not contain the scan root: {normal_index_dir}"
        )
    excluded = []
    for item in opts.exclude_roots:
        try:
            excluded.append(normalize_path(item))
        except Exception:  # noqa: BLE001 - a bad exclusion is ignored, never fatal
            continue
    if exclude_index_dir:
        excluded.append(normal_index_dir)
    excluded.append(normalize_path(str(final_path)))
    excluded.append(normalize_path(str(staging)))
    index = OccupancyIndex(staging, scan_id, create=True)
    ctx = _Ctx(
        scan_id=scan_id,
        rules=tuple(rules),
        options=opts,
        index=index,
        progress=progress,
        cancel_event=cancel_event,
        excluded=tuple(dict.fromkeys(excluded)),
    )
    report: Optional[OccupancyReport] = None
    try:
        root_name = root.rstrip("\\") or root
        root_frame = _new_frame(
            ctx,
            root,
            "",
            root_name,
            0,
            int(getattr(st, "st_mtime_ns", 0)),
            is_reparse=False,
        )
        root_frame.own_dirs = 0
        ctx.dirs = 1
        ctx.emit(force=True)
        _walk(ctx, root_frame)
        ctx.flush()
        status = ctx.stopped if ctx.stopped in ("cancelled", "timeout") else "complete"
        if ctx.stopped == "limit":
            status = "partial"
        if status == "complete" and ctx.truncated:
            status = "partial"
        coverage = "complete" if status == "complete" and root_frame.complete else "partial"
        top = _top_files(ctx)
        by_tier = _top_by_tier(top)
        totals = {
            "bytes": root_frame.size,
            "files": root_frame.files,
            "dirs": root_frame.dirs + 1,
            "denied_dirs": root_frame.denied_dirs,
            "denied_files": root_frame.denied_files,
            "error_dirs": root_frame.error_dirs,
            "error_files": root_frame.error_files,
            "reparse_dirs": root_frame.reparse_dirs,
            "errors": ctx.errors,
            "top_limit": opts.top_limit,
        }
        finished_at = _now_iso()
        duration_s = time.monotonic() - started
        index.add_top(top)
        index.finalize(
            {
                "scan_id": scan_id,
                "mode": "occupancy",
                "root": root,
                "status": status,
                "coverage": coverage,
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_ms": int(duration_s * 1000),
                "rules_version": rules_version,
                "rules_hash": rules_hash,
                "tool_version": TOOL_VERSION,
                "max_seconds": opts.max_seconds,
                "max_files": opts.max_files,
                "truncated": bool(ctx.truncated),
                "cancelled": status == "cancelled",
                "totals": totals,
                "top_by_tier": by_tier,
                "drive_path": drive_path,
                "drive_total": drive_total,
                "drive_used": drive_used,
                "drive_free": drive_free,
                "deleted_anything": False,
            }
        )
        report = OccupancyReport(
            scan_id=scan_id,
            started_at=started_at,
            finished_at=finished_at,
            duration_s=duration_s,
            mode="occupancy",
            status=status,
            coverage=coverage,
            rules_version=rules_version,
            rules_hash=rules_hash,
            tool_version=TOOL_VERSION,
            root=root,
            drive_path=drive_path,
            drive_total=drive_total,
            drive_used=drive_used,
            drive_free=drive_free,
            max_seconds=opts.max_seconds,
            max_files=opts.max_files,
            totals=totals,
            top_by_tier=by_tier,
            index_path=None,
            index_dir_rows=index.count_dirs(),
            index_top_rows=index.count_top(),
            index_complete=coverage == "complete",
            top_files=top,
            errors=ctx.error_messages[:50],
            truncated=bool(ctx.truncated),
            cancelled=status == "cancelled",
            deleted_anything=False,
        )
        ctx.emit(force=True)
    except Exception as exc:  # noqa: BLE001 - report an error, never guess
        ctx.note_error(_error_text(exc))
        finished_at = _now_iso()
        duration_s = time.monotonic() - started
        report = OccupancyReport(
            scan_id=scan_id,
            started_at=started_at,
            finished_at=finished_at,
            duration_s=duration_s,
            mode="occupancy",
            status="error",
            coverage="partial",
            rules_version=rules_version,
            rules_hash=rules_hash,
            tool_version=TOOL_VERSION,
            root=root,
            drive_path=drive_path,
            drive_total=drive_total,
            drive_used=drive_used,
            drive_free=drive_free,
            max_seconds=opts.max_seconds,
            max_files=opts.max_files,
            totals={},
            top_by_tier={},
            index_path=None,
            index_dir_rows=0,
            index_top_rows=0,
            index_complete=False,
            top_files=[],
            errors=ctx.error_messages[:50],
            truncated=True,
            cancelled=False,
            deleted_anything=False,
        )
    finally:
        try:
            ctx.flush()
        except Exception:  # noqa: BLE001
            pass
        index.close()

    if report is not None:
        if opts.publish and report.status == "complete":
            try:
                publish_index(staging, final_path)
                report.index_path = str(final_path)
            except Exception as exc:  # noqa: BLE001
                report.status = "error"
                report.coverage = "partial"
                report.index_complete = False
                report.errors.append(f"index publish failed: {_error_text(exc)}")
        elif opts.publish:
            discard_index(staging)
        else:
            report.index_path = str(staging)
        if report.status != "complete":
            report.index_complete = False
    return report

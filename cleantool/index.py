from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import quote

from .models import FILE_STATUSES, FileRecord

INDEX_SCHEMA_VERSION = 1
INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    record_id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id TEXT NOT NULL,
    root_id TEXT NOT NULL,
    rule_id TEXT NOT NULL DEFAULT '',
    category_id TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL,
    path_key TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    tier TEXT NOT NULL,
    status TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    reason_text TEXT NOT NULL,
    depth INTEGER NOT NULL,
    is_reparse INTEGER NOT NULL DEFAULT 0,
    is_dir INTEGER NOT NULL DEFAULT 0,
    deletable INTEGER NOT NULL DEFAULT 0,
    auto_select INTEGER NOT NULL DEFAULT 0,
    UNIQUE(path_key)
);
CREATE INDEX IF NOT EXISTS idx_files_tier_status ON files(tier, status);
CREATE INDEX IF NOT EXISTS idx_files_root ON files(root_id);
CREATE INDEX IF NOT EXISTS idx_files_rule ON files(rule_id);
CREATE INDEX IF NOT EXISTS idx_files_size ON files(is_dir, size DESC);
"""

_TIERS = {"red", "yellow", "green", "unknown"}
_STATUSES = set(FILE_STATUSES)
_ORDER_SQL = {
    "size_desc": "is_dir ASC, size DESC, path ASC",
    "size_asc": "is_dir ASC, size ASC, path ASC",
    "path_asc": "is_dir ASC, path ASC",
}


class IndexError_(RuntimeError):
    """Base class for index errors (kept separate from builtin IndexError)."""


class IndexNotFound(IndexError_):
    pass


class IndexSchemaMismatch(IndexError_):
    pass


class IndexExists(IndexError_):
    pass


def _as_bytes(value: int) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _as_bool(value: Any) -> bool:
    return bool(value)


class ScanIndex:
    """SQLite file index for one read-only scan.

    This class never deletes user files.  It writes only the tool-owned index
    database (and its staging file).  All query methods are safe for the
    `files` CLI and for a UI adapter; a read-only connection cannot mutate the
    index.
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
                raise IndexExists(f"index already exists: {self.path}")
            self._conn = sqlite3.connect(str(self.path))
            self._conn.row_factory = sqlite3.Row
            self._conn.executescript(INDEX_SCHEMA)
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                (str(INDEX_SCHEMA_VERSION),),
            )
            self._conn.commit()
        else:
            if not self.path.is_file():
                raise IndexNotFound(f"index not found: {self.path}")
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

    # -- metadata ---------------------------------------------------------
    def _check_schema(self) -> None:
        try:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'"
            ).fetchone()
        except sqlite3.DatabaseError as exc:
            raise IndexSchemaMismatch(f"not a CleanTool index: {self.path}: {exc}") from exc
        if row is None:
            raise IndexSchemaMismatch(f"index has no schema_version: {self.path}")
        if str(row["value"]) != str(INDEX_SCHEMA_VERSION):
            raise IndexSchemaMismatch(
                f"unsupported index schema {row['value']!r}; expected {INDEX_SCHEMA_VERSION}"
            )

    def set_meta(self, key: str, value: Any) -> None:
        if self._closed:
            raise IndexError_("index is closed")
        text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        self._conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, text)
        )
        self._conn.commit()

    def set_meta_many(self, values: dict[str, Any]) -> None:
        if self._closed:
            raise IndexError_("index is closed")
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

    # -- writes (scanner only) -------------------------------------------
    _INSERT_SQL = """
        INSERT OR IGNORE INTO files(
            scan_id, root_id, rule_id, category_id, path, path_key,
            size, mtime_ns, tier, status, reason_code, reason_text,
            depth, is_reparse, is_dir, deletable, auto_select
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """

    def _row_values(self, record: FileRecord) -> tuple[Any, ...]:
        if record.status not in _STATUSES:
            raise ValueError(f"bad status: {record.status!r}")
        if record.tier not in _TIERS:
            raise ValueError(f"bad tier: {record.tier!r}")
        return (
            record.scan_id,
            record.root_id,
            record.rule_id,
            record.category_id,
            record.path,
            record.path.replace("/", "\\").lower(),
            _as_bytes(record.size),
            int(record.mtime_ns),
            record.tier,
            record.status,
            record.reason_code,
            record.reason_text,
            int(record.depth),
            int(bool(record.is_reparse)),
            int(bool(record.is_dir)),
            int(bool(record.deletable)),
            int(bool(record.auto_select)),
        )

    def add(self, record: FileRecord) -> Optional[int]:
        if self._closed:
            raise IndexError_("index is closed")
        cur = self._conn.execute(self._INSERT_SQL, self._row_values(record))
        if cur.rowcount != 1:
            self._conn.commit()
            return None
        self._conn.commit()
        return int(cur.lastrowid)

    def add_many(self, records: Iterable[FileRecord]) -> int:
        if self._closed:
            raise IndexError_("index is closed")
        rows = [self._row_values(record) for record in records]
        if not rows:
            return 0
        before = int(self._conn.execute("SELECT COUNT(*) AS n FROM files").fetchone()["n"])
        self._conn.executemany(self._INSERT_SQL, rows)
        self._conn.commit()
        after = int(self._conn.execute("SELECT COUNT(*) AS n FROM files").fetchone()["n"])
        return after - before

    def finalize(self, values: dict[str, Any]) -> None:
        values = dict(values)
        values.setdefault("schema_version", str(INDEX_SCHEMA_VERSION))
        values.setdefault("scan_id", self.scan_id)
        values.setdefault("deleted_anything", False)
        values["file_rows"] = self.count(files_only=True)
        values["dir_rows"] = self.count(files_only=False) - values["file_rows"]
        self.set_meta_many(values)

    # -- read queries -----------------------------------------------------
    def count(self, *, tier: Optional[str] = None, status: Optional[str] = None,
              files_only: bool = False) -> int:
        where, params = self._where(tier=tier, status=status, files_only=files_only)
        row = self._conn.execute("SELECT COUNT(*) AS n FROM files" + where, params).fetchone()
        return int(row["n"])

    def _where(self, *, tier: Optional[str], status: Optional[str], rule_id: Optional[str] = None,
               root_id: Optional[str] = None, files_only: bool = False) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if tier is not None:
            if tier not in _TIERS:
                raise ValueError(f"bad tier: {tier!r}")
            clauses.append("tier = ?")
            params.append(tier)
        if status is not None:
            if status not in _STATUSES:
                raise ValueError(f"bad status: {status!r}")
            clauses.append("status = ?")
            params.append(status)
        if rule_id is not None:
            clauses.append("rule_id = ?")
            params.append(rule_id)
        if root_id is not None:
            clauses.append("root_id = ?")
            params.append(root_id)
        if files_only:
            clauses.append("is_dir = 0")
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    def page(self, *, tier: Optional[str] = None, status: Optional[str] = None,
             rule_id: Optional[str] = None, root_id: Optional[str] = None,
             offset: int = 0, limit: int = 200, order: str = "size_desc",
             files_only: bool = False) -> dict:
        if offset < 0:
            raise ValueError("offset must be >= 0")
        if not (1 <= limit <= 1000):
            raise ValueError("limit must be between 1 and 1000")
        if order not in _ORDER_SQL:
            raise ValueError(f"bad order: {order!r}")
        where, params = self._where(
            tier=tier, status=status, rule_id=rule_id, root_id=root_id,
            files_only=files_only,
        )
        total = int(
            self._conn.execute("SELECT COUNT(*) AS n FROM files" + where, params).fetchone()["n"]
        )
        rows = self._conn.execute(
            "SELECT * FROM files" + where + " ORDER BY " + _ORDER_SQL[order] + " LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
        return {
            "scan_id": self.scan_id,
            "total": total,
            "offset": offset,
            "limit": limit,
            "order": order,
            "items": [self._row_to_record(row).to_dict() for row in rows],
        }

    def record(self, record_id: int) -> Optional[FileRecord]:
        """Return one record by id, or None.  P2 re-resolves every plan item."""
        row = self._conn.execute(
            "SELECT * FROM files WHERE record_id = ?", (int(record_id),)
        ).fetchone()
        return self._row_to_record(row) if row is not None else None

    def _row_to_record(self, row: sqlite3.Row) -> FileRecord:
        return FileRecord(
            record_id=int(row["record_id"]),
            scan_id=str(row["scan_id"]),
            root_id=str(row["root_id"]),
            rule_id=str(row["rule_id"]),
            category_id=str(row["category_id"]),
            path=str(row["path"]),
            size=int(row["size"]),
            mtime_ns=int(row["mtime_ns"]),
            tier=str(row["tier"]),
            status=str(row["status"]),
            reason_code=str(row["reason_code"]),
            reason_text=str(row["reason_text"]),
            depth=int(row["depth"]),
            is_reparse=bool(row["is_reparse"]),
            is_dir=bool(row["is_dir"]),
            deletable=bool(row["deletable"]),
            auto_select=bool(row["auto_select"]),
        )

    def facets(self) -> dict[str, dict[str, int]]:
        tiers = {"red": 0, "yellow": 0, "green": 0, "unknown": 0}
        statuses = {status: 0 for status in FILE_STATUSES}
        for row in self._conn.execute(
            "SELECT tier, status, COUNT(*) AS n FROM files GROUP BY tier, status"
        ):
            tier = str(row["tier"])
            status = str(row["status"])
            if tier in tiers:
                tiers[tier] += int(row["n"])
            if status in statuses:
                statuses[status] += int(row["n"])
        return {"tier": tiers, "status": statuses}

    def by_tier(self) -> dict[str, dict[str, int]]:
        out = {tier: {"files": 0, "dirs": 0, "bytes": 0} for tier in ("red", "yellow", "green", "unknown")}
        for row in self._conn.execute(
            "SELECT tier, "
            "COALESCE(SUM(CASE WHEN is_dir=0 THEN 1 ELSE 0 END),0) AS files, "
            "COALESCE(SUM(CASE WHEN is_dir=1 THEN 1 ELSE 0 END),0) AS dirs, "
            "COALESCE(SUM(CASE WHEN is_dir=0 THEN size ELSE 0 END),0) AS bytes "
            "FROM files GROUP BY tier"
        ):
            tier = str(row["tier"])
            if tier in out:
                out[tier] = {
                    "files": int(row["files"]),
                    "dirs": int(row["dirs"]),
                    "bytes": int(row["bytes"]),
                }
        return out

    def totals(self) -> dict[str, int]:
        row = self._conn.execute(
            """
            SELECT
              COALESCE(SUM(CASE WHEN is_dir=0 THEN 1 ELSE 0 END),0) AS files,
              COALESCE(SUM(CASE WHEN is_dir=1 THEN 1 ELSE 0 END),0) AS dirs,
              COALESCE(SUM(CASE WHEN is_dir=0 THEN size ELSE 0 END),0) AS bytes,
              COALESCE(SUM(CASE WHEN status='candidate' AND is_dir=0 THEN 1 ELSE 0 END),0) AS candidate_files,
              COALESCE(SUM(CASE WHEN status='candidate' AND is_dir=0 THEN size ELSE 0 END),0) AS candidate_bytes,
              COALESCE(SUM(CASE WHEN status='skipped_denied' AND is_dir=0 THEN 1 ELSE 0 END),0) AS denied_files,
              COALESCE(SUM(CASE WHEN status='skipped_denied' AND is_dir=1 THEN 1 ELSE 0 END),0) AS denied_dirs,
              COALESCE(SUM(CASE WHEN status='error' THEN 1 ELSE 0 END),0) AS errors,
              COALESCE(SUM(CASE WHEN status='skipped_reparse' THEN 1 ELSE 0 END),0) AS reparse_skipped
            FROM files
            """
        ).fetchone()
        return {
            "files": int(row["files"]),
            "dirs": int(row["dirs"]),
            "bytes": int(row["bytes"]),
            "candidate_files": int(row["candidate_files"]),
            "candidate_bytes": int(row["candidate_bytes"]),
            "denied_files": int(row["denied_files"]),
            "denied_dirs": int(row["denied_dirs"]),
            "errors": int(row["errors"]),
            "reparse_skipped": int(row["reparse_skipped"]),
        }

    def rule_stats(self, rule_id: str) -> dict[str, int]:
        row = self._conn.execute(
            """
            SELECT
              COALESCE(SUM(CASE WHEN is_dir=0 THEN 1 ELSE 0 END),0) AS files,
              COALESCE(SUM(CASE WHEN is_dir=1 THEN 1 ELSE 0 END),0) AS dirs,
              COALESCE(SUM(CASE WHEN is_dir=0 THEN size ELSE 0 END),0) AS bytes,
              COALESCE(SUM(CASE WHEN is_dir=0 AND status='candidate' THEN 1 ELSE 0 END),0) AS candidate_files,
              COALESCE(SUM(CASE WHEN is_dir=0 AND status='candidate' THEN size ELSE 0 END),0) AS candidate_bytes,
              COALESCE(SUM(CASE WHEN status='skipped_denied' AND is_dir=0 THEN 1 ELSE 0 END),0) AS denied_files,
              COALESCE(SUM(CASE WHEN status='skipped_denied' AND is_dir=1 THEN 1 ELSE 0 END),0) AS denied_dirs,
              COALESCE(SUM(CASE WHEN status='error' THEN 1 ELSE 0 END),0) AS errors,
              COALESCE(SUM(CASE WHEN status='skipped_reparse' THEN 1 ELSE 0 END),0) AS reparse_skipped,
              COALESCE(SUM(CASE WHEN status='skipped_truncated' THEN 1 ELSE 0 END),0) AS truncated_rows
            FROM files WHERE rule_id = ?
            """,
            (rule_id,),
        ).fetchone()
        return {key: int(row[key]) for key in row.keys()}

    def top_candidates(self, limit: int = 100) -> list[FileRecord]:
        if not (1 <= limit <= 1000):
            raise ValueError("limit must be between 1 and 1000")
        rows = self._conn.execute(
            "SELECT * FROM files WHERE is_dir=0 AND status='candidate' "
            "ORDER BY size DESC, path ASC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def summary_meta(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        for key, value in self.meta().items():
            try:
                data[key] = json.loads(value)
            except Exception:  # noqa: BLE001 - strings such as scan_id stay strings
                data[key] = value
        return data

    def close(self) -> None:
        if not self._closed:
            self._conn.close()
            self._closed = True

    def __enter__(self) -> "ScanIndex":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def default_index_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
    return Path(base) / "CleanTool" / "index"


def staging_path(final: str | Path) -> Path:
    final = Path(final)
    return final.with_name(final.name + ".staging-" + os.urandom(6).hex())


def publish_index(staging: str | Path, final: str | Path) -> Path:
    staging = Path(staging)
    final = Path(final)
    if final.exists():
        raise IndexExists(f"index already exists: {final}")
    final.parent.mkdir(parents=True, exist_ok=True)
    os.replace(staging, final)
    return final


def discard_index(path: str | Path) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


_INDEX_NAME_RE = re.compile(r"^(?P<sid>[A-Za-z0-9_-]+)\.sqlite$")
_OCCUPANCY_NAME_RE = re.compile(r"^(?P<sid>[A-Za-z0-9_-]+)\.occupancy\.sqlite$")


def prune_index_dir(
    index_dir: str | Path,
    *,
    keep: int = 3,
    protect: Iterable[str] = (),
    dry_run: bool = False,
) -> dict[str, Any]:
    """Delete only stale tool-owned index files under *index_dir*.

    Retention is per index kind: the newest *keep* "<scan_id>.sqlite" files
    and the newest *keep* "<scan_id>.occupancy.sqlite" files are kept.
    *protect* lists scan_ids that must never be removed.  Symlinks, staging
    files, directories and names outside the two exact patterns are untouched.
    Every candidate is re-checked to resolve inside *index_dir* immediately
    before unlink.
    """
    if keep < 1:
        raise ValueError("keep must be >= 1")
    root = Path(index_dir)
    result: dict[str, Any] = {
        "index_dir": str(root),
        "keep": int(keep),
        "dry_run": bool(dry_run),
        "scanned": 0,
        "kept": 0,
        "protected": 0,
        "removed": [],
        "errors": [],
    }
    if not root.is_dir():
        result["errors"].append(f"index directory not found: {root}")
        return result
    try:
        root_resolved = root.resolve(strict=True)
    except OSError as exc:
        result["errors"].append(f"cannot resolve index directory: {root}: {exc}")
        return result

    try:
        entries = list(root.iterdir())
    except OSError as exc:
        result["errors"].append(f"cannot list index directory: {root}: {exc}")
        return result

    groups: dict[str, list[tuple[float, str, Path]]] = {"scan": [], "occupancy": []}
    protected = {str(item) for item in protect}
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
        except OSError:
            continue
        match = _OCCUPANCY_NAME_RE.match(entry.name)
        kind = "occupancy"
        if match is None:
            match = _INDEX_NAME_RE.match(entry.name)
            kind = "scan"
        if match is None:
            continue
        result["scanned"] += 1
        scan_id = match.group("sid")
        if scan_id in protected:
            result["protected"] += 1
            continue
        try:
            mtime = entry.stat().st_mtime
        except OSError:
            mtime = 0.0
        groups[kind].append((mtime, scan_id, entry))

    for kind, items in groups.items():
        items.sort(key=lambda item: (-item[0], item[2].name))
        result["kept"] += min(len(items), keep)
        for _mtime, _scan_id, path in items[keep:]:
            name = path.name
            try:
                if path.is_symlink():
                    continue
                if path.parent.resolve(strict=True) != root_resolved:
                    result["errors"].append(f"refusing outside path: {path}")
                    continue
                if path.resolve(strict=True).parent != root_resolved:
                    result["errors"].append(f"refusing unresolved path: {path}")
                    continue
                if not path.is_file():
                    continue
                if not (
                    _OCCUPANCY_NAME_RE.match(name) or _INDEX_NAME_RE.match(name)
                ):
                    continue
                if dry_run:
                    result["removed"].append(str(path))
                    continue
                path.unlink()
                result["removed"].append(str(path))
            except OSError as exc:
                result["errors"].append(f"cannot remove {path}: {exc}")
    return result

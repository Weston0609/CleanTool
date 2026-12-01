from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Tier(str, Enum):
    RED = "red"
    GREEN = "green"
    YELLOW = "yellow"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return {
            "red": "禁碰区",
            "green": "放心区",
            "yellow": "谨慎区",
            "unknown": "未知区",
        }[self.value]

    @property
    def color(self) -> str:
        return {
            "red": "#C0392B",
            "green": "#1E8449",
            "yellow": "#B9770E",
            "unknown": "#6E6E6E",
        }[self.value]

    @property
    def order(self) -> int:
        return {"red": 0, "yellow": 1, "green": 2, "unknown": 3}[self.value]


@dataclass(frozen=True)
class Rule:
    id: str
    tier: Tier
    pattern: str
    match: str  # exact | subtree | glob | glob_subtree
    category: str
    title: str
    explain: str
    why: str
    auto_select: bool = False
    deletable: bool = False
    requires_admin: bool = False
    requires_closed: tuple[str, ...] = ()
    source: str = ""
    confidence: str = "high"  # high | medium
    official_only: bool = False
    official_route: str = ""
    p0_actionable: bool = False
    excludes: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "tier": self.tier.value,
            "pattern": self.pattern,
            "match": self.match,
            "category": self.category,
            "title": self.title,
            "explain": self.explain,
            "why": self.why,
            "auto_select": self.auto_select,
            "deletable": self.deletable,
            "requires_admin": self.requires_admin,
            "requires_closed": list(self.requires_closed),
            "source": self.source,
            "confidence": self.confidence,
            "official_only": self.official_only,
            "official_route": self.official_route,
            "p0_actionable": self.p0_actionable,
            "excludes": list(self.excludes),
        }


@dataclass(frozen=True)
class Operation:
    id: str
    category: str
    title: str
    command: str
    explain: str
    estimated: str
    duration: str
    requires_admin: bool
    official_route: str
    p0_actionable: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "category": self.category,
            "title": self.title,
            "command": self.command,
            "explain": self.explain,
            "estimated": self.estimated,
            "duration": self.duration,
            "requires_admin": self.requires_admin,
            "official_route": self.official_route,
            "p0_actionable": self.p0_actionable,
        }


@dataclass
class Verdict:
    input_path: str
    normalized_path: str
    tier: Tier
    rule_id: Optional[str]
    rule_title: str
    category: str
    reason: str
    deletable: bool
    auto_select: bool
    match_kind: str
    canonical_ok: bool = True
    reparse_hit: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "input_path": self.input_path,
            "normalized_path": self.normalized_path,
            "tier": self.tier.value,
            "risk_level": self.tier.value,
            "risk_label": self.tier.label,
            "rule_id": self.rule_id,
            "rule_title": self.rule_title,
            "category": self.category,
            "reason": self.reason,
            "deletable": self.deletable,
            "auto_select": self.auto_select,
            "match_kind": self.match_kind,
            "canonical_ok": self.canonical_ok,
            "reparse_hit": self.reparse_hit,
            "error": self.error,
        }


@dataclass
class FileEntry:
    path: str
    size: int
    mtime: float
    tier: str
    rule_id: str

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "size": self.size,
            "mtime": self.mtime,
            "tier": self.tier,
            "rule_id": self.rule_id,
        }


@dataclass
class CategoryResult:
    rule_id: str
    tier: Tier
    category: str
    title: str
    root: str
    actionable: bool = False
    requires_admin: bool = False
    requires_closed: tuple[str, ...] = ()
    bytes: int = 0
    files: int = 0
    dirs: int = 0
    denied: int = 0
    errors: int = 0
    reparse_skipped: int = 0
    truncated: bool = False
    samples: list[FileEntry] = field(default_factory=list)
    error_messages: list[str] = field(default_factory=list)

    def add_sample(self, entry: FileEntry, limit: int = 200) -> None:
        if len(self.samples) < limit:
            self.samples.append(entry)

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "tier": self.tier.value,
            "risk_level": self.tier.value,
            "risk_label": self.tier.label,
            "category": self.category,
            "title": self.title,
            "root": self.root,
            "actionable": self.actionable,
            "requires_admin": self.requires_admin,
            "requires_closed": list(self.requires_closed),
            "bytes": self.bytes,
            "files": self.files,
            "dirs": self.dirs,
            "denied": self.denied,
            "errors": self.errors,
            "reparse_skipped": self.reparse_skipped,
            "truncated": self.truncated,
            "samples": [s.to_dict() for s in self.samples],
            "error_messages": self.error_messages[:20],
        }


@dataclass
class ScanReport:
    started_at: str
    finished_at: str
    duration_s: float
    mode: str
    drive_path: str
    drive_total: int
    drive_used: int
    drive_free: int
    green_rule_count: int
    yellow_rule_count: int
    red_rule_count: int
    categories: list[CategoryResult] = field(default_factory=list)
    top_files: list[FileEntry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    truncated: bool = False
    deleted_anything: bool = False

    @property
    def green_bytes(self) -> int:
        return sum(c.bytes for c in self.categories if c.tier == Tier.GREEN)

    @property
    def green_files(self) -> int:
        return sum(c.files for c in self.categories if c.tier == Tier.GREEN)

    @property
    def yellow_bytes(self) -> int:
        return sum(c.bytes for c in self.categories if c.tier == Tier.YELLOW)

    @property
    def yellow_files(self) -> int:
        return sum(c.files for c in self.categories if c.tier == Tier.YELLOW)

    @property
    def denied(self) -> int:
        return sum(c.denied for c in self.categories)

    @property
    def error_count(self) -> int:
        return sum(c.errors for c in self.categories) + len(self.errors)

    def to_dict(self) -> dict:
        return {
            "schema": "cleantool.p0.scan.v1",
            "mode": self.mode,
            "deleted_anything": self.deleted_anything,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_s": round(self.duration_s, 3),
            "drive": {
                "path": self.drive_path,
                "total": self.drive_total,
                "used": self.drive_used,
                "free": self.drive_free,
            },
            "rule_counts": {
                "green": self.green_rule_count,
                "yellow": self.yellow_rule_count,
                "red": self.red_rule_count,
            },
            "totals": {
                "green_bytes": self.green_bytes,
                "green_files": self.green_files,
                "yellow_bytes": self.yellow_bytes,
                "yellow_files": self.yellow_files,
                "denied": self.denied,
                "errors": self.error_count,
                "truncated": self.truncated,
            },
            "categories": [c.to_dict() for c in self.categories],
            "top_files": [f.to_dict() for f in self.top_files],
            "errors": self.errors[:50],
        }


# ---------------------------------------------------------------------------
# P1.0 read-only index contract.  P0 classes above stay unchanged so old JSON
# and old tests remain valid; P1 uses the explicit v2 schema below.
# ---------------------------------------------------------------------------

FILE_STATUSES = (
    "candidate",
    "protected_red",
    "protected_yellow",
    "unknown",
    "skipped_denied",
    "skipped_reparse",
    "skipped_truncated",
    "error",
)

SCAN_STATUSES = ("complete", "cancelled", "timeout", "partial", "error")


@dataclass(frozen=True)
class FileRecord:
    """One row in the P1 file index.

    `status` is authoritative and is written by the classifier, never inferred
    by the UI from `tier`.  P1 is still read-only: `deletable` stays false for
    every row; `candidate` only means "eligible for a later, separately
    confirmed soft-delete phase".
    """

    record_id: int
    scan_id: str
    root_id: str
    rule_id: str
    category_id: str
    path: str
    size: int
    mtime_ns: int
    tier: str
    status: str
    reason_code: str
    reason_text: str
    depth: int
    is_reparse: bool = False
    is_dir: bool = False
    deletable: bool = False
    auto_select: bool = False

    def to_dict(self) -> dict:
        return {
            "record_id": self.record_id,
            "scan_id": self.scan_id,
            "root_id": self.root_id,
            "rule_id": self.rule_id,
            "category_id": self.category_id,
            "path": self.path,
            "size": self.size,
            "mtime_ns": self.mtime_ns,
            "tier": self.tier,
            "status": self.status,
            "reason_code": self.reason_code,
            "reason_text": self.reason_text,
            "depth": self.depth,
            "is_reparse": self.is_reparse,
            "is_dir": self.is_dir,
            "deletable": self.deletable,
            "auto_select": self.auto_select,
        }


@dataclass
class IndexCategory:
    """Category summary for scan v2 (no 200-sample cap)."""

    rule_id: str
    tier: Tier
    category: str
    title: str
    root: str
    actionable: bool = False
    requires_admin: bool = False
    requires_closed: tuple[str, ...] = ()
    scanned: bool = False
    missing: bool = False
    complete: bool = False
    truncated: bool = False
    bytes: int = 0
    files: int = 0
    dirs: int = 0
    candidate_files: int = 0
    candidate_bytes: int = 0
    denied_files: int = 0
    denied_dirs: int = 0
    errors: int = 0
    reparse_skipped: int = 0

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "tier": self.tier.value,
            "risk_level": self.tier.value,
            "risk_label": self.tier.label,
            "category": self.category,
            "title": self.title,
            "root": self.root,
            "actionable": self.actionable,
            "requires_admin": self.requires_admin,
            "requires_closed": list(self.requires_closed),
            "scanned": self.scanned,
            "missing": self.missing,
            "complete": self.complete,
            "truncated": self.truncated,
            "bytes": self.bytes,
            "files": self.files,
            "dirs": self.dirs,
            "candidate_files": self.candidate_files,
            "candidate_bytes": self.candidate_bytes,
            "denied_files": self.denied_files,
            "denied_dirs": self.denied_dirs,
            "errors": self.errors,
            "reparse_skipped": self.reparse_skipped,
        }


@dataclass
class ScanReportV2:
    scan_id: str
    started_at: str
    finished_at: str
    duration_s: float
    mode: str
    status: str
    coverage: str
    rules_version: str
    rules_hash: str
    tool_version: str
    drive_path: str
    drive_total: int
    drive_used: int
    drive_free: int
    max_seconds: float
    max_files: int
    categories: list[IndexCategory] = field(default_factory=list)
    totals: dict = field(default_factory=dict)
    facets: dict = field(default_factory=dict)
    by_tier: dict = field(default_factory=dict)
    index_path: Optional[str] = None
    index_file_rows: int = 0
    index_dir_rows: int = 0
    index_complete: bool = False
    top_candidates: list[FileRecord] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    truncated: bool = False
    cancelled: bool = False
    deleted_anything: bool = False

    @property
    def complete(self) -> bool:
        return self.status == "complete" and self.coverage == "complete"

    def to_dict(self) -> dict:
        index = (
            {
                "kind": "sqlite",
                "path": self.index_path,
                "file_rows": self.index_file_rows,
                "dir_rows": self.index_dir_rows,
                "complete": self.index_complete,
            }
            if self.index_path
            else None
        )
        return {
            "schema": "cleantool.scan.v2",
            "scan_id": self.scan_id,
            "mode": self.mode,
            "status": self.status,
            "coverage": self.coverage,
            "deleted_anything": self.deleted_anything,
            "rules_version": self.rules_version,
            "rules_hash": self.rules_hash,
            "tool_version": self.tool_version,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_s": round(self.duration_s, 3),
            "drive": {
                "path": self.drive_path,
                "total": self.drive_total,
                "used": self.drive_used,
                "free": self.drive_free,
            },
            "scan": {
                "max_seconds": self.max_seconds,
                "max_files": self.max_files,
                "truncated": self.truncated,
                "cancelled": self.cancelled,
            },
            "totals": self.totals,
            "facets": self.facets,
            "by_tier": self.by_tier,
            "categories": [c.to_dict() for c in self.categories],
            "index": index,
            "top": {"candidates": [r.to_dict() for r in self.top_candidates]},
            "errors": self.errors[:50],
        }


# ---------------------------------------------------------------------------
# P1.3 read-only full-volume occupancy contract.  This is an observation
# index only: every row is `deletable=False`, and no per-file detail is kept.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DirRecord:
    """One directory node in the occupancy index.

    `size`/`files`/`dirs` are recursive totals.  `own_*` are the direct
    children of this directory, so a tree view can explain why a node is big.
    `complete` is recursive: a denied/truncated/reparse child makes every
    ancestor incomplete, and the UI must render its size as "at least".
    """

    record_id: int
    scan_id: str
    path: str
    parent_path: str
    name: str
    depth: int
    tier: str
    rule_id: str
    category_id: str
    size: int
    files: int
    dirs: int
    own_bytes: int
    own_files: int
    own_dirs: int
    mtime_ns: int
    complete: bool
    denied_self: bool
    denied_descendants: bool
    denied_dirs: int
    denied_files: int
    truncated_self: bool
    truncated_descendants: bool
    error_self: bool
    error_descendants: bool
    error_dirs: int
    error_files: int
    is_reparse: bool
    reparse_descendants: bool
    reparse_dirs: int
    deletable: bool = False

    def to_dict(self) -> dict:
        label = {"red": "禁碰区", "green": "放心区", "yellow": "谨慎区", "unknown": "未知区"}.get(
            self.tier, "未知区"
        )
        return {
            "record_id": self.record_id,
            "scan_id": self.scan_id,
            "path": self.path,
            "parent_path": self.parent_path,
            "name": self.name,
            "depth": self.depth,
            "tier": self.tier,
            "risk_label": label,
            "rule_id": self.rule_id,
            "category_id": self.category_id,
            "size": self.size,
            "files": self.files,
            "dirs": self.dirs,
            "own_bytes": self.own_bytes,
            "own_files": self.own_files,
            "own_dirs": self.own_dirs,
            "mtime_ns": self.mtime_ns,
            "complete": self.complete,
            "denied_self": self.denied_self,
            "denied_descendants": self.denied_descendants,
            "denied_dirs": self.denied_dirs,
            "denied_files": self.denied_files,
            "truncated_self": self.truncated_self,
            "truncated_descendants": self.truncated_descendants,
            "error_self": self.error_self,
            "error_descendants": self.error_descendants,
            "error_dirs": self.error_dirs,
            "error_files": self.error_files,
            "is_reparse": self.is_reparse,
            "reparse_descendants": self.reparse_descendants,
            "reparse_dirs": self.reparse_dirs,
            "deletable": False,
            "auto_select": False,
        }


@dataclass(frozen=True)
class TopFile:
    """One entry in the bounded global Top list (observation only)."""

    record_id: int
    scan_id: str
    path: str
    parent_path: str
    size: int
    mtime_ns: int
    tier: str
    rule_id: str
    category_id: str
    deletable: bool = False

    def to_dict(self) -> dict:
        label = {"red": "禁碰区", "green": "放心区", "yellow": "谨慎区", "unknown": "未知区"}.get(
            self.tier, "未知区"
        )
        return {
            "record_id": self.record_id,
            "scan_id": self.scan_id,
            "path": self.path,
            "parent_path": self.parent_path,
            "size": self.size,
            "mtime_ns": self.mtime_ns,
            "tier": self.tier,
            "risk_label": label,
            "rule_id": self.rule_id,
            "category_id": self.category_id,
            "deletable": False,
            "auto_select": False,
        }


@dataclass
class OccupancyReport:
    """Result of one read-only full-volume occupancy scan."""

    scan_id: str
    started_at: str
    finished_at: str
    duration_s: float
    mode: str
    status: str
    coverage: str
    rules_version: str
    rules_hash: str
    tool_version: str
    root: str
    drive_path: str
    drive_total: int
    drive_used: int
    drive_free: int
    max_seconds: float
    max_files: int
    totals: dict = field(default_factory=dict)
    top_by_tier: dict = field(default_factory=dict)
    index_path: Optional[str] = None
    index_dir_rows: int = 0
    index_top_rows: int = 0
    index_complete: bool = False
    top_files: list[TopFile] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    truncated: bool = False
    cancelled: bool = False
    deleted_anything: bool = False

    @property
    def complete(self) -> bool:
        return self.status == "complete" and self.coverage == "complete"

    def to_dict(self) -> dict:
        index = (
            {
                "kind": "sqlite",
                "path": self.index_path,
                "dir_rows": self.index_dir_rows,
                "top_rows": self.index_top_rows,
                "complete": self.index_complete,
            }
            if self.index_path
            else None
        )
        return {
            "schema": "cleantool.occupancy.v1",
            "scan_id": self.scan_id,
            "mode": self.mode,
            "status": self.status,
            "coverage": self.coverage,
            "deleted_anything": False,
            "rules_version": self.rules_version,
            "rules_hash": self.rules_hash,
            "tool_version": self.tool_version,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_s": round(self.duration_s, 3),
            "root": self.root,
            "drive": {
                "path": self.drive_path,
                "total": self.drive_total,
                "used": self.drive_used,
                "free": self.drive_free,
            },
            "scan": {
                "max_seconds": self.max_seconds,
                "max_files": self.max_files,
                "truncated": self.truncated,
                "cancelled": self.cancelled,
            },
            "totals": self.totals,
            "top_by_tier": self.top_by_tier,
            "index": index,
            "top": {"files": [record.to_dict() for record in self.top_files]},
            "errors": self.errors[:50],
        }

# ---------------------------------------------------------------------------
# P1.4b quarantine contract.  A move is not a deletion: the original bytes are
# preserved under the quarantine root until an explicit restore or purge.
# Purge is a separate, explicit, per-entry operation in cleantool/purge.py; it
# is never implied by a status transition or by the retention clock.
# ---------------------------------------------------------------------------

QUARANTINE_SCHEMA = "cleantool.quarantine.v1"  # legacy reader contract
QUARANTINE_SCHEMA_V11 = "cleantool.quarantine.v1.1"
# P3.2.1 yellow application caches use an opt-in schema.  It is deliberately
# NOT added to QUARANTINE_SCHEMAS: the green P2 service must keep rejecting it.
QUARANTINE_SCHEMA_V12 = "cleantool.quarantine.v1.2"
QUARANTINE_SCHEMAS = (QUARANTINE_SCHEMA, QUARANTINE_SCHEMA_V11)
QUARANTINE_STATUSES = (
    "pending",
    "quarantined",
    "aborted",
    "purged",
    "restored",
    "failed",
    "needs_review",
)
# Terminal states are never migrated automatically.  aborted is terminal once
# confirmed_at is set; before that it stays in the review queue.
QUARANTINE_TERMINAL_STATUSES = ("purged", "restored")


@dataclass
class QuarantineEntry:
    """One file tracked by a quarantine batch manifest.

    Status is a lifecycle marker, not a deletion flag:
    pending -> quarantined -> restored|purged.  A crash or an on-disk conflict
    becomes needs_review and is never resolved by deleting bytes automatically.
    """

    entry_id: str
    batch_id: str
    original_path: str
    quarantine_path: str
    size: int
    mtime_ns: int
    sha256: str
    tier: str
    rule_id: str
    category_id: str
    status: str
    created_at: str
    updated_at: str
    moved_at: str = ""
    restored_at: str = ""
    restored_path: str = ""
    purged_at: str = ""
    confirmed_at: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "entry_id": self.entry_id,
            "batch_id": self.batch_id,
            "original_path": self.original_path,
            "quarantine_path": self.quarantine_path,
            "size": int(self.size),
            "mtime_ns": int(self.mtime_ns),
            "sha256": self.sha256,
            "tier": self.tier,
            "rule_id": self.rule_id,
            "category_id": self.category_id,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "moved_at": self.moved_at,
            "restored_at": self.restored_at,
            "restored_path": self.restored_path,
            "purged_at": self.purged_at,
            "confirmed_at": self.confirmed_at,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "QuarantineEntry":
        return cls(
            entry_id=str(data["entry_id"]),
            batch_id=str(data["batch_id"]),
            original_path=str(data["original_path"]),
            quarantine_path=str(data["quarantine_path"]),
            size=int(data["size"]),
            mtime_ns=int(data["mtime_ns"]),
            sha256=str(data["sha256"]),
            tier=str(data["tier"]),
            rule_id=str(data["rule_id"]),
            category_id=str(data["category_id"]),
            status=str(data["status"]),
            created_at=str(data["created_at"]),
            updated_at=str(data["updated_at"]),
            moved_at=str(data.get("moved_at", "")),
            restored_at=str(data.get("restored_at", "")),
            restored_path=str(data.get("restored_path", "")),
            purged_at=str(data.get("purged_at", "")),
            confirmed_at=str(data.get("confirmed_at", "")),
            error=str(data.get("error", "")),
        )


# ---------------------------------------------------------------------------
# P3.2.0 read-only yellow inventory.  This type exists to describe, never to
# authorize: deletable and auto_select are fixed false, and the inventory does
# not touch the P2 allowlist, the quarantine, or the purge entry point.
# ---------------------------------------------------------------------------

YELLOW_INVENTORY_SCHEMA = "cleantool.p3.yellow_inventory.v1"
YELLOW_ROUTES = ("app_cache", "official_system", "package_manager", "observe")


@dataclass
class YellowItem:
    rule_id: str
    category: str
    category_label: str
    title: str
    path: str
    exists: bool
    is_dir: bool
    size_bytes: int
    file_count: int
    dir_count: int
    denied_count: int
    reparse_skipped: int
    error_count: int
    coverage: str
    route: str
    route_label: str
    classified: bool
    requires_closed: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    observed_at: str = ""
    deletable: bool = False
    auto_select: bool = False

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "category": self.category,
            "category_label": self.category_label,
            "title": self.title,
            "path": self.path,
            "exists": bool(self.exists),
            "is_dir": bool(self.is_dir),
            "size_bytes": int(self.size_bytes),
            "file_count": int(self.file_count),
            "dir_count": int(self.dir_count),
            "denied_count": int(self.denied_count),
            "reparse_skipped": int(self.reparse_skipped),
            "error_count": int(self.error_count),
            "coverage": self.coverage,
            "route": self.route,
            "route_label": self.route_label,
            "classified": bool(self.classified),
            "requires_closed": list(self.requires_closed),
            "blockers": list(self.blockers),
            "observed_at": self.observed_at,
            "deletable": False,
            "auto_select": False,
        }


from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional

from .catalog import GREEN_RULES, RULES
from .index import (
    ScanIndex,
    default_index_dir,
    discard_index,
    publish_index,
    staging_path,
)
from .models import FileRecord, IndexCategory, Rule, ScanReportV2, Tier, Verdict
from .paths import (
    FILE_ATTRIBUTE_REPARSE_POINT,
    classify,
    glob_match,
    is_reparse_point,
    is_under,
    prepare_pattern,
    traverses_reparse,
)
from .version import TOOL_VERSION

RULES_VERSION = "p1.1-catalog-1"
P2_SCAN_MODE = "p2_cleanup"
_INDEX_BATCH = 256
_MAX_GLOB_DIRS = 20000


@dataclass(frozen=True)
class ScanProgress:
    phase: str
    roots_total: int
    roots_done: int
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
            "roots_total": self.roots_total,
            "roots_done": self.roots_done,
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
class ScanOptions:
    max_seconds: float = 180.0
    max_files: int = 500000
    index_dir: Optional[str] = None
    index_path: Optional[str] = None
    publish: bool = True

    def __post_init__(self) -> None:
        if self.max_seconds <= 0:
            raise ValueError("max_seconds must be > 0")
        if self.max_files < 1:
            raise ValueError("max_files must be >= 1")


@dataclass(frozen=True)
class RootSpec:
    rule: Rule
    path: str
    kind: str  # tree | glob | exact
    pattern: str


@dataclass
class _BuildState:
    truncated: bool = False
    errors: list[str] = field(default_factory=list)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def rules_fingerprint(rules: Iterable[Rule]) -> str:
    payload = json.dumps(
        [rule.to_dict() for rule in rules],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _has_wildcard(text: str) -> bool:
    return "*" in text or "?" in text


def _split_anchor(pattern: str) -> tuple[str, list[str]]:
    if pattern.startswith("\\\\"):
        parts = pattern.split("\\")
        if len(parts) >= 4:
            anchor = "\\\\" + parts[2] + "\\" + parts[3]
            return anchor, [p for p in parts[4:] if p]
        return "\\", []
    if len(pattern) >= 3 and pattern[1] == ":":
        return pattern[:3], [p for p in pattern[3:].split("\\") if p]
    return pattern, []


def _check_stop(deadline: float, cancel: Optional[object]) -> Optional[str]:
    if cancel is not None and getattr(cancel, "is_set", lambda: False)():
        return "cancelled"
    if time.monotonic() >= deadline:
        return "timeout"
    return None


def _expand_dirs(
    pattern: str,
    *,
    deadline: float,
    cancel: Optional[object],
    state: _BuildState,
) -> list[str]:
    """Expand only directory components.  Never follows a reparse point."""
    anchor, parts = _split_anchor(pattern)
    current = [anchor] if anchor and os.path.isdir(anchor) else []
    for part in parts:
        if not current:
            break
        if _check_stop(deadline, cancel) is not None:
            state.truncated = True
            break
        nxt: list[str] = []
        for base in current:
            if _has_wildcard(part):
                try:
                    with os.scandir(base) as iterator:
                        for entry in iterator:
                            if len(nxt) >= _MAX_GLOB_DIRS:
                                state.truncated = True
                                break
                            try:
                                if not entry.is_dir(follow_symlinks=False):
                                    continue
                            except OSError:
                                continue
                            if is_reparse_point(entry.path):
                                continue
                            try:
                                if glob_match(entry.name, part):
                                    nxt.append(entry.path)
                            except Exception as exc:  # noqa: BLE001
                                state.errors.append(f"{_error_text(exc)} @ {entry.path}")
                except PermissionError as exc:
                    state.errors.append(f"{_error_text(exc)} @ {base}")
                except OSError as exc:
                    state.errors.append(f"{_error_text(exc)} @ {base}")
            else:
                candidate = os.path.join(base, part)
                if os.path.isdir(candidate) and not is_reparse_point(candidate):
                    nxt.append(candidate)
            if len(nxt) >= _MAX_GLOB_DIRS:
                state.truncated = True
                break
        current = nxt[: _MAX_GLOB_DIRS]
    return current


def _rule_roots(rule: Rule, *, deadline: float, cancel: Optional[object], state: _BuildState) -> list[RootSpec]:
    pattern = prepare_pattern(rule.pattern)
    if rule.match == "subtree":
        if os.path.isdir(pattern):
            return [RootSpec(rule=rule, path=pattern, kind="tree", pattern=pattern)]
        return []
    if rule.match == "exact":
        if os.path.exists(pattern):
            parent = os.path.dirname(pattern) or pattern
            return [RootSpec(rule=rule, path=parent, kind="exact", pattern=pattern)]
        return []
    if rule.match == "glob":
        parent = os.path.dirname(pattern) or pattern
        if _has_wildcard(parent):
            parents = _expand_dirs(parent, deadline=deadline, cancel=cancel, state=state)
        else:
            parents = [parent] if os.path.isdir(parent) else []
        return [
            RootSpec(rule=rule, path=p, kind="glob", pattern=pattern)
            for p in parents
            if os.path.isdir(p)
        ]
    if rule.match == "glob_subtree":
        dirs = _expand_dirs(pattern, deadline=deadline, cancel=cancel, state=state)
        return [RootSpec(rule=rule, path=d, kind="tree", pattern=pattern) for d in dirs]
    raise ValueError(f"unknown rule match kind: {rule.match!r}")


@dataclass
class _ScanContext:
    scan_id: str
    rules: tuple[Rule, ...]
    index: ScanIndex
    deadline: float
    max_files: int
    cancel: Optional[object]
    progress: Optional[Callable[[ScanProgress], None]]
    started: float
    roots_total: int = 0
    roots_done: int = 0
    files: int = 0
    dirs: int = 0
    bytes: int = 0
    denied: int = 0
    errors: int = 0
    current: str = ""
    truncated: bool = False
    status: str = "running"
    error_messages: list[str] = field(default_factory=list)
    batch: list[FileRecord] = field(default_factory=list)
    last_emit: float = 0.0
    phase: str = "discovering"

    def check(self) -> Optional[str]:
        reason = _check_stop(self.deadline, self.cancel)
        if reason is not None:
            self.status = reason
            self.truncated = True
            return reason
        if self.files >= self.max_files:
            self.status = "partial"
            self.truncated = True
            return "partial"
        return None

    def note_error(self, text: str) -> None:
        self.errors += 1
        if len(self.error_messages) < 50:
            self.error_messages.append(text)

    def snapshot(self) -> ScanProgress:
        return ScanProgress(
            phase=self.phase,
            roots_total=self.roots_total,
            roots_done=self.roots_done,
            files=self.files,
            dirs=self.dirs,
            bytes=self.bytes,
            denied=self.denied,
            errors=self.errors,
            current=self.current,
            elapsed_s=time.monotonic() - self.started,
            truncated=self.truncated,
            status=self.status,
        )

    def emit(self, force: bool = False) -> None:
        if self.progress is None:
            return
        now = time.monotonic()
        if not force and now - self.last_emit < 0.25:
            return
        self.last_emit = now
        try:
            self.progress(self.snapshot())
        except Exception:  # noqa: BLE001 - a UI callback must not abort a scan
            pass

    def add(self, record: FileRecord) -> None:
        self.batch.append(record)
        if len(self.batch) >= _INDEX_BATCH:
            self.flush()

    def flush(self) -> None:
        if self.batch:
            self.index.add_many(self.batch)
            self.batch.clear()


def _status_for(verdict: Verdict, forced: Optional[str] = None) -> str:
    if forced is not None:
        return forced
    if verdict.tier == Tier.RED:
        return "protected_red"
    if verdict.tier == Tier.YELLOW:
        return "protected_yellow"
    if verdict.tier == Tier.GREEN and verdict.deletable:
        return "candidate"
    return "unknown"


def _reason_code(verdict: Verdict, status: str, forced: bool = False) -> str:
    if forced:
        return {
            "skipped_denied": "ACCESS_DENIED",
            "skipped_reparse": "REPARSE_POINT",
            "skipped_truncated": "SCAN_LIMIT",
            "error": "STAT_ERROR",
        }.get(status, "SCAN_ERROR")
    if status == "protected_red":
        return "RED_PROTECTED"
    if status == "protected_yellow":
        return "YELLOW_PROTECTED"
    if status == "candidate":
        return "GREEN_CANDIDATE"
    if verdict.tier == Tier.GREEN:
        return "GREEN_NOT_ACTIONABLE"
    return "UNKNOWN_PROTECTED"


def _make_record(
    ctx: _ScanContext,
    *,
    path: str,
    st: Optional[os.stat_result],
    is_dir: bool,
    depth: int,
    root_id: str,
    forced_status: Optional[str] = None,
    is_reparse: bool = False,
    error: Optional[BaseException] = None,
) -> tuple[FileRecord, Verdict]:
    verdict = classify(path, ctx.rules, verify_reparse=False)
    status = _status_for(verdict, forced_status)
    if status in ("skipped_denied", "error", "skipped_reparse", "skipped_truncated"):
        forced = True
    else:
        forced = False
    if error is not None:
        text = f"{verdict.reason} | {_error_text(error)}"
    elif forced_status == "skipped_denied":
        text = f"{verdict.reason} | 访问被拒绝，已跳过，不记为 0 字节。"
    else:
        text = verdict.reason
    size = 0 if is_dir else max(0, int(getattr(st, "st_size", 0) or 0))
    mtime_ns = int(getattr(st, "st_mtime_ns", 0) or 0)
    record = FileRecord(
        record_id=0,
        scan_id=ctx.scan_id,
        root_id=root_id,
        rule_id=verdict.rule_id or "",
        category_id=verdict.category,
        path=path,
        size=size,
        mtime_ns=mtime_ns,
        tier=verdict.tier.value,
        status=status,
        reason_code=_reason_code(verdict, status, forced=forced),
        reason_text=text[:800],
        depth=depth,
        is_reparse=bool(is_reparse),
        is_dir=bool(is_dir),
        deletable=False,
        auto_select=False,
    )
    if is_dir:
        ctx.dirs += 1
    else:
        ctx.files += 1
        ctx.bytes += size
    if status == "skipped_denied":
        ctx.denied += 1
    ctx.add(record)
    return record, verdict


def _record_dir(
    ctx: _ScanContext,
    path: str,
    depth: int,
    root_id: str,
    *,
    forced_status: Optional[str] = None,
    error: Optional[BaseException] = None,
    is_reparse: bool = False,
) -> Verdict:
    try:
        st = os.lstat(path)
    except OSError:
        st = None
    _record, verdict = _make_record(
        ctx,
        path=path,
        st=st,
        is_dir=True,
        depth=depth,
        root_id=root_id,
        forced_status=forced_status,
        error=error,
        is_reparse=is_reparse,
    )
    return verdict


def _scan_tree(ctx: _ScanContext, root: RootSpec) -> None:
    stack: list[tuple[str, int]] = [(root.path, 0)]
    while stack:
        stop = ctx.check()
        if stop is not None:
            return
        current, depth = stack.pop()
        ctx.current = current
        try:
            iterator = os.scandir(current)
        except PermissionError as exc:
            _record_dir(ctx, current, depth, root.rule.id, forced_status="skipped_denied", error=exc)
            continue
        except OSError as exc:
            _record_dir(ctx, current, depth, root.rule.id, forced_status="error", error=exc)
            ctx.note_error(f"{_error_text(exc)} @ {current}")
            continue

        verdict = _record_dir(ctx, current, depth, root.rule.id)
        if verdict.tier != Tier.GREEN or not verdict.deletable:
            iterator.close()
            continue

        try:
            with iterator:
                for entry in iterator:
                    stop = ctx.check()
                    if stop is not None:
                        return
                    ctx.current = entry.path
                    ctx.emit()
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    except PermissionError as exc:
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            is_dir = False
                        _make_record(
                            ctx,
                            path=entry.path,
                            st=None,
                            is_dir=is_dir,
                            depth=depth + 1,
                            root_id=root.rule.id,
                            forced_status="skipped_denied",
                            error=exc,
                        )
                        continue
                    except OSError as exc:
                        _make_record(
                            ctx,
                            path=entry.path,
                            st=None,
                            is_dir=False,
                            depth=depth + 1,
                            root_id=root.rule.id,
                            forced_status="error",
                            error=exc,
                        )
                        ctx.note_error(f"{_error_text(exc)} @ {entry.path}")
                        continue

                    attrs = getattr(st, "st_file_attributes", 0)
                    reparse = bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT) or stat.S_ISLNK(st.st_mode)
                    try:
                        is_dir = stat.S_ISDIR(st.st_mode)
                        is_file = stat.S_ISREG(st.st_mode)
                    except OSError as exc:
                        _make_record(
                            ctx,
                            path=entry.path,
                            st=st,
                            is_dir=False,
                            depth=depth + 1,
                            root_id=root.rule.id,
                            forced_status="error",
                            error=exc,
                        )
                        ctx.note_error(f"{_error_text(exc)} @ {entry.path}")
                        continue

                    if reparse:
                        _make_record(
                            ctx,
                            path=entry.path,
                            st=st,
                            is_dir=is_dir,
                            depth=depth + 1,
                            root_id=root.rule.id,
                            forced_status="skipped_reparse",
                            is_reparse=True,
                        )
                        continue
                    if not is_dir and not is_file:
                        continue
                    if is_dir:
                        child = classify(entry.path, ctx.rules, verify_reparse=False)
                        if child.tier == Tier.GREEN and child.deletable:
                            stack.append((entry.path, depth + 1))
                        else:
                            _make_record(
                                ctx,
                                path=entry.path,
                                st=st,
                                is_dir=True,
                                depth=depth + 1,
                                root_id=root.rule.id,
                            )
                    else:
                        _make_record(
                            ctx,
                            path=entry.path,
                            st=st,
                            is_dir=False,
                            depth=depth + 1,
                            root_id=root.rule.id,
                        )
        except OSError as exc:
            ctx.note_error(f"{_error_text(exc)} @ {current}")
            _make_record(
                ctx,
                path=current,
                st=None,
                is_dir=True,
                depth=depth,
                root_id=root.rule.id,
                forced_status="error",
                error=exc,
            )


def _scan_flat(ctx: _ScanContext, root: RootSpec) -> None:
    """Scan one directory without recursion (exact files and *.db globs)."""
    try:
        iterator = os.scandir(root.path)
    except PermissionError as exc:
        _record_dir(ctx, root.path, 0, root.rule.id, forced_status="skipped_denied", error=exc)
        return
    except OSError as exc:
        _record_dir(ctx, root.path, 0, root.rule.id, forced_status="error", error=exc)
        ctx.note_error(f"{_error_text(exc)} @ {root.path}")
        return
    with iterator:
        for entry in iterator:
            stop = ctx.check()
            if stop is not None:
                return
            ctx.current = entry.path
            ctx.emit()
            if root.kind == "exact":
                if os.path.normcase(entry.path) != os.path.normcase(root.pattern):
                    continue
            else:
                if not glob_match(entry.path, root.pattern):
                    continue
            try:
                st = entry.stat(follow_symlinks=False)
            except PermissionError as exc:
                _make_record(
                    ctx,
                    path=entry.path,
                    st=None,
                    is_dir=False,
                    depth=0,
                    root_id=root.rule.id,
                    forced_status="skipped_denied",
                    error=exc,
                )
                continue
            except OSError as exc:
                _make_record(
                    ctx,
                    path=entry.path,
                    st=None,
                    is_dir=False,
                    depth=0,
                    root_id=root.rule.id,
                    forced_status="error",
                    error=exc,
                )
                ctx.note_error(f"{_error_text(exc)} @ {entry.path}")
                continue
            attrs = getattr(st, "st_file_attributes", 0)
            if attrs & FILE_ATTRIBUTE_REPARSE_POINT or stat.S_ISLNK(st.st_mode):
                _make_record(
                    ctx,
                    path=entry.path,
                    st=st,
                    is_dir=False,
                    depth=0,
                    root_id=root.rule.id,
                    forced_status="skipped_reparse",
                    is_reparse=True,
                )
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            _make_record(
                ctx,
                path=entry.path,
                st=st,
                is_dir=False,
                depth=0,
                root_id=root.rule.id,
            )


def _dedupe_roots(roots: list[RootSpec]) -> tuple[list[RootSpec], dict[str, str]]:
    """Keep non-overlapping tree roots and record which rules they cover."""
    trees = sorted((r for r in roots if r.kind == "tree"), key=lambda r: len(r.path))
    selected_trees: list[RootSpec] = []
    covered: dict[str, str] = {}
    for spec in trees:
        parent = next((p for p in selected_trees if is_under(spec.path, p.path)), None)
        if parent is not None:
            covered[spec.rule.id] = parent.rule.id
        else:
            selected_trees.append(spec)
    selected: list[RootSpec] = list(selected_trees)
    for spec in roots:
        if spec.kind == "tree":
            continue
        # Flat (glob/exact) roots are only covered by a selected *tree* root,
        # never by another flat root in the same parent directory (e.g.
        # thumbcache_*.db and iconcache_*.db both live under Explorer).
        parent = next((p for p in selected_trees if is_under(spec.path, p.path)), None)
        if parent is not None:
            covered[spec.rule.id] = parent.rule.id
        else:
            selected.append(spec)
    return selected, covered


def _drive_info() -> tuple[str, int, int, int]:
    drive = os.environ.get("SystemDrive", "C:") + "\\"
    try:
        usage = shutil.disk_usage(drive)
        return drive, int(usage.total), int(usage.used), int(usage.free)
    except OSError:
        return drive, 0, 0, 0


def _category_rows(
    green_rules: Iterable[Rule],
    index: ScanIndex,
    roots_by_rule: dict[str, list[RootSpec]],
    covered: dict[str, str],
    ctx: _ScanContext,
) -> list[IndexCategory]:
    out: list[IndexCategory] = []
    for rule in green_rules:
        stats = index.rule_stats(rule.id)
        specs = roots_by_rule.get(rule.id, [])
        scanned = bool(specs) or rule.id in covered
        missing = not scanned
        complete = (
            scanned
            and not ctx.truncated
            and stats["denied_files"] == 0
            and stats["denied_dirs"] == 0
            and stats["errors"] == 0
            and stats["reparse_skipped"] == 0
        )
        root = specs[0].path if specs else prepare_pattern(rule.pattern)
        out.append(
            IndexCategory(
                rule_id=rule.id,
                tier=rule.tier,
                category=rule.category,
                title=rule.title,
                root=root,
                actionable=bool(rule.p0_actionable),
                requires_admin=bool(rule.requires_admin),
                requires_closed=tuple(rule.requires_closed),
                scanned=scanned,
                missing=missing,
                complete=complete,
                truncated=bool(ctx.truncated and scanned),
                bytes=stats["bytes"],
                files=stats["files"],
                dirs=stats["dirs"],
                candidate_files=stats["candidate_files"],
                candidate_bytes=stats["candidate_bytes"],
                denied_files=stats["denied_files"],
                denied_dirs=stats["denied_dirs"],
                errors=stats["errors"],
                reparse_skipped=stats["reparse_skipped"],
            )
        )
    return out


def scan_candidates(
    *,
    scan_id: Optional[str] = None,
    rules: Optional[Iterable[Rule]] = None,
    green_rules: Optional[Iterable[Rule]] = None,
    rules_version: Optional[str] = None,
    rules_hash: Optional[str] = None,
    options: Optional[ScanOptions] = None,
    progress: Optional[Callable[[ScanProgress], None]] = None,
    cancel_event: Optional[object] = None,
    mode: str = "candidate",
) -> ScanReportV2:
    """Read-only candidate scan.

    Only the supplied green rules are used as scan roots.  Every encountered
    path is classified by the full rule set (RED > YELLOW > GREEN > UNKNOWN).
    No file is deleted or modified; the only writes are to the tool-owned
    SQLite index.  `mode` is written into the index and report so P2 can
    reject P1 candidate/occupancy indexes.
    """
    if mode not in ("candidate", P2_SCAN_MODE):
        raise ValueError(f"unsupported scan mode: {mode!r}")
    opts = options or ScanOptions()
    scan_id = scan_id or (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8])
    full_rules = tuple(rules if rules is not None else RULES)
    greens = tuple(green_rules if green_rules is not None else GREEN_RULES)
    active_rules_version = str(rules_version) if rules_version is not None else RULES_VERSION
    if not active_rules_version.strip():
        raise ValueError("rules_version must not be empty")
    active_rules_hash = str(rules_hash) if rules_hash is not None else rules_fingerprint(full_rules)
    started_at = _now_iso()
    started = time.monotonic()
    deadline = started + opts.max_seconds

    if opts.index_path:
        final_path = Path(opts.index_path)
        staging = final_path
        publish = False
    else:
        base = Path(opts.index_dir) if opts.index_dir else default_index_dir()
        final_path = base / (scan_id + ".sqlite")
        staging = staging_path(final_path)
        publish = opts.publish

    build = _BuildState()
    roots_by_rule: dict[str, list[RootSpec]] = {}
    for rule in greens:
        try:
            found = _rule_roots(rule, deadline=deadline, cancel=cancel_event, state=build)
        except Exception as exc:  # noqa: BLE001 - a broken rule is reported, not guessed
            build.errors.append(f"{rule.id}: {_error_text(exc)}")
            found = []
        roots_by_rule[rule.id] = found

    all_roots = [spec for found in roots_by_rule.values() for spec in found]
    selected, covered = _dedupe_roots(all_roots)
    tree_roots = [spec for spec in selected if spec.kind == "tree"]
    flat_roots = [spec for spec in selected if spec.kind != "tree"]
    total_units = len(tree_roots) + len(flat_roots)

    index = ScanIndex(staging, scan_id, create=True)
    ctx = _ScanContext(
        scan_id=scan_id,
        rules=full_rules,
        index=index,
        deadline=deadline,
        max_files=opts.max_files,
        cancel=cancel_event,
        progress=progress,
        started=started,
        roots_total=total_units,
        truncated=build.truncated,
    )
    for text in build.errors[:50]:
        ctx.note_error(text)

    status = "complete"
    drive_path, drive_total, drive_used, drive_free = _drive_info()
    report: Optional[ScanReportV2] = None
    try:
        ctx.phase = "scanning"
        ctx.emit(force=True)

        # A root that is itself a reparse point is never followed.
        for root in tree_roots:
            stop = ctx.check()
            if stop is not None:
                break
            ctx.roots_done += 1
            if not os.path.isdir(root.path):
                ctx.note_error(f"root disappeared: {root.path}")
                ctx.truncated = True
                continue
            if is_reparse_point(root.path) or traverses_reparse(root.path):
                _record_dir(
                    ctx,
                    root.path,
                    0,
                    root.rule.id,
                    forced_status="skipped_reparse",
                    error=OSError("reparse root"),
                    is_reparse=True,
                )
                ctx.truncated = True
                continue
            _scan_tree(ctx, root)
            if ctx.status != "running":
                break

        for root in flat_roots:
            if ctx.status != "running":
                break
            stop = ctx.check()
            if stop is not None:
                break
            ctx.roots_done += 1
            if not os.path.isdir(root.path):
                ctx.note_error(f"root disappeared: {root.path}")
                ctx.truncated = True
                continue
            if is_reparse_point(root.path) or traverses_reparse(root.path):
                _record_dir(
                    ctx,
                    root.path,
                    0,
                    root.rule.id,
                    forced_status="skipped_reparse",
                    error=OSError("reparse root"),
                    is_reparse=True,
                )
                ctx.truncated = True
                continue
            _scan_flat(ctx, root)

        ctx.flush()
        ctx.phase = "finalizing"
        ctx.emit(force=True)
        status = ctx.status if ctx.status != "running" else "complete"
        if status == "complete" and ctx.truncated:
            status = "partial"
        totals = index.totals()
        # ``status`` describes the scan lifecycle; ``coverage`` describes whether
        # the data is complete.  Denied/error/reparse rows leave gaps without
        # aborting the scan, so they must make coverage partial and the index
        # non-complete, never a false "complete" claim.
        data_complete = (
            status == "complete"
            and not ctx.truncated
            and ctx.denied == 0
            and ctx.errors == 0
            and totals["reparse_skipped"] == 0
        )
        coverage = "complete" if data_complete else "partial"
        categories = _category_rows(greens, index, roots_by_rule, covered, ctx)
        facets = index.facets()
        by_tier = index.by_tier()
        top = index.top_candidates(50)
        finished_at = _now_iso()
        duration_s = time.monotonic() - started

        index.finalize(
            {
                "scan_id": scan_id,
                "mode": mode,
                "status": status,
                "coverage": coverage,
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_ms": int(duration_s * 1000),
                "rules_version": active_rules_version,
                "rules_hash": active_rules_hash,
                "tool_version": TOOL_VERSION,
                "max_seconds": opts.max_seconds,
                "max_files": opts.max_files,
                "truncated": bool(ctx.truncated),
                "cancelled": status == "cancelled",
                "deleted_anything": False,
                "roots_scanned": len(selected),
                "roots_total": total_units,
                "green_rules": len(greens),
            }
        )

        report = ScanReportV2(
            scan_id=scan_id,
            started_at=started_at,
            finished_at=finished_at,
            duration_s=duration_s,
            mode=mode,
            status=status,
            coverage=coverage,
            rules_version=active_rules_version,
            rules_hash=active_rules_hash,
            tool_version=TOOL_VERSION,
            drive_path=drive_path,
            drive_total=drive_total,
            drive_used=drive_used,
            drive_free=drive_free,
            max_seconds=opts.max_seconds,
            max_files=opts.max_files,
            categories=categories,
            totals=totals,
            facets=facets,
            by_tier=by_tier,
            index_path=None,
            index_file_rows=totals["files"],
            index_dir_rows=totals["dirs"],
            index_complete=data_complete,
            top_candidates=top,
            errors=ctx.error_messages[:50],
            truncated=bool(ctx.truncated),
            cancelled=status == "cancelled",
            deleted_anything=False,
        )
    except Exception as exc:  # noqa: BLE001 - report a failed scan, never guess
        status = "error"
        ctx.note_error(_error_text(exc))
        ctx.truncated = True
        finished_at = _now_iso()
        duration_s = time.monotonic() - started
        report = ScanReportV2(
            scan_id=scan_id,
            started_at=started_at,
            finished_at=finished_at,
            duration_s=duration_s,
            mode=mode,
            status="error",
            coverage="partial",
            rules_version=active_rules_version,
            rules_hash=active_rules_hash,
            tool_version=TOOL_VERSION,
            drive_path=drive_path,
            drive_total=drive_total,
            drive_used=drive_used,
            drive_free=drive_free,
            max_seconds=opts.max_seconds,
            max_files=opts.max_files,
            categories=[],
            totals={},
            facets={},
            by_tier={},
            index_path=None,
            index_file_rows=0,
            index_dir_rows=0,
            index_complete=False,
            top_candidates=[],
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

    if report is not None and publish:
        if report.status == "complete":
            try:
                publish_index(staging, final_path)
                report.index_path = str(final_path)
            except Exception as exc:  # noqa: BLE001
                report.status = "error"
                report.coverage = "partial"
                report.index_complete = False
                report.errors.append(f"index publish failed: {_error_text(exc)}")
        else:
            discard_index(staging)
    elif report is not None and not publish:
        report.index_path = str(staging)

    if report is not None and report.status != "complete":
        report.index_complete = False
    return report

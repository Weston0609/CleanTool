from __future__ import annotations

import heapq
import os
import shutil
import time
from datetime import datetime
from typing import Callable, Iterable, Optional

from .catalog import GREEN_RULES, RED_RULES, YELLOW_RULES
from .models import CategoryResult, FileEntry, Rule, ScanReport, Tier
from .paths import (
    FILE_ATTRIBUTE_REPARSE_POINT,
    glob_match,
    is_reparse_point,
    prepare_pattern,
    scan_root_for,
    traverses_reparse,
)

ProgressCallback = Callable[[int, int, CategoryResult], None]


class _TopFiles:
    def __init__(self, limit: int = 100) -> None:
        self.limit = limit
        self._heap: list[tuple[int, str, float, str, str]] = []

    def add(self, entry: FileEntry) -> None:
        item = (entry.size, entry.path, entry.mtime, entry.tier, entry.rule_id)
        if len(self._heap) < self.limit:
            heapq.heappush(self._heap, item)
        elif item > self._heap[0]:
            heapq.heapreplace(self._heap, item)

    def entries(self) -> list[FileEntry]:
        result = [
            FileEntry(path=path, size=size, mtime=mtime, tier=tier, rule_id=rule_id)
            for size, path, mtime, tier, rule_id in self._heap
        ]
        result.sort(key=lambda f: f.size, reverse=True)
        return result


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def _record_file(
    category: CategoryResult,
    top: _TopFiles,
    path: str,
    st: os.stat_result,
    rule: Rule,
    sample_limit: int,
) -> None:
    size = max(0, int(getattr(st, "st_size", 0) or 0))
    mtime = float(getattr(st, "st_mtime", 0.0) or 0.0)
    entry = FileEntry(path=path, size=size, mtime=mtime, tier=rule.tier.value, rule_id=rule.id)
    category.bytes += size
    category.files += 1
    category.add_sample(entry, limit=sample_limit)
    top.add(entry)


def _record_error(category: CategoryResult, exc: BaseException, path: str) -> None:
    if isinstance(exc, PermissionError):
        category.denied += 1
    else:
        category.errors += 1
    if len(category.error_messages) < 20:
        category.error_messages.append(f"{_error_text(exc)} @ {path}")


def _scan_dir(
    root: str,
    rule: Rule,
    category: CategoryResult,
    deadline: float,
    max_files: int,
    top: _TopFiles,
    sample_limit: int,
    file_filter: Optional[Callable[[str], bool]] = None,
) -> None:
    stack = [root]
    while stack:
        if time.monotonic() >= deadline:
            category.truncated = True
            return
        current = stack.pop()
        try:
            iterator = os.scandir(current)
        except PermissionError as exc:
            _record_error(category, exc, current)
            continue
        except OSError as exc:
            _record_error(category, exc, current)
            continue

        try:
            with iterator:
                for entry in iterator:
                    if category.files >= max_files:
                        category.truncated = True
                        return
                    if time.monotonic() >= deadline:
                        category.truncated = True
                        return
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        # A file disappeared between scandir and stat; not an error.
                        continue
                    except PermissionError as exc:
                        _record_error(category, exc, entry.path)
                        continue
                    except OSError as exc:
                        _record_error(category, exc, entry.path)
                        continue

                    attrs = getattr(st, "st_file_attributes", 0)
                    if attrs & FILE_ATTRIBUTE_REPARSE_POINT or entry.is_symlink():
                        category.reparse_skipped += 1
                        continue

                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                        is_file = entry.is_file(follow_symlinks=False)
                    except OSError as exc:
                        _record_error(category, exc, entry.path)
                        continue

                    if is_dir:
                        category.dirs += 1
                        stack.append(entry.path)
                    elif is_file:
                        if file_filter is None or file_filter(entry.path):
                            _record_file(category, top, entry.path, st, rule, sample_limit)
        except OSError as exc:
            _record_error(category, exc, current)


def _has_wildcard(text: str) -> bool:
    return "*" in text or "?" in text


def _split_anchor(pattern: str) -> tuple[str, list[str]]:
    if pattern.startswith("\\\\"):
        parts = pattern.split("\\")
        if len(parts) >= 4:
            anchor = "\\" + "\\" + parts[2] + "\\" + parts[3]
            return anchor, [p for p in parts[4:] if p]
        return "\\", []
    if len(pattern) >= 3 and pattern[1] == ":":
        return pattern[:3], [p for p in pattern[3:].split("\\") if p]
    return pattern, []


def _expand_glob_dirs(
    pattern: str,
    category: CategoryResult,
    deadline: float,
    max_dirs: int = 20000,
) -> list[str]:
    anchor, parts = _split_anchor(pattern)
    current = [anchor] if anchor and os.path.isdir(anchor) else []
    for part in parts:
        if not current:
            break
        if time.monotonic() >= deadline:
            category.truncated = True
            break
        nxt: list[str] = []
        for base in current:
            if _has_wildcard(part):
                try:
                    with os.scandir(base) as it:
                        for entry in it:
                            try:
                                if not entry.is_dir(follow_symlinks=False):
                                    continue
                            except OSError:
                                continue
                            if is_reparse_point(entry.path):
                                category.reparse_skipped += 1
                                continue
                            if glob_match(entry.name, part):
                                nxt.append(entry.path)
                                if len(nxt) >= max_dirs:
                                    category.truncated = True
                                    break
                except PermissionError as exc:
                    _record_error(category, exc, base)
                except OSError as exc:
                    _record_error(category, exc, base)
            else:
                candidate = os.path.join(base, part)
                if os.path.isdir(candidate):
                    if is_reparse_point(candidate):
                        category.reparse_skipped += 1
                    else:
                        nxt.append(candidate)
            if len(nxt) >= max_dirs:
                break
        current = nxt
    return current[:max_dirs]


def _scan_exact(
    pattern: str,
    rule: Rule,
    category: CategoryResult,
    top: _TopFiles,
    sample_limit: int,
) -> None:
    if not os.path.exists(pattern):
        return
    if traverses_reparse(pattern):
        category.reparse_skipped += 1
        return
    try:
        st = os.stat(pattern, follow_symlinks=False)
    except PermissionError as exc:
        _record_error(category, exc, pattern)
        return
    except OSError as exc:
        _record_error(category, exc, pattern)
        return
    if os.path.isdir(pattern):
        # Exact rules in this catalog describe files; a directory here is a
        # configuration error, not something to recursively count.
        category.errors += 1
        category.error_messages.append(f"expected file but found directory @ {pattern}")
        return
    _record_file(category, top, pattern, st, rule, sample_limit)


def scan_rule(
    rule: Rule,
    deadline: float,
    max_files: int,
    top: _TopFiles,
    sample_limit: int = 200,
) -> CategoryResult:
    pattern = prepare_pattern(rule.pattern)
    category = CategoryResult(
        rule_id=rule.id,
        tier=rule.tier,
        category=rule.category,
        title=rule.title,
        root=scan_root_for(rule),
        actionable=bool(rule.tier == Tier.GREEN and rule.deletable and rule.p0_actionable),
        requires_admin=rule.requires_admin,
        requires_closed=tuple(rule.requires_closed),
    )

    if rule.match == "exact":
        _scan_exact(pattern, rule, category, top, sample_limit)
        return category

    if not os.path.exists(category.root):
        return category
    if traverses_reparse(category.root):
        category.reparse_skipped += 1
        return category

    if rule.match == "subtree":
        if not os.path.isdir(category.root):
            category.errors += 1
            category.error_messages.append(f"expected directory @ {category.root}")
            return category
        _scan_dir(category.root, rule, category, deadline, max_files, top, sample_limit)
        return category

    if rule.match == "glob":
        if not os.path.isdir(category.root):
            category.errors += 1
            category.error_messages.append(f"expected directory @ {category.root}")
            return category
        _scan_dir(
            category.root,
            rule,
            category,
            deadline,
            max_files,
            top,
            sample_limit,
            file_filter=lambda p: glob_match(p, pattern),
        )
        return category

    if rule.match == "glob_subtree":
        roots = _expand_glob_dirs(pattern, category, deadline)
        if not roots:
            return category
        category.root = roots[0] if len(roots) == 1 else category.root
        for root in roots:
            if time.monotonic() >= deadline:
                category.truncated = True
                break
            if not os.path.isdir(root):
                continue
            if is_reparse_point(root):
                category.reparse_skipped += 1
                continue
            _scan_dir(root, rule, category, deadline, max_files, top, sample_limit)
            if category.truncated:
                break
        return category

    category.errors += 1
    category.error_messages.append(f"unknown match kind: {rule.match}")
    return category


def scan(
    *,
    include_yellow: bool = False,
    max_seconds: float = 180.0,
    max_files_per_category: int = 200000,
    sample_limit: int = 200,
    progress: Optional[ProgressCallback] = None,
    rules: Optional[Iterable[Rule]] = None,
) -> ScanReport:
    """Read-only scan of explicit allowlisted roots. Never deletes anything."""
    started_wall = datetime.now().astimezone()
    started = time.monotonic()
    deadline = started + max(0.1, float(max_seconds))

    if rules is None:
        selected = list(GREEN_RULES)
        if include_yellow:
            selected += list(YELLOW_RULES)
    else:
        selected = [r for r in rules if r.tier in (Tier.GREEN, Tier.YELLOW)]

    drive_path = os.environ.get("SystemDrive", "C:") + "\\"
    try:
        usage = shutil.disk_usage(drive_path)
        total, used, free = usage.total, usage.used, usage.free
    except OSError:
        total = used = free = 0

    top = _TopFiles(limit=100)
    categories: list[CategoryResult] = []
    errors: list[str] = []
    truncated = False

    for index, rule in enumerate(selected, start=1):
        if time.monotonic() >= deadline:
            truncated = True
            break
        category = scan_rule(rule, deadline, max_files_per_category, top, sample_limit)
        if category.denied:
            # Observed denial is stronger evidence than static metadata.
            category.requires_admin = True
        category.samples.sort(key=lambda f: f.size, reverse=True)
        categories.append(category)
        if category.truncated:
            truncated = True
        if progress is not None:
            try:
                progress(index, len(selected), category)
            except Exception as exc:  # noqa: BLE001 - UI callback must not break scan
                errors.append(_error_text(exc))

    finished_wall = datetime.now().astimezone()
    duration = time.monotonic() - started
    return ScanReport(
        started_at=started_wall.isoformat(timespec="seconds"),
        finished_at=finished_wall.isoformat(timespec="seconds"),
        duration_s=duration,
        mode="read_only",
        drive_path=drive_path,
        drive_total=total,
        drive_used=used,
        drive_free=free,
        green_rule_count=len(GREEN_RULES),
        yellow_rule_count=len(YELLOW_RULES),
        red_rule_count=len(RED_RULES),
        categories=categories,
        top_files=top.entries(),
        errors=errors,
        truncated=truncated,
        deleted_anything=False,
    )

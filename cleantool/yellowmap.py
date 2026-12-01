from __future__ import annotations

import os
import stat
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

from .models import (
    YELLOW_INVENTORY_SCHEMA,
    Rule,
    Tier,
    YellowItem,
)
from .paths import (
    classify,
    glob_match,
    is_reparse_point,
    normcase,
    prepare_pattern,
    try_normalize,
)
from .version import TOOL_VERSION

YELLOW_MAX_SECONDS = 120.0
YELLOW_MAX_FILES = 200_000
_MAX_GLOB_DIRS = 2_000

# Route is an explicit property of a rule id, not a guess from its category.
# A yellow rule added by a hot-updated package is therefore never promoted to
# an executable route by accident: it falls back to observe + unclassified.
APP_CACHE_RULES = frozenset(
    {
        "YELLOW-CHROME-AI-1",
        "YELLOW-CHROME-AI-2",
        "YELLOW-CHROME-AI-3",
        "YELLOW-VSCODE-CACHEDDATA",
    }
)
OFFICIAL_SYSTEM_RULES = frozenset(
    {
        "YELLOW-WU-DOWNLOAD",
        "YELLOW-DELIVERY-OPT",
        "YELLOW-DELIVERY-OPT-NET",
        "YELLOW-WINDOWS-OLD",
    }
)
PACKAGE_MANAGER_RULES = frozenset(
    {
        "YELLOW-NPM-CACHE",
        "YELLOW-PIP-CACHE",
        "YELLOW-SCOOP-CACHE",
        "YELLOW-YARN-CACHE",
        "YELLOW-PNPM-STORE",
    }
)
OBSERVE_RULES = frozenset(
    {
        "YELLOW-VSCODE-LOGS",
        "YELLOW-VSCODE-CRASHPAD",
        "YELLOW-CBS-LOG",
        "YELLOW-DISM-LOG",
        "YELLOW-WU-LOG",
        "YELLOW-OLD-APP-LOCAL",
        "YELLOW-OLD-APP-ROAMING",
        "YELLOW-SPOTIFY-STORAGE",
    }
)

ROUTE_LABELS = {
    "app_cache": "应用缓存（P3.2.1 候选）",
    "official_system": "Windows 官方维护（未执行）",
    "package_manager": "包管理器官方命令（未执行）",
    "observe": "只观察（无清理入口）",
}
UNCLASSIFIED_LABEL = "只观察（未分类）"

CATEGORY_LABELS = {
    "chrome_ai": "Chrome 端侧 AI",
    "vscode": "VS Code",
    "windows_update": "Windows 更新",
    "windows_upgrade": "Windows 升级",
    "package_manager": "包管理器",
    "windows_logs": "Windows 日志",
    "old_app": "旧版本应用",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class _ExpandState:
    denied: int = 0
    reparse: int = 0
    truncated: bool = False
    errors: list[str] = field(default_factory=list)


@dataclass
class _ScanContext:
    rules: tuple[Rule, ...]
    deadline: float
    max_files: int
    cancel: Optional[object]
    seen: set[str] = field(default_factory=set)
    entries: int = 0
    stop: str = ""
    total_bytes: int = 0
    total_files: int = 0
    total_dirs: int = 0
    total_denied: int = 0
    total_reparse: int = 0
    total_errors: int = 0
    errors: list[str] = field(default_factory=list)
    observed_at: str = field(default_factory=_now_iso)

    def note_error(self, text: str) -> None:
        self.total_errors += 1
        if len(self.errors) < 50:
            self.errors.append(text)

    def check(self) -> str:
        if self.stop:
            return self.stop
        if self.cancel is not None and getattr(self.cancel, "is_set", lambda: False)():
            self.stop = "cancelled"
            return self.stop
        if time.monotonic() >= self.deadline:
            self.stop = "timeout"
            return self.stop
        if self.entries >= self.max_files:
            self.stop = "limit"
            return self.stop
        return ""


def _error_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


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


def _route_for(rule: Rule) -> tuple[str, str, bool]:
    if rule.id in APP_CACHE_RULES:
        return "app_cache", ROUTE_LABELS["app_cache"], True
    if rule.id in OFFICIAL_SYSTEM_RULES:
        return "official_system", ROUTE_LABELS["official_system"], True
    if rule.id in PACKAGE_MANAGER_RULES:
        return "package_manager", ROUTE_LABELS["package_manager"], True
    if rule.id in OBSERVE_RULES:
        return "observe", ROUTE_LABELS["observe"], True
    return "observe", UNCLASSIFIED_LABEL, False


def _category_label(category: str) -> str:
    return CATEGORY_LABELS.get(category, category or "未分类")


def _blockers_for(rule: Rule, route: str, classified: bool) -> list[str]:
    blockers = ["P3.2.0 只读：不提供清理、隔离或释放入口"]
    if not classified:
        blockers.append("未分类的黄色规则：默认只观察")
    if route == "app_cache":
        if rule.requires_closed:
            blockers.append("应用可能正在运行；P3.2.0 不检测进程，也不强制关闭")
        blockers.append("即使关闭应用，删除缓存后应用也可能重新下载")
    elif route == "official_system":
        blockers.append("需要 Microsoft 官方接口；P3.2.0 不执行任何系统清理")
    elif route == "package_manager":
        blockers.append("需要包管理器官方命令；P3.2.0 不执行第三方命令")
    else:
        if rule.category == "windows_logs":
            blockers.append("排障价值高，长期只观察")
        elif rule.category == "old_app":
            blockers.append("无法证明旧版本不再使用，只观察")
        elif rule.category == "vscode":
            blockers.append("日志与崩溃转储有排障价值，只观察")
        else:
            blockers.append("没有可验证的清理入口，默认只观察")
    return blockers


def _expand_entries(
    pattern: str,
    *,
    dirs_only: bool,
    ctx: _ScanContext,
    state: _ExpandState,
) -> list[str]:
    """Expand a glob pattern without ever following a reparse point.

    Only directories are used as traversal bases.  The final component may be
    a file when dirs_only is false, so a glob rule can point at a file.
    """
    anchor, parts = _split_anchor(pattern)
    current = [anchor] if anchor and os.path.isdir(anchor) else []
    found: list[str] = []
    for index, part in enumerate(parts):
        if not current:
            break
        if ctx.check():
            state.truncated = True
            break
        last = index == len(parts) - 1
        nxt: list[str] = []
        for base in current:
            try:
                if not _has_wildcard(part):
                    candidate = os.path.join(base, part)
                    if last:
                        if dirs_only:
                            if os.path.isdir(candidate):
                                if is_reparse_point(candidate):
                                    state.reparse += 1
                                else:
                                    found.append(candidate)
                        elif os.path.exists(candidate):
                            if is_reparse_point(candidate):
                                state.reparse += 1
                            else:
                                found.append(candidate)
                    elif os.path.isdir(candidate):
                        if is_reparse_point(candidate):
                            state.reparse += 1
                        else:
                            nxt.append(candidate)
                    continue
                with os.scandir(base) as iterator:
                    for entry in iterator:
                        if ctx.check():
                            state.truncated = True
                            break
                        ctx.entries += 1
                        if not glob_match(entry.name, part):
                            continue
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                            is_file = entry.is_file(follow_symlinks=False)
                        except OSError as exc:
                            state.errors.append(f"{_error_text(exc)} @ {entry.path}")
                            continue
                        if is_dir:
                            if is_reparse_point(entry.path):
                                state.reparse += 1
                                continue
                            if last:
                                if len(found) < _MAX_GLOB_DIRS:
                                    found.append(entry.path)
                                else:
                                    state.truncated = True
                            else:
                                if len(nxt) < _MAX_GLOB_DIRS:
                                    nxt.append(entry.path)
                                else:
                                    state.truncated = True
                        elif last and not dirs_only and is_file:
                            found.append(entry.path)
            except PermissionError as exc:
                state.denied += 1
                state.errors.append(f"{_error_text(exc)} @ {base}")
            except OSError as exc:
                state.errors.append(f"{_error_text(exc)} @ {base}")
        current = nxt[:_MAX_GLOB_DIRS]
    return found


def _probe_root(path: str, *, state: _ExpandState) -> tuple[bool, bool]:
    """Probe a literal root without treating access denied as "missing".

    ``os.path.exists`` returns False for ERROR_ACCESS_DENIED, which would make a
    readable-but-protected directory look absent.  A permission failure is a
    measurement gap: count it as denied, keep the item partial, and never invent
    a zero size.
    """
    try:
        st = os.stat(path)
    except PermissionError:
        state.denied += 1
        return False, False
    except FileNotFoundError:
        return False, False
    except OSError as exc:
        state.errors.append(f"{_error_text(exc)} @ {path}")
        return False, False
    return True, stat.S_ISDIR(st.st_mode)


def _root_paths(
    rule: Rule,
    *,
    ctx: _ScanContext,
) -> tuple[str, list[str], bool, bool, _ExpandState]:
    """Return (display path, roots, exists, is_dir, expansion state)."""
    pattern = prepare_pattern(rule.pattern)
    state = _ExpandState()
    if rule.match == "subtree":
        exists, is_dir = _probe_root(pattern, state=state)
        return pattern, ([pattern] if exists else []), exists, is_dir, state
    if rule.match == "exact":
        exists, is_dir = _probe_root(pattern, state=state)
        return pattern, ([pattern] if exists else []), exists, is_dir, state
    if rule.match == "glob":
        roots = _expand_entries(pattern, dirs_only=False, ctx=ctx, state=state)
        is_dir = bool(roots) and all(os.path.isdir(p) and not os.path.islink(p) for p in roots)
        return pattern, roots, bool(roots), is_dir, state
    if rule.match == "glob_subtree":
        roots = _expand_entries(pattern, dirs_only=True, ctx=ctx, state=state)
        return pattern, roots, bool(roots), bool(roots), state
    raise ValueError(f"unknown rule match kind: {rule.match!r}")


def _mark_path(path: str, *, is_dir: bool, size: int, item: YellowItem, ctx: _ScanContext) -> bool:
    """Count one path once across all rules.  Returns True when it is yellow."""
    normalized, error = try_normalize(path)
    if normalized is None:
        ctx.note_error(f"cannot normalize {path}: {error}")
        item.error_count += 1
        return False
    verdict = classify(normalized, ctx.rules, verify_reparse=False)
    if verdict.tier != Tier.YELLOW:
        return False
    # Attribute a path only to the authoritative rule.  A broader root can
    # contain a narrower yellow rule; without this check the first rule to
    # reach the file would claim it in its per-rule row.
    if verdict.rule_id != item.rule_id:
        return False
    key = normcase(normalized)
    if key in ctx.seen:
        return True
    ctx.seen.add(key)
    ctx.total_bytes += max(0, int(size))
    if is_dir:
        ctx.total_dirs += 1
        item.dir_count += 1
    else:
        ctx.total_files += 1
        item.file_count += 1
        item.size_bytes += max(0, int(size))
    return True


def _scan_file(path: str, *, item: YellowItem, ctx: _ScanContext) -> None:
    try:
        st = os.lstat(path)
    except PermissionError:
        item.denied_count += 1
        ctx.total_denied += 1
        return
    except OSError as exc:
        item.error_count += 1
        ctx.note_error(f"{_error_text(exc)} @ {path}")
        return
    _mark_path(path, is_dir=False, size=st.st_size, item=item, ctx=ctx)


def _scan_root(path: str, *, item: YellowItem, ctx: _ScanContext) -> bool:
    """Scan one rule root.  Returns True when the root is protected."""
    if is_reparse_point(path):
        item.reparse_skipped += 1
        ctx.total_reparse += 1
        return False
    verdict = classify(path, ctx.rules, verify_reparse=False)
    if verdict.tier != Tier.YELLOW:
        item.blockers.append("根路径当前由更高优先级规则保护；P3.2.0 不扫描")
        return True
    try:
        is_dir = os.path.isdir(path)
    except OSError as exc:
        item.error_count += 1
        ctx.note_error(f"{_error_text(exc)} @ {path}")
        return False
    if not is_dir:
        _scan_file(path, item=item, ctx=ctx)
        return False

    _mark_path(path, is_dir=True, size=0, item=item, ctx=ctx)
    if ctx.stop:
        return False
    stack = [path]
    while stack:
        if ctx.check():
            break
        current = stack.pop()
        try:
            with os.scandir(current) as iterator:
                for entry in iterator:
                    if ctx.check():
                        break
                    ctx.entries += 1
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if is_reparse_point(entry.path):
                                item.reparse_skipped += 1
                                ctx.total_reparse += 1
                                continue
                            if _mark_path(entry.path, is_dir=True, size=0, item=item, ctx=ctx):
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            try:
                                size = entry.stat(follow_symlinks=False).st_size
                            except PermissionError:
                                item.denied_count += 1
                                ctx.total_denied += 1
                                continue
                            except OSError as exc:
                                item.error_count += 1
                                ctx.note_error(f"{_error_text(exc)} @ {entry.path}")
                                continue
                            _mark_path(entry.path, is_dir=False, size=size, item=item, ctx=ctx)
                    except OSError as exc:
                        item.error_count += 1
                        ctx.note_error(f"{_error_text(exc)} @ {entry.path}")
        except PermissionError:
            item.denied_count += 1
            ctx.total_denied += 1
        except OSError as exc:
            item.error_count += 1
            ctx.note_error(f"{_error_text(exc)} @ {current}")
    return False


def _item_for(
    rule: Rule,
    *,
    path: str,
    exists: bool,
    is_dir: bool,
    route: str,
    route_label: str,
    classified: bool,
    ctx: _ScanContext,
    expand: _ExpandState,
) -> YellowItem:
    blocked = bool(expand.denied or expand.errors)
    if not exists:
        coverage = "partial" if blocked else "missing"
    elif expand.denied or expand.reparse or expand.truncated or expand.errors:
        coverage = "partial"
    else:
        coverage = "complete"
    item = YellowItem(
        rule_id=rule.id,
        category=rule.category,
        category_label=_category_label(rule.category),
        title=rule.title,
        path=path,
        exists=bool(exists),
        is_dir=bool(is_dir),
        size_bytes=0,
        file_count=0,
        dir_count=0,
        denied_count=expand.denied,
        reparse_skipped=expand.reparse,
        error_count=len(expand.errors),
        coverage=coverage,
        route=route,
        route_label=route_label,
        classified=classified,
        requires_closed=list(rule.requires_closed),
        blockers=_blockers_for(rule, route, classified),
        observed_at=ctx.observed_at,
    )
    if not exists and blocked:
        item.blockers.append("根路径无法读取（权限拒绝或系统错误）；无法确认大小或是否存在")
    return item


def scan_yellow(
    *,
    rules: Iterable[Rule],
    rules_version: str,
    rules_hash: str,
    max_seconds: float = YELLOW_MAX_SECONDS,
    max_files: int = YELLOW_MAX_FILES,
    cancel_event: Optional[object] = None,
    progress: Optional[Callable[[dict], None]] = None,
) -> dict:
    """Build a read-only inventory of every YELLOW rule.

    The function never moves, deletes, elevates or launches anything.  Every
    path is classified with the full rule set; a path is counted only when the
    authoritative verdict is YELLOW.  Totals are deduplicated across rules by
    normalized path so overlapping yellow rules cannot inflate the number.
    """
    started = time.monotonic()
    started_at = _now_iso()
    scan_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    all_rules = tuple(rules)
    yellow_rules = tuple(rule for rule in all_rules if rule.tier == Tier.YELLOW)
    ctx = _ScanContext(
        rules=all_rules,
        deadline=started + max(float(max_seconds), 0.001),
        max_files=max(1, int(max_files)),
        cancel=cancel_event,
    )
    items: list[YellowItem] = []
    routes = {"app_cache": 0, "official_system": 0, "package_manager": 0, "observe": 0, "unclassified": 0}

    try:
        for rule in yellow_rules:
            route, route_label, classified = _route_for(rule)
            if classified:
                routes[route] += 1
            else:
                routes["unclassified"] += 1
            display, roots, exists, is_dir, expand = _root_paths(rule, ctx=ctx)
            ctx.total_denied += expand.denied
            ctx.total_reparse += expand.reparse
            for text in expand.errors:
                ctx.note_error(text)
            if not roots:
                items.append(
                    _item_for(
                        rule,
                        path=display,
                        exists=exists,
                        is_dir=is_dir,
                        route=route,
                        route_label=route_label,
                        classified=classified,
                        ctx=ctx,
                        expand=expand,
                    )
                )
                if progress is not None:
                    progress({"items": len(items), "bytes": ctx.total_bytes})
                continue
            first_root = True
            for root in roots:
                # Expansion-level skips belong to the rule, not to every root it
                # produced.  Attribute them to the first row only so item counts
                # cannot invent N copies of one skipped directory.
                root_expand = expand if first_root else _ExpandState()
                item = _item_for(
                    rule,
                    path=root,
                    exists=True,
                    is_dir=os.path.isdir(root),
                    route=route,
                    route_label=route_label,
                    classified=classified,
                    ctx=ctx,
                    expand=root_expand,
                )
                if first_root and (expand.denied or expand.reparse or expand.errors or expand.truncated):
                    item.blockers.append(
                        "glob 展开阶段统计：拒绝 {0}、重解析 {1}、错误 {2}、截断 {3}；计入本行".format(
                            expand.denied, expand.reparse, len(expand.errors), "是" if expand.truncated else "否"
                        )
                    )
                first_root = False
                blocked = _scan_root(root, item=item, ctx=ctx)
                if item.denied_count or item.reparse_skipped or item.error_count or ctx.stop or expand.truncated:
                    item.coverage = "blocked" if blocked else "partial"
                elif blocked:
                    item.coverage = "blocked"
                else:
                    item.coverage = "complete"
                items.append(item)
                if progress is not None:
                    progress({"items": len(items), "bytes": ctx.total_bytes})
                if ctx.stop:
                    break
            if ctx.stop:
                break
    except Exception as exc:  # noqa: BLE001 - return an error report, never guess
        ctx.note_error(_error_text(exc))
        status = "error"
    else:
        status = "cancelled" if ctx.stop == "cancelled" else "timeout" if ctx.stop == "timeout" else "partial" if ctx.stop == "limit" else "complete"

    if ctx.total_denied or ctx.total_reparse or ctx.total_errors or ctx.stop:
        coverage = "partial"
    else:
        coverage = "partial" if any(item.coverage == "partial" for item in items) else "complete"

    finished_at = _now_iso()
    duration_ms = int((time.monotonic() - started) * 1000)

    route_order = {"app_cache": 0, "official_system": 1, "package_manager": 2, "observe": 3}
    items.sort(key=lambda item: (route_order.get(item.route, 9), -item.size_bytes, item.rule_id, item.path))

    return {
        "schema": YELLOW_INVENTORY_SCHEMA,
        "scan_id": scan_id,
        "status": status,
        "coverage": coverage,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "tool_version": TOOL_VERSION,
        "rules_version": rules_version,
        "rules_hash": rules_hash,
        "max_seconds": float(max_seconds),
        "max_files": int(max_files),
        "yellow_rules": len(yellow_rules),
        "items": [item.to_dict() for item in items],
        "totals": {
            "bytes": ctx.total_bytes,
            "files": ctx.total_files,
            "dirs": ctx.total_dirs,
            "denied": ctx.total_denied,
            "reparse_skipped": ctx.total_reparse,
            "errors": ctx.total_errors,
            "overlap_deduped": True,
        },
        "routes": routes,
        "errors": ctx.errors[:50],
        "deleted_anything": False,
    }

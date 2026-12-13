from __future__ import annotations

import ctypes
import os
import re
import stat
from ctypes import wintypes
from functools import lru_cache
from typing import Iterable, Optional

from .models import Rule, Tier, Verdict

FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_MAX_PATH = 32768

# Only these environment variables may be expanded in paths/patterns.  A
# user-supplied %PATH% or unknown %VAR% stays literal and therefore cannot
# silently pull a rule into an unexpected directory.
_ALLOWED_ENV = {
    "systemdrive",
    "systemroot",
    "windir",
    "userprofile",
    "localappdata",
    "appdata",
    "programdata",
    "programfiles",
    "programfiles(x86)",
    "temp",
    "tmp",
}
_ENV_RE = re.compile(r"%([^%]+)%")


def expand_env(path: str) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name.lower() not in _ALLOWED_ENV:
            return match.group(0)
        return os.environ.get(name, match.group(0))

    return _ENV_RE.sub(replace, path)

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_GetFullPathNameW = _kernel32.GetFullPathNameW
_GetFullPathNameW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.c_void_p,
]
_GetFullPathNameW.restype = wintypes.DWORD

_GetLongPathNameW = _kernel32.GetLongPathNameW
_GetLongPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
_GetLongPathNameW.restype = wintypes.DWORD


def _full_path(path: str) -> str:
    size = _MAX_PATH
    while True:
        buf = ctypes.create_unicode_buffer(size)
        n = _GetFullPathNameW(path, size, buf, None)
        if n == 0:
            raise OSError(ctypes.get_last_error(), "GetFullPathNameW failed", path)
        if n < size:
            return buf.value
        size = n + 1


def _long_path(path: str) -> str:
    def _expand(value: str) -> str:
        size = _MAX_PATH
        while True:
            buf = ctypes.create_unicode_buffer(size)
            n = _GetLongPathNameW(value, buf, size)
            if n == 0:
                return value
            if n < size:
                return buf.value
            size = n + 1

    if os.path.exists(path):
        return _expand(path)
    # Expand the longest existing ancestor so an 8.3 short-name parent like
    # C:\PROGRA~1\missing.txt still canonicalizes to C:\Program Files\missing.txt.
    tail: list[str] = []
    cur = path
    while True:
        parent, name = os.path.split(cur)
        if not name or parent == cur:
            return path
        tail.append(name)
        cur = parent
        if os.path.exists(cur):
            expanded = _expand(cur)
            for part in reversed(tail):
                expanded = os.path.join(expanded, part)
            return expanded


def _strip_extended_prefix(path: str) -> str:
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    if path.startswith("\\\\?\\"):
        return path[4:]
    return path


def _reject_ambiguous_components(path: str) -> None:
    """Reject Win32 aliases that hide a different path (trailing dot/space).

    GetFullPathNameW can silently turn C:\\Windows\\Temp. into
    C:\\Windows\\Temp.  That is convenient for Explorer, but a cleanup tool must
    not guess: an ambiguous component is reported as UNKNOWN and never deleted.
    """
    components = path.split("\\")
    for idx, component in enumerate(components):
        if component in ("", ".", ".."):
            continue
        if idx == 0 and len(component) == 2 and component[0].isalpha() and component[1] == ":":
            continue
        if component.endswith(".") or component.endswith(" "):
            raise ValueError(f"ambiguous path component ends with dot/space: {component!r}")
        # A colon here is an NTFS alternate data stream (file:stream), not a
        # normal file.  Wildcards and other Win32-invalid characters must never
        # be treated as literal paths either: fail closed as UNKNOWN.
        if ":" in component:
            raise ValueError(f"alternate data stream component is not a normal path: {component!r}")
        invalid = set('<>"|?*')
        if any(ch in invalid or ord(ch) < 32 for ch in component):
            raise ValueError(f"invalid Windows filename component: {component!r}")


def normalize_path(raw: str) -> str:
    """Canonical absolute Windows path: no short names, no dot segments, no trailing slash."""
    if not isinstance(raw, str):
        raise TypeError("path must be a string")
    if not raw or not raw.strip():
        raise ValueError("empty path")
    # Strip line breaks / tabs and matching outer quotes, while preserving
    # trailing spaces on path components so Win32 alias ambiguity is rejected
    # explicitly by _reject_ambiguous_components() rather than silently trimmed.
    path = raw.strip("\r\n\t")
    if len(path) >= 2 and path[0] == path[-1] and path[0] in ('"', "'"):
        path = path[1:-1]
    path = path.lstrip(" ")
    if not path or not path.strip():
        raise ValueError("empty path")
    if "\x00" in path:
        raise ValueError("path contains NUL")
    path = expand_env(path)
    path = path.replace("/", "\\")
    if path.startswith("\\\\.\\") or path.startswith("\\??\\"):
        raise ValueError(f"device namespace path is not allowed: {path!r}")
    path = _strip_extended_prefix(path)
    _reject_ambiguous_components(path)
    path = _full_path(path)
    path = _long_path(path)
    path = _strip_extended_prefix(path)
    if len(path) > 3:
        path = path.rstrip("\\")
    if not path:
        raise ValueError("empty path after normalization")
    return path


def try_normalize(raw: str) -> tuple[Optional[str], Optional[str]]:
    try:
        return normalize_path(raw), None
    except Exception as exc:  # noqa: BLE001 - caller records it, never deletes
        return None, f"{type(exc).__name__}: {exc}"


def normcase(path: str) -> str:
    return path.replace("/", "\\").lower()


def is_under(path: str, parent: str) -> bool:
    p = normcase(path)
    q = normcase(parent).rstrip("\\")
    if not q:
        return False
    return p == q or p.startswith(q + "\\")


def is_same_or_under(path: str, parent: str) -> bool:
    return is_under(path, parent)


def is_reparse_point(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT) or stat.S_ISLNK(st.st_mode)


def reparse_kind(path: str) -> str:
    try:
        st = os.lstat(path)
    except OSError:
        return "unknown"
    attrs = getattr(st, "st_file_attributes", 0)
    if not (attrs & FILE_ATTRIBUTE_REPARSE_POINT):
        return "none"
    try:
        target = os.readlink(path)
    except OSError:
        target = ""
    if target.startswith("\\\\?\\"):
        target = target[4:]
    if target and os.path.isdir(target):
        return "junction"
    return "symlink"


def traverses_reparse(path: str) -> bool:
    """True if the path itself or any existing ancestor is a reparse point.

    Walks every existing ancestor with os.lstat (catching non-redirecting
    reparse points such as cloud placeholders and failing closed on unreadable
    ancestors) and also compares os.path.realpath against the deepest existing
    prefix.  A mismatch means the path resolves somewhere else, so the caller
    must fail closed to UNKNOWN rather than trust the lexical match.
    """
    drive, rest = os.path.splitdrive(path)
    parts = [part for part in rest.split("\\") if part]
    if drive:
        cur = drive + "\\"
    elif path.startswith("\\\\"):
        cur = path
        parts = []
    else:
        cur = ""
    deepest_existing: Optional[str] = None
    prefixes: list[str] = []
    if cur:
        prefixes.append(cur)
    for part in parts:
        cur = os.path.join(cur, part) if cur else part
        prefixes.append(cur)
    for prefix in prefixes:
        try:
            st = os.lstat(prefix)
        except (FileNotFoundError, PermissionError):
            break
        except OSError:
            return True
        attrs = getattr(st, "st_file_attributes", 0)
        if bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT) or stat.S_ISLNK(st.st_mode):
            return True
        deepest_existing = prefix
    if deepest_existing is None:
        return False
    try:
        resolved = os.path.realpath(deepest_existing, strict=True)
    except PermissionError:
        try:
            resolved = os.path.realpath(deepest_existing, strict=False)
        except OSError:
            return True
    except OSError:
        return True
    resolved = _strip_extended_prefix(resolved)
    return normcase(resolved) != normcase(deepest_existing)


def _has_wildcard(text: str) -> bool:
    return "*" in text or "?" in text


@lru_cache(maxsize=4096)
def _glob_re(pattern: str) -> re.Pattern[str]:
    out: list[str] = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "*":
            if i + 1 < len(pattern) and pattern[i + 1] == "*":
                out.append(".*")
                i += 2
                continue
            out.append("[^\\\\]*")
        elif ch == "?":
            out.append("[^\\\\]")
        else:
            out.append(re.escape(ch))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE)


def glob_match(path: str, pattern: str) -> bool:
    return bool(_glob_re(normcase(pattern)).match(normcase(path)))


def _excluded(path: str, excludes: Iterable[str], tier: Tier) -> bool:
    for raw in excludes:
        try:
            ex = prepare_pattern(raw)
        except Exception:  # noqa: BLE001 - fail closed
            # A broken exclude must not widen a GREEN/YELLOW rule. For RED,
            # keeping the rule active protects the path.
            return tier != Tier.RED
        if _has_wildcard(ex):
            if glob_match(path, ex):
                return True
        elif is_under(path, ex):
            return True
    return False


@lru_cache(maxsize=8192)
def prepare_pattern(raw: str) -> str:
    """Expand env vars and normalize the fixed prefix of a rule pattern.

    Cached: rule patterns are static for a process, and the P1 index scan calls
    this for every rule on every file.  Caching only avoids repeating Win32
    normalization; it does not change which paths match.
    """
    text = expand_env(raw.strip().replace("/", "\\"))
    if not text:
        raise ValueError("empty rule pattern")
    wildcard = len(text)
    for mark in ("*", "?"):
        pos = text.find(mark)
        if pos != -1:
            wildcard = min(wildcard, pos)
    if wildcard == len(text):
        return normalize_path(text)
    prefix = text[:wildcard]
    tail = text[wildcard:]
    if prefix:
        cut = prefix.rfind("\\")
        if cut > 0:
            base, leaf = prefix[: cut + 1], prefix[cut + 1 :]
            if leaf in (".", "..") or leaf.endswith(".") or leaf.endswith(" "):
                raise ValueError(f"ambiguous wildcard prefix component: {leaf!r}")
            base = normalize_path(base) if base not in ("\\",) else base
            if base.endswith("\\"):
                prefix = base + leaf
            else:
                prefix = base + "\\" + leaf
        elif re.match(r"^[A-Za-z]:$", prefix):
            prefix = prefix + "\\"
    return prefix + tail


def _rule_matches(rule: Rule, path: str, pattern: str) -> bool:
    if _excluded(path, rule.excludes, rule.tier):
        return False
    if rule.match == "exact":
        return normcase(path) == normcase(pattern)
    if rule.match == "subtree":
        return is_under(path, pattern)
    if rule.match == "glob":
        return glob_match(path, pattern)
    if rule.match == "glob_subtree":
        if glob_match(path, pattern):
            return True
        parent = os.path.dirname(path)
        while parent and parent != path:
            if glob_match(parent, pattern):
                return True
            nxt = os.path.dirname(parent)
            if nxt == parent:
                break
            parent = nxt
        return False
    raise ValueError(f"unknown rule match kind: {rule.match!r}")


def matching_rules(path: str, rules: Iterable[Rule]) -> list[tuple[Rule, str]]:
    hits: list[tuple[Rule, str]] = []
    for rule in rules:
        try:
            pattern = prepare_pattern(rule.pattern)
            if _rule_matches(rule, path, pattern):
                hits.append((rule, pattern))
        except Exception:  # noqa: BLE001 - fail closed
            if rule.tier == Tier.RED:
                # A broken RED rule must still protect, never fall through to
                # a GREEN rule or to an unprotected path.
                hits.append((rule, ""))
            continue
    return hits


def scan_root_for(rule: Rule) -> str:
    pattern = prepare_pattern(rule.pattern)
    if rule.match == "subtree":
        return pattern
    if rule.match == "exact":
        return os.path.dirname(pattern) or pattern
    wildcard = len(pattern)
    for mark in ("*", "?"):
        pos = pattern.find(mark)
        if pos != -1:
            wildcard = min(wildcard, pos)
    prefix = pattern[:wildcard]
    if prefix.endswith("\\"):
        return prefix if len(prefix) <= 3 else prefix.rstrip("\\")
    return os.path.dirname(prefix) or prefix


def _specificity(rule: Rule) -> int:
    return len(rule.pattern.replace("*", "").replace("?", ""))


def classify(path: str, rules: Iterable[Rule], *, verify_reparse: bool = True) -> Verdict:
    normalized, err = try_normalize(path)
    if normalized is None:
        return Verdict(
            input_path=path,
            normalized_path=path,
            tier=Tier.UNKNOWN,
            rule_id=None,
            rule_title="未知区",
            category="unknown",
            reason=f"路径无法规范化，按未知保护：{err}",
            deletable=False,
            auto_select=False,
            match_kind="none",
            canonical_ok=False,
            error=err,
        )

    hits = matching_rules(normalized, rules)
    if not hits:
        reparse_hit = normalized if (verify_reparse and traverses_reparse(normalized)) else None
        reason = "未命中任何规则：未知 ≠ 可删，默认保护、不勾选。"
        if reparse_hit:
            reason = "路径包含重解析点（junction/symlink），且未命中规则；按未知保护。"
        return Verdict(
            input_path=path,
            normalized_path=normalized,
            tier=Tier.UNKNOWN,
            rule_id=None,
            rule_title="未知区",
            category="unknown",
            reason=reason,
            deletable=False,
            auto_select=False,
            match_kind="none",
            canonical_ok=True,
            reparse_hit=reparse_hit,
        )

    # RED beats YELLOW beats GREEN. Within a tier prefer the most specific pattern.
    hits.sort(key=lambda item: (item[0].tier.order, -_specificity(item[0])))
    rule, _pattern = hits[0]
    tier = rule.tier
    # A lexical match under a cache root is not enough if the path (or an
    # ancestor) is a junction/symlink: the real target may be Documents or
    # System32.  RED stays RED (hard protection), everything else falls back
    # to UNKNOWN and is never selectable.
    if tier != Tier.RED and verify_reparse and traverses_reparse(normalized):
        return Verdict(
            input_path=path,
            normalized_path=normalized,
            tier=Tier.UNKNOWN,
            rule_id=None,
            rule_title="未知区",
            category="unknown",
            reason="路径包含重解析点（junction/symlink），真实目标可能不同；按未知保护。",
            deletable=False,
            auto_select=False,
            match_kind=rule.match,
            canonical_ok=True,
            reparse_hit=normalized,
        )
    if tier == Tier.RED:
        deletable = False
        auto_select = False
        reason = f"命中禁碰区规则 {rule.id}：{rule.explain} 本工具不提供直接删除入口。"
    elif tier == Tier.YELLOW:
        deletable = False
        auto_select = False
        reason = f"命中谨慎区规则 {rule.id}：{rule.explain} P0 只展示、不执行。"
    elif tier == Tier.GREEN:
        deletable = bool(rule.deletable and rule.p0_actionable)
        auto_select = bool(rule.auto_select and deletable)
        reason = f"命中放心区规则 {rule.id}：{rule.explain}"
    else:
        deletable = False
        auto_select = False
        reason = "未知 ≠ 可删，默认保护。"

    return Verdict(
        input_path=path,
        normalized_path=normalized,
        tier=tier,
        rule_id=rule.id,
        rule_title=rule.title,
        category=rule.category,
        reason=reason,
        deletable=deletable,
        auto_select=auto_select,
        match_kind=rule.match,
        canonical_ok=True,
    )

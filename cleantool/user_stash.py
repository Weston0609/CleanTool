r"""User-chosen file & directory staging box (same-volume atomic move & restore).

Lets the user move non-system folders or large files they explicitly chose from
the Space Lens into a recoverable staging area (1/3/7-day retention) and restore
them intact with one click, while enforcing strict fail-closed invariants:
  - System RED rules AND any ancestor directory containing a RED rule subtree
    are always rejected (H3 / H5).
  - Structural containers (C:\, C:\Users, USERPROFILE, AppData, Local/Roaming)
    are always rejected.
  - CleanTool's own app directory and quarantine roots are always rejected.
  - Reparse points / junctions / symlinks — both on the target/ancestors AND
    nested inside a directory — are always rejected (H0 / H4).
  - Moves use same-volume MoveFileExW(..., 0) with replacement disabled so
    concurrent name collisions can never silently overwrite user files (H1).
  - Every move uses intent-first pending manifest + SHA-256 integrity hashing
    (single-file sha256 or canonical tree_sha256) + reconcile() for crash
    visibility and orphan discovery (H2 / M1 / M3).
  - Legacy v1 entries created without SHA-256 records are preserved intact
    without fabricating hashes and surfaced for explicit user review.

This module contains zero deletion primitives; permanent deletion of staged
entries is delegated exclusively to ``cleantool.purge``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import stat
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

if os.name == "nt":
    import msvcrt
else:  # pragma: no cover
    msvcrt = None

from .logs import default_data_dir
from .models import Tier
from .ownership import _protected_container_paths, describe_space_item
from .paths import (
    classify as classify_path,
    expand_env,
    is_reparse_point,
    is_under,
    normalize_path,
    normcase,
    scan_root_for,
    traverses_reparse,
    try_normalize,
)
from .quarantine import _move_file_ex
from .resources import app_root
from .settings import DEFAULT_RETENTION_DAYS, MAX_RETENTION_DAYS

USER_STASH_SCHEMA = "cleantool.user_stash.v1"
USER_STASH_STATUSES = (
    "pending",
    "quarantined",
    "restored",
    "purged",
    "aborted",
    "failed",
    "needs_review",
)
MAX_TREE_HASH_FILES = 200_000
_WINERROR_ALREADY_EXISTS = 183
_WINERROR_FILE_EXISTS = 80


class UserStashError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def default_user_stash_root() -> str:
    return str(default_data_dir() / "quarantine-user")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _extended(path: str) -> str:
    if path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        ch in "0123456789abcdef" for ch in value
    )


def _move_no_replace(source: str, destination: str) -> None:
    """Atomically move one file or directory on the same volume without overwrite.

    Delegates exclusively to ``cleantool.quarantine._move_file_ex`` so the
    single same-volume no-replace primitive stays centralized in quarantine.py.
    """
    if os.name == "nt":
        _move_file_ex(source, destination)
        return
    if os.path.lexists(destination):
        raise FileExistsError(f"destination already exists: {destination}")
    os.rename(source, destination)


def _is_already_exists_oserror(exc: OSError) -> bool:
    if isinstance(exc, FileExistsError):
        return True
    winerr = getattr(exc, "winerror", None)
    errno_val = getattr(exc, "errno", None)
    return winerr in (_WINERROR_ALREADY_EXISTS, _WINERROR_FILE_EXISTS) or errno_val in (
        _WINERROR_ALREADY_EXISTS,
        _WINERROR_FILE_EXISTS,
    )


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(_extended(path) if os.name == "nt" else path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _measure_size(path: str, *, max_entries: int = MAX_TREE_HASH_FILES) -> int:
    try:
        st = os.lstat(_extended(path) if os.name == "nt" else path)
    except OSError:
        return 0
    if stat.S_ISREG(st.st_mode):
        return max(0, int(st.st_size))
    if not stat.S_ISDIR(st.st_mode):
        return 0
    total = 0
    seen = 0
    stack = [path]
    while stack and seen < max_entries:
        current = stack.pop()
        try:
            with os.scandir(_extended(current) if os.name == "nt" else current) as it:
                for entry in it:
                    seen += 1
                    if seen > max_entries:
                        break
                    try:
                        child = os.path.join(current, entry.name)
                        if entry.is_symlink() or is_reparse_point(child):
                            continue
                        est = entry.stat(follow_symlinks=False)
                        if stat.S_ISDIR(est.st_mode):
                            stack.append(child)
                        elif stat.S_ISREG(est.st_mode):
                            total += max(0, int(est.st_size))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def scan_directory_for_reparse(root: str, *, max_entries: int = MAX_TREE_HASH_FILES) -> Optional[str]:
    """Return the first nested reparse point (junction/symlink) inside ``root``.

    Uses os.scandir with follow_symlinks=False and explicit Win32 reparse
    attribute checks so NTFS Junctions are never descended into.
    """
    stack = [root]
    seen = 0
    while stack:
        current = stack.pop()
        try:
            with os.scandir(_extended(current) if os.name == "nt" else current) as it:
                for entry in it:
                    seen += 1
                    if seen > max_entries:
                        raise UserStashError(
                            "TOO_MANY_FILES",
                            f"目录条目数超过安全上限（{max_entries}），为防超时拒绝整目录操作。",
                        )
                    child = os.path.join(current, entry.name)
                    if entry.is_symlink() or is_reparse_point(child):
                        return child
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        raise UserStashError("STAT_FAILED", f"无法读取子项属性（{child}）：{exc}") from exc
                    if stat.S_ISDIR(est.st_mode):
                        stack.append(child)
        except UserStashError:
            raise
        except OSError as exc:
            raise UserStashError("SCAN_FAILED", f"无法读取目录内容（{current}）：{exc}") from exc
    return None


def compute_integrity(path: str, *, is_dir: bool, max_files: int = MAX_TREE_HASH_FILES) -> dict[str, Any]:
    """Compute SHA-256 content integrity metadata for a file or directory tree.

    Refuses any reparse point (including nested NTFS Junctions) and fails closed
    on unreadable files or concurrent mutations.
    """
    ext_path = _extended(path) if os.name == "nt" else path
    if is_reparse_point(path):
        raise UserStashError("REPARSE", "目标是重解析点，拒绝计算哈希。")
    if not is_dir:
        try:
            st_before = os.lstat(ext_path)
        except OSError as exc:
            raise UserStashError("STAT_FAILED", f"无法读取源文件属性：{exc}") from exc
        if not stat.S_ISREG(st_before.st_mode):
            raise UserStashError("NOT_FILE", "目标不是普通文件。")
        try:
            digest = _sha256_file(path)
        except OSError as exc:
            raise UserStashError("HASH_FAILED", f"无法读取文件内容计算 SHA-256：{exc}") from exc
        try:
            st_after = os.lstat(ext_path)
        except OSError as exc:
            raise UserStashError("STAT_FAILED", f"哈希校验后无法读取源文件属性：{exc}") from exc
        if int(st_before.st_size) != int(st_after.st_size) or int(st_before.st_mtime_ns) != int(
            st_after.st_mtime_ns
        ):
            raise UserStashError("SOURCE_CHANGED", "文件在计算校验值期间发生变化，拒绝移动。")
        return {
            "integrity_kind": "file_sha256",
            "sha256": digest,
            "size": max(0, int(st_after.st_size)),
            "mtime_ns": max(0, int(st_after.st_mtime_ns)),
            "file_count": 1,
        }

    # Directory tree: collect all regular files & empty dirs deterministically
    records: list[tuple[str, int, str]] = []
    dir_records: list[str] = []
    total_bytes = 0
    seen = 0
    stack = [("", path)]
    while stack:
        rel_cur, abs_cur = stack.pop()
        try:
            with os.scandir(_extended(abs_cur) if os.name == "nt" else abs_cur) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError as exc:
            raise UserStashError("HASH_FAILED", f"无法读取目录内容（{abs_cur}）：{exc}") from exc
        for entry in entries:
            seen += 1
            if seen > max_files:
                raise UserStashError(
                    "TOO_MANY_FILES",
                    f"目录包含超过 {max_files} 个条目，超出整目录哈希保护上限，拒绝移动。",
                )
            child_abs = os.path.join(abs_cur, entry.name)
            child_rel = f"{rel_cur}/{entry.name}" if rel_cur else entry.name
            if entry.is_symlink() or is_reparse_point(child_abs):
                raise UserStashError(
                    "REPARSE_DESCENDANT",
                    f"目录内部包含符号链接/NTFS 联接点（{child_abs}），出于安全拒绝整目录移动或删除。",
                )
            try:
                est = entry.stat(follow_symlinks=False)
            except OSError as exc:
                raise UserStashError("STAT_FAILED", f"无法读取子项属性（{child_abs}）：{exc}") from exc
            if stat.S_ISDIR(est.st_mode):
                dir_records.append(child_rel.lower())
                stack.append((child_rel, child_abs))
            elif stat.S_ISREG(est.st_mode):
                try:
                    fhash = _sha256_file(child_abs)
                except OSError as exc:
                    raise UserStashError("HASH_FAILED", f"无法读取子文件计算 SHA-256（{child_abs}）：{exc}") from exc
                fsize = max(0, int(est.st_size))
                total_bytes += fsize
                records.append((child_rel.lower(), fsize, fhash))
            else:
                raise UserStashError("UNSUPPORTED_TYPE", f"目录包含不支持的特殊文件对象：{child_abs}")

    records.sort(key=lambda item: item[0])
    dir_records.sort()
    tree_hash = hashlib.sha256()
    for drel in dir_records:
        tree_hash.update(f"D:{drel}\n".encode("utf-8"))
    for frel, fsize, fhash in records:
        tree_hash.update(f"F:{frel}:{fsize}:{fhash}\n".encode("utf-8"))
    return {
        "integrity_kind": "tree_sha256",
        "tree_sha256": tree_hash.hexdigest(),
        "size": total_bytes,
        "file_count": len(records),
    }


def entry_has_integrity_hash(entry: dict[str, Any]) -> bool:
    kind = str(entry.get("kind", "file") or "file")
    if kind == "dir":
        return _hex64(entry.get("tree_sha256"))
    return _hex64(entry.get("sha256"))


def _red_rule_anchors(rules: Iterable[Any]) -> list[tuple[str, str]]:
    """Extract normalized root anchors for every Tier.RED rule."""
    anchors: list[tuple[str, str]] = []
    for rule in rules:
        if getattr(rule, "tier", None) != Tier.RED:
            continue
        label = str(getattr(rule, "title", "") or getattr(rule, "id", "") or "RED")
        anchor: Optional[str] = None
        try:
            anchor = scan_root_for(rule)
        except Exception:
            raw = str(getattr(rule, "pattern", "") or "")
            if raw:
                expanded = expand_env(raw)
                # Trim glob wildcard suffix if any
                parts = expanded.replace("/", "\\").split("\\")
                clean_parts: list[str] = []
                for part in parts:
                    if any(ch in part for ch in "*?"):
                        break
                    clean_parts.append(part)
                if clean_parts:
                    cand = "\\".join(clean_parts)
                    if len(cand) == 2 and cand[1] == ":":
                        cand += "\\"
                    anchor, _err = try_normalize(cand)
        if anchor:
            anchors.append((anchor, label))
    return anchors


class UserStashService:
    """Atomic same-volume stash & restore for user-chosen files and folders."""

    def __init__(
        self,
        rules_service: Any,
        *,
        root: Optional[str] = None,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        protected_roots: Iterable[str] = (),
    ) -> None:
        self._rules = rules_service
        raw_root = str(root or default_user_stash_root())
        norm_root, err = try_normalize(raw_root)
        if norm_root is None:
            raise ValueError(f"invalid user stash root: {err}")
        self._root = norm_root
        self._retention_days = max(0, min(MAX_RETENTION_DAYS, int(retention_days)))
        self._protected_roots: list[str] = []
        for p in protected_roots:
            if p:
                np, _e = try_normalize(str(p))
                if np:
                    self._protected_roots.append(np)
        self._lock = threading.RLock()

    @property
    def root(self) -> str:
        return self._root

    @property
    def retention_days(self) -> int:
        return self._retention_days

    def set_policy(self, *, retention_days: Optional[int] = None) -> None:
        with self._lock:
            if retention_days is not None:
                self._retention_days = max(0, min(MAX_RETENTION_DAYS, int(retention_days)))

    def contains(self, path: str) -> bool:
        try:
            target = normalize_path(path)
        except Exception:
            return False
        return is_under(target, self._root)

    def _all_protected_roots(self) -> list[str]:
        roots = list(self._protected_roots)
        roots.append(self._root)
        for extra in (str(app_root()), str(default_data_dir())):
            np, _e = try_normalize(extra)
            if np:
                roots.append(np)
        return roots

    def _guard_path_policy(self, target: str, *, is_dir: bool) -> None:
        """Enforce hard structural, self, RED-rule, and RED-ancestor protections."""
        norm_key = normcase(target)
        protected_containers = _protected_container_paths()

        # 1. Structural containers & drive roots (target itself OR ancestor containing a container)
        if norm_key in protected_containers or (len(Path(target).parts) <= 1):
            raise UserStashError("PROTECTED_CONTAINER", "系统或用户总容器目录受保护，禁止移动、恢复覆写或删除。")
        if is_dir:
            for cont in protected_containers:
                if is_under(cont, target):
                    raise UserStashError(
                        "PROTECTED_CONTAINER",
                        "目标目录包含受保护的系统或用户总容器目录，禁止整目录操作。",
                    )

        # 2. CleanTool self & quarantine roots (both inside or ancestor containing them)
        for prot in self._all_protected_roots():
            if is_under(target, prot) or is_under(prot, target):
                raise UserStashError("PROTECTED_SELF", "该路径属于或包含本工具运行目录/暂存区，已锁定保护。")

        # 3. Hard RED rule protection on target itself AND any RED subtree underneath target (H3/H5)
        snapshot = self._rules.snapshot()
        verdict = classify_path(target, snapshot.rules, verify_reparse=True)
        if verdict.tier == Tier.RED:
            raise UserStashError(
                "PROTECTED_SYSTEM",
                f"系统核心保护路径（{verdict.rule_title or verdict.rule_id}），绝对禁止移动、覆写或删除。",
            )
        if is_dir:
            for red_anchor, red_label in _red_rule_anchors(snapshot.rules):
                if is_under(red_anchor, target):
                    raise UserStashError(
                        "PROTECTED_SYSTEM_ANCESTOR",
                        f"目标目录包含系统红线受保护子树（{red_label}: {red_anchor}），禁止整目录操作。",
                    )

    def _guard_source(self, raw_path: str) -> tuple[str, bool]:
        target, err = try_normalize(raw_path)
        if target is None:
            raise UserStashError("BAD_PATH", f"路径无法规范化：{err}")
        ext_target = _extended(target) if os.name == "nt" else target
        if not os.path.lexists(ext_target):
            raise UserStashError("NOT_FOUND", "目标文件或文件夹不存在。")
        if is_reparse_point(target) or traverses_reparse(target):
            raise UserStashError("REPARSE", "目标或其父目录是符号链接/重解析点，出于安全拒绝移动。")

        try:
            st = os.lstat(ext_target)
        except OSError as exc:
            raise UserStashError("STAT_FAILED", f"无法读取目标属性：{exc}") from exc
        if stat.S_ISDIR(st.st_mode):
            is_dir = True
        elif stat.S_ISREG(st.st_mode):
            is_dir = False
        else:
            raise UserStashError("UNSUPPORTED_TYPE", "仅支持普通文件或普通文件夹。")

        self._guard_path_policy(target, is_dir=is_dir)

        if is_dir:
            nested_reparse = scan_directory_for_reparse(target)
            if nested_reparse is not None:
                raise UserStashError(
                    "REPARSE_DESCENDANT",
                    f"目标目录内包含符号链接/NTFS 联接点（{nested_reparse}），为防穿透外部数据拒绝整目录移动。",
                )
        return target, is_dir

    @contextlib.contextmanager
    def _process_lock(self, *, timeout_s: float = 10.0) -> Iterator[None]:
        """Cross-process exclusive lock on the stash root to serialize concurrent processes."""
        os.makedirs(self._root, exist_ok=True)
        lock_path = os.path.join(self._root, ".user_stash.lock")
        fh = None
        locked = False
        try:
            fh = open(lock_path, "a+b")
            if os.name == "nt" and msvcrt is not None:
                deadline = time.monotonic() + max(0.5, float(timeout_s))
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise UserStashError(
                                "STASH_BUSY",
                                "另一个 CleanTool 进程正在操作暂存箱，请稍后重试。",
                            )
                        time.sleep(0.02)
            yield
        finally:
            if fh is not None:
                if locked and os.name == "nt" and msvcrt is not None:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
                try:
                    fh.close()
                except OSError:
                    pass

    def _entry_dir(self, entry_id: str) -> Path:
        return Path(self._root) / entry_id

    def _manifest_path(self, entry_dir: Path) -> Path:
        return entry_dir / "manifest.json"

    def _write_manifest(self, entry_dir: Path, payload: dict[str, Any]) -> None:
        entry_dir.mkdir(parents=True, exist_ok=True)
        target = self._manifest_path(entry_dir)
        tmp = entry_dir / f"manifest.json.tmp-{uuid.uuid4().hex[:8]}"
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        try:
            with tmp.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        except OSError as exc:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise UserStashError("MANIFEST_WRITE_FAILED", f"写入暂存清单失败：{exc}") from exc

    def _load_manifest(self, entry_dir: Path) -> dict[str, Any]:
        path = self._manifest_path(entry_dir)
        if not path.is_file() or is_reparse_point(str(path)):
            raise UserStashError("BAD_MANIFEST", "缺少有效的 manifest.json。")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise UserStashError("BAD_MANIFEST", f"无法读取暂存清单：{exc}") from exc
        if not isinstance(data, dict) or data.get("schema") != USER_STASH_SCHEMA:
            raise UserStashError("BAD_MANIFEST", "暂存清单 schema 不合法。")
        if str(data.get("entry_id", "")) != entry_dir.name:
            raise UserStashError("BAD_MANIFEST", "entry_id 与目录名不一致。")
        if str(data.get("status", "")) not in USER_STASH_STATUSES:
            raise UserStashError("BAD_MANIFEST", "暂存条目状态无效。")
        return data

    def find_entry(self, entry_id: str) -> tuple[Path, dict[str, Any]]:
        clean_id = str(entry_id or "").strip()
        if not clean_id or not all(ch.isalnum() or ch in "-_" for ch in clean_id):
            raise UserStashError("BAD_ENTRY_ID", "entry_id 不合法。")
        entry_dir = self._entry_dir(clean_id)
        if not entry_dir.is_dir() or is_reparse_point(str(entry_dir)):
            raise UserStashError("ENTRY_NOT_FOUND", "用户暂存箱中找不到该条目。")
        manifest = self._load_manifest(entry_dir)
        return entry_dir, manifest

    def verify_entry_integrity(self, manifest: dict[str, Any], target: str) -> tuple[bool, str, str]:
        """Verify staged file or directory integrity against its recorded SHA-256.

        Never fabricates hashes for legacy entries lacking hash metadata.
        """
        ext_target = _extended(target) if os.name == "nt" else target
        if not os.path.lexists(ext_target):
            return False, "STASH_MISSING", "暂存本体已不存在。"
        if is_reparse_point(target) or traverses_reparse(target):
            return False, "REPARSE", "暂存路径存在重解析点，拒绝操作。"

        kind = str(manifest.get("kind", "file") or "file")
        is_dir = kind == "dir"
        try:
            st = os.lstat(ext_target)
        except OSError as exc:
            return False, "STAT_FAILED", f"无法读取暂存本体属性：{exc}"
        if is_dir and not stat.S_ISDIR(st.st_mode):
            return False, "TYPE_MISMATCH", "暂存清单声明为目录，但磁盘对象不是目录。"
        if not is_dir and not stat.S_ISREG(st.st_mode):
            return False, "TYPE_MISMATCH", "暂存清单声明为文件，但磁盘对象不是普通文件。"

        if is_dir:
            try:
                nested = scan_directory_for_reparse(target)
            except UserStashError as exc:
                return False, exc.code, exc.message
            if nested is not None:
                return (
                    False,
                    "REPARSE_DESCENDANT",
                    f"暂存目录内发现重解析点（{nested}），拒绝恢复或自动删除，需人工核查。",
                )

        if not entry_has_integrity_hash(manifest):
            return (
                False,
                "LEGACY_UNVERIFIED",
                "该条目由旧版暂存箱创建，缺少 SHA-256 完整性记录，无法自动验证内容是否被修改；请人工核对并明确确认后再操作。",
            )

        try:
            actual = compute_integrity(target, is_dir=is_dir)
        except UserStashError as exc:
            return False, exc.code, exc.message

        if is_dir:
            if actual.get("tree_sha256") != str(manifest.get("tree_sha256", "")):
                return False, "HASH_MISMATCH", "暂存目录的 SHA-256 内容指纹与清单不一致，拒绝操作以防损坏或篡改。"
        else:
            if actual.get("sha256") != str(manifest.get("sha256", "")):
                return False, "HASH_MISMATCH", "暂存文件的 SHA-256 与清单不一致，拒绝操作以防损坏或篡改。"
            expected_size = manifest.get("size")
            if isinstance(expected_size, int) and expected_size >= 0 and actual.get("size") != expected_size:
                return False, "SIZE_MISMATCH", "暂存文件大小与清单不一致。"
        return True, "OK", ""

    def purge_after_utc(self, entry: dict[str, Any]) -> str:
        moved = str(entry.get("moved_at", "") or "")
        if not moved:
            return ""
        try:
            dt = datetime.fromisoformat(moved.replace("Z", "+00:00"))
        except ValueError:
            return ""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        due = dt.astimezone(timezone.utc) + timedelta(days=self._retention_days)
        return due.isoformat(timespec="seconds").replace("+00:00", "Z")

    def is_purge_due(self, entry: dict[str, Any]) -> bool:
        if str(entry.get("status", "")) != "quarantined":
            return False
        due_raw = self.purge_after_utc(entry)
        if not due_raw:
            return False
        try:
            due = datetime.fromisoformat(due_raw.replace("Z", "+00:00"))
        except ValueError:
            return False
        return datetime.now(timezone.utc) >= due

    def usage_bytes(self) -> int:
        with self._lock:
            total = 0
            for _dir, entry in self._iter_entries():
                if entry.get("status") in ("quarantined", "needs_review", "pending"):
                    total += max(0, int(entry.get("size", 0) or 0))
            for orphan in self._scan_orphans():
                total += max(0, int(orphan.get("size", 0) or 0))
            return total

    def _scan_orphans(self) -> list[dict[str, Any]]:
        """Detect staged directories lacking a valid manifest (e.g. legacy crash orphans)."""
        root_p = Path(self._root)
        if not root_p.is_dir():
            return []
        orphans: list[dict[str, Any]] = []
        try:
            children = sorted(root_p.iterdir())
        except OSError:
            return []
        for child in children:
            if not child.is_dir() or is_reparse_point(str(child)):
                continue
            try:
                self._load_manifest(child)
                continue
            except UserStashError as exc:
                payload = child / "payload"
                payload_exists = os.path.lexists(_extended(str(payload)) if os.name == "nt" else str(payload))
                size = _measure_size(str(payload)) if payload_exists else _measure_size(str(child))
                kind = "dir" if (payload_exists and payload.is_dir() and not is_reparse_point(str(payload))) else "file"
                orphans.append(
                    {
                        "schema": USER_STASH_SCHEMA,
                        "entry_id": child.name,
                        "kind": kind,
                        "original_path": "",
                        "file_name": f"[缺失清单·请核对] {child.name}",
                        "stash_path": str(payload if payload_exists else child),
                        "size": size,
                        "owner": "需人工核对（异常中断孤儿数据）",
                        "what": (
                            f"检测到暂存目录 {child} 缺少有效清单（{exc.message}），数据已原样保留，未做删除。"
                            "请打开该目录人工核对后手动移回原位。"
                        ),
                        "impact": "本工具绝不会自动删除缺少清单的数据，您可按路径直接打开文件夹取回文件。",
                        "status": "needs_review",
                        "integrity_status": "orphan_no_manifest",
                        "orphan": True,
                        "moved_at": "",
                        "updated_at": "",
                        "restored_at": "",
                        "purged_at": "",
                        "error": f"{exc.code}: {exc.message}",
                    }
                )
        return orphans

    def _iter_entries(self) -> list[tuple[Path, dict[str, Any]]]:
        root_p = Path(self._root)
        if not root_p.is_dir():
            return []
        found: list[tuple[Path, dict[str, Any]]] = []
        try:
            children = sorted(root_p.iterdir())
        except OSError:
            return []
        for child in children:
            if not child.is_dir() or is_reparse_point(str(child)):
                continue
            try:
                manifest = self._load_manifest(child)
            except UserStashError:
                continue
            found.append((child, manifest))
        return found

    def list_entries(
        self,
        status: Optional[str] = None,
        *,
        include_orphans: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for _dir, entry in self._iter_entries():
                if status is not None and entry.get("status") != status:
                    continue
                item = dict(entry)
                item["integrity_status"] = (
                    "verified_hash_recorded" if entry_has_integrity_hash(item) else "legacy_unverified"
                )
                item["orphan"] = False
                out.append(item)
            if include_orphans and (status is None or status == "needs_review"):
                out.extend(self._scan_orphans())
            return out

    def reconcile(self) -> dict[str, Any]:
        """Reconcile pending/interrupted user-stash entries and report orphans without deleting."""
        with self._lock:
            if not os.path.isdir(self._root):
                return {
                    "schema": "cleantool.user_stash.reconcile.v1",
                    "root": self._root,
                    "scanned_entries": 0,
                    "changed_entries": 0,
                    "orphan_count": 0,
                    "orphans": [],
                    "orphan_entries": [],
                    "errors": [],
                    "deleted_anything": False,
                }
            with self._process_lock():
                return self._reconcile_locked()

    def _reconcile_locked(self) -> dict[str, Any]:
        changed_entries = 0
        scanned_entries = 0
        errors: list[str] = []
        for entry_dir, manifest in self._iter_entries():
            scanned_entries += 1
            old_status = str(manifest.get("status", ""))
            old_error = str(manifest.get("error", ""))
            new_status = old_status
            new_error = old_error
            src = str(manifest.get("original_path", "") or "")
            dst = str(manifest.get("stash_path", "") or "")
            ext_src = _extended(src) if (src and os.name == "nt") else src
            ext_dst = _extended(dst) if (dst and os.name == "nt") else dst
            src_exists = bool(src and os.path.lexists(ext_src))
            dst_exists = bool(dst and os.path.lexists(ext_dst))

            if not dst or not is_under(dst, str(entry_dir)):
                new_status, new_error = "needs_review", "暂存路径不在条目目录内"
            elif old_status == "pending":
                if src_exists and dst_exists:
                    new_status, new_error = "needs_review", "源文件与暂存本体同时存在"
                elif dst_exists:
                    ok, code, msg = self.verify_entry_integrity(manifest, dst)
                    if ok:
                        # Positive SHA-256 proof: move completed, keep moved_at empty
                        # so retention is never fabricated.
                        new_status, new_error = "quarantined", ""
                    else:
                        new_status, new_error = "needs_review", f"中断对账校验未通过：{code}: {msg}"
                elif src_exists:
                    new_status, new_error = "aborted", "移动未完成，源文件仍在原位置"
                else:
                    new_status, new_error = "needs_review", "源文件与暂存本体均不存在"
            elif old_status == "quarantined":
                if not dst_exists:
                    new_status, new_error = "needs_review", "清单为 quarantined 但暂存本体缺失"

            if new_status != old_status or new_error != old_error:
                manifest["status"] = new_status
                manifest["error"] = new_error
                manifest["updated_at"] = _now_iso()
                try:
                    self._write_manifest(entry_dir, manifest)
                    changed_entries += 1
                except UserStashError as exc:
                    errors.append(f"{entry_dir.name}: {exc.code}: {exc.message}")

        orphans = self._scan_orphans()
        return {
            "schema": "cleantool.user_stash.reconcile.v1",
            "root": self._root,
            "scanned_entries": scanned_entries,
            "changed_entries": changed_entries,
            "orphan_count": len(orphans),
            "orphans": [o["stash_path"] for o in orphans],
            "orphan_entries": orphans,
            "errors": errors,
            "deleted_anything": False,
        }

    def stash_path(self, raw_path: str, *, known_size: Optional[int] = None) -> dict[str, Any]:
        """Atomically move a user-selected file or folder into the staging box.

        Uses intent-first pending manifest + SHA-256 integrity recording +
        MoveFileExW(flags=0) so crashes leave recoverable state and no existing
        target can ever be silently overwritten.
        """
        with self._lock:
            try:
                target, is_dir = self._guard_source(raw_path)
            except UserStashError as exc:
                return {
                    "status": "rejected",
                    "code": exc.code,
                    "message": exc.message,
                    "path": raw_path,
                    "entry": None,
                    "deleted_anything": False,
                }

            try:
                os.makedirs(self._root, exist_ok=True)
            except OSError as exc:
                return {
                    "status": "failed",
                    "code": "ROOT_CREATE_FAILED",
                    "message": f"无法创建暂存箱目录：{exc}",
                    "path": target,
                    "entry": None,
                    "deleted_anything": False,
                }
            if is_reparse_point(self._root) or traverses_reparse(self._root):
                return {
                    "status": "rejected",
                    "code": "REPARSE_ROOT",
                    "message": "暂存箱目录异常（重解析点），拒绝移动。",
                    "path": target,
                    "entry": None,
                    "deleted_anything": False,
                }
            try:
                with self._process_lock():
                    return self._stash_path_locked(target, is_dir=is_dir, known_size=known_size)
            except UserStashError as exc:
                return {
                    "status": "rejected",
                    "code": exc.code,
                    "message": exc.message,
                    "path": target,
                    "entry": None,
                    "deleted_anything": False,
                }

    def _stash_path_locked(
        self, target: str, *, is_dir: bool, known_size: Optional[int]
    ) -> dict[str, Any]:
        try:
            src_st = os.lstat(_extended(target) if os.name == "nt" else target)
            root_st = os.stat(self._root)
        except OSError as exc:
            return {
                "status": "failed",
                "code": "STAT_FAILED",
                "message": f"无法读取磁盘卷信息：{exc}",
                "path": target,
                "entry": None,
                "deleted_anything": False,
            }
        if src_st.st_dev != root_st.st_dev:
            return {
                "status": "rejected",
                "code": "CROSS_VOLUME",
                "message": "暂存箱仅支持同盘原子移动（目标与暂存箱不在同一磁盘分区）。",
                "path": target,
                "entry": None,
                "deleted_anything": False,
            }

        # Compute SHA-256 content integrity BEFORE any move (M3 + H0)
        try:
            integrity = compute_integrity(target, is_dir=is_dir)
        except UserStashError as exc:
            return {
                "status": "rejected" if exc.code in ("REPARSE", "REPARSE_DESCENDANT", "TOO_MANY_FILES", "UNSUPPORTED_TYPE", "SOURCE_CHANGED") else "failed",
                "code": exc.code,
                "message": exc.message,
                "path": target,
                "entry": None,
                "deleted_anything": False,
            }

        measured_size = int(integrity.get("size", 0) or 0)
        size = measured_size if measured_size > 0 else (int(known_size) if known_size is not None and known_size >= 0 else 0)
        snapshot = self._rules.snapshot()
        verdict = classify_path(target, snapshot.rules, verify_reparse=False)
        info = describe_space_item(target, is_dir=is_dir, size=size, tier=verdict.tier.value)

        entry_id = "usr-" + uuid.uuid4().hex[:16]
        entry_dir = self._entry_dir(entry_id)
        dst = str(entry_dir / "payload")
        now = _now_iso()
        manifest: dict[str, Any] = {
            "schema": USER_STASH_SCHEMA,
            "entry_id": entry_id,
            "kind": "dir" if is_dir else "file",
            "original_path": target,
            "file_name": Path(target).name or target,
            "stash_path": dst,
            "size": size,
            "file_count": int(integrity.get("file_count", 0) or 0),
            "integrity_kind": str(integrity.get("integrity_kind", "")),
            "owner": info["owner"],
            "what": info["what"],
            "impact": info["impact"],
            "status": "pending",
            "created_at": now,
            "moved_at": "",
            "updated_at": now,
            "restored_at": "",
            "purged_at": "",
            "error": "",
        }
        if is_dir:
            manifest["tree_sha256"] = str(integrity["tree_sha256"])
        else:
            manifest["sha256"] = str(integrity["sha256"])
            manifest["mtime_ns"] = int(integrity.get("mtime_ns", 0) or 0)

        # 1. Intent-first: create entry dir and write pending manifest BEFORE moving (H2)
        try:
            entry_dir.mkdir(parents=True, exist_ok=False)
            self._write_manifest(entry_dir, manifest)
        except (OSError, UserStashError) as exc:
            try:
                if entry_dir.is_dir() and not any(entry_dir.iterdir()):
                    os.rmdir(entry_dir)
            except OSError:
                pass
            code = exc.code if isinstance(exc, UserStashError) else "MANIFEST_WRITE_FAILED"
            return {
                "status": "failed",
                "code": code,
                "message": f"无法创建暂存意图清单，源文件未被移动：{exc}",
                "path": target,
                "entry": None,
                "deleted_anything": False,
            }

        # 2. Same-volume atomic move without overwrite (H1)
        try:
            _move_no_replace(target, dst)
        except OSError as exc:
            manifest["status"] = "failed"
            manifest["error"] = f"MOVE_FAILED: {exc}"
            manifest["updated_at"] = _now_iso()
            try:
                self._write_manifest(entry_dir, manifest)
            except UserStashError:
                pass
            return {
                "status": "failed",
                "code": "MOVE_FAILED",
                "message": f"无法移入暂存箱（文件或文件夹可能正在被程序占用）：{exc}",
                "path": target,
                "entry": manifest,
                "deleted_anything": False,
            }

        # 3. Verify destination and finalize manifest to quarantined
        ext_target = _extended(target) if os.name == "nt" else target
        if os.path.lexists(ext_target):
            manifest["status"] = "needs_review"
            manifest["error"] = "SOURCE_STILL_EXISTS: 移动后原路径仍存在"
            manifest["updated_at"] = _now_iso()
            try:
                self._write_manifest(entry_dir, manifest)
            except UserStashError:
                pass
            return {
                "status": "needs_review",
                "code": "SOURCE_STILL_EXISTS",
                "message": "移动后原路径仍存在，已标记需人工核对，未删除任何内容。",
                "path": target,
                "entry": manifest,
                "deleted_anything": False,
            }

        ok_int, int_code, int_msg = self.verify_entry_integrity(manifest, dst)
        if not ok_int:
            manifest["status"] = "needs_review"
            manifest["error"] = f"{int_code}: {int_msg}"
            manifest["updated_at"] = _now_iso()
            try:
                self._write_manifest(entry_dir, manifest)
            except UserStashError:
                pass
            return {
                "status": "needs_review",
                "code": int_code,
                "message": f"移入暂存箱后完整性校验未通过：{int_msg}",
                "path": target,
                "entry": manifest,
                "deleted_anything": False,
            }

        done_at = _now_iso()
        manifest["status"] = "quarantined"
        manifest["moved_at"] = done_at
        manifest["updated_at"] = done_at
        manifest["error"] = ""
        try:
            self._write_manifest(entry_dir, manifest)
        except UserStashError as exc:
            # Never silently swallow finalize errors (M1); pending manifest remains on disk
            # and reconcile() can recover the staged payload safely.
            return {
                "status": "needs_review",
                "code": "MANIFEST_FINALIZE_FAILED",
                "message": f"文件已移入暂存箱，但更新清单状态失败（可通过对账恢复）：{exc.message}",
                "path": target,
                "entry": manifest,
                "deleted_anything": False,
            }

        return {
            "status": "quarantined",
            "code": "OK",
            "message": f"已将「{manifest['file_name']}」放入暂存箱（已记录 SHA-256，可原样还原）。",
            "path": target,
            "entry": manifest,
            "deleted_anything": False,
        }

    def restore(
        self,
        entry_id: str,
        *,
        allow_unverified_legacy: bool = False,
    ) -> dict[str, Any]:
        """Atomically restore a staged file or directory back to its original path."""
        clean_id = str(entry_id or "").strip()
        if not clean_id or not all(ch.isalnum() or ch in "-_" for ch in clean_id):
            return {
                "status": "rejected",
                "code": "BAD_ENTRY_ID",
                "message": "entry_id 不合法。",
                "entry": None,
                "restored_anything": False,
            }
        with self._lock:
            if not os.path.isdir(self._root):
                return {
                    "status": "rejected",
                    "code": "ENTRY_NOT_FOUND",
                    "message": "用户暂存箱中找不到该条目。",
                    "entry": None,
                    "restored_anything": False,
                }
            try:
                with self._process_lock():
                    return self._restore_locked(
                        entry_id,
                        allow_unverified_legacy=allow_unverified_legacy,
                    )
            except UserStashError as exc:
                return {
                    "status": "rejected",
                    "code": exc.code,
                    "message": exc.message,
                    "entry": None,
                    "restored_anything": False,
                }

    def _restore_locked(
        self,
        entry_id: str,
        *,
        allow_unverified_legacy: bool = False,
    ) -> dict[str, Any]:
        try:
            entry_dir, manifest = self.find_entry(entry_id)
        except UserStashError as exc:
            return {
                "status": "rejected",
                "code": exc.code,
                "message": exc.message,
                "entry": None,
                "restored_anything": False,
            }

        if manifest.get("status") != "quarantined":
            return {
                "status": "rejected",
                "code": "NOT_QUARANTINED",
                "message": f"该条目当前状态为 {manifest.get('status')}，不允许自动还原。",
                "entry": manifest,
                "restored_anything": False,
            }
        raw_src = str(manifest.get("stash_path", "") or "")
        src, src_err = try_normalize(raw_src)
        if src is None or not is_under(src, str(entry_dir)) or normcase(os.path.dirname(src)) != normcase(str(entry_dir)):
            return {
                "status": "rejected",
                "code": "BAD_STASH_PATH",
                "message": f"暂存路径非法：{src_err or '不在条目目录内'}",
                "entry": manifest,
                "restored_anything": False,
            }
        ext_src = _extended(src) if os.name == "nt" else src
        if not os.path.lexists(ext_src):
            return {
                "status": "failed",
                "code": "STASH_MISSING",
                "message": "暂存箱中的备份本体丢失，无法还原。",
                "entry": manifest,
                "restored_anything": False,
            }

        # Integrity + reparse check on staged payload (H0 + M3 + legacy review gate)
        ok_int, int_code, int_msg = self.verify_entry_integrity(manifest, src)
        if not ok_int:
            if int_code == "LEGACY_UNVERIFIED":
                if not allow_unverified_legacy:
                    return {
                        "status": "rejected",
                        "code": "LEGACY_UNVERIFIED_REVIEW_REQUIRED",
                        "message": int_msg,
                        "entry": manifest,
                        "restored_anything": False,
                    }
            else:
                return {
                    "status": "rejected",
                    "code": int_code,
                    "message": int_msg,
                    "entry": manifest,
                    "restored_anything": False,
                }

        # Validate & re-authorize destination path (H4 + H5 + H3)
        raw_dst = str(manifest.get("original_path", "") or "")
        dst, dst_err = try_normalize(raw_dst)
        if dst is None:
            return {
                "status": "rejected",
                "code": "BAD_ORIGINAL_PATH",
                "message": f"原路径无法规范化，拒绝还原：{dst_err}",
                "entry": manifest,
                "restored_anything": False,
            }
        if is_reparse_point(dst) or traverses_reparse(dst):
            return {
                "status": "rejected",
                "code": "REPARSE",
                "message": "原恢复路径或其祖先目录是重解析点（Junction/Symlink），拒绝还原。",
                "entry": manifest,
                "restored_anything": False,
            }

        is_dir = str(manifest.get("kind", "file") or "file") == "dir"
        try:
            self._guard_path_policy(dst, is_dir=is_dir)
        except UserStashError as exc:
            return {
                "status": "rejected",
                "code": exc.code,
                "message": f"恢复目标路径未通过安全保护校验：{exc.message}",
                "entry": manifest,
                "restored_anything": False,
            }

        ext_dst = _extended(dst) if os.name == "nt" else dst
        if os.path.lexists(ext_dst):
            return {
                "status": "rejected",
                "code": "TARGET_EXISTS",
                "message": f"原位置已存在同名文件或文件夹（{dst}），为防覆盖已拒绝还原。",
                "entry": manifest,
                "restored_anything": False,
            }

        parent = Path(dst).parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {
                "status": "failed",
                "code": "RESTORE_FAILED",
                "message": f"无法创建原路径父目录：{exc}",
                "entry": manifest,
                "restored_anything": False,
            }
        # Re-check reparse points on parent right before move (H4 TOCTOU defense)
        if is_reparse_point(str(parent)) or traverses_reparse(dst):
            return {
                "status": "rejected",
                "code": "REPARSE",
                "message": "恢复前复检发现目标父目录经过重解析点，拒绝还原。",
                "entry": manifest,
                "restored_anything": False,
            }

        # Atomic non-overwriting move (H1)
        try:
            _move_no_replace(src, dst)
        except OSError as exc:
            if _is_already_exists_oserror(exc):
                return {
                    "status": "rejected",
                    "code": "TARGET_EXISTS",
                    "message": f"原位置在还原瞬间出现同名对象（{dst}），已由操作系统原子拦截，未覆盖新文件。",
                    "entry": manifest,
                    "restored_anything": False,
                }
            return {
                "status": "failed",
                "code": "RESTORE_FAILED",
                "message": f"还原失败：{exc}",
                "entry": manifest,
                "restored_anything": False,
            }

        # Post-move integrity verification for hashed entries (M3)
        if entry_has_integrity_hash(manifest):
            ok_post, post_code, post_msg = self.verify_entry_integrity(manifest, dst)
            if not ok_post:
                manifest["status"] = "needs_review"
                manifest["error"] = f"RESTORE_VERIFY_FAILED: {post_code}: {post_msg}"
                manifest["updated_at"] = _now_iso()
                try:
                    self._write_manifest(entry_dir, manifest)
                except UserStashError:
                    pass
                return {
                    "status": "needs_review",
                    "code": "RESTORE_VERIFY_FAILED",
                    "message": f"文件已移动回原位，但恢复后 SHA-256 校验异常：{post_msg}",
                    "entry": manifest,
                    "restored_anything": True,
                }

        now = _now_iso()
        manifest["status"] = "restored"
        manifest["restored_at"] = now
        manifest["updated_at"] = now
        manifest["error"] = ""
        try:
            self._write_manifest(entry_dir, manifest)
        except UserStashError as exc:
            # Never silently swallow finalize errors (M1)
            return {
                "status": "needs_review",
                "code": "MANIFEST_FINALIZE_FAILED",
                "message": f"文件已原样还原到原位置，但更新暂存清单失败（需核对）：{exc.message}",
                "entry": manifest,
                "restored_anything": True,
            }
        return {
            "status": "restored",
            "code": "OK",
            "message": f"已原样还原「{manifest.get('file_name', '')}」到原位置。",
            "entry": manifest,
            "restored_anything": True,
        }

r"""User-chosen file & directory staging box (same-volume atomic move & restore).

Lets the user move non-system folders or large files they explicitly chose from
the Space Lens into a recoverable staging area (1/3/7-day retention) and restore
them intact with one click, while enforcing strict hard-protection invariants:
  - System RED rules are always rejected.
  - Structural containers (C:\, C:\Users, USERPROFILE, AppData, Local/Roaming)
    are always rejected.
  - CleanTool's own app directory and quarantine roots are always rejected.
  - Reparse points / junctions / symlinks and cross-volume paths are rejected.

This module contains zero deletion primitives; permanent deletion of staged
entries is delegated exclusively to ``cleantool.purge``.
"""

from __future__ import annotations

import json
import os
import stat
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .logs import default_data_dir
from .models import Tier
from .ownership import _protected_container_paths, describe_space_item
from .paths import (
    classify as classify_path,
    is_reparse_point,
    is_under,
    normalize_path,
    normcase,
    traverses_reparse,
    try_normalize,
)
from .resources import app_root
from .settings import DEFAULT_RETENTION_DAYS, MAX_RETENTION_DAYS

USER_STASH_SCHEMA = "cleantool.user_stash.v1"
USER_STASH_STATUSES = ("quarantined", "restored", "purged")


class UserStashError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def default_user_stash_root() -> str:
    return str(default_data_dir() / "quarantine-user")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _measure_size(path: str, *, max_entries: int = 200_000) -> int:
    try:
        st = os.lstat(path)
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
            with os.scandir(current) as it:
                for entry in it:
                    seen += 1
                    if seen > max_entries:
                        break
                    try:
                        if entry.is_symlink():
                            continue
                        est = entry.stat(follow_symlinks=False)
                        if is_reparse_point(entry.path):
                            continue
                        if stat.S_ISDIR(est.st_mode):
                            stack.append(entry.path)
                        elif stat.S_ISREG(est.st_mode):
                            total += max(0, int(est.st_size))
                    except OSError:
                        continue
        except OSError:
            continue
    return total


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

    def _guard_source(self, raw_path: str) -> tuple[str, bool]:
        target, err = try_normalize(raw_path)
        if target is None:
            raise UserStashError("BAD_PATH", f"路径无法规范化：{err}")
        if not os.path.lexists(target):
            raise UserStashError("NOT_FOUND", "目标文件或文件夹不存在。")
        if is_reparse_point(target) or traverses_reparse(target):
            raise UserStashError("REPARSE", "目标或其父目录是符号链接/重解析点，出于安全拒绝移动。")

        norm_key = normcase(target)
        # 1. Structural containers
        if norm_key in _protected_container_paths() or (len(Path(target).parts) <= 1):
            raise UserStashError("PROTECTED_CONTAINER", "系统或用户总容器目录受保护，禁止整目录移动或删除。")

        # 2. CleanTool self & quarantine roots (both inside or ancestor containing them)
        for prot in self._all_protected_roots():
            if is_under(target, prot) or is_under(prot, target):
                raise UserStashError("PROTECTED_SELF", "该路径属于或包含本工具运行目录/暂存区，已锁定保护。")

        # 3. Hard RED rule protection
        snapshot = self._rules.snapshot()
        verdict = classify_path(target, snapshot.rules, verify_reparse=True)
        if verdict.tier == Tier.RED:
            raise UserStashError(
                "PROTECTED_SYSTEM",
                f"系统核心保护路径（{verdict.rule_title or verdict.rule_id}），绝对禁止移动或删除。",
            )

        try:
            st = os.lstat(target)
        except OSError as exc:
            raise UserStashError("STAT_FAILED", f"无法读取目标属性：{exc}") from exc
        if stat.S_ISDIR(st.st_mode):
            return target, True
        if stat.S_ISREG(st.st_mode):
            return target, False
        raise UserStashError("UNSUPPORTED_TYPE", "仅支持普通文件或普通文件夹。")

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
                if entry.get("status") == "quarantined":
                    total += max(0, int(entry.get("size", 0) or 0))
            return total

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

    def list_entries(self, status: Optional[str] = None) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for _dir, entry in self._iter_entries():
                if status is not None and entry.get("status") != status:
                    continue
                out.append(dict(entry))
            return out

    def stash_path(self, raw_path: str, *, known_size: Optional[int] = None) -> dict[str, Any]:
        """Atomically move a user-selected file or folder into the staging box."""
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

            os.makedirs(self._root, exist_ok=True)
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
                src_st = os.lstat(target)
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

            size = int(known_size) if known_size is not None and known_size >= 0 else _measure_size(target)
            snapshot = self._rules.snapshot()
            verdict = classify_path(target, snapshot.rules, verify_reparse=False)
            info = describe_space_item(target, is_dir=is_dir, size=size, tier=verdict.tier.value)

            entry_id = "usr-" + uuid.uuid4().hex[:16]
            entry_dir = self._entry_dir(entry_id)
            payload_name = "payload"
            dst = str(entry_dir / payload_name)
            now = _now_iso()
            manifest: dict[str, Any] = {
                "schema": USER_STASH_SCHEMA,
                "entry_id": entry_id,
                "kind": "dir" if is_dir else "file",
                "original_path": target,
                "file_name": Path(target).name or target,
                "stash_path": dst,
                "size": size,
                "owner": info["owner"],
                "what": info["what"],
                "impact": info["impact"],
                "status": "quarantined",
                "moved_at": now,
                "updated_at": now,
                "restored_at": "",
                "purged_at": "",
                "error": "",
            }

            try:
                entry_dir.mkdir(parents=True, exist_ok=False)
                os.replace(target, dst)
            except OSError as exc:
                try:
                    if entry_dir.is_dir():
                        os.rmdir(entry_dir)
                except OSError:
                    pass
                return {
                    "status": "failed",
                    "code": "MOVE_FAILED",
                    "message": f"无法移入暂存箱（文件或文件夹可能正在被程序占用）：{exc}",
                    "path": target,
                    "entry": None,
                    "deleted_anything": False,
                }

            try:
                self._write_manifest(entry_dir, manifest)
            except UserStashError as exc:
                # Best-effort roll back if manifest write failed
                try:
                    os.replace(dst, target)
                except OSError:
                    pass
                return {
                    "status": "failed",
                    "code": exc.code,
                    "message": exc.message,
                    "path": target,
                    "entry": None,
                    "deleted_anything": False,
                }

            return {
                "status": "quarantined",
                "code": "OK",
                "message": f"已将「{manifest['file_name']}」放入暂存箱（可还原）。",
                "path": target,
                "entry": manifest,
                "deleted_anything": False,
            }

    def restore(self, entry_id: str) -> dict[str, Any]:
        """Atomically restore a staged file or directory back to its original path."""
        with self._lock:
            try:
                entry_dir, manifest = self.find_entry(entry_id)
            except UserStashError as exc:
                return {"status": "rejected", "code": exc.code, "message": exc.message, "entry": None}

            if manifest.get("status") != "quarantined":
                return {
                    "status": "rejected",
                    "code": "NOT_QUARANTINED",
                    "message": "该条目已不在暂存状态，无法还原。",
                    "entry": manifest,
                }
            src = str(manifest.get("stash_path", "") or "")
            dst = str(manifest.get("original_path", "") or "")
            if not is_under(src, str(entry_dir)) or not os.path.lexists(src):
                return {
                    "status": "failed",
                    "code": "STASH_MISSING",
                    "message": "暂存箱中的备份本体丢失，无法还原。",
                    "entry": manifest,
                }
            if is_reparse_point(src) or traverses_reparse(src):
                return {
                    "status": "rejected",
                    "code": "REPARSE",
                    "message": "暂存路径存在重解析点，拒绝还原。",
                    "entry": manifest,
                }
            if os.path.lexists(dst):
                return {
                    "status": "rejected",
                    "code": "TARGET_EXISTS",
                    "message": f"原位置已存在同名文件或文件夹（{dst}），为防覆盖已拒绝还原。",
                    "entry": manifest,
                }
            parent = Path(dst).parent
            try:
                parent.mkdir(parents=True, exist_ok=True)
                os.replace(src, dst)
            except OSError as exc:
                return {
                    "status": "failed",
                    "code": "RESTORE_FAILED",
                    "message": f"还原失败：{exc}",
                    "entry": manifest,
                }

            now = _now_iso()
            manifest["status"] = "restored"
            manifest["restored_at"] = now
            manifest["updated_at"] = now
            manifest["error"] = ""
            try:
                self._write_manifest(entry_dir, manifest)
            except UserStashError:
                pass
            return {
                "status": "restored",
                "code": "OK",
                "message": f"已原样还原「{manifest.get('file_name', '')}」到原位置。",
                "entry": manifest,
            }

"""P1.4b explicit purge of already-quarantined files.

This is the only module allowed to contain a deletion primitive.  The public
API deliberately takes an entry id and never a filesystem path: the target is
always read from a manifest that has already passed validation, so an
arbitrary path (an orphan, a .tmp-* file, or a user-supplied path) cannot reach
the deletion call.

Purge is opt-in (dry-run by default), one entry at a time, and gated by the
retention policy.  Retention is a policy/display value, never an automatic
clock: nothing here runs on a timer.
"""

from __future__ import annotations

import os
import stat
import threading
from typing import Optional

from .paths import (
    is_reparse_point,
    is_under,
    normalize_path,
    normcase,
    traverses_reparse,
    try_normalize,
)
from .quarantine import (
    QuarantineError,
    QuarantineService,
    audit_fields,
    verify_entry_file,
)
from .models import QUARANTINE_SCHEMA_V11, QUARANTINE_SCHEMA_V12


def _same_path(a: str, b: str) -> bool:
    return normcase(normalize_path(a)) == normcase(normalize_path(b))


def _extended(path: str) -> str:
    if os.name != "nt":
        return path
    if path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _remove_regular_file(target: str) -> None:
    """Single deletion call site owned exclusively by cleantool.purge."""
    os.remove(_extended(target))


def _safe_collect_tree_for_purge(target: str) -> tuple[list[str], list[str]]:
    """Collect regular files and subdirectories under ``target`` without ever
    entering a symlink, NTFS Junction, or any other reparse point.

    Fails closed (raises UserStashError) before any deletion occurs if any
    nested reparse point or unsupported filesystem object is encountered.
    """
    from .user_stash import MAX_TREE_HASH_FILES, UserStashError

    files: list[str] = []
    dirs_preorder: list[str] = [target]
    stack: list[str] = [target]
    seen = 0
    while stack:
        current = stack.pop()
        if is_reparse_point(current) or traverses_reparse(current):
            raise UserStashError(
                "REPARSE_DESCENDANT",
                f"暂存目录路径包含重解析点（{current}），严禁穿透删除。",
            )
        try:
            with os.scandir(_extended(current)) as it:
                for entry in it:
                    seen += 1
                    if seen > MAX_TREE_HASH_FILES:
                        raise UserStashError(
                            "TOO_MANY_FILES",
                            f"暂存目录条目数超过安全上限（{MAX_TREE_HASH_FILES}），拒绝递归删除。",
                        )
                    child = os.path.join(current, entry.name)
                    if not is_under(child, target):
                        raise UserStashError("BAD_STASH_PATH", f"子项逃逸暂存根目录：{child}")
                    if entry.is_symlink() or is_reparse_point(child):
                        raise UserStashError(
                            "REPARSE_DESCENDANT",
                            f"暂存目录内包含符号链接/NTFS 联接点（{child}），拒绝递归删除以防误删外部文件。",
                        )
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        raise UserStashError("STAT_FAILED", f"无法读取子项属性（{child}）：{exc}") from exc
                    if stat.S_ISDIR(est.st_mode):
                        dirs_preorder.append(child)
                        stack.append(child)
                    elif stat.S_ISREG(est.st_mode):
                        files.append(child)
                    else:
                        raise UserStashError("UNSUPPORTED_TYPE", f"暂存目录含不支持对象：{child}")
        except UserStashError:
            raise
        except OSError as exc:
            raise UserStashError("SCAN_FAILED", f"无法读取暂存目录内容（{current}）：{exc}") from exc
    dirs_bottom_up = list(reversed(dirs_preorder))
    return files, dirs_bottom_up


class PurgeService:
    """Explicit, entry-id-only release of quarantined bytes."""

    def __init__(self, quarantine: QuarantineService) -> None:
        self._quarantine = quarantine
        self._root = quarantine.root
        # Share the quarantine lock so purge cannot race restore/reconcile on
        # the same manifest or quarantined file.
        self._lock = quarantine._lock

    @property
    def root(self) -> str:
        return self._root

    @property
    def retention_days(self) -> int:
        return self._quarantine.retention_days

    def _result(
        self,
        status: str,
        *,
        code: str = "",
        message: str = "",
        dry_run: bool = False,
        batch_id: str = "",
        entry: Optional[dict] = None,
        target_path: str = "",
        bytes_to_release: int = 0,
        bytes_released: int = 0,
        deleted_anything: bool = False,
    ) -> dict:
        projected = entry if isinstance(entry, dict) else {}
        return {
            "schema": "cleantool.purge.result.v1",
            "status": status,
            "code": code,
            "message": message,
            "root": self._root,
            "dry_run": bool(dry_run),
            "batch_id": batch_id,
            "entry": entry,
            "target_path": target_path,
            "bytes_to_release": int(bytes_to_release),
            "bytes_released": int(bytes_released),
            "deleted_anything": bool(deleted_anything),
            "rules_version": str(projected.get("rules_version", "") or ""),
            "rules_hash": str(projected.get("rules_hash", "") or ""),
            "rules_known": bool(projected.get("rules_known", False)),
        }

    def _reject(
        self,
        exc: QuarantineError,
        *,
        dry_run: bool,
        entry: Optional[dict] = None,
    ) -> dict:
        return self._result(
            "rejected",
            code=exc.code,
            message=exc.message,
            dry_run=dry_run,
            entry=entry,
        )

    def _assert_purge_target(
        self,
        batch_dir,
        entry: dict,
        *,
        verify_content: bool,
    ) -> str:
        """Hard guard: must be called before any deletion, and again just before it.

        It is independent of the caller's business decisions: status, path
        containment, direct-parent relation, file type, reparse state and the
        original-path absence are all re-proved here.
        """
        batch_text = str(batch_dir)
        if not is_under(batch_text, self._root) or _same_path(batch_text, self._root):
            raise QuarantineError("BAD_BATCH_PATH", "批次目录不在隔离区内部。")
        if not _same_path(os.path.dirname(batch_text), self._root):
            raise QuarantineError("BAD_BATCH_PATH", "批次目录不是隔离区的直接子目录。")
        if str(entry.get("status", "")) != "quarantined":
            raise QuarantineError(
                "NOT_QUARANTINED",
                f"状态 {entry.get('status', '')!r} 不是 quarantined，拒绝永久释放。",
            )
        expected_tier = str(getattr(self._quarantine, "tier", "") or "")
        if expected_tier and str(entry.get("tier", "")) != expected_tier:
            raise QuarantineError(
                "TIER_MISMATCH",
                f"entry tier 与当前隔离区策略不一致（{entry.get('tier', '')!r}）。",
            )
        policy_id = str(getattr(self._quarantine, "policy_id", "") or "")
        if policy_id and str(entry.get("policy_id", "")) != policy_id:
            raise QuarantineError(
                "POLICY_MISMATCH",
                "entry policy_id 与当前黄色策略不一致，拒绝永久释放。",
            )
        raw = str(entry.get("quarantine_path", ""))
        target, err = try_normalize(raw)
        if target is None:
            raise QuarantineError("BAD_QUARANTINE_PATH", f"隔离路径无法规范化：{err}")
        if not is_under(target, batch_text):
            raise QuarantineError("BAD_QUARANTINE_PATH", "隔离路径不在批次目录内。")
        if not _same_path(os.path.dirname(target), batch_text):
            raise QuarantineError("BAD_QUARANTINE_PATH", "隔离路径不是批次目录的直接子项。")
        if not os.path.lexists(target):
            raise QuarantineError("QUARANTINE_FILE_MISSING", "隔离文件不存在。")
        if is_reparse_point(target) or traverses_reparse(target):
            raise QuarantineError("REPARSE", "隔离路径或其祖先目录是重解析点，拒绝永久释放。")
        try:
            mode = os.lstat(target).st_mode
        except OSError as exc:
            raise QuarantineError("STAT_FAILED", f"无法读取隔离文件属性：{exc}") from exc
        if not stat.S_ISREG(mode):
            raise QuarantineError("NOT_FILE", "隔离路径不是普通文件，拒绝永久释放。")
        original = str(entry.get("original_path", ""))
        original_reappeared = bool(original and os.path.lexists(original))
        # Yellow app caches are expected to be regenerated by the application.
        # Keeping the old quarantine copy forever would leak disk space, and
        # deleting that copy cannot touch the newly regenerated cache file.
        # Green entries keep the conservative "original reappeared" block.
        if original_reappeared and str(entry.get("tier", "")) != "yellow":
            raise QuarantineError(
                "ORIGINAL_REAPPEARED",
                "原路径重新出现同名对象，需人工复核后再处理。",
            )
        if verify_content:
            ok, code, message = verify_entry_file(entry, target)
            if not ok:
                raise QuarantineError(code, message)
        return target

    def purge_entry(self, entry_id: str, *, apply: bool = False) -> dict:
        """Purge one quarantined entry by id.

        There is intentionally no path parameter.  Dry-run is the default; the
        first call never deletes.  Retention must be due, and all evidence is
        re-checked immediately before the single os.remove call.
        """
        return self._purge_entry_impl(entry_id, apply=apply, ignore_retention=False)

    def purge_entry_confirmed(self, entry_id: str, *, apply: bool = False) -> dict:
        """Purge one quarantined entry after explicit user risk confirmation.

        Skips the retention wait so the user can permanently delete a stashed
        file immediately when they choose to, while preserving every path,
        manifest, hash, reparse, and tier guard before the single os.remove.
        """
        return self._purge_entry_impl(entry_id, apply=apply, ignore_retention=True)

    def _purge_entry_impl(
        self, entry_id: str, *, apply: bool = False, ignore_retention: bool = False
    ) -> dict:
        with self._lock:
            try:
                batch_dir, manifest, entry = self._quarantine._find_entry(entry_id)
            except QuarantineError as exc:
                return self._reject(exc, dry_run=not apply)
            audit = audit_fields(manifest)
            try:
                self._assert_purge_target(batch_dir, entry, verify_content=False)
            except QuarantineError as exc:
                return self._reject(
                    exc,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            if not ignore_retention and not self._quarantine.is_purge_due(entry):
                return self._result(
                    "rejected",
                    code="RETENTION_NOT_DUE",
                    message=(
                        "保留期未到或移动时间未知，拒绝永久释放；"
                        "保留期届满后仍需显式执行 purge。"
                    ),
                    dry_run=not apply,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            try:
                target = self._assert_purge_target(batch_dir, entry, verify_content=True)
            except QuarantineError as exc:
                return self._reject(
                    exc,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            size = int(entry.get("size", 0))
            original = str(entry.get("original_path", ""))
            yellow_regenerated = bool(
                original
                and os.path.lexists(original)
                and str(entry.get("tier", "")) == "yellow"
            )
            if not apply:
                return self._result(
                    "purge_planned",
                    code="OK",
                    message=(
                        f"将永久删除 1 个文件（{size} 字节），不可恢复；"
                        "加 --apply 才会执行。"
                        + (
                            " 原路径已重新生成；只释放隔离副本，不影响新缓存。"
                            if yellow_regenerated
                            else ""
                        )
                    ),
                    dry_run=True,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                    target_path=target,
                    bytes_to_release=size,
                )

            # Re-prove every guard immediately before the only deletion call.
            try:
                target = self._assert_purge_target(batch_dir, entry, verify_content=True)
            except QuarantineError as exc:
                return self._reject(
                    exc,
                    dry_run=False,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            try:
                _remove_regular_file(target)
            except OSError as exc:
                entry["error"] = f"PURGE_DELETE_FAILED: {exc}"
                entry["updated_at"] = _now_iso()
                manifest["updated_at"] = entry["updated_at"]
                try:
                    self._quarantine._write_manifest(batch_dir, manifest)
                except QuarantineError:
                    pass
                return self._result(
                    "failed",
                    code="PURGE_DELETE_FAILED",
                    message=f"永久释放失败，隔离文件仍在：{exc}",
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                    target_path=target,
                )
            if os.path.lexists(target):
                return self._result(
                    "needs_review",
                    code="PURGE_VERIFY_FAILED",
                    message="删除调用返回后隔离文件仍存在，需人工复核。",
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                    target_path=target,
                )

            now = _now_iso()
            entry["status"] = "purged"
            entry["purged_at"] = now
            entry["error"] = ""
            entry["updated_at"] = now
            manifest["updated_at"] = now
            manifest["deleted_anything"] = True
            if manifest.get("schema") not in (
                QUARANTINE_SCHEMA_V11,
                QUARANTINE_SCHEMA_V12,
            ):
                # Upgrade an old v1 batch without inventing rules metadata.
                manifest["schema"] = QUARANTINE_SCHEMA_V11
                manifest.setdefault("rules_version", "")
                manifest.setdefault("rules_hash", "")
                manifest.setdefault("tool_version", "")
            try:
                self._quarantine._write_manifest(batch_dir, manifest)
            except QuarantineError as exc:
                return self._result(
                    "needs_review",
                    code="MANIFEST_FINALIZE_FAILED",
                    message=(
                        f"文件已永久删除（{size} 字节），但清单未能标记 purged：{exc.message}"
                    ),
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                    target_path=target,
                    bytes_released=size,
                    deleted_anything=True,
                )
            return self._result(
                "purged",
                code="OK",
                message=(
                    f"已永久删除 1 个文件（{size} 字节），不可恢复。"
                    + (
                        "原路径已重新生成，新缓存未受影响。"
                        if yellow_regenerated
                        else ""
                    )
                ),
                batch_id=str(entry.get("batch_id", "")),
                entry={**entry, **audit, "deletable": False, "auto_select": False},
                target_path=target,
                bytes_released=size,
                deleted_anything=True,
            )


def _now_iso() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


def purge_user_stash_entry(
    user_stash,
    entry_id: str,
    *,
    apply: bool = False,
    ignore_retention: bool = False,
    allow_unverified_legacy: bool = False,
) -> dict:
    """Explicitly purge one user-staged file or folder (single deletion owner).

    Fail-closed by default: dry-run (apply=False), retention-gated
    (ignore_retention=False), SHA-256 verified, and strictly refuses any
    directory containing nested symlinks or NTFS Junctions before removing
    a single byte.
    """
    from .user_stash import UserStashError

    clean_id = str(entry_id or "").strip()
    if not clean_id or not all(ch.isalnum() or ch in "-_" for ch in clean_id):
        return {
            "status": "rejected",
            "code": "BAD_ENTRY_ID",
            "message": "entry_id 不合法。",
            "bytes_released": 0,
            "deleted_anything": False,
            "entry": None,
        }
    with user_stash._lock:
        if not os.path.isdir(user_stash.root):
            return {
                "status": "rejected",
                "code": "ENTRY_NOT_FOUND",
                "message": "用户暂存箱中找不到该条目。",
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": None,
            }
        try:
            with user_stash._process_lock():
                return _purge_user_stash_entry_locked(
                    user_stash,
                    entry_id,
                    apply=apply,
                    ignore_retention=ignore_retention,
                    allow_unverified_legacy=allow_unverified_legacy,
                )
        except UserStashError as exc:
            return {
                "status": "rejected",
                "code": exc.code,
                "message": exc.message,
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": None,
            }


def _purge_user_stash_entry_locked(
    user_stash,
    entry_id: str,
    *,
    apply: bool,
    ignore_retention: bool,
    allow_unverified_legacy: bool,
) -> dict:
    from .user_stash import UserStashError

    if True:
        try:
            entry_dir, manifest = user_stash.find_entry(entry_id)
        except UserStashError as exc:
            return {
                "status": "rejected",
                "code": exc.code,
                "message": exc.message,
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": None,
            }
        if manifest.get("status") != "quarantined":
            return {
                "status": "rejected",
                "code": "NOT_QUARANTINED",
                "message": f"该条目当前状态为 {manifest.get('status')}，不是 quarantined，拒绝永久删除。",
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": manifest,
            }
        if not ignore_retention and not user_stash.is_purge_due(manifest):
            return {
                "status": "rejected",
                "code": "RETENTION_NOT_DUE",
                "message": "保留期未到或移动时间未知，拒绝永久删除。",
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": manifest,
            }
        raw_target = str(manifest.get("stash_path", "") or "")
        target, err = try_normalize(raw_target)
        entry_dir_text = str(entry_dir)
        if target is None or not is_under(target, entry_dir_text) or not _same_path(os.path.dirname(target), entry_dir_text):
            return {
                "status": "rejected",
                "code": "BAD_STASH_PATH",
                "message": f"暂存路径校验失败：{err or '不在条目目录内'}",
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": manifest,
            }
        ext_target = _extended(target)
        if not os.path.lexists(ext_target):
            return {
                "status": "rejected",
                "code": "STASH_MISSING",
                "message": "暂存文件本体已不存在。",
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": manifest,
            }
        if is_reparse_point(target) or traverses_reparse(target):
            return {
                "status": "rejected",
                "code": "REPARSE",
                "message": "暂存路径存在重解析点，拒绝永久删除。",
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": manifest,
            }

        # Verify integrity and reject nested NTFS Junctions/symlinks BEFORE deletion (H0 + M3)
        ok_int, int_code, int_msg = user_stash.verify_entry_integrity(manifest, target)
        if not ok_int:
            if int_code == "LEGACY_UNVERIFIED":
                if not allow_unverified_legacy:
                    return {
                        "status": "rejected",
                        "code": "LEGACY_UNVERIFIED_REVIEW_REQUIRED",
                        "message": int_msg,
                        "bytes_released": 0,
                        "deleted_anything": False,
                        "entry": manifest,
                    }
            else:
                return {
                    "status": "rejected",
                    "code": int_code,
                    "message": int_msg,
                    "bytes_released": 0,
                    "deleted_anything": False,
                    "entry": manifest,
                }

        size = max(0, int(manifest.get("size", 0) or 0))
        if not apply:
            return {
                "status": "purge_planned",
                "code": "OK",
                "message": f"将永久删除「{manifest.get('file_name', '')}」（{size} 字节），不可恢复。",
                "bytes_to_release": size,
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": manifest,
            }

        deleted_any = False
        try:
            st = os.lstat(ext_target)
            if stat.S_ISDIR(st.st_mode):
                # Phase 1: pre-flight collect all regular files & dirs without descending any reparse point
                files_to_remove, dirs_bottom_up = _safe_collect_tree_for_purge(target)
                # Phase 2: remove regular files, then empty subdirs bottom-up
                for fpath in files_to_remove:
                    if not is_under(fpath, target) or is_reparse_point(fpath):
                        raise UserStashError("REPARSE_DESCENDANT", f"删除前复检发现非法/重解析路径：{fpath}")
                    try:
                        os.chmod(_extended(fpath), 0o666)
                    except OSError:
                        pass
                    _remove_regular_file(fpath)
                    deleted_any = True
                for dpath in dirs_bottom_up:
                    if not is_under(dpath, target) or is_reparse_point(dpath):
                        raise UserStashError("REPARSE_DESCENDANT", f"删除前复检发现非法/重解析目录：{dpath}")
                    os.rmdir(_extended(dpath))
                    deleted_any = True
            elif stat.S_ISREG(st.st_mode):
                try:
                    os.chmod(ext_target, 0o666)
                except OSError:
                    pass
                _remove_regular_file(target)
                deleted_any = True
            else:
                return {
                    "status": "rejected",
                    "code": "UNSUPPORTED_TYPE",
                    "message": "暂存对象不是普通文件或普通目录，拒绝删除。",
                    "bytes_released": 0,
                    "deleted_anything": False,
                    "entry": manifest,
                }
        except UserStashError as exc:
            if deleted_any:
                manifest["status"] = "needs_review"
                manifest["error"] = f"PARTIAL_PURGE_FAILED: {exc.code}: {exc.message}"
                manifest["updated_at"] = _now_iso()
                try:
                    user_stash._write_manifest(entry_dir, manifest)
                except UserStashError:
                    pass
                return {
                    "status": "needs_review",
                    "code": "PARTIAL_PURGE_FAILED",
                    "message": f"永久删除中途因安全复检中止（已有部分内容被删除，已标记需人工核对）：{exc.message}",
                    "bytes_released": 0,
                    "deleted_anything": True,
                    "entry": manifest,
                }
            return {
                "status": "rejected",
                "code": exc.code,
                "message": exc.message,
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": manifest,
            }
        except OSError as exc:
            now_err = _now_iso()
            if deleted_any:
                # Partial directory deletion occurred: transition to needs_review (M2)
                manifest["status"] = "needs_review"
                manifest["error"] = f"PARTIAL_PURGE_FAILED: {exc}"
                manifest["updated_at"] = now_err
                try:
                    user_stash._write_manifest(entry_dir, manifest)
                except UserStashError:
                    pass
                return {
                    "status": "needs_review",
                    "code": "PARTIAL_PURGE_FAILED",
                    "message": f"目录永久删除中途失败（部分文件已删除，条目已标记为需人工核对）：{exc}",
                    "bytes_released": 0,
                    "deleted_anything": True,
                    "entry": manifest,
                }
            manifest["error"] = f"PURGE_DELETE_FAILED: {exc}"
            manifest["updated_at"] = now_err
            try:
                user_stash._write_manifest(entry_dir, manifest)
            except UserStashError:
                pass
            return {
                "status": "failed",
                "code": "PURGE_DELETE_FAILED",
                "message": f"永久删除未能完成（文件或目录可能被占用，未删除任何内容）：{exc}",
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": manifest,
            }

        now = _now_iso()
        manifest["status"] = "purged"
        manifest["purged_at"] = now
        manifest["updated_at"] = now
        manifest["error"] = ""
        try:
            user_stash._write_manifest(entry_dir, manifest)
        except UserStashError as exc:
            # Never silently swallow manifest finalize failures (M1)
            return {
                "status": "needs_review",
                "code": "MANIFEST_FINALIZE_FAILED",
                "message": f"文件已永久删除（释放 {size} 字节），但更新暂存清单失败（需核对）：{exc.message}",
                "bytes_released": size,
                "deleted_anything": True,
                "entry": manifest,
            }
        return {
            "status": "purged",
            "code": "OK",
            "message": f"已永久删除「{manifest.get('file_name', '')}」（释放 {size} 字节，不可恢复）。",
            "bytes_released": size,
            "deleted_anything": True,
            "entry": manifest,
        }

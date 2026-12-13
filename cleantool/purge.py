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


def _remove_regular_file(target: str) -> None:
    """Single deletion call site owned exclusively by cleantool.purge."""
    os.remove(target)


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
    ignore_retention: bool = True,
) -> dict:
    """Explicitly purge one user-staged file or folder (single deletion owner).

    Walks staged directories with ``followlinks=False`` and removes regular
    files solely through ``_remove_regular_file`` plus ``os.rmdir`` on empty
    subdirectories, never descending into symlinks or junctions.
    """
    from .user_stash import UserStashError

    with user_stash._lock:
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
                "message": "该条目已不在暂存状态，无需删除。",
                "bytes_released": 0,
                "deleted_anything": False,
                "entry": manifest,
            }
        if not ignore_retention and not user_stash.is_purge_due(manifest):
            return {
                "status": "rejected",
                "code": "RETENTION_NOT_DUE",
                "message": "保留期未到。",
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
        if not os.path.lexists(target):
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
            st = os.lstat(target)
            if stat.S_ISDIR(st.st_mode):
                for cur_root, dirs, files in os.walk(target, topdown=False, followlinks=False):
                    # Unlink/remove symlinked subdirs without descending into them
                    for dname in dirs:
                        dpath = os.path.join(cur_root, dname)
                        if not is_under(dpath, target):
                            continue
                        if is_reparse_point(dpath) or os.path.islink(dpath):
                            try:
                                os.rmdir(dpath)
                                deleted_any = True
                            except OSError:
                                _remove_regular_file(dpath)
                                deleted_any = True
                    for fname in files:
                        fpath = os.path.join(cur_root, fname)
                        if not is_under(fpath, target):
                            continue
                        try:
                            os.chmod(fpath, 0o666)
                        except OSError:
                            pass
                        _remove_regular_file(fpath)
                        deleted_any = True
                    if is_under(cur_root, target):
                        os.rmdir(cur_root)
                        deleted_any = True
            else:
                try:
                    os.chmod(target, 0o666)
                except OSError:
                    pass
                _remove_regular_file(target)
                deleted_any = True
        except OSError as exc:
            manifest["error"] = f"PURGE_DELETE_FAILED: {exc}"
            manifest["updated_at"] = _now_iso()
            try:
                user_stash._write_manifest(entry_dir, manifest)
            except UserStashError:
                pass
            return {
                "status": "failed",
                "code": "PURGE_DELETE_FAILED",
                "message": f"永久删除未能完成（部分文件可能被占用）：{exc}",
                "bytes_released": 0,
                "deleted_anything": deleted_any,
                "entry": manifest,
            }

        now = _now_iso()
        manifest["status"] = "purged"
        manifest["purged_at"] = now
        manifest["updated_at"] = now
        manifest["error"] = ""
        try:
            user_stash._write_manifest(entry_dir, manifest)
        except UserStashError:
            pass
        return {
            "status": "purged",
            "code": "OK",
            "message": f"已永久删除「{manifest.get('file_name', '')}」（释放 {size} 字节，不可恢复）。",
            "bytes_released": size,
            "deleted_anything": True,
            "entry": manifest,
        }

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import stat
import threading
import time
import uuid
from ctypes import wintypes
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .models import (
    QUARANTINE_SCHEMA,
    QUARANTINE_SCHEMA_V11,
    QUARANTINE_SCHEMA_V12,
    QUARANTINE_SCHEMAS,
    QUARANTINE_STATUSES,
    QuarantineEntry,
    Rule,
    Tier,
)
from .paths import (
    classify,
    is_reparse_point,
    is_under,
    normalize_path,
    normcase,
    scan_root_for,
    traverses_reparse,
    try_normalize,
)
from .version import TOOL_VERSION

_LOG_PREFIX = "quarantine"
_MOVEFILE_REPLACE_EXISTING = 0x1
_MOVEFILE_COPY_ALLOWED = 0x2
_MAX_NAME = 120
_INVALID_NAME = set('<>:"/\\|?*')
_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_MoveFileExW = _kernel32.MoveFileExW
_MoveFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
_MoveFileExW.restype = wintypes.BOOL


def default_quarantine_root() -> str:
    """Same-volume quarantine root, inside the current user's local profile."""
    base = os.environ.get("LOCALAPPDATA", "")
    if not base:
        profile = os.environ.get("USERPROFILE", "")
        if profile:
            base = os.path.join(profile, "AppData", "Local")
    if not base:
        base = os.getcwd()
    return os.path.join(os.path.abspath(base), "CleanTool", "quarantine")


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _extended(path: str) -> str:
    if path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _move_file_ex(source: str, destination: str) -> None:
    """Move one file on the same volume.  COPY_ALLOWED is deliberately off."""
    if not _MoveFileExW(_extended(source), _extended(destination), 0):
        err = ctypes.get_last_error()
        raise OSError(
            err,
            f"MoveFileExW failed (WinError {err}: {ctypes.FormatError(err)})",
            source,
        )


def _safe_name(name: str) -> str:
    cleaned = "".join("_" if (ch in _INVALID_NAME or ord(ch) < 32) else ch for ch in name)
    cleaned = cleaned.strip(" .")
    if not cleaned:
        cleaned = "file"
    if len(cleaned) > _MAX_NAME:
        cleaned = cleaned[:_MAX_NAME].rstrip(" .")
    if not cleaned:
        cleaned = "file"
    stem = cleaned.split(".")[0].upper()
    if stem in _RESERVED_NAMES:
        cleaned = "_" + cleaned
    return cleaned


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_regular_file(path: str) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if is_reparse_point(path):
        return False
    return stat.S_ISREG(st.st_mode)


def verify_entry_file(entry: dict, path: str) -> tuple[bool, str, str]:
    """Verify one quarantined file against its manifest record.

    This is shared by restore and purge so both operations refuse on the same
    missing-file / size / mtime / sha256 evidence.  It never writes or deletes.
    """
    if not _is_regular_file(path):
        return False, "QUARANTINE_FILE_MISSING", "隔离文件不存在或不是普通文件。"
    try:
        st = os.lstat(path)
    except OSError as exc:
        return False, "STAT_FAILED", f"无法读取隔离文件属性：{exc}"
    if int(st.st_size) != int(entry.get("size", -1)) or int(st.st_mtime_ns) != int(
        entry.get("mtime_ns", -1)
    ):
        return False, "SIZE_MTIME_MISMATCH", "隔离文件的大小/修改时间与清单不一致。"
    try:
        digest = _sha256_file(path)
    except OSError as exc:
        return False, "HASH_FAILED", f"无法读取隔离文件内容计算校验值：{exc}"
    if digest != str(entry.get("sha256", "")):
        return False, "HASH_MISMATCH", "隔离文件的 SHA-256 与清单不一致。"
    return True, "OK", ""


def _path_drive(path: str) -> str:
    return os.path.splitdrive(path)[0].lower()


def _hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(
        ch in "0123456789abcdef" for ch in value
    )


def _valid_rules_hash(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if value.startswith("sha256:"):
        value = value[len("sha256:") :]
    return _hex64(value)


def audit_fields(manifest: Optional[dict]) -> dict:
    """Project the batch-level rules audit fields without inventing metadata."""
    data = manifest if isinstance(manifest, dict) else {}
    version = str(data.get("rules_version", "") or "")
    digest = str(data.get("rules_hash", "") or "")
    return {
        "rules_version": version,
        "rules_hash": digest,
        "rules_known": bool(version and digest),
    }


class QuarantineError(RuntimeError):
    """A fail-closed quarantine refusal with a stable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


class QuarantineService:
    """Same-volume quarantine: move, verify, manifest, restore, reconcile.

    Permanent release lives in cleantool/purge.py and is never triggered from
    here, and no retention timer exists.  Every move first writes a pending
    manifest entry (intent), then calls MoveFileExW, then verifies the
    destination and updates the manifest.  A crash is surfaced as
    needs_review/aborted; it is never repaired by deleting bytes.
    """

    def __init__(
        self,
        rules: Any,
        root: Optional[str] = None,
        *,
        retention_days: int = 3,
        schema: str = QUARANTINE_SCHEMA_V11,
        tier: str = "green",
        policy_id: str = "",
        policy_version: str = "",
        allowlist_version: str = "",
        allowlist_hash: str = "",
        allowed_rule_ids: Optional[Iterable[str]] = None,
        quota_bytes: Optional[int] = None,
        encryptor: Optional[Callable[[str], tuple[bool, str]]] = None,
        decryptor: Optional[Callable[[str], tuple[bool, str]]] = None,
        extra_usage: Optional[Callable[[], int]] = None,
    ) -> None:
        self._rules = rules
        self._root = normalize_path(root or default_quarantine_root())
        self._retention_days = max(0, int(retention_days))
        self._quota_bytes = None if quota_bytes is None else max(0, int(quota_bytes))
        self._encryptor = encryptor
        self._decryptor = decryptor
        self._extra_usage = extra_usage
        self._lock = threading.RLock()
        # Green P2 uses the historical v1.1 contract.  Yellow P3.2.1 opts in
        # explicitly to v1.2; the green service never accepts v1.2 by accident.
        if schema not in (QUARANTINE_SCHEMA_V11, QUARANTINE_SCHEMA_V12):
            raise ValueError(f"unsupported quarantine schema: {schema!r}")
        if tier not in ("green", "yellow"):
            raise ValueError(f"unsupported quarantine tier: {tier!r}")
        if schema == QUARANTINE_SCHEMA_V12 and tier != "yellow":
            raise ValueError("v1.2 quarantine is only for yellow policy batches")
        if schema == QUARANTINE_SCHEMA_V11 and tier != "green":
            raise ValueError("v1.1 quarantine is only for green batches")
        self._schema = schema
        self._tier = tier
        self._policy_id = str(policy_id)
        self._policy_version = str(policy_version)
        self._allowlist_version = str(allowlist_version)
        self._allowlist_hash = str(allowlist_hash)
        self._allowed_rule_ids = (
            frozenset(str(item) for item in allowed_rule_ids)
            if allowed_rule_ids is not None
            else None
        )
        # A disabled yellow policy still constructs its service with an empty
        # allowlist so the rest of the app can start; every source is then
        # rejected as NOT_ALLOWLISTED.  Only the policy id is mandatory.
        if tier == "yellow" and not self._policy_id:
            raise ValueError("yellow quarantine requires a policy id")

    @property
    def root(self) -> str:
        return self._root

    @property
    def retention_days(self) -> int:
        return self._retention_days

    @property
    def quota_bytes(self) -> Optional[int]:
        return self._quota_bytes

    def set_policy(
        self,
        *,
        retention_days: Optional[int] = None,
        quota_bytes: Optional[int] = None,
    ) -> dict:
        """Apply a new retention/quota policy in place (settings, not data)."""
        from .settings import MAX_RETENTION_DAYS

        with self._lock:
            if retention_days is not None:
                self._retention_days = max(0, min(MAX_RETENTION_DAYS, int(retention_days)))
            if quota_bytes is not None:
                self._quota_bytes = max(0, int(quota_bytes))
            return self.capacity()

    def set_extra_usage(self, reader: Optional[Callable[[], int]]) -> None:
        with self._lock:
            self._extra_usage = reader

    def usage_bytes(self) -> int:
        """Sum the sizes of entries that still hold bytes in quarantine.

        Read from manifests rather than walking files so a missing/reviewed
        file cannot inflate the number, and restored/purged/failed/aborted
        entries (which hold no quarantined bytes) are excluded by status.
        """
        with self._lock:
            total = 0
            try:
                batches = sorted(Path(self._root).iterdir())
            except OSError:
                return 0
            for batch_dir in batches:
                if not batch_dir.is_dir() or is_reparse_point(str(batch_dir)):
                    continue
                manifest_path = self._manifest_path(batch_dir)
                try:
                    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                for entry in payload.get("entries", []) or []:
                    if not isinstance(entry, dict):
                        continue
                    if str(entry.get("status", "")) in ("restored", "purged", "failed", "aborted"):
                        continue
                    try:
                        total += max(0, int(entry.get("size", 0) or 0))
                    except (TypeError, ValueError):
                        continue
            return total

    def total_usage_bytes(self) -> int:
        own = self.usage_bytes()
        extra = 0
        reader = self._extra_usage
        if reader is not None:
            try:
                extra = max(0, int(reader()))
            except Exception:  # noqa: BLE001
                extra = 0
        return own + extra

    def capacity(self) -> dict:
        used = self.total_usage_bytes()
        quota = self._quota_bytes
        unlimited = quota == 0 or quota is None
        return {
            "quota_bytes": quota,
            "used_bytes": used,
            "remaining_bytes": None if unlimited else max(0, quota - used),
            "unlimited": unlimited,
        }

    # -- optional at-rest encryption (EFS) --------------------------------
    @staticmethod
    def _encryption_path(batch_dir: Path) -> Path:
        return batch_dir / "encryption.json"

    def _load_encryption(self, batch_dir: Path) -> dict:
        path = self._encryption_path(batch_dir)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict):
            return {}
        entries = payload.get("entries")
        return entries if isinstance(entries, dict) else {}

    def _write_encryption(self, batch_dir: Path, entries: dict) -> None:
        path = self._encryption_path(batch_dir)
        tmp = path.with_name(path.name + f".tmp-{uuid.uuid4().hex[:8]}")
        payload = {
            "schema": "cleantool.quarantine.encryption.v1",
            "entries": entries,
        }
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, path)

    def _entry_encryption(self, batch_dir: Path, entry_id: str) -> dict:
        info = self._load_encryption(batch_dir).get(entry_id)
        return info if isinstance(info, dict) else {}

    def _set_entry_encryption(
        self, batch_dir: Path, entry_id: str, encrypted: bool, *, error: str = ""
    ) -> None:
        entries = self._load_encryption(batch_dir)
        entries[entry_id] = {
            "encrypted": bool(encrypted),
            "error": str(error),
            "checked_at": _now_iso(),
        }
        try:
            self._write_encryption(batch_dir, entries)
        except OSError:
            pass

    def encryption_enabled(self) -> bool:
        return self._encryptor is not None

    def set_encryption(
        self,
        encryptor: Optional[Callable[[str], tuple[bool, str]]] = None,
        decryptor: Optional[Callable[[str], tuple[bool, str]]] = None,
    ) -> None:
        self._encryptor = encryptor
        self._decryptor = decryptor

    def _check_quota(self, incoming_bytes: int) -> Optional[QuarantineError]:
        quota = self._quota_bytes
        if not quota:
            return None
        used = self.total_usage_bytes()
        if used + max(0, int(incoming_bytes)) <= quota:
            return None
        return QuarantineError(
            "QUARANTINE_QUOTA_EXCEEDED",
            (
                "隔离区暂存上限不足：现有 "
                f"{used / (1024 ** 3):.2f} GB，本次 {incoming_bytes / (1024 ** 3):.2f} GB，"
                f"上限 {quota / (1024 ** 3):.2f} GB。请先回档或显式释放部分条目，"
                "或在“隔离与回档”页调大上限。"
            ),
        )

    @property
    def schema(self) -> str:
        return self._schema

    @property
    def tier(self) -> str:
        return self._tier

    @property
    def policy_id(self) -> str:
        return self._policy_id

    @property
    def policy_version(self) -> str:
        return self._policy_version

    @property
    def allowlist_version(self) -> str:
        return self._allowlist_version

    @property
    def allowlist_hash(self) -> str:
        return self._allowlist_hash

    def contains(self, path: str) -> bool:
        normalized, _err = try_normalize(path)
        return normalized is not None and is_under(normalized, self._root)

    def purge_after_utc(self, entry: dict) -> str:
        """Derive the release-after instant from moved_at and the retention policy.

        Retention is a display/policy value, never an automatic deletion clock.
        An empty result means the move time is unknown and the entry cannot be
        treated as due.
        """
        moved_at = str(entry.get("moved_at", ""))
        if not moved_at:
            return ""
        try:
            moved = datetime.fromisoformat(moved_at)
        except ValueError:
            return ""
        if moved.tzinfo is None:
            moved = moved.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return (moved + timedelta(days=self._retention_days)).astimezone().isoformat(
            timespec="seconds"
        )

    def is_purge_due(self, entry: dict, *, now: Optional[datetime] = None) -> bool:
        purge_after = self.purge_after_utc(entry)
        if not purge_after:
            return False
        current = now or datetime.now().astimezone()
        try:
            return current >= datetime.fromisoformat(purge_after)
        except ValueError:
            return False

    # -- validation -------------------------------------------------------
    def _validate_source(self, path: str) -> tuple[str, os.stat_result, Any, Rule, Any]:
        normalized, err = try_normalize(path)
        if normalized is None:
            raise QuarantineError("BAD_PATH", f"路径无法规范化，拒绝隔离：{err}")
        if is_under(normalized, self._root):
            raise QuarantineError("IN_QUARANTINE", "目标位于隔离区内部，拒绝再次隔离。")
        if is_reparse_point(normalized):
            raise QuarantineError("REPARSE", "目标是重解析点（junction/symlink），拒绝隔离。")
        try:
            st = os.lstat(normalized)
        except OSError as exc:
            raise QuarantineError("STAT_FAILED", f"无法读取目标属性：{exc}") from exc
        if not stat.S_ISREG(st.st_mode):
            raise QuarantineError("NOT_FILE", "只允许隔离普通文件，目录和其他对象拒绝。")

        # One snapshot for both classification and rule lookup: a concurrent
        # reload must not make verdict.rule_id and the looked-up rule disagree.
        snapshot = self._rules.snapshot()
        verdict = classify(normalized, snapshot.rules, verify_reparse=True)
        expected_tier = Tier.YELLOW if self._tier == "yellow" else Tier.GREEN
        if verdict.tier != expected_tier:
            code = "NOT_YELLOW" if self._tier == "yellow" else "NOT_GREEN"
            label = "谨慎区黄名单" if self._tier == "yellow" else "放心区"
            raise QuarantineError(
                code,
                f"目标不是{label}（当前 {verdict.tier.value}: {verdict.reason}），拒绝隔离。",
            )
        if self._tier == "green" and not verdict.deletable:
            raise QuarantineError("NOT_DELETABLE", "规则判定该目标不可移动。")
        rule = next(
            (item for item in snapshot.rules if item.id == verdict.rule_id),
            None,
        )
        if rule is None:
            raise QuarantineError("NO_RULE", "未能找到命中规则，拒绝隔离。")
        if self._tier == "green":
            if not (rule.deletable and rule.p0_actionable):
                raise QuarantineError("NOT_ACTIONABLE", f"规则 {rule.id} 在当前版本不可操作。")
        else:
            # YELLOW rules intentionally stay deletable=False in P0.  The
            # independent, frozen P3.2.1 allowlist is the only authorization.
            if self._allowed_rule_ids is None or rule.id not in self._allowed_rule_ids:
                raise QuarantineError(
                    "NOT_ALLOWLISTED",
                    f"规则 {rule.id} 不在 P3.2.1 黄色应用缓存白名单内，拒绝隔离。",
                )
        try:
            expected_root = scan_root_for(rule)
        except Exception as exc:  # noqa: BLE001 - fail closed
            raise QuarantineError("BAD_RULE", f"规则 {rule.id} 的扫描根无效：{exc}") from exc
        if not is_under(normalized, expected_root):
            raise QuarantineError(
                "OUTSIDE_SCAN_ROOT",
                f"目标不在规则 {rule.id} 的授权扫描根 {expected_root} 下，拒绝隔离。",
            )
        return normalized, st, verdict, rule, snapshot

    def _validate_root(self, source: str, *, require_exists: bool) -> str:
        root = self._root
        source_drive = _path_drive(source)
        root_drive = _path_drive(root)
        if not root_drive or not source_drive or root_drive != source_drive:
            raise QuarantineError(
                "CROSS_VOLUME",
                f"隔离区必须与源文件同卷（源 {source_drive or '?'} / 隔离区 {root_drive or '?'}）。",
            )
        if is_under(source, root):
            raise QuarantineError("ROOT_CONTAINS_SOURCE", "隔离区不能是源文件的父目录。")
        if os.path.lexists(root):
            if is_reparse_point(root):
                raise QuarantineError("ROOT_REPARSE", "隔离区根不能是重解析点。")
            if not os.path.isdir(root):
                raise QuarantineError("ROOT_NOT_DIR", "隔离区根已存在但不是目录。")
        if traverses_reparse(root):
            raise QuarantineError("ROOT_REPARSE", "隔离区根经过重解析点，拒绝使用。")
        if self._tier == "yellow":
            green_root = normalize_path(default_quarantine_root())
            if is_under(root, green_root) or is_under(green_root, root):
                raise QuarantineError(
                    "ROOT_OVERLAPS_GREEN",
                    "黄色隔离区不得与绿色隔离区互相包含。",
                )
        verdict = classify(root, self._rules.snapshot().rules, verify_reparse=True)
        if verdict.tier != Tier.UNKNOWN:
            raise QuarantineError(
                "ROOT_NOT_UNKNOWN",
                f"隔离区根必须是未知区（不得落进红/黄/绿规则）；当前 {verdict.tier.value}。",
            )
        if require_exists:
            try:
                root_st = os.stat(root)
                source_st = os.stat(source)
            except OSError as exc:
                raise QuarantineError("ROOT_STAT_FAILED", f"无法读取隔离区/源文件卷信息：{exc}") from exc
            if root_st.st_dev != source_st.st_dev:
                raise QuarantineError("CROSS_VOLUME", "隔离区与源文件不在同一卷（st_dev 不同）。")
        return root

    def _ensure_root(self, source: str) -> str:
        root = self._validate_root(source, require_exists=False)
        try:
            os.makedirs(root, exist_ok=True)
        except OSError as exc:
            raise QuarantineError("ROOT_CREATE_FAILED", f"无法创建隔离区根：{exc}") from exc
        return self._validate_root(source, require_exists=True)

    # -- manifest ---------------------------------------------------------
    def _manifest_path(self, batch_dir: Path) -> Path:
        return batch_dir / "manifest.json"

    def _write_manifest(self, batch_dir: Path, manifest: dict) -> None:
        # v1.2 is the opt-in yellow policy contract and must never be degraded.
        # An old v1 batch is upgraded on its first green post-P1.4b write, but
        # rules metadata is left empty rather than invented.
        if manifest.get("schema") == QUARANTINE_SCHEMA_V12:
            pass
        elif manifest.get("schema") != QUARANTINE_SCHEMA_V11:
            manifest["schema"] = QUARANTINE_SCHEMA_V11
            manifest.setdefault("rules_version", "")
            manifest.setdefault("rules_hash", "")
            manifest.setdefault("tool_version", "")
            if "deleted_anything" not in manifest:
                manifest["deleted_anything"] = False
        path = self._manifest_path(batch_dir)
        tmp = path.with_name(path.name + f".tmp-{uuid.uuid4().hex[:8]}")
        payload = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        except OSError as exc:
            raise QuarantineError("MANIFEST_WRITE_FAILED", f"清单写入失败：{exc}") from exc

    def _validate_manifest(self, data: Any, batch_dir: Path) -> dict:
        if not isinstance(data, dict):
            raise QuarantineError("BAD_MANIFEST", "manifest 不是 JSON 对象。")
        schema = data.get("schema")
        allowed_schemas = (
            (QUARANTINE_SCHEMA_V12,)
            if self._schema == QUARANTINE_SCHEMA_V12
            else QUARANTINE_SCHEMAS
        )
        if schema not in allowed_schemas:
            raise QuarantineError(
                "BAD_MANIFEST",
                f"manifest schema 与本隔离区策略不匹配：{schema!r}。",
            )
        versioned = schema in (QUARANTINE_SCHEMA_V11, QUARANTINE_SCHEMA_V12)
        policy_manifest = schema == QUARANTINE_SCHEMA_V12
        if str(data.get("batch_id", "")) != batch_dir.name:
            raise QuarantineError("BAD_MANIFEST", "manifest batch_id 与目录名不一致。")
        if normcase(str(data.get("quarantine_root", ""))) != normcase(self._root):
            raise QuarantineError("BAD_MANIFEST", "manifest quarantine_root 与当前隔离区不一致。")
        deleted_anything = data.get("deleted_anything")
        if versioned:
            if not isinstance(deleted_anything, bool):
                raise QuarantineError("BAD_MANIFEST", "v1.1 manifest 必须声明 deleted_anything 为布尔值。")
            for key in ("rules_version", "rules_hash", "tool_version"):
                value = data.get(key)
                if value is not None and not isinstance(value, str):
                    raise QuarantineError("BAD_MANIFEST", f"manifest {key} 不是字符串。")
            if data.get("rules_hash") and not _valid_rules_hash(data["rules_hash"]):
                raise QuarantineError("BAD_MANIFEST", "manifest rules_hash 格式无效。")
            if policy_manifest:
                if data.get("tier") != "yellow":
                    raise QuarantineError("BAD_MANIFEST", "v1.2 manifest 的 tier 必须是 yellow。")
                if str(data.get("policy_id", "")) != self._policy_id:
                    raise QuarantineError("BAD_MANIFEST", "manifest policy_id 与当前黄色策略不一致。")
                for key in ("policy_version", "allowlist_version", "allowlist_hash"):
                    if not isinstance(data.get(key), str) or not data.get(key):
                        raise QuarantineError("BAD_MANIFEST", f"v1.2 manifest 缺少 {key}。")
                if not _valid_rules_hash(str(data.get("allowlist_hash", ""))):
                    raise QuarantineError("BAD_MANIFEST", "manifest allowlist_hash 格式无效。")
        else:
            # Old v1 manifests did not record rules or tool versions.  They stay
            # readable, but they must still prove that no purge happened.
            if deleted_anything is not False:
                raise QuarantineError("BAD_MANIFEST", "v1 manifest 必须声明 deleted_anything=false。")
        for key in ("created_at", "updated_at"):
            if not isinstance(data.get(key), str) or not data.get(key):
                raise QuarantineError("BAD_MANIFEST", f"manifest 缺少 {key}。")
        entries = data.get("entries")
        if not isinstance(entries, list):
            raise QuarantineError("BAD_MANIFEST", "manifest entries 不是数组。")
        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise QuarantineError("BAD_MANIFEST", "manifest entry 不是对象。")
            for key in (
                "entry_id",
                "batch_id",
                "original_path",
                "quarantine_path",
                "sha256",
                "tier",
                "rule_id",
                "category_id",
                "status",
                "created_at",
                "updated_at",
            ):
                if not isinstance(entry.get(key), str) or not entry.get(key):
                    raise QuarantineError("BAD_MANIFEST", f"entry 缺少字符串字段 {key}。")
            for key in ("moved_at", "restored_at", "restored_path", "purged_at", "confirmed_at", "error"):
                if key in entry and not isinstance(entry[key], str):
                    raise QuarantineError("BAD_MANIFEST", f"entry {key} 不是字符串。")
            entry_id = str(entry["entry_id"])
            if entry_id in seen:
                raise QuarantineError("BAD_MANIFEST", f"entry_id 重复：{entry_id}")
            seen.add(entry_id)
            if entry.get("batch_id") != data.get("batch_id"):
                raise QuarantineError("BAD_MANIFEST", "entry batch_id 与 manifest 不一致。")
            if entry.get("status") not in QUARANTINE_STATUSES:
                raise QuarantineError("BAD_MANIFEST", f"未知 entry 状态：{entry.get('status')}")
            if entry.get("tier") != self._tier:
                raise QuarantineError(
                    "BAD_MANIFEST",
                    f"隔离清单只接受 {self._tier} 记录。",
                )
            if policy_manifest:
                if str(entry.get("policy_id", "")) != self._policy_id:
                    raise QuarantineError("BAD_MANIFEST", "entry policy_id 与 manifest 不一致。")
                if not isinstance(entry.get("action_class"), str) or not entry.get("action_class"):
                    raise QuarantineError("BAD_MANIFEST", "v1.2 entry 缺少 action_class。")
                check = entry.get("app_closed_check")
                if not isinstance(check, dict) or check.get("state") != "closed":
                    raise QuarantineError(
                        "BAD_MANIFEST",
                        "v1.2 entry 缺少 closed 状态的应用关闭检查。",
                    )
            if not _hex64(entry.get("sha256")):
                raise QuarantineError("BAD_MANIFEST", "entry sha256 不是 64 位十六进制。")
            for key in ("size", "mtime_ns"):
                value = entry.get(key)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise QuarantineError("BAD_MANIFEST", f"entry {key} 不是非负整数。")
            if not is_under(str(entry["quarantine_path"]), str(batch_dir)):
                raise QuarantineError("BAD_MANIFEST", "entry quarantine_path 不在本批次目录内。")
        if versioned and deleted_anything and not any(
            entry.get("status") == "purged" for entry in entries
        ):
            raise QuarantineError("BAD_MANIFEST", "deleted_anything=true 但没有 purged 记录。")
        return data

    def _load_manifest(self, batch_dir: Path) -> dict:
        path = self._manifest_path(batch_dir)
        if not path.is_file() or is_reparse_point(str(path)):
            raise QuarantineError("MANIFEST_MISSING", "批次缺少普通 manifest.json。")
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            raise QuarantineError("MANIFEST_READ_FAILED", f"manifest 无法读取：{exc}") from exc
        return self._validate_manifest(data, batch_dir)

    def _scan_batches(self) -> list[tuple[Path, Optional[dict], str]]:
        if not os.path.isdir(self._root):
            return []
        result: list[tuple[Path, Optional[dict], str]] = []
        try:
            names = sorted(os.listdir(self._root))
        except OSError as exc:
            return [(Path(self._root), None, f"无法读取隔离区根：{exc}")]
        for name in names:
            batch_dir = Path(self._root) / name
            try:
                st = os.lstat(batch_dir)
            except OSError as exc:
                result.append((batch_dir, None, f"无法读取批次 {name}：{exc}"))
                continue
            if not stat.S_ISDIR(st.st_mode) or is_reparse_point(str(batch_dir)):
                continue
            try:
                manifest = self._load_manifest(batch_dir)
            except QuarantineError as exc:
                result.append((batch_dir, None, f"{name}: {exc.code}: {exc.message}"))
                continue
            result.append((batch_dir, manifest, ""))
        return result

    # -- results ----------------------------------------------------------
    @staticmethod
    def _result(
        status: str,
        *,
        code: str = "",
        message: str = "",
        root: str = "",
        dry_run: bool = False,
        batch_id: str = "",
        entry: Optional[dict] = None,
        quarantined_anything: bool = False,
        restored_anything: bool = False,
        target_path: str = "",
    ) -> dict:
        projected = entry if isinstance(entry, dict) else {}
        return {
            "schema": "cleantool.quarantine.result.v1",
            "status": status,
            "code": code,
            "message": message,
            "root": root,
            "dry_run": bool(dry_run),
            "batch_id": batch_id,
            "entry": entry,
            "target_path": target_path,
            "quarantined_anything": bool(quarantined_anything),
            "restored_anything": bool(restored_anything),
            "deleted_anything": False,
            "rules_version": str(projected.get("rules_version", "") or ""),
            "rules_hash": str(projected.get("rules_hash", "") or ""),
            "rules_known": bool(projected.get("rules_known", False)),
        }

    def _reject(
        self,
        exc: QuarantineError,
        *,
        dry_run: bool = False,
        entry: Optional[dict] = None,
    ) -> dict:
        return self._result(
            "rejected",
            code=exc.code,
            message=exc.message,
            root=self._root,
            dry_run=dry_run,
            entry=entry,
        )

    # -- quarantine -------------------------------------------------------
    def _yellow_metadata(self, metadata: Optional[dict]) -> dict:
        if self._tier != "yellow":
            return {}
        meta = metadata if isinstance(metadata, dict) else {}
        action_class = str(meta.get("action_class", "") or "")
        check = meta.get("app_closed_check")
        if not action_class:
            raise QuarantineError("YELLOW_POLICY_DISABLED", "黄色隔离缺少 action_class。")
        if not isinstance(check, dict) or check.get("state") != "closed":
            raise QuarantineError("APP_STATE_UNKNOWN", "黄色隔离要求应用关闭检测为 closed。")
        if not str(check.get("checked_at", "") or ""):
            raise QuarantineError("APP_STATE_UNKNOWN", "应用关闭检测缺少 checked_at。")
        if not isinstance(check.get("process_names"), list):
            raise QuarantineError("APP_STATE_UNKNOWN", "应用关闭检测缺少 process_names。")
        if not str(check.get("method", "") or ""):
            raise QuarantineError("APP_STATE_UNKNOWN", "应用关闭检测缺少 method。")
        return {
            "action_class": action_class,
            "app_closed_check": {
                "state": "closed",
                "checked_at": str(check["checked_at"]),
                "process_names": [str(item) for item in check["process_names"]],
                "method": str(check["method"]),
            },
        }

    def _entry_payload(
        self, entry: QuarantineEntry, metadata: Optional[dict],
    ) -> dict:
        data = entry.to_dict()
        if self._tier == "yellow":
            meta = self._yellow_metadata(metadata)
            data["policy_id"] = self._policy_id
            data["action_class"] = meta["action_class"]
            data["app_closed_check"] = meta["app_closed_check"]
        return data

    def plan_file(self, path: str, metadata: Optional[dict] = None) -> dict:
        """Validate and project a move without reading content or writing bytes."""
        with self._lock:
            try:
                self._yellow_metadata(metadata)
            except QuarantineError as exc:
                return self._reject(exc, dry_run=True)
            try:
                normalized, st, verdict, rule, _snapshot = self._validate_source(path)
                root = self._validate_root(normalized, require_exists=False)
            except QuarantineError as exc:
                return self._reject(exc, dry_run=True)
            batch_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
            entry_id = uuid.uuid4().hex
            batch_dir = Path(root) / batch_id
            target = str(batch_dir / f"{entry_id}_{_safe_name(os.path.basename(normalized))}")
            now = _now_iso()
            entry = self._entry_payload(
                QuarantineEntry(
                    entry_id=entry_id,
                    batch_id=batch_id,
                    original_path=normalized,
                    quarantine_path=target,
                    size=int(st.st_size),
                    mtime_ns=int(st.st_mtime_ns),
                    sha256="",
                    tier=verdict.tier.value,
                    rule_id=rule.id,
                    category_id=rule.category,
                    status="pending",
                    created_at=now,
                    updated_at=now,
                ),
                metadata,
            )
            entry.update({"deletable": False, "auto_select": False})
            return self._result(
                "planned",
                code="OK",
                message="计划可用；加 --apply 才会移动到同盘隔离区。",
                root=root,
                dry_run=True,
                batch_id=batch_id,
                entry=entry,
                target_path=target,
            )

    def quarantine_file(
        self, path: str, *, apply: bool = False, metadata: Optional[dict] = None,
    ) -> dict:
        """Quarantine one explicitly supplied allowlisted file.  No walk."""
        with self._lock:
            try:
                self._yellow_metadata(metadata)
            except QuarantineError as exc:
                return self._reject(exc, dry_run=not apply)
            try:
                normalized, st, verdict, rule, snapshot = self._validate_source(path)
            except QuarantineError as exc:
                return self._reject(exc, dry_run=not apply)
            if not apply:
                return self.plan_file(normalized, metadata)

            batch_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
            entry_id = uuid.uuid4().hex
            try:
                root = self._ensure_root(normalized)
            except QuarantineError as exc:
                return self._reject(exc, dry_run=False)
            batch_dir = Path(root) / batch_id
            target = batch_dir / f"{entry_id}_{_safe_name(os.path.basename(normalized))}"
            if os.path.lexists(target):
                return self._result(
                    "rejected",
                    code="TARGET_EXISTS",
                    message="隔离目标路径已存在，拒绝覆盖。",
                    root=root,
                    batch_id=batch_id,
                )

            now = _now_iso()
            try:
                digest = _sha256_file(normalized)
            except OSError as exc:
                return self._result(
                    "rejected",
                    code="HASH_FAILED",
                    message=f"无法读取文件内容计算校验值：{exc}",
                    root=root,
                    batch_id=batch_id,
                )
            try:
                st_after = os.lstat(normalized)
            except OSError as exc:
                return self._result(
                    "rejected",
                    code="STAT_FAILED",
                    message=f"计算校验值后无法读取源文件属性：{exc}",
                    root=root,
                    batch_id=batch_id,
                )
            if int(st_after.st_size) != int(st.st_size) or int(st_after.st_mtime_ns) != int(
                st.st_mtime_ns
            ):
                return self._result(
                    "rejected",
                    code="SOURCE_CHANGED",
                    message="源文件在计算校验值时发生变化，拒绝隔离。",
                    root=root,
                    batch_id=batch_id,
                )

            quota_error = self._check_quota(int(st_after.st_size))
            if quota_error is not None:
                return self._result(
                    "rejected",
                    code=quota_error.code,
                    message=quota_error.message,
                    root=root,
                    batch_id=batch_id,
                )

            entry = QuarantineEntry(
                entry_id=entry_id,
                batch_id=batch_id,
                original_path=normalized,
                quarantine_path=str(target),
                size=int(st_after.st_size),
                mtime_ns=int(st_after.st_mtime_ns),
                sha256=digest,
                tier=verdict.tier.value,
                rule_id=rule.id,
                category_id=rule.category,
                status="pending",
                created_at=now,
                updated_at=now,
            )
            manifest = {
                "schema": self._schema,
                "batch_id": batch_id,
                "created_at": now,
                "updated_at": now,
                "quarantine_root": root,
                "rules_version": snapshot.version,
                "rules_hash": snapshot.hash,
                "tool_version": TOOL_VERSION,
                "entries": [self._entry_payload(entry, metadata)],
                "deleted_anything": False,
            }
            if self._schema == QUARANTINE_SCHEMA_V12:
                manifest.update(
                    {
                        "tier": "yellow",
                        "policy_id": self._policy_id,
                        "policy_version": self._policy_version,
                        "allowlist_version": self._allowlist_version,
                        "allowlist_hash": self._allowlist_hash,
                    }
                )
            try:
                os.mkdir(batch_dir)
            except OSError as exc:
                return self._result(
                    "error",
                    code="BATCH_CREATE_FAILED",
                    message=f"无法创建隔离批次目录：{exc}",
                    root=root,
                    batch_id=batch_id,
                )
            try:
                self._write_manifest(batch_dir, manifest)
            except QuarantineError as exc:
                return self._result(
                    "error",
                    code=exc.code,
                    message=exc.message,
                    root=root,
                    batch_id=batch_id,
                )

            try:
                _move_file_ex(normalized, str(target))
            except OSError as exc:
                entry.status = "failed"
                entry.error = f"MOVE_FAILED: {exc}"
                entry.updated_at = _now_iso()
                manifest["entries"] = [self._entry_payload(entry, metadata)]
                manifest["updated_at"] = entry.updated_at
                try:
                    self._write_manifest(batch_dir, manifest)
                except QuarantineError:
                    pass
                return self._result(
                    "failed",
                    code="MOVE_FAILED",
                    message=f"移动失败，源文件未删除：{exc}",
                    root=root,
                    batch_id=batch_id,
                    entry={**self._entry_payload(entry, metadata), "deletable": False, "auto_select": False},
                )

            try:
                self._verify_destination(normalized, str(target), entry)
            except QuarantineError as exc:
                entry.status = "needs_review"
                entry.error = f"{exc.code}: {exc.message}"
                entry.updated_at = _now_iso()
                manifest["entries"] = [self._entry_payload(entry, metadata)]
                manifest["updated_at"] = entry.updated_at
                try:
                    self._write_manifest(batch_dir, manifest)
                except QuarantineError:
                    pass
                return self._result(
                    "needs_review",
                    code=exc.code,
                    message=exc.message,
                    root=root,
                    batch_id=batch_id,
                    entry={**self._entry_payload(entry, metadata), "deletable": False, "auto_select": False},
                    quarantined_anything=True,
                )

            audit = audit_fields(manifest)
            entry.status = "quarantined"
            entry.moved_at = _now_iso()
            entry.updated_at = entry.moved_at
            manifest["entries"] = [self._entry_payload(entry, metadata)]
            manifest["updated_at"] = entry.updated_at
            try:
                self._write_manifest(batch_dir, manifest)
            except QuarantineError as exc:
                return self._result(
                    "needs_review",
                    code="MANIFEST_FINALIZE_FAILED",
                    message=f"文件已移动但清单未能标记 quarantined：{exc.message}",
                    root=root,
                    batch_id=batch_id,
                    entry={**self._entry_payload(entry, metadata), **audit, "deletable": False, "auto_select": False},
                    quarantined_anything=True,
                )
            if self._encryptor is not None:
                ok, encrypt_message = self._encryptor(str(target))
                self._set_entry_encryption(
                    batch_dir, entry.entry_id, ok, error=encrypt_message
                )
                if not ok:
                    entry.status = "needs_review"
                    entry.error = f"ENCRYPT_FAILED: {encrypt_message}"
                    entry.updated_at = _now_iso()
                    manifest["entries"] = [self._entry_payload(entry, metadata)]
                    manifest["updated_at"] = entry.updated_at
                    try:
                        self._write_manifest(batch_dir, manifest)
                    except QuarantineError:
                        pass
                    return self._result(
                        "needs_review",
                        code="ENCRYPT_FAILED",
                        message=(
                            f"文件已隔离，但 EFS 加密未生效：{encrypt_message}。"
                            "隔离副本仍完整，可正常恢复；请确认卷支持 EFS。"
                        ),
                        root=root,
                        batch_id=batch_id,
                        entry={
                            **self._entry_payload(entry, metadata),
                            **audit,
                            "deletable": False,
                            "auto_select": False,
                        },
                        quarantined_anything=True,
                    )
            return self._result(
                "quarantined",
                code="OK",
                message="已移动到同盘隔离区；原文件未永久删除，可恢复。",
                root=root,
                batch_id=batch_id,
                entry={**self._entry_payload(entry, metadata), **audit, "deletable": False, "auto_select": False},
                quarantined_anything=True,
            )

    def _verify_destination(self, source: str, destination: str, entry: QuarantineEntry) -> None:
        if os.path.lexists(source):
            raise QuarantineError("SOURCE_STILL_EXISTS", "移动后源路径仍存在，需人工复核。")
        if not _is_regular_file(destination):
            raise QuarantineError("DEST_NOT_FILE", "移动后隔离路径不是普通文件，需人工复核。")
        try:
            st = os.lstat(destination)
        except OSError as exc:
            raise QuarantineError("DEST_STAT_FAILED", f"无法读取隔离文件属性：{exc}") from exc
        if int(st.st_size) != int(entry.size) or int(st.st_mtime_ns) != int(entry.mtime_ns):
            raise QuarantineError(
                "SIZE_MTIME_MISMATCH",
                "隔离文件的大小/修改时间与清单不一致，需人工复核。",
            )
        try:
            digest = _sha256_file(destination)
        except OSError as exc:
            raise QuarantineError("HASH_FAILED", f"无法读取隔离文件内容计算校验值：{exc}") from exc
        if digest != entry.sha256:
            raise QuarantineError("HASH_MISMATCH", "隔离文件的 SHA-256 与清单不一致，需人工复核。")

    # -- query ------------------------------------------------------------
    def _collect(self) -> tuple[list[dict], list[tuple[Path, Optional[dict], str]], list[str]]:
        batches = self._scan_batches()
        entries: list[dict] = []
        errors: list[str] = []
        for batch_dir, manifest, error in batches:
            if error:
                errors.append(error)
                continue
            if manifest is not None:
                rules_version = str(manifest.get("rules_version", ""))
                rules_hash = str(manifest.get("rules_hash", ""))
                tool_version = str(manifest.get("tool_version", ""))
                rules_known = bool(rules_version and rules_hash)
                encryption_map = self._load_encryption(batch_dir)
                for entry in manifest["entries"]:
                    item = dict(entry)
                    info = encryption_map.get(str(entry.get("entry_id", "")))
                    item["encrypted"] = bool(
                        isinstance(info, dict) and info.get("encrypted")
                    )
                    item["rules_version"] = rules_version
                    item["rules_hash"] = rules_hash
                    item["rules_known"] = rules_known
                    item["tool_version"] = tool_version
                    entries.append(item)
        return entries, batches, errors

    def list_entries(self, status: Optional[str] = None) -> dict:
        if status is not None and status not in QUARANTINE_STATUSES:
            raise ValueError(f"bad quarantine status: {status!r}")
        with self._lock:
            entries, batches, errors = self._collect()
            output: list[dict] = []
            for entry in entries:
                if status is not None and entry["status"] != status:
                    continue
                item = dict(entry)
                exists = _is_regular_file(str(item.get("quarantine_path", "")))
                item["exists"] = exists
                item["can_restore"] = exists and item["status"] in (
                    "pending",
                    "quarantined",
                    "failed",
                    "needs_review",
                )
                item["purge_after_utc"] = self.purge_after_utc(item)
                item["purge_due"] = self.is_purge_due(item)
                item["can_purge"] = exists and item["status"] == "quarantined" and item[
                    "purge_due"
                ]
                item["aborted_pending_confirmation"] = (
                    item["status"] == "aborted" and not str(item.get("confirmed_at", ""))
                )
                item["deletable"] = False
                item["auto_select"] = False
                output.append(item)
            output.sort(key=lambda item: (item.get("created_at", ""), item.get("entry_id", "")))
            summary = self._summary_from(entries, batches, errors)
            return {
                "schema": "cleantool.quarantine.list.v1",
                "root": self._root,
                "entries": output,
                "summary": summary,
                "errors": errors,
                "deleted_anything": False,
            }

    def summary(self) -> dict:
        with self._lock:
            entries, batches, errors = self._collect()
            return self._summary_from(entries, batches, errors)

    def _summary_from(
        self,
        entries: list[dict],
        batches: list[tuple[Path, Optional[dict], str]],
        errors: list[str],
    ) -> dict:
        counts = {state: 0 for state in QUARANTINE_STATUSES}
        bytes_by_state = {state: 0 for state in QUARANTINE_STATUSES}
        can_restore = 0
        can_purge = 0
        purge_due = 0
        rules_unknown = 0
        aborted_unconfirmed = 0
        bytes_on_disk = 0
        for entry in entries:
            state = str(entry.get("status", ""))
            if state in counts:
                counts[state] += 1
                bytes_by_state[state] += int(entry.get("size", 0))
            exists = _is_regular_file(str(entry.get("quarantine_path", "")))
            if exists:
                # Report real allocated-byte count, not the manifest's claim:
                # the two can diverge when a file is modified outside the tool.
                try:
                    bytes_on_disk += int(os.lstat(str(entry["quarantine_path"])).st_size)
                except OSError:
                    pass
            if exists and state in ("pending", "quarantined", "failed", "needs_review"):
                can_restore += 1
            if exists and state == "quarantined" and self.is_purge_due(entry):
                purge_due += 1
                can_purge += 1
            if not entry.get("rules_known", False):
                rules_unknown += 1
            if state == "aborted" and not str(entry.get("confirmed_at", "")):
                aborted_unconfirmed += 1
        orphans: list[str] = []
        for batch_dir, manifest, _error in batches:
            if not os.path.isdir(batch_dir):
                continue
            known = {
                os.path.basename(str(entry.get("quarantine_path", "")))
                for entry in (manifest["entries"] if manifest is not None else [])
            }
            try:
                names = sorted(os.listdir(batch_dir))
            except OSError as exc:
                errors.append(f"{batch_dir.name}: 无法列出批次目录：{exc}")
                continue
            for name in names:
                if name in ("manifest.json", "encryption.json"):
                    continue
                if name not in known:
                    orphans.append(str(batch_dir / name))
        status = "empty"
        if counts["needs_review"] or errors:
            status = "needs_review"
        elif entries:
            status = "ok"
        return {
            "schema": "cleantool.quarantine.summary.v1",
            "root": self._root,
            "exists": os.path.isdir(self._root),
            "status": status,
            "batches": len(batches),
            "entries": len(entries),
            "counts": counts,
            "bytes_by_state": bytes_by_state,
            "bytes_quarantined": bytes_by_state["quarantined"],
            "bytes_needs_review": bytes_by_state["needs_review"],
            "bytes_restored": bytes_by_state["restored"],
            "bytes_released": bytes_by_state["purged"],
            "bytes_on_disk": bytes_on_disk,
            "needs_review": counts["needs_review"],
            "can_restore": can_restore,
            "can_purge": can_purge,
            "purge_due": purge_due,
            "rules_unknown": rules_unknown,
            "aborted_unconfirmed": aborted_unconfirmed,
            "orphan_count": len(orphans),
            "orphans": orphans,
            "errors": errors,
            "deleted_anything": False,
        }

    # -- reconcile --------------------------------------------------------
    def reconcile(self) -> dict:
        with self._lock:
            batches = self._scan_batches()
            errors: list[str] = []
            orphans: list[str] = []
            changed_batches = 0
            changed_entries = 0
            scanned_entries = 0
            for batch_dir, manifest, error in batches:
                if error:
                    errors.append(error)
                    continue
                if manifest is None:
                    continue
                known: set[str] = set()
                changed = False
                for entry in manifest["entries"]:
                    scanned_entries += 1
                    known.add(os.path.basename(str(entry.get("quarantine_path", ""))))
                    old_status = str(entry.get("status", ""))
                    old_error = str(entry.get("error", ""))
                    reason = old_error
                    status = old_status
                    src = str(entry.get("original_path", ""))
                    dst = str(entry.get("quarantine_path", ""))
                    if not is_under(dst, str(batch_dir)):
                        status, reason = "needs_review", "隔离路径不在批次目录内"
                    elif status == "pending":
                        if os.path.lexists(dst) and os.path.lexists(src):
                            status, reason = "needs_review", "源文件与隔离文件同时存在"
                        elif os.path.lexists(dst):
                            ok, code, message = verify_entry_file(entry, dst)
                            if ok:
                                # Positive evidence (size + mtime + sha256) is stronger
                                # than the pending record, so the move is provably done.
                                # moved_at stays unknown; retention therefore stays unknown
                                # rather than being fabricated from reconcile time.
                                status, reason = "quarantined", ""
                            else:
                                status, reason = (
                                    "needs_review",
                                    f"隔离文件存在但校验失败：{code}: {message}",
                                )
                        elif os.path.lexists(src):
                            status, reason = (
                                "aborted",
                                "移动未完成，源文件仍在，隔离文件不存在",
                            )
                        else:
                            status, reason = "needs_review", "源文件与隔离文件都不存在"
                    elif status == "aborted":
                        if os.path.lexists(dst):
                            status, reason = "needs_review", "aborted 记录的隔离文件重新出现"
                        elif not os.path.lexists(src):
                            status, reason = "needs_review", "aborted 记录的原文件已不存在"
                    elif status == "quarantined":
                        if not os.path.lexists(dst):
                            status, reason = "needs_review", "清单为 quarantined 但隔离文件缺失"
                        elif os.path.lexists(src) and str(entry.get("tier", "")) != "yellow":
                            # App caches are expected to be regenerated at the original
                            # path; that does not invalidate the yellow quarantine
                            # copy, so only green entries need review here.  This
                            # matches purge.py's yellow branch.
                            status, reason = "needs_review", "原路径重新出现同名对象"
                    elif status == "failed":
                        if os.path.lexists(dst) and os.path.lexists(src):
                            status, reason = "needs_review", "failed 记录同时存在源文件与隔离文件"
                        elif os.path.lexists(dst):
                            status, reason = "needs_review", "failed 记录的隔离文件存在但源文件不在"
                        elif not os.path.lexists(src):
                            status, reason = "needs_review", "failed 记录的源文件与隔离文件都不存在"
                    if status != old_status or reason != old_error:
                        entry["status"] = status
                        entry["error"] = reason
                        entry["updated_at"] = _now_iso()
                        changed = True
                        changed_entries += 1
                try:
                    names = sorted(os.listdir(batch_dir))
                except OSError as exc:
                    errors.append(f"{batch_dir.name}: 无法列出批次目录：{exc}")
                    names = []
                for name in names:
                    if name in ("manifest.json", "encryption.json"):
                        continue
                    if name not in known:
                        orphans.append(str(batch_dir / name))
                if changed:
                    manifest["updated_at"] = _now_iso()
                    try:
                        self._write_manifest(batch_dir, manifest)
                    except QuarantineError as exc:
                        errors.append(f"{batch_dir.name}: {exc.code}: {exc.message}")
                        continue
                    changed_batches += 1
            return {
                "schema": "cleantool.quarantine.reconcile.v1",
                "root": self._root,
                "scanned_batches": len(batches),
                "scanned_entries": scanned_entries,
                "changed_batches": changed_batches,
                "changed_entries": changed_entries,
                "orphans": orphans,
                "orphan_count": len(orphans),
                "errors": errors,
                "deleted_anything": False,
            }

    def confirm_aborted(self, entry_id: str, *, apply: bool = False) -> dict:
        """Acknowledge an aborted move after checking it really had no effect."""
        with self._lock:
            try:
                batch_dir, manifest, entry = self._find_entry(entry_id)
            except QuarantineError as exc:
                return self._reject(exc, dry_run=not apply)
            status = str(entry.get("status", ""))
            if status != "aborted":
                return self._result(
                    "rejected",
                    code="NOT_ABORTED",
                    message=f"状态 {status} 不是 aborted，拒绝确认。",
                    root=self._root,
                    dry_run=not apply,
                )
            dst = str(entry.get("quarantine_path", ""))
            src = str(entry.get("original_path", ""))
            if not is_under(dst, str(batch_dir)) or not is_under(dst, self._root):
                return self._result(
                    "rejected",
                    code="BAD_QUARANTINE_PATH",
                    message="清单中的隔离路径不在批次目录内，拒绝确认。",
                    root=self._root,
                    dry_run=not apply,
                )
            if os.path.lexists(dst):
                return self._result(
                    "rejected",
                    code="QUARANTINE_FILE_PRESENT",
                    message="隔离文件已出现，aborted 不再成立，需重新对账。",
                    root=self._root,
                    dry_run=not apply,
                )
            if not os.path.lexists(src):
                return self._result(
                    "rejected",
                    code="SOURCE_MISSING",
                    message="原文件不存在，aborted 不再成立，需重新对账。",
                    root=self._root,
                    dry_run=not apply,
                )
            if not apply:
                return self._result(
                    "abort_planned",
                    code="OK",
                    message="计划确认该次移动未发生；加 --apply 才会写入确认时间。",
                    root=self._root,
                    dry_run=True,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, "deletable": False, "auto_select": False},
                )
            entry["confirmed_at"] = _now_iso()
            entry["updated_at"] = entry["confirmed_at"]
            manifest["updated_at"] = entry["updated_at"]
            try:
                self._write_manifest(batch_dir, manifest)
            except QuarantineError as exc:
                return self._result(
                    "needs_review",
                    code="MANIFEST_FINALIZE_FAILED",
                    message=f"确认时间未能写入清单：{exc.message}",
                    root=self._root,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, "deletable": False, "auto_select": False},
                )
            return self._result(
                "aborted_confirmed",
                code="OK",
                message="已确认该次移动未发生，原文件未被修改。",
                root=self._root,
                batch_id=str(entry.get("batch_id", "")),
                entry={**entry, "deletable": False, "auto_select": False},
            )

    # -- restore ----------------------------------------------------------
    def _find_entry(self, entry_id: str) -> tuple[Path, dict, dict]:
        matches: list[tuple[Path, dict, dict]] = []
        for batch_dir, manifest, _error in self._scan_batches():
            if manifest is None:
                continue
            for entry in manifest["entries"]:
                if entry.get("entry_id") == entry_id:
                    matches.append((batch_dir, manifest, entry))
        if not matches:
            raise QuarantineError("ENTRY_NOT_FOUND", f"未找到隔离记录：{entry_id}")
        if len(matches) > 1:
            raise QuarantineError("DUPLICATE_ENTRY", f"隔离记录 ID 重复：{entry_id}")
        return matches[0]

    @staticmethod
    def _restore_target(original: str) -> str:
        if not os.path.lexists(original):
            return original
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        candidate = f"{original}.restored-{stamp}"
        if not os.path.lexists(candidate):
            return candidate
        for index in range(2, 1000):
            candidate = f"{original}.restored-{stamp}-{index}"
            if not os.path.lexists(candidate):
                return candidate
        raise QuarantineError("RESTORE_CONFLICT", "无法为恢复文件找到不冲突的名称。")

    def restore(self, entry_id: str, *, apply: bool = False) -> dict:
        with self._lock:
            try:
                batch_dir, manifest, entry = self._find_entry(entry_id)
            except QuarantineError as exc:
                return self._reject(exc, dry_run=not apply)
            audit = audit_fields(manifest)
            status = str(entry.get("status", ""))
            if status not in ("pending", "quarantined", "failed", "needs_review"):
                return self._result(
                    "rejected",
                    code="NOT_RESTORABLE",
                    message=f"状态 {status} 不允许恢复。",
                    root=self._root,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            dst = str(entry.get("quarantine_path", ""))
            if not is_under(dst, str(batch_dir)) or not is_under(dst, self._root):
                return self._result(
                    "rejected",
                    code="BAD_QUARANTINE_PATH",
                    message="清单中的隔离路径不在批次目录内，拒绝恢复。",
                    root=self._root,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            if not _is_regular_file(dst):
                return self._result(
                    "rejected",
                    code="QUARANTINE_FILE_MISSING",
                    message="隔离文件不存在或不是普通文件，拒绝恢复。",
                    root=self._root,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            ok, code, message = verify_entry_file(entry, dst)
            if not ok:
                return self._result(
                    "rejected",
                    code=code,
                    message=f"{message} 拒绝恢复，隔离文件保持原位。",
                    root=self._root,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            encryption = self._entry_encryption(
                batch_dir, str(entry.get("entry_id", ""))
            )
            if encryption.get("encrypted") and self._decryptor is None:
                return self._result(
                    "rejected",
                    code="ENCRYPTION_UNAVAILABLE",
                    message="该条目以 EFS 加密保存，但当前未启用解密能力，拒绝恢复。",
                    root=self._root,
                    dry_run=not apply,
                    entry={
                        **entry,
                        **audit,
                        "deletable": False,
                        "auto_select": False,
                    },
                )
            try:
                original = normalize_path(str(entry.get("original_path", "")))
            except Exception as exc:  # noqa: BLE001 - fail closed
                return self._result(
                    "rejected",
                    code="BAD_ORIGINAL_PATH",
                    message=f"原路径无法规范化：{exc}",
                    root=self._root,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            if is_under(original, self._root):
                return self._result(
                    "rejected",
                    code="BAD_ORIGINAL_PATH",
                    message="原路径位于隔离区内，拒绝恢复。",
                    root=self._root,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            if traverses_reparse(original):
                return self._result(
                    "rejected",
                    code="REPARSE",
                    message="原路径或其祖先目录包含重解析点，拒绝恢复。",
                    root=self._root,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            if (
                str(entry.get("tier", "")) == "yellow"
                and os.path.lexists(original)
            ):
                return self._result(
                    "rejected",
                    code="RESTORE_TARGET_EXISTS",
                    message=(
                        "原路径已重新生成；为避免在应用缓存目录留下 "
                        "“.restored-*” 文件，拒绝恢复。请先处理原路径的新文件，"
                        "或释放隔离副本。"
                    ),
                    root=self._root,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            try:
                target = self._restore_target(original)
            except QuarantineError as exc:
                return self._reject(
                    exc,
                    dry_run=not apply,
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            if not apply:
                return self._result(
                    "restore_planned",
                    code="OK",
                    message="计划可恢复；加 --apply 才会移动回原路径。",
                    root=self._root,
                    dry_run=True,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                    target_path=target,
                )
            parent = os.path.dirname(target)
            try:
                os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                return self._result(
                    "failed",
                    code="RESTORE_PARENT_FAILED",
                    message=f"无法创建原路径父目录：{exc}",
                    root=self._root,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            if os.path.lexists(target):
                return self._result(
                    "failed",
                    code="RESTORE_TARGET_EXISTS",
                    message="恢复目标在移动前被占用，拒绝覆盖。",
                    root=self._root,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            if encryption.get("encrypted"):
                ok, decrypt_message = self._decryptor(dst)
                if not ok:
                    return self._result(
                        "rejected",
                        code="DECRYPT_FAILED",
                        message=f"恢复前解密失败：{decrypt_message}；隔离文件保持原位。",
                        root=self._root,
                        dry_run=False,
                        entry={
                            **entry,
                            **audit,
                            "deletable": False,
                            "auto_select": False,
                        },
                    )
                self._set_entry_encryption(
                    batch_dir, str(entry.get("entry_id", "")), False
                )
            try:
                _move_file_ex(dst, target)
            except OSError as exc:
                entry["error"] = f"RESTORE_MOVE_FAILED: {exc}"
                entry["updated_at"] = _now_iso()
                manifest["updated_at"] = entry["updated_at"]
                try:
                    self._write_manifest(batch_dir, manifest)
                except QuarantineError:
                    pass
                return self._result(
                    "failed",
                    code="RESTORE_MOVE_FAILED",
                    message=f"恢复移动失败，隔离文件仍在：{exc}",
                    root=self._root,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                )
            restored_ok = not os.path.lexists(dst) and _is_regular_file(target)
            if restored_ok:
                try:
                    restored_ok = _sha256_file(target) == str(entry.get("sha256", ""))
                except OSError:
                    restored_ok = False
            if not restored_ok:
                entry["status"] = "needs_review"
                entry["error"] = "RESTORE_VERIFY_FAILED"
                entry["updated_at"] = _now_iso()
                manifest["updated_at"] = entry["updated_at"]
                try:
                    self._write_manifest(batch_dir, manifest)
                except QuarantineError:
                    pass
                return self._result(
                    "needs_review",
                    code="RESTORE_VERIFY_FAILED",
                    message="恢复移动后校验失败，需人工复核。",
                    root=self._root,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                    restored_anything=True,
                )
            entry["status"] = "restored"
            entry["restored_at"] = _now_iso()
            entry["restored_path"] = target
            entry["error"] = ""
            entry["updated_at"] = entry["restored_at"]
            manifest["updated_at"] = entry["updated_at"]
            try:
                self._write_manifest(batch_dir, manifest)
            except QuarantineError as exc:
                return self._result(
                    "needs_review",
                    code="MANIFEST_FINALIZE_FAILED",
                    message=f"文件已恢复但清单未能标记 restored：{exc.message}",
                    root=self._root,
                    batch_id=str(entry.get("batch_id", "")),
                    entry={**entry, **audit, "deletable": False, "auto_select": False},
                    restored_anything=True,
                    target_path=target,
                )
            return self._result(
                "restored",
                code="OK",
                message="已恢复到原路径（或冲突后缀），未永久删除任何内容。",
                root=self._root,
                batch_id=str(entry.get("batch_id", "")),
                entry={**entry, **audit, "deletable": False, "auto_select": False},
                restored_anything=True,
                target_path=target,
            )

"""P3.2.1 谨慎区应用缓存：黄色 allowlist、应用关闭检测、计划与策略层。

设计边界（与 docs/P3_2_1_SPEC.md 对齐）：
- 只接受 release/p3_yellow_allowlist.json 中冻结的 6 条黄色规则；
- 黄色规则的 P0 flag 不被修改，授权只存在于独立 allowlist；
- 本模块不包含 MoveFileExW、os.remove、os.unlink 或删除调用点；
- 移动/恢复/释放全部委托给 QuarantineService 与 PurgeService；
- 应用未关闭或无法确认时整单拒绝，默认 dry-run。
"""

from __future__ import annotations

import ctypes
import glob
import json
import os
import stat
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .index import ScanIndex, default_index_dir, discard_index, publish_index, staging_path
from .models import FileRecord, QUARANTINE_SCHEMA_V12
from .paths import (
    classify,
    is_reparse_point,
    is_under,
    prepare_pattern,
    scan_root_for,
    try_normalize,
)
from .p2 import rule_fingerprint
from .resources import is_packaged, resource_path
from .version import TOOL_VERSION


P321_MODE = "p321_cleanup"
P321_SCAN_SCHEMA = "cleantool.p3.yellow_cleanup_scan.v1"
P321_PLAN_SCHEMA = "cleantool.p3.yellow_plan.v1"
P321_RUN_SCHEMA = "cleantool.p3.yellow_run.v1"
YELLOW_ALLOWLIST_SCHEMA = "cleantool.p3.yellow_allowlist.v1"
YELLOW_POLICY_ID = "p3-yellow-cache"
YELLOW_ACTION_CLASS = "yellow_app_cache"
MAX_PLAN_ITEMS = 2000
PLAN_TTL_SECONDS = 600
BATCH_SIZE = 100
MAX_SCAN_FILES = 200000
SCAN_TIMEOUT_SECONDS = 120.0
YELLOW_RULE_IDS = (
    "YELLOW-CHROME-AI-1",
    "YELLOW-CHROME-AI-2",
    "YELLOW-CHROME-AI-3",
    "YELLOW-VSCODE-CACHEDDATA",
    "YELLOW-VSCODE-LOGS",
    "YELLOW-VSCODE-CRASHPAD",
)
REQUIRED_CLOSED = {
    "YELLOW-CHROME-AI-1": ("chrome.exe",),
    "YELLOW-CHROME-AI-2": ("chrome.exe",),
    "YELLOW-CHROME-AI-3": ("chrome.exe",),
    "YELLOW-VSCODE-CACHEDDATA": ("Code.exe",),
    "YELLOW-VSCODE-LOGS": ("Code.exe",),
    "YELLOW-VSCODE-CRASHPAD": ("Code.exe",),
}


class YellowCleanupError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# allowlist / policy
# ---------------------------------------------------------------------------
class YellowPolicy:
    def __init__(
        self,
        *,
        path: str,
        version: str = "",
        hash_value: str = "",
        policy_id: str = YELLOW_POLICY_ID,
        policy_version: str = "",
        rules_version: str = "",
        rules_hash: str = "",
        entries: Optional[dict[str, dict]] = None,
        enabled: bool = False,
        code: str = "",
        message: str = "",
        errors: Optional[list[str]] = None,
    ) -> None:
        self.path = path
        self.version = version
        self.hash = hash_value
        self.policy_id = policy_id
        self.policy_version = policy_version
        self.rules_version = rules_version
        self.rules_hash = rules_hash
        self.entries = dict(entries or {})
        self.enabled = bool(enabled)
        self.code = code
        self.message = message
        self.errors = list(errors or [])

    def entry(self, rule_id: str) -> Optional[dict]:
        return self.entries.get(rule_id) if self.enabled else None

    def requires_closed(self, rule_id: str) -> tuple[str, ...]:
        entry = self.entry(rule_id) or {}
        value = entry.get("requires_closed", ())
        return tuple(str(item) for item in value) if isinstance(value, (list, tuple)) else ()

    def status(self) -> dict:
        return {
            "schema": YELLOW_ALLOWLIST_SCHEMA,
            "path": self.path,
            "enabled": self.enabled,
            "code": self.code,
            "message": self.message,
            "version": self.version,
            "hash": self.hash,
            "policy_id": self.policy_id,
            "policy_version": self.policy_version,
            "rules_version": self.rules_version,
            "rules_hash": self.rules_hash,
            "entries": len(self.entries),
            "errors": list(self.errors),
        }


def default_yellow_allowlist_path() -> Path:
    if not is_packaged():
        override = os.environ.get("CLEANTOOL_P3_YELLOW_ALLOWLIST")
        if override:
            return Path(override)
    return resource_path("release") / "p3_yellow_allowlist.json"


def default_yellow_quarantine_root() -> str:
    """P3.2.1 keeps its own quarantine root; it never mixes with green v1.1."""
    base = os.environ.get("LOCALAPPDATA", "")
    if not base:
        profile = os.environ.get("USERPROFILE", "")
        if profile:
            base = os.path.join(profile, "AppData", "Local")
    if not base:
        base = os.getcwd()
    return os.path.join(os.path.abspath(base), "CleanTool", "quarantine-yellow")


def _disabled_policy(
    path: str,
    code: str,
    message: str,
    *,
    version: str = "",
    hash_value: str = "",
    policy_id: str = YELLOW_POLICY_ID,
    policy_version: str = "",
    rules_version: str = "",
    rules_hash: str = "",
    errors: Optional[list[str]] = None,
) -> YellowPolicy:
    return YellowPolicy(
        path=path,
        version=version,
        hash_value=hash_value,
        policy_id=policy_id,
        policy_version=policy_version,
        rules_version=rules_version,
        rules_hash=rules_hash,
        enabled=False,
        code=code,
        message=message,
        errors=errors,
    )


def _allowlist_hash(payload: dict) -> str:
    # Same serialization as P2: only the policy-defining subset is hashed.
    import hashlib

    subset = {
        "schema": payload.get("schema", ""),
        "version": payload.get("version", ""),
        "rules_version": payload.get("rules_version", ""),
        "rules_hash": payload.get("rules_hash", ""),
        "entries": payload.get("entries", []),
    }
    text = json.dumps(subset, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_yellow_policy(
    snapshot,
    *,
    path: Optional[str] = None,
) -> YellowPolicy:
    allowlist_path = str(path or default_yellow_allowlist_path())
    try:
        raw = Path(allowlist_path).read_text(encoding="utf-8")
    except OSError as exc:
        return _disabled_policy(
            allowlist_path,
            "YELLOW_POLICY_DISABLED",
            f"黄色可清理集缺失或不可读：{exc}",
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    if len(raw.encode("utf-8")) > 1024 * 1024:
        return _disabled_policy(
            allowlist_path,
            "YELLOW_POLICY_DISABLED",
            "黄色可清理集文件过大，拒绝加载。",
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        return _disabled_policy(
            allowlist_path,
            "YELLOW_POLICY_DISABLED",
            f"黄色可清理集不是合法 JSON：{exc}",
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    if not isinstance(payload, dict) or payload.get("schema") != YELLOW_ALLOWLIST_SCHEMA:
        return _disabled_policy(
            allowlist_path,
            "YELLOW_POLICY_DISABLED",
            f"黄色可清理集 schema 不识别：{payload.get('schema') if isinstance(payload, dict) else None!r}",
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    version = str(payload.get("version", "") or "").strip()
    policy_id = str(payload.get("policy_id", "") or "").strip()
    policy_version = str(payload.get("policy_version", "") or "").strip()
    rules_version = str(payload.get("rules_version", "") or "")
    rules_hash = str(payload.get("rules_hash", "") or "")
    hash_value = _allowlist_hash(payload)
    if not version or not policy_id or not policy_version:
        return _disabled_policy(
            allowlist_path,
            "YELLOW_POLICY_DISABLED",
            "黄色可清理集缺少 version/policy_id/policy_version。",
            version=version,
            hash_value=hash_value,
            policy_id=policy_id,
            policy_version=policy_version,
            rules_version=rules_version,
            rules_hash=rules_hash,
        )
    if policy_id != YELLOW_POLICY_ID:
        return _disabled_policy(
            allowlist_path,
            "YELLOW_POLICY_DISABLED",
            f"黄色 policy_id 不认识：{policy_id!r}",
            version=version,
            hash_value=hash_value,
            policy_id=policy_id,
            policy_version=policy_version,
            rules_version=rules_version,
            rules_hash=rules_hash,
        )
    if rules_version != snapshot.version or rules_hash != snapshot.hash:
        return _disabled_policy(
            allowlist_path,
            "RULES_CHANGED",
            "规则包已更新，黄色可清理集未更新，黄色清理已禁用。",
            version=version,
            hash_value=hash_value,
            policy_id=policy_id,
            policy_version=policy_version,
            rules_version=rules_version,
            rules_hash=rules_hash,
        )
    declared_hash = str(payload.get("allowlist_hash", "") or "")
    if declared_hash != hash_value:
        return _disabled_policy(
            allowlist_path,
            "YELLOW_POLICY_DISABLED",
            "黄色可清理集 allowlist_hash 与内容不一致。",
            version=version,
            hash_value=hash_value,
            policy_id=policy_id,
            policy_version=policy_version,
            rules_version=rules_version,
            rules_hash=rules_hash,
        )
    entries_raw = payload.get("entries")
    if not isinstance(entries_raw, list):
        return _disabled_policy(
            allowlist_path,
            "YELLOW_POLICY_DISABLED",
            "黄色可清理集 entries 必须是数组。",
            version=version,
            hash_value=hash_value,
            policy_id=policy_id,
            policy_version=policy_version,
            rules_version=rules_version,
            rules_hash=rules_hash,
        )
    rules_by_id = {rule.id: rule for rule in snapshot.rules}
    entries: dict[str, dict] = {}
    errors: list[str] = []
    for raw_entry in entries_raw:
        if not isinstance(raw_entry, dict):
            errors.append("entry 不是对象")
            continue
        rule_id = str(raw_entry.get("rule_id", "") or "")
        action_class = str(raw_entry.get("action_class", "") or "")
        fingerprint = str(raw_entry.get("rule_fingerprint", "") or "")
        if rule_id not in YELLOW_RULE_IDS:
            errors.append(f"不在黄色可清理集（6 条）内：{rule_id!r}")
            continue
        if rule_id in entries:
            errors.append(f"重复规则：{rule_id}")
            continue
        if action_class != YELLOW_ACTION_CLASS:
            errors.append(f"action_class 必须是 {YELLOW_ACTION_CLASS}：{rule_id}")
            continue
        rule = rules_by_id.get(rule_id)
        if rule is None:
            errors.append(f"规则不存在：{rule_id}")
            continue
        if rule.tier.value != "yellow":
            errors.append(f"规则不是黄色：{rule_id}")
            continue
        if fingerprint != rule_fingerprint(rule):
            errors.append(f"规则指纹不一致：{rule_id}")
            continue
        requires = raw_entry.get("requires_closed")
        expected = list(REQUIRED_CLOSED[rule_id])
        if not isinstance(requires, list) or [str(item) for item in requires] != expected:
            errors.append(f"requires_closed 必须固定为 {expected}：{rule_id}")
            continue
        entries[rule_id] = {
            "rule_id": rule_id,
            "action_class": action_class,
            "rule_fingerprint": fingerprint,
            "requires_closed": expected,
            "note": str(raw_entry.get("note", "") or ""),
        }
    if set(entries) != set(YELLOW_RULE_IDS):
        errors.append("黄色可清理集必须完整为 6 条，缺失或多出都拒绝")
    if errors:
        return _disabled_policy(
            allowlist_path,
            "YELLOW_POLICY_DISABLED",
            "黄色可清理集与规则包不一致，黄色清理已禁用：" + "；".join(errors[:5]),
            version=version,
            hash_value=hash_value,
            policy_id=policy_id,
            policy_version=policy_version,
            rules_version=rules_version,
            rules_hash=rules_hash,
            errors=errors,
        )
    return YellowPolicy(
        path=allowlist_path,
        version=version,
        hash_value=hash_value,
        policy_id=policy_id,
        policy_version=policy_version,
        rules_version=rules_version,
        rules_hash=rules_hash,
        entries=entries,
        enabled=True,
        code="OK",
        message=f"黄色可清理集 {version} 已加载（6 条应用缓存）。",
    )


# ---------------------------------------------------------------------------
# application closed check (read-only Toolhelp32)
# ---------------------------------------------------------------------------
class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_ulong),
        ("cntUsage", ctypes.c_ulong),
        ("th32ProcessID", ctypes.c_ulong),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_ulong),
        ("cntThreads", ctypes.c_ulong),
        ("th32ParentProcessID", ctypes.c_ulong),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_ulong),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def list_process_names() -> list[str]:
    if os.name != "nt":
        raise OSError("process enumeration is only available on Windows")
    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    invalid = ctypes.c_void_p(-1).value
    if snapshot == invalid or snapshot in (0, None):
        raise OSError("CreateToolhelp32Snapshot failed")
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        names: list[str] = []
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        if not ok:
            raise OSError("Process32FirstW failed")
        while True:
            names.append(str(entry.szExeFile))
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
        return names
    finally:
        kernel32.CloseHandle(snapshot)


def check_apps(
    exe_names: Iterable[str],
    *,
    enumerator: Optional[Any] = None,
) -> dict:
    wanted = sorted({str(name).strip() for name in exe_names if str(name).strip()}, key=str.lower)
    method = "toolhelp32"
    try:
        names = (enumerator or list_process_names)()
        if not isinstance(names, (list, tuple)):
            raise OSError("process enumerator returned an invalid result")
    except Exception as exc:  # noqa: BLE001 - any failure is unknown, never closed
        return {
            "state": "unknown",
            "checked_at": _now_iso(),
            "process_names": [],
            "method": method,
            "error": f"{type(exc).__name__}: {exc}",
        }
    present = {str(name).lower() for name in names}
    found = [name for name in wanted if name.lower() in present]
    return {
        "state": "running" if found else "closed",
        "checked_at": _now_iso(),
        "process_names": found,
        "method": method,
        "error": "",
    }


def _closed_check(check: dict) -> bool:
    return isinstance(check, dict) and check.get("state") == "closed"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_iso(value: str) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _new_scan_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def _empty_totals() -> dict[str, int]:
    return {
        "bytes": 0,
        "files": 0,
        "dirs": 0,
        "candidate_files": 0,
        "candidate_bytes": 0,
        "denied_dirs": 0,
        "denied_files": 0,
        "errors": 0,
        "reparse_skipped": 0,
        "truncated": 0,
    }


def _empty_summary() -> dict[str, int]:
    return {
        "requested": 0,
        "unique": 0,
        "succeeded": 0,
        "rejected": 0,
        "failed": 0,
        "needs_review": 0,
        "skipped": 0,
        "bytes": 0,
        "batches": 0,
        "batch_size": BATCH_SIZE,
    }


def _status_family(status: str) -> str:
    if status == "planned":
        return "planned"
    if status == "quarantined":
        return "succeeded"
    if status in ("rejected", "failed", "needs_review", "error"):
        return status
    if status in ("skipped", "busy"):
        return "skipped"
    return "error"


def _run_result(
    *,
    kind: str,
    status: str,
    code: str = "",
    message: str = "",
    plan_id: str = "",
    run_id: str = "",
    scan_id: str = "",
    policy: Optional[YellowPolicy] = None,
    started_at: str = "",
    finished_at: str = "",
    items: Optional[list[dict]] = None,
    summary: Optional[dict] = None,
    batches: int = 0,
    app_check: Optional[dict] = None,
    deleted_anything: bool = False,
    bytes_released: int = 0,
) -> dict:
    policy = policy or _disabled_policy("", "", "")
    return {
        "schema": P321_RUN_SCHEMA,
        "kind": kind,
        "status": status,
        "code": code,
        "message": message,
        "plan_id": plan_id,
        "run_id": run_id,
        "scan_id": scan_id,
        "scan_mode": P321_MODE,
        "policy_id": policy.policy_id,
        "policy_version": policy.policy_version,
        "allowlist_version": policy.version,
        "allowlist_hash": policy.hash,
        "rules_version": policy.rules_version,
        "rules_hash": policy.rules_hash,
        "app_check": app_check or {},
        "started_at": started_at or _now_iso(),
        "finished_at": finished_at or _now_iso(),
        "items": list(items or []),
        "summary": dict(summary or _empty_summary()),
        "batches": int(batches),
        "deleted_anything": bool(deleted_anything),
        "bytes_released": int(bytes_released),
    }


# ---------------------------------------------------------------------------
# scan
# ---------------------------------------------------------------------------
def _expand_roots(rule) -> list[str]:
    pattern = prepare_pattern(rule.pattern)
    if rule.match in ("exact", "subtree"):
        return [pattern]
    # glob / glob_subtree: only the pattern's concrete matches become roots.
    return sorted({os.path.abspath(item) for item in glob.glob(pattern, recursive=False) if os.path.isdir(item)})


def _rule_files(rule) -> list[FileRecord]:
    return []


class YellowCleanupService:
    """Read-only scan plus explicit plan/apply over four yellow app caches."""

    def __init__(
        self,
        rules,
        quarantine,
        purge,
        *,
        index_dir: Optional[str] = None,
        allowlist_path: Optional[str] = None,
        policy_loader=None,
        app_checker=None,
    ) -> None:
        self._rules = rules
        self._quarantine = quarantine
        self._purge = purge
        # Injection is for tests only; production always uses the frozen
        # loader and the read-only Toolhelp32 checker.
        self._policy_loader = policy_loader or load_yellow_policy
        self._app_checker = app_checker or check_apps
        self._index_dir = Path(index_dir) if index_dir else default_index_dir()
        self._allowlist_path = str(allowlist_path) if allowlist_path else str(default_yellow_allowlist_path())
        self._lock = threading.RLock()
        self._policy: Optional[YellowPolicy] = None
        self._plans: dict[str, dict] = {}
        self._runs: dict[str, dict] = {}
        self._current_report: Optional[dict] = None
        self._current_index_path = ""
        self.refresh_policy()

    # -- policy ------------------------------------------------------------
    def refresh_policy(self) -> YellowPolicy:
        snapshot = self._rules.snapshot()
        policy = self._policy_loader(snapshot, path=self._allowlist_path)
        with self._lock:
            self._policy = policy
        return policy

    def policy_status(self) -> dict:
        return self.refresh_policy().status()

    def _snapshot(self):
        return self._rules.snapshot()

    def current_scan_id(self) -> str:
        with self._lock:
            return str(self._current_report.get("scan_id", "")) if self._current_report else ""

    # -- scan --------------------------------------------------------------
    def scan(
        self,
        *,
        max_files: int = MAX_SCAN_FILES,
        max_seconds: float = SCAN_TIMEOUT_SECONDS,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict:
        policy = self.refresh_policy()
        started = datetime.now(timezone.utc)
        started_mono = time.monotonic()
        scan_id = _new_scan_id()
        snapshot = self._snapshot()
        totals = _empty_totals()
        categories: dict[str, dict] = {}
        seen: set[str] = set()
        errors: list[str] = []
        status = "complete"
        truncated = False
        cancelled = False
        state = {"files": 0, "entries": 0, "denied": 0, "errors": 0}

        final_path = self._index_dir / f"{scan_id}.yellow.sqlite"
        staging = staging_path(final_path)
        try:
            index = ScanIndex(staging, scan_id=scan_id, create=True)
        except Exception as exc:  # noqa: BLE001
            return self._scan_error(scan_id, policy, started, f"无法创建索引：{exc}")

        def stop() -> bool:
            if cancel_event is not None and cancel_event.is_set():
                return True
            return time.monotonic() - started_mono > max_seconds

        def add_record(record: FileRecord) -> None:
            index.add(record)

        def record_denied(path: str, rule_id: str, category: str, depth: int) -> None:
            totals["denied_dirs"] += 1
            add_record(
                FileRecord(
                    record_id=0,
                    scan_id=scan_id,
                    root_id=rule_id,
                    rule_id=rule_id,
                    category_id=category,
                    path=path,
                    size=0,
                    mtime_ns=0,
                    tier="yellow",
                    status="skipped_denied",
                    reason_code="ACCESS_DENIED",
                    reason_text="拒绝访问，未读取该目录。",
                    depth=depth,
                    is_dir=True,
                )
            )

        try:
            for rule_id in YELLOW_RULE_IDS:
                rule = next((item for item in snapshot.rules if item.id == rule_id), None)
                category = {
                    "rule_id": rule_id,
                    "title": rule.title if rule else rule_id,
                    "root": scan_root_for(rule) if rule else "",
                    "exists": False,
                    "missing": False,
                    "coverage": "complete",
                    "bytes": 0,
                    "files": 0,
                    "candidate_files": 0,
                    "denied_dirs": 0,
                    "reparse_skipped": 0,
                    "truncated": False,
                }
                categories[rule_id] = category
                if rule is None:
                    category["missing"] = True
                    category["coverage"] = "missing"
                    errors.append(f"规则不存在：{rule_id}")
                    continue
                roots = _expand_roots(rule)
                if not roots:
                    category["missing"] = True
                    category["coverage"] = "missing"
                    continue
                for root in roots:
                    if stop():
                        cancelled = True
                        status = "cancelled"
                        break
                    try:
                        root_stat = os.lstat(root)
                    except OSError:
                        category["missing"] = True
                        category["coverage"] = "missing"
                        continue
                    if stat.S_ISLNK(root_stat.st_mode) or bool(
                        getattr(root_stat, "st_file_attributes", 0) & 0x400
                    ):
                        totals["reparse_skipped"] += 1
                        category["reparse_skipped"] += 1
                        category["coverage"] = "partial"
                        continue
                    if not stat.S_ISDIR(root_stat.st_mode):
                        category["missing"] = True
                        category["coverage"] = "missing"
                        continue
                    category["exists"] = True
                    stack: list[tuple[str, int]] = [(root, 0)]
                    while stack:
                        if stop():
                            cancelled = True
                            status = "cancelled"
                            break
                        current, depth = stack.pop()
                        try:
                            with os.scandir(current) as iterator:
                                for entry in iterator:
                                    state["entries"] += 1
                                    if state["entries"] % 256 == 0 and stop():
                                        cancelled = True
                                        status = "cancelled"
                                        break
                                    if state["files"] >= max_files:
                                        truncated = True
                                        status = "partial"
                                        break
                                    try:
                                        st = entry.stat(follow_symlinks=False)
                                    except OSError:
                                        state["denied"] += 1
                                        totals["denied_files"] += 1
                                        category["coverage"] = "partial"
                                        continue
                                    is_dir = stat.S_ISDIR(st.st_mode)
                                    is_reparse = bool(
                                        getattr(st, "st_file_attributes", 0) & 0x400
                                    ) or stat.S_ISLNK(st.st_mode)
                                    if is_reparse:
                                        totals["reparse_skipped"] += 1
                                        category["reparse_skipped"] += 1
                                        category["coverage"] = "partial"
                                        add_record(
                                            FileRecord(
                                                record_id=0,
                                                scan_id=scan_id,
                                                root_id=rule_id,
                                                rule_id=rule_id,
                                                category_id=rule.category,
                                                path=entry.path,
                                                size=0,
                                                mtime_ns=0,
                                                tier="yellow",
                                                status="skipped_reparse",
                                                reason_code="REPARSE",
                                                reason_text="重解析点，不跟随。",
                                                depth=depth + 1,
                                                is_reparse=True,
                                                is_dir=is_dir,
                                            )
                                        )
                                        continue
                                    if is_dir:
                                        totals["dirs"] += 1
                                        if depth >= 64:
                                            truncated = True
                                            status = "partial"
                                            category["coverage"] = "partial"
                                            continue
                                        stack.append((entry.path, depth + 1))
                                        continue
                                    state["files"] += 1
                                    totals["files"] += 1
                                    category["files"] += 1
                                    normalized, error = try_normalize(entry.path)
                                    if normalized is None:
                                        state["errors"] += 1
                                        totals["errors"] += 1
                                        category["coverage"] = "partial"
                                        errors.append(f"{entry.path}: {error}")
                                        continue
                                    verdict = classify(normalized, snapshot.rules, verify_reparse=False)
                                    if verdict.tier.value != "yellow" or verdict.rule_id != rule_id:
                                        category["coverage"] = "partial"
                                        continue
                                    key = normalized.lower()
                                    if key in seen:
                                        continue
                                    seen.add(key)
                                    category["bytes"] += int(st.st_size)
                                    category["candidate_files"] += 1
                                    totals["bytes"] += int(st.st_size)
                                    totals["candidate_files"] += 1
                                    totals["candidate_bytes"] += int(st.st_size)
                                    add_record(
                                        FileRecord(
                                            record_id=0,
                                            scan_id=scan_id,
                                            root_id=rule_id,
                                            rule_id=rule_id,
                                            category_id=rule.category,
                                            path=normalized,
                                            size=int(st.st_size),
                                            mtime_ns=int(st.st_mtime_ns),
                                            tier="yellow",
                                            status="candidate",
                                            reason_code="OK",
                                            reason_text="黄色应用缓存候选；默认不勾选。",
                                            depth=depth + 1,
                                            deletable=False,
                                            auto_select=False,
                                        )
                                    )
                                if cancelled or truncated:
                                    break
                        except PermissionError:
                            record_denied(current, rule_id, rule.category, depth)
                            category["denied_dirs"] += 1
                            category["coverage"] = "partial"
                            state["denied"] += 1
                        except OSError as exc:
                            state["errors"] += 1
                            totals["errors"] += 1
                            category["coverage"] = "partial"
                            errors.append(f"{current}: {exc}")
                        if cancelled or truncated:
                            break
                    if cancelled or truncated:
                        break
                if cancelled or truncated:
                    break
            if truncated:
                status = "partial"
            coverage = "complete"
            if any(
                item["denied_dirs"] or item["reparse_skipped"] or item["truncated"]
                for item in categories.values()
            ) or totals["denied_files"] or totals["errors"] or truncated:
                coverage = "partial"
            finished = datetime.now(timezone.utc)
            report = {
                "schema": P321_SCAN_SCHEMA,
                "scan_id": scan_id,
                "mode": P321_MODE,
                "status": status,
                "coverage": coverage,
                "started_at": started.isoformat(timespec="seconds"),
                "finished_at": finished.isoformat(timespec="seconds"),
                "duration_s": round(time.monotonic() - started_mono, 3),
                "tool_version": TOOL_VERSION,
                "rules_version": snapshot.version,
                "rules_hash": snapshot.hash,
                "policy_id": policy.policy_id,
                "policy_version": policy.policy_version,
                "allowlist_version": policy.version,
                "allowlist_hash": policy.hash,
                "policy_enabled": policy.enabled,
                "totals": totals,
                "categories": list(categories.values()),
                "errors": errors[:200],
                "truncated": truncated,
                "cancelled": cancelled,
                "index_path": "",
                "deleted_anything": False,
            }
            if not policy.enabled:
                # Still return the scan for read-only inspection, but no plan
                # can be created while the policy is disabled.
                report["status"] = "complete" if status == "complete" else status
            if status in ("complete", "partial") and not cancelled:
                index.set_meta_many(
                    {
                        "schema": P321_SCAN_SCHEMA,
                        "mode": P321_MODE,
                        "scan_id": scan_id,
                        "status": status,
                        "coverage": coverage,
                        "started_at": report["started_at"],
                        "finished_at": report["finished_at"],
                        "duration_ms": int(report["duration_s"] * 1000),
                        "rules_version": snapshot.version,
                        "rules_hash": snapshot.hash,
                        "tool_version": TOOL_VERSION,
                        "policy_id": policy.policy_id,
                        "allowlist_hash": policy.hash,
                        "totals": totals,
                    }
                )
                index.finalize({"status": status, "coverage": coverage, "mode": P321_MODE})
                index.close()
                publish_index(staging, final_path)
                report["index_path"] = str(final_path)
                with self._lock:
                    self._current_report = report
                    self._current_index_path = str(final_path)
            else:
                index.close()
                discard_index(staging)
        except Exception as exc:  # noqa: BLE001
            try:
                index.close()
            except Exception:
                pass
            discard_index(staging)
            return self._scan_error(scan_id, policy, started, f"{type(exc).__name__}: {exc}")
        return report

    def _scan_error(self, scan_id: str, policy: YellowPolicy, started: datetime, message: str) -> dict:
        return {
            "schema": P321_SCAN_SCHEMA,
            "scan_id": scan_id,
            "mode": P321_MODE,
            "status": "error",
            "coverage": "none",
            "started_at": started.isoformat(timespec="seconds"),
            "finished_at": _now_iso(),
            "duration_s": 0.0,
            "tool_version": TOOL_VERSION,
            "rules_version": policy.rules_version,
            "rules_hash": policy.rules_hash,
            "policy_id": policy.policy_id,
            "policy_version": policy.policy_version,
            "allowlist_version": policy.version,
            "allowlist_hash": policy.hash,
            "policy_enabled": policy.enabled,
            "totals": _empty_totals(),
            "categories": [],
            "errors": [message],
            "truncated": False,
            "cancelled": False,
            "index_path": "",
            "deleted_anything": False,
        }

    # -- candidates --------------------------------------------------------
    def candidates(
        self,
        *,
        scan_id: Optional[str] = None,
        offset: int = 0,
        limit: int = 200,
        rule_id: Optional[str] = None,
        order: str = "size_desc",
    ) -> dict:
        policy = self.refresh_policy()
        report, index_path = self._resolve_scan(scan_id)
        index = self._open_index(index_path)
        try:
            page = index.page(
                tier="yellow",
                status="candidate",
                rule_id=rule_id,
                offset=offset,
                limit=limit,
                order=order,
                files_only=True,
            )
            facets = index.facets()
            totals = index.totals()
        finally:
            index.close()
        for item in page.get("items", []):
            entry = policy.entry(str(item.get("rule_id", ""))) or {}
            item["allowlisted"] = bool(entry)
            item["action_class"] = entry.get("action_class", "")
            item["requires_closed"] = list(entry.get("requires_closed", []))
            item["deletable"] = False
            item["auto_select"] = False
        page.update(
            {
                "schema": "cleantool.p3.yellow_candidates.v1",
                "scan_id": report.get("scan_id", ""),
                "scan_mode": P321_MODE,
                "policy": policy.status(),
                "facets": facets,
                "totals": totals,
                "deleted_anything": False,
            }
        )
        return page

    def _resolve_scan(self, scan_id: Optional[str]) -> tuple[dict, str]:
        with self._lock:
            report = self._current_report
            index_path = self._current_index_path
        if scan_id:
            if not all(ch.isalnum() or ch in "-_" for ch in scan_id):
                raise YellowCleanupError("BAD_SCAN_ID", "scan_id 不合法。")
            candidate = self._index_dir / f"{scan_id}.yellow.sqlite"
            if not candidate.is_file():
                raise YellowCleanupError("NO_YELLOW_SCAN", "找不到该黄色清理扫描索引。")
            index_path = str(candidate)
            report = self._attach_report(scan_id, candidate)
            with self._lock:
                self._current_report = report
                self._current_index_path = index_path
        if report is None or not index_path:
            raise YellowCleanupError("NO_YELLOW_SCAN", "当前没有黄色清理扫描；请先执行 p321-scan。")
        return report, index_path

    def _attach_report(self, scan_id: str, path: Path) -> dict:
        index = self._open_index(str(path))
        try:
            meta = index.meta()
        finally:
            index.close()
        if str(meta.get("mode", "")) != P321_MODE:
            raise YellowCleanupError("NOT_YELLOW_SCOPE", "该索引不是 P3.2.1 黄色清理范围。")
        if str(meta.get("status", "")) != "complete":
            raise YellowCleanupError("SCAN_NOT_COMPLETE", "该黄色扫描未完成。")
        if str(meta.get("scan_id", "")) != scan_id:
            raise YellowCleanupError("SCAN_CHANGED", "索引 scan_id 不一致。")
        snapshot = self._snapshot()
        if str(meta.get("rules_hash", "")) != snapshot.hash:
            raise YellowCleanupError("RULES_CHANGED", "规则包已更新，该黄色索引已过期。")
        return {
            "scan_id": scan_id,
            "mode": P321_MODE,
            "status": "complete",
            "coverage": str(meta.get("coverage", "partial")),
            "rules_version": str(meta.get("rules_version", snapshot.version)),
            "rules_hash": str(meta.get("rules_hash", snapshot.hash)),
            "policy_id": str(meta.get("policy_id", "")),
            "allowlist_hash": str(meta.get("allowlist_hash", "")),
            "index_path": str(path),
        }

    @staticmethod
    def _open_index(path: str) -> ScanIndex:
        try:
            return ScanIndex(path)
        except Exception as exc:  # noqa: BLE001
            raise YellowCleanupError("INDEX_UNAVAILABLE", f"无法打开索引：{exc}") from exc

    # -- plan --------------------------------------------------------------
    def plan(self, scan_id: str, record_ids: Iterable[int]) -> dict:
        policy = self.refresh_policy()
        started = _now_iso()
        if not policy.enabled:
            return self._plan_rejected(policy, scan_id, started, policy.code or "YELLOW_POLICY_DISABLED", policy.message)
        snapshot = self._snapshot()
        if policy.rules_hash != snapshot.hash:
            return self._plan_rejected(policy, scan_id, started, "RULES_CHANGED", "规则包已更新，黄色清理已暂停。")
        try:
            report, index_path = self._resolve_scan(scan_id)
        except YellowCleanupError as exc:
            return self._plan_rejected(policy, scan_id, started, exc.code, exc.message)
        if report.get("status") != "complete":
            return self._plan_rejected(policy, scan_id, started, "SCAN_NOT_COMPLETE", "黄色扫描未完成，不能生成计划。")
        index = self._open_index(index_path)
        try:
            meta = index.meta()
            if str(meta.get("mode", "")) != P321_MODE or str(meta.get("scan_id", "")) != scan_id:
                return self._plan_rejected(policy, scan_id, started, "INDEX_MODE_MISMATCH", "索引 mode/scan_id 与黄色扫描不一致。")
            ids: list[int] = []
            seen: set[int] = set()
            for value in record_ids:
                try:
                    record_id = int(value)
                except (TypeError, ValueError):
                    return self._plan_rejected(policy, scan_id, started, "INVALID_RECORD_ID", "record_id 必须是整数。")
                if record_id in seen:
                    continue
                seen.add(record_id)
                ids.append(record_id)
            if not ids:
                return self._plan_rejected(policy, scan_id, started, "EMPTY_SELECTION", "没有选择任何文件。")
            if len(ids) > MAX_PLAN_ITEMS:
                return self._plan_rejected(
                    policy, scan_id, started, "TOO_MANY_ITEMS",
                    f"单次最多 {MAX_PLAN_ITEMS} 个文件，本次选择 {len(ids)} 个。",
                )
            items: list[dict] = []
            errors: list[dict] = []
            seen_paths: dict[str, int] = {}
            apps: set[str] = set()
            for record_id in ids:
                record = index.record(record_id)
                if record is None:
                    errors.append({"record_id": record_id, "code": "RECORD_NOT_FOUND", "message": "索引中没有该文件。"})
                    continue
                ok, code, message = self._check_record(record, snapshot, policy, index_path, scan_id)
                if not ok:
                    errors.append({"record_id": record_id, "path": record.path, "code": code, "message": message})
                    continue
                key = record.path.lower()
                first = seen_paths.get(key)
                if first is not None:
                    errors.append({
                        "record_id": record.record_id, "path": record.path, "code": "DUPLICATE_PATH",
                        "message": f"与 record_id {first} 指向同一路径；整份计划已拒绝。",
                    })
                    continue
                seen_paths[key] = record.record_id
                entry = policy.entry(record.rule_id) or {}
                apps.update(entry.get("requires_closed", []))
                items.append({
                    "record_id": record.record_id,
                    "path": record.path,
                    "size": int(record.size),
                    "mtime_ns": int(record.mtime_ns),
                    "rule_id": record.rule_id,
                    "action_class": entry.get("action_class", YELLOW_ACTION_CLASS),
                    "requires_closed": list(entry.get("requires_closed", [])),
                    "note": entry.get("note", ""),
                    "status": "planned",
                })
        finally:
            index.close()
        if errors:
            result = self._plan_rejected(policy, scan_id, started, "INVALID_SELECTION", f"{len(errors)} 个文件未通过校验；整份计划已拒绝，没有移动任何文件。")
            result["item_errors"] = errors[:200]
            return result
        app_check = self._app_checker(sorted(apps))
        if not _closed_check(app_check):
            code = "APP_RUNNING" if app_check.get("state") == "running" else "APP_STATE_UNKNOWN"
            message = (
                "检测到应用正在运行，已拒绝；请关闭应用后重新扫描。"
                if code == "APP_RUNNING"
                else "无法确认应用是否关闭，已拒绝；请关闭应用后重新扫描。"
            )
            result = self._plan_rejected(policy, scan_id, started, code, message)
            result["app_check"] = app_check
            return result
        plan_id = uuid.uuid4().hex
        started_dt = _parse_iso(started) or datetime.now(timezone.utc)
        expires = started_dt + timedelta(seconds=PLAN_TTL_SECONDS)
        summary = {
            "count": len(items),
            "bytes": sum(int(item["size"]) for item in items),
            "batches": (len(items) + BATCH_SIZE - 1) // BATCH_SIZE,
            "batch_size": BATCH_SIZE,
        }
        plan = {
            "schema": P321_PLAN_SCHEMA,
            "status": "planned",
            "code": "OK",
            "message": "计划已生成；尚未移动任何文件。",
            "plan_id": plan_id,
            "created_at": started,
            "expires_at": expires.isoformat(timespec="seconds"),
            "scan_id": scan_id,
            "scan_mode": P321_MODE,
            "index_path": index_path,
            "policy_id": policy.policy_id,
            "policy_version": policy.policy_version,
            "allowlist_version": policy.version,
            "allowlist_hash": policy.hash,
            "rules_version": snapshot.version,
            "rules_hash": snapshot.hash,
            "app_check": app_check,
            "items": items,
            "summary": summary,
            "deleted_anything": False,
        }
        with self._lock:
            self._plans[plan_id] = plan
        return plan

    def _plan_rejected(self, policy: YellowPolicy, scan_id: str, started: str, code: str, message: str) -> dict:
        return {
            "schema": P321_PLAN_SCHEMA,
            "status": "rejected",
            "code": code,
            "message": message,
            "plan_id": "",
            "created_at": started,
            "expires_at": "",
            "scan_id": scan_id,
            "scan_mode": P321_MODE,
            "index_path": "",
            "policy_id": policy.policy_id,
            "policy_version": policy.policy_version,
            "allowlist_version": policy.version,
            "allowlist_hash": policy.hash,
            "rules_version": policy.rules_version,
            "rules_hash": policy.rules_hash,
            "app_check": {},
            "items": [],
            "summary": {"count": 0, "bytes": 0, "batches": 0, "batch_size": BATCH_SIZE},
            "deleted_anything": False,
        }

    def _check_record(
        self,
        record: FileRecord,
        snapshot,
        policy: YellowPolicy,
        index_path: str,
        expected_scan_id: str,
    ) -> tuple[bool, str, str]:
        if record.scan_id != expected_scan_id:
            return False, "SCAN_CHANGED", "记录不属于当前黄色扫描。"
        if record.status != "candidate":
            return False, "NOT_CANDIDATE", f"记录状态为 {record.status}，不是候选。"
        if record.tier != "yellow" or record.is_dir:
            return False, "NOT_YELLOW_FILE", "记录不是黄色普通文件。"
        if record.is_reparse:
            return False, "REPARSE", "记录是重解析点，不跟随。"
        rule = next((item for item in snapshot.rules if item.id == record.rule_id), None)
        if rule is None:
            return False, "RULE_MISSING", "规则已不存在。"
        entry = policy.entry(rule.id)
        if entry is None:
            return False, "NOT_IN_YELLOW_ALLOWLIST", "规则不在黄色可清理集中。"
        if rule.tier.value != "yellow":
            return False, "RULE_NOT_YELLOW", "规则不是黄色。"
        if entry.get("rule_fingerprint") != rule_fingerprint(rule):
            return False, "FINGERPRINT_CHANGED", "规则指纹已变化。"
        normalized, error = try_normalize(record.path)
        if normalized is None:
            return False, "PATH_INVALID", f"路径无法规范化：{error}"
        roots = _expand_roots(rule)
        if not any(is_under(normalized, root) for root in roots):
            return False, "OUTSIDE_RULE_ROOT", "路径不在规则扫描根下。"
        verdict = classify(normalized, snapshot.rules, verify_reparse=True)
        if verdict.tier.value != "yellow" or verdict.rule_id != rule.id:
            return False, "RECLASSIFIED", f"当前分类为 {verdict.tier.value}/{verdict.rule_id}，不再是该黄色规则。"
        quarantine_root = str(getattr(self._quarantine, "root", "") or "")
        if quarantine_root and is_under(normalized, quarantine_root):
            return False, "QUARANTINE_INTERNAL", "路径位于隔离区内。"
        index_dir = str(Path(index_path).parent)
        if is_under(normalized, index_dir):
            return False, "INDEX_INTERNAL", "路径位于工具索引目录内。"
        try:
            st = os.lstat(normalized)
        except OSError as exc:
            return False, "STAT_FAILED", f"无法读取文件属性：{exc}"
        if stat.S_ISLNK(st.st_mode) or stat.S_ISDIR(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return False, "NOT_REGULAR_FILE", "不是普通文件。"
        if bool(getattr(st, "st_file_attributes", 0) & 0x400):
            return False, "REPARSE", "文件带重解析属性。"
        if int(st.st_size) != int(record.size) or int(st.st_mtime_ns) != int(record.mtime_ns):
            return False, "STALE", "文件在扫描后已变化，请重新扫描。"
        return True, "OK", ""

    # -- apply -------------------------------------------------------------
    def apply(
        self,
        plan_id: str,
        *,
        apply: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict:
        policy = self.refresh_policy()
        started = _now_iso()
        with self._lock:
            plan = self._plans.get(plan_id)
        if plan is None:
            return _run_result(kind="quarantine", status="rejected", code="PLAN_NOT_FOUND", message="计划不存在或已被替换；请重新生成计划。", plan_id=plan_id)
        if not policy.enabled:
            return self._reject_run(plan, policy, "YELLOW_POLICY_DISABLED", policy.message, started)
        expires = _parse_iso(plan.get("expires_at", ""))
        if expires is None or datetime.now(timezone.utc) > expires:
            return self._reject_run(plan, policy, "PLAN_EXPIRED", "计划已过期；请重新生成计划。", started)
        with self._lock:
            report = self._current_report
            index_path = self._current_index_path
        if report is None or report.get("scan_id") != plan["scan_id"] or index_path != plan["index_path"]:
            return self._reject_run(plan, policy, "SCAN_CHANGED", "扫描索引已变化；整份计划拒绝，不执行半批。", started)
        snapshot = self._snapshot()
        if policy.rules_hash != snapshot.hash or plan["rules_hash"] != snapshot.hash:
            return self._reject_run(plan, policy, "RULES_CHANGED", "规则包已变化；整份计划拒绝。", started)
        if plan["allowlist_hash"] != policy.hash:
            return self._reject_run(plan, policy, "ALLOWLIST_CHANGED", "黄色可清理集已变化；整份计划拒绝。", started)
        app_check = self._app_checker(
            sorted({name for item in plan["items"] for name in item.get("requires_closed", [])})
        )
        if not _closed_check(app_check):
            code = "APP_RUNNING" if app_check.get("state") == "running" else "APP_STATE_UNKNOWN"
            return self._reject_run(plan, policy, code, "应用未关闭或无法确认；整批拒绝，0 移动。", started, app_check=app_check)
        if not apply:
            items = [
                {**item, "batch_index": index // BATCH_SIZE + 1, "status": "planned"}
                for index, item in enumerate(plan["items"])
            ]
            summary = _empty_summary()
            summary.update({"requested": len(items), "unique": len(items), "bytes": sum(int(i["size"]) for i in items), "batches": (len(items) + BATCH_SIZE - 1) // BATCH_SIZE})
            return _run_result(
                kind="quarantine", status="planned", code="OK",
                message=f"将把 {len(items)} 个文件移入黄色隔离区；这是预览，没有移动任何文件。",
                plan_id=plan_id, scan_id=plan["scan_id"], policy=policy,
                started_at=started, finished_at=_now_iso(), items=items, summary=summary,
                batches=summary["batches"], app_check=app_check,
            )
        index = self._open_index(index_path)
        valid: list[dict] = []
        try:
            for item in plan["items"]:
                record = index.record(int(item["record_id"]))
                if record is None:
                    return self._reject_run(plan, policy, "RECORD_NOT_FOUND", "执行前索引记录不存在；整份计划拒绝。", started, app_check=app_check)
                ok, code, message = self._check_record(record, snapshot, policy, index_path, plan["scan_id"])
                if not ok:
                    return self._reject_run(plan, policy, code or "INVALID_SELECTION", f"执行前校验失败：{message}；整份计划拒绝。", started, app_check=app_check)
                valid.append({**item, "path": record.path, "size": int(record.size), "mtime_ns": int(record.mtime_ns)})
        finally:
            index.close()
        run_id = uuid.uuid4().hex
        items_out: list[dict] = []
        executed_batches = 0
        stopped = ""
        for offset in range(0, len(valid), BATCH_SIZE):
            batch_no = offset // BATCH_SIZE + 1
            if stopped:
                for item in valid[offset:]:
                    items_out.append({**item, "batch_index": batch_no, "status": "skipped", "code": stopped, "message": "前序批次需要检查，后续未执行。"})
                break
            if cancel_event is not None and cancel_event.is_set():
                stopped = "CANCELLED"
                for item in valid[offset:]:
                    items_out.append({**item, "batch_index": batch_no, "status": "skipped", "code": stopped, "message": "用户取消，后续未执行。"})
                break
            app_batch = self._app_checker(
                sorted({name for item in valid[offset:offset + BATCH_SIZE] for name in item.get("requires_closed", [])})
            )
            if not _closed_check(app_batch):
                stopped = "APP_RUNNING" if app_batch.get("state") == "running" else "APP_STATE_UNKNOWN"
                for item in valid[offset:]:
                    items_out.append({**item, "batch_index": batch_no, "status": "skipped", "code": stopped, "message": "应用未关闭或无法确认，后续未执行。"})
                break
            executed_batches += 1
            batch = valid[offset:offset + BATCH_SIZE]
            for position, item in enumerate(batch):
                if cancel_event is not None and cancel_event.is_set():
                    stopped = "CANCELLED"
                current = self._app_checker(item.get("requires_closed", []))
                if not stopped and not _closed_check(current):
                    stopped = "APP_RUNNING" if current.get("state") == "running" else "APP_STATE_UNKNOWN"
                if stopped:
                    reason = (
                        "用户取消，未执行。"
                        if stopped == "CANCELLED"
                        else "应用在移动前未关闭，未执行。"
                    )
                    for rest in batch[position:]:
                        items_out.append({**rest, "batch_index": batch_no, "status": "skipped", "code": stopped, "message": reason})
                    for rest in valid[offset + BATCH_SIZE:]:
                        items_out.append({**rest, "batch_index": batch_no + 1, "status": "skipped", "code": stopped, "message": "前序批次需要检查，后续未执行。"})
                    break
                result = self._quarantine.quarantine_file(
                    item["path"], apply=True,
                    metadata={"action_class": item.get("action_class", YELLOW_ACTION_CLASS), "app_closed_check": current},
                )
                entry = result.get("entry") if isinstance(result.get("entry"), dict) else {}
                status = str(result.get("status", "error"))
                if status == "quarantined":
                    item_status = "quarantined"
                elif status == "rejected":
                    item_status = "rejected"
                elif status == "needs_review":
                    item_status = "needs_review"
                elif status == "failed":
                    item_status = "failed"
                    stopped = "MOVE_FAILED"
                else:
                    item_status = "failed"
                items_out.append({**item, "batch_index": batch_no, "status": item_status, "code": str(result.get("code", "")), "message": str(result.get("message", "")), "entry_id": str(entry.get("entry_id", "")), "quarantine_path": str(entry.get("quarantine_path", "")), "result": result})
                if stopped:
                    for rest in batch[position + 1:]:
                        items_out.append({**rest, "batch_index": batch_no, "status": "skipped", "code": stopped, "message": "前序条目需要检查，未执行。"})
                    for rest in valid[offset + BATCH_SIZE:]:
                        items_out.append({**rest, "batch_index": batch_no + 1, "status": "skipped", "code": stopped, "message": "前序批次需要检查，后续未执行。"})
                    break
            if stopped:
                break
        summary = self._summarize(items_out)
        succeeded = summary["succeeded"]
        if succeeded == 0:
            status = "rejected"
            code = "NO_ITEM_QUARANTINED"
            message = "没有任何文件被隔离；请查看逐条原因。"
        elif succeeded < summary["requested"]:
            status = "partial"
            code = "PARTIAL"
            message = f"已隔离 {succeeded} 个，未隔离 {summary['requested'] - succeeded} 个；尚未释放空间。"
        else:
            status = "completed"
            code = "OK"
            message = f"已隔离 {succeeded} 个文件；尚未释放空间，72 小时内可回档。"
        result = _run_result(
            kind="quarantine", status=status, code=code, message=message,
            plan_id=plan_id, run_id=run_id, scan_id=plan["scan_id"], policy=policy,
            started_at=started, finished_at=_now_iso(), items=items_out, summary=summary,
            batches=executed_batches, app_check=app_check, deleted_anything=False,
        )
        with self._lock:
            self._runs[run_id] = result
        return result

    def _reject_run(self, plan: dict, policy: YellowPolicy, code: str, message: str, started: str, *, app_check: Optional[dict] = None) -> dict:
        return _run_result(
            kind="quarantine", status="rejected", code=code, message=message,
            plan_id=str(plan.get("plan_id", "")), scan_id=str(plan.get("scan_id", "")),
            policy=policy, started_at=started, finished_at=_now_iso(), app_check=app_check,
        )

    @staticmethod
    def _summarize(items: list[dict]) -> dict:
        summary = _empty_summary()
        summary["requested"] = len(items)
        summary["unique"] = len(items)
        summary["batches"] = len({item.get("batch_index") for item in items if item.get("batch_index")})
        for item in items:
            family = _status_family(str(item.get("status", "")))
            if family in summary:
                summary[family] += 1
            if item.get("status") == "quarantined":
                summary["bytes"] += int(item.get("size", 0) or 0)
        return summary

    # -- restore / undo / release -----------------------------------------
    def undo_run(self, run_id: str, *, apply: bool = False) -> dict:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            return _run_result(kind="undo", status="rejected", code="RUN_NOT_FOUND", message="本次运行记录不存在；只能撤销当前进程内的隔离运行。")
        entry_ids = [item["entry_id"] for item in run.get("items", []) if item.get("status") == "quarantined" and item.get("entry_id")]
        if not entry_ids:
            return _run_result(kind="undo", status="rejected", code="NOTHING_TO_UNDO", message="本次运行没有仍为 quarantined 的条目可撤销。", plan_id=run.get("plan_id", ""), scan_id=run.get("scan_id", ""))
        if not apply:
            summary = _empty_summary()
            summary.update({"requested": len(entry_ids), "unique": len(entry_ids)})
            return _run_result(kind="undo", status="planned", code="OK", message=f"将恢复本次运行的 {len(entry_ids)} 个隔离条目；这是预览。", plan_id=run.get("plan_id", ""), scan_id=run.get("scan_id", ""), summary=summary)
        return self._restore_ids(entry_ids, apply=True, kind="undo")

    def restore_entries(self, entry_ids: Iterable[str], *, apply: bool = False) -> dict:
        ids = [str(item) for item in entry_ids if str(item)]
        if not apply:
            summary = _empty_summary()
            summary.update({"requested": len(ids), "unique": len(ids)})
            return _run_result(kind="restore", status="planned", code="OK", message=f"将恢复 {len(ids)} 个黄色隔离条目；这是预览。", summary=summary)
        return self._restore_ids(ids, apply=True, kind="restore")

    def _restore_ids(self, entry_ids: list[str], *, apply: bool, kind: str) -> dict:
        items: list[dict] = []
        for entry_id in entry_ids[:MAX_PLAN_ITEMS]:
            result = self._quarantine.restore(entry_id, apply=apply)
            items.append({"entry_id": entry_id, "status": str(result.get("status", "error")), "code": str(result.get("code", "")), "message": str(result.get("message", "")), "result": result})
        summary = _empty_summary()
        summary["requested"] = len(items)
        summary["unique"] = len(items)
        for item in items:
            if item["status"] == "restored":
                summary["succeeded"] += 1
            elif item["status"] == "rejected":
                summary["rejected"] += 1
            elif item["status"] == "failed":
                summary["failed"] += 1
            elif item["status"] == "needs_review":
                summary["needs_review"] += 1
            else:
                summary["skipped"] += 1
        status = "completed" if summary["succeeded"] == len(items) else ("rejected" if summary["succeeded"] == 0 else "partial")
        return _run_result(kind=kind, status=status, code="OK" if status == "completed" else "PARTIAL", message=f"已恢复 {summary['succeeded']} 个条目。", items=items, summary=summary, deleted_anything=False)

    def release_entries(self, entry_ids: Iterable[str], *, apply: bool = False, confirm: str = "") -> dict:
        ids = [str(item) for item in entry_ids if str(item)]
        if apply and confirm != "释放":
            return _run_result(kind="release", status="rejected", code="CONFIRM_REQUIRED", message="永久释放必须输入固定确认词“释放”。")
        if not apply:
            results = []
            for entry_id in ids:
                results.append(self._purge.purge_entry(entry_id, apply=False))
            return _run_result(kind="release", status="planned", code="OK", message=f"将永久释放 {len(results)} 个黄色隔离条目；这是预览，没有删除任何文件。", items=results, summary=_empty_summary())
        items: list[dict] = []
        for entry_id in ids:
            result = self._purge.purge_entry(entry_id, apply=True)
            items.append({"entry_id": entry_id, "status": str(result.get("status", "error")), "result": result, "bytes_released": int(result.get("bytes_released", 0) or 0)})
        summary = _empty_summary()
        summary["requested"] = len(items)
        summary["unique"] = len(items)
        released = 0
        deleted = False
        for item in items:
            if item["status"] == "purged":
                summary["succeeded"] += 1
                released += item["bytes_released"]
                deleted = True
            else:
                summary["rejected"] += 1
        status = "completed" if summary["succeeded"] == len(items) else ("rejected" if summary["succeeded"] == 0 else "partial")
        return _run_result(kind="release", status=status, code="OK" if status == "completed" else "PARTIAL", message=f"已释放 {summary['succeeded']} 个条目，{released} 字节。", items=items, summary=summary, deleted_anything=deleted, bytes_released=released)

    # -- status ------------------------------------------------------------
    def status(self) -> dict:
        policy = self.refresh_policy()
        summary = self._quarantine.summary() if hasattr(self._quarantine, "summary") else {}
        current = self.current_scan_id()
        app_check = self._app_checker(("chrome.exe", "Code.exe"))
        return {
            "schema": "cleantool.p3.yellow_status.v1",
            "policy": policy.status(),
            "current_scan_id": current,
            "quarantine_root": str(getattr(self._quarantine, "root", "") or ""),
            "summary": summary,
            "app_check": app_check,
            "can_plan": bool(policy.enabled and current and _closed_check(app_check)),
            "deleted_anything": False,
        }

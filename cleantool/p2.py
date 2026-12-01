"""P2 product layer: release allowlist, explicit plan, batched quarantine.

Boundaries (docs/P2_SPEC.md):
- P2 is not a fifth risk tier.  The four P0 tiers still come from
  cleantool.paths.classify; RED > YELLOW > GREEN > UNKNOWN is unchanged.
- P2 only accepts a published index with mode=p2_cleanup and record_id values.
  It never accepts arbitrary paths, directories, wildcards, or P1 indexes.
- P2 does not reimplement moving/deleting.  Quarantine and release go through
  the existing BatchService / QuarantineService / PurgeService.
- Every check fails closed: allowlist, rules hash, environment, index, record.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import stat
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .index import ScanIndex
from .models import FileRecord, Rule, ScanReportV2
from .paths import classify, is_under, normcase, scan_root_for, try_normalize
from .quarantine import QuarantineService
from .resources import is_packaged, resource_path

P2_ALLOWLIST_SCHEMA = "cleantool.p2.allowlist.v1"
P2_PLAN_SCHEMA = "cleantool.p2.plan.v1"
P2_RUN_SCHEMA = "cleantool.p2.run.v1"
P2_MODE = "p2_cleanup"

MAX_PLAN_ITEMS = 2000
PLAN_TTL_SECONDS = 600
BATCH_SIZE = 100

P2_EXCLUDED_RULES = frozenset(
    {
        "GREEN-WINDOWS-TEMP",
        "GREEN-WINDOWS-SYSTEMTEMP",
        "GREEN-MINIDUMP",
        "GREEN-MEMORY-DMP",
        "GREEN-WER-PROGRAMDATA-ARCHIVE",
        "GREEN-WER-PROGRAMDATA-QUEUE",
        "GREEN-LIVEKERNEL",
    }
)

ACTION_CLASS_A = frozenset(
    {
        "GREEN-USER-TEMP",
        "GREEN-THUMBCACHE",
        "GREEN-ICONCACHE",
        "GREEN-NVIDIA-DXCACHE",
        "GREEN-NVIDIA-GLCACHE",
        "GREEN-NVIDIA-COMPUTE",
        "GREEN-D3DSCACHE",
        "GREEN-AMD-DXCACHE",
        "GREEN-AMD-GLCACHE",
        "GREEN-INTEL-SHADER",
    }
)

_APP_PREFIXES = (
    ("GREEN-CHROME-", "Chrome"),
    ("GREEN-EDGE-", "Edge"),
    ("GREEN-BRAVE-", "Brave"),
    ("GREEN-VIVALDI-", "Vivaldi"),
    ("GREEN-OPERA-LOCAL-", "Opera"),
    ("GREEN-OPERA-", "Opera"),
    ("GREEN-FIREFOX-", "Firefox"),
    ("GREEN-SLACK-", "Slack"),
    ("GREEN-DISCORD-", "Discord"),
    ("GREEN-NOTION-", "Notion"),
    ("GREEN-VSCODE-", "VS Code"),
    ("GREEN-TEAMS-", "Teams"),
    ("GREEN-POSTMAN-", "Postman"),
    ("GREEN-OBSIDIAN-", "Obsidian"),
    ("GREEN-FIGMA-", "Figma"),
)


class P2Error(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(text: str) -> Optional[datetime]:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if value.tzinfo is None:
        return None
    return value.astimezone(timezone.utc)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def rule_fingerprint(rule: Rule) -> str:
    return _sha256_text(
        _canonical(
            {
                "id": rule.id,
                "tier": rule.tier.value,
                "pattern": rule.pattern,
                "match": rule.match,
                "excludes": sorted(rule.excludes or ()),
                "deletable": bool(rule.deletable),
                "p0_actionable": bool(rule.p0_actionable),
            }
        )
    )


def allowlist_hash(payload: dict) -> str:
    subset = {
        "schema": payload.get("schema", ""),
        "version": payload.get("version", ""),
        "rules_version": payload.get("rules_version", ""),
        "rules_hash": payload.get("rules_hash", ""),
        "entries": payload.get("entries", []),
    }
    return _sha256_text(_canonical(subset))


def action_class_for(rule_id: str) -> str:
    return "A" if rule_id in ACTION_CLASS_A else "B"


def app_name_for(rule_id: str) -> str:
    for prefix, name in _APP_PREFIXES:
        if rule_id.startswith(prefix):
            return name
    return ""


# ---------------------------------------------------------------------------
# environment
# ---------------------------------------------------------------------------
def _is_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return True


def _volume_fs(root: str) -> str:
    try:
        fs = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root), None, 0, None, None, None, fs, len(fs)
        )
        return fs.value.upper() if ok else ""
    except Exception:
        return ""


class _WTS_SESSION_INFO(ctypes.Structure):
    _fields_ = [
        ("SessionId", ctypes.c_ulong),
        ("pWinStationName", ctypes.c_wchar_p),
        ("State", ctypes.c_int),
    ]


def _active_session_count() -> Optional[int]:
    try:
        wtsapi = ctypes.windll.wtsapi32
        count = ctypes.c_ulong(0)
        pointer = ctypes.POINTER(_WTS_SESSION_INFO)()
        if not wtsapi.WTSEnumerateSessionsW(
            None, 0, 1, ctypes.byref(pointer), ctypes.byref(count)
        ):
            return None
        try:
            active = 0
            for index in range(int(count.value)):
                if int(pointer[index].State) == 0:
                    active += 1
            return active
        finally:
            wtsapi.WTSFreeMemory(pointer)
    except Exception:
        return None


def _vm_hint() -> str:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS"
        ) as key:
            values = []
            for name in ("SystemManufacturer", "SystemProductName"):
                try:
                    values.append(str(winreg.QueryValueEx(key, name)[0]))
                except OSError:
                    pass
        text = " ".join(values).lower()
        for marker in ("vmware", "virtualbox", "hyper-v", "qemu", "xen", "parallels"):
            if marker in text:
                return marker
    except Exception:
        pass
    return ""


def inspect_environment(overrides: Optional[dict] = None) -> dict:
    if overrides is not None:
        result = {
            "ok": bool(overrides.get("ok", False)),
            "issues": [str(item) for item in overrides.get("issues", [])],
            "warnings": [str(item) for item in overrides.get("warnings", [])],
            "details": dict(overrides.get("details", {})),
        }
        return result

    details: dict[str, Any] = {}
    issues: list[str] = []
    warnings: list[str] = []
    windows = os.name == "nt" and sys.platform == "win32"
    details["windows"] = bool(windows)
    machine = platform.machine().lower()
    details["machine"] = machine
    details["x64"] = machine in ("amd64", "x86_64")
    try:
        version = sys.getwindowsversion()
        details["os_version"] = f"{version.major}.{version.minor}.{version.build}"
        details["build"] = int(version.build)
    except Exception:
        details["os_version"] = ""
        details["build"] = 0
    details["elevated"] = _is_elevated()
    details["c_drive_ntfs"] = _volume_fs("C:\\") == "NTFS"
    local = os.environ.get("LOCALAPPDATA", "")
    details["localappdata"] = local
    details["localappdata_on_c"] = bool(local and os.path.splitdrive(local)[0].upper() == "C:")
    domain = os.environ.get("USERDOMAIN", "")
    computer = os.environ.get("COMPUTERNAME", "")
    details["user_domain"] = domain
    details["computer_name"] = computer
    details["domain_joined"] = bool(
        domain and domain.upper() != computer.upper() and domain.upper() != "WORKGROUP"
    )
    details["azure_ad"] = "AZUREAD" in domain.upper()
    sessions = _active_session_count()
    details["active_sessions"] = sessions
    details["vm"] = _vm_hint()

    if not windows:
        issues.append("不是 Windows")
    if not details["x64"]:
        issues.append("不是 x64 架构")
    build = int(details["build"] or 0)
    if build and build < 19045:
        issues.append("Windows 版本低于 10 22H2 / 11 22H2")
    if details["elevated"]:
        issues.append("当前以管理员权限运行")
    if not details["c_drive_ntfs"]:
        issues.append("C: 不是 NTFS 或无法确认")
    if not details["localappdata_on_c"]:
        issues.append("LOCALAPPDATA 不在本机 C:")
    if details["domain_joined"] or details["azure_ad"]:
        issues.append("设备已加入域 / Azure AD")
    if sessions is not None and sessions > 1:
        issues.append("检测到多个交互会话")
    if details["vm"]:
        issues.append(f"检测到虚拟化特征（{details['vm']}）；首批公测不支持虚拟机")

    return {"ok": not issues, "issues": issues, "warnings": warnings, "details": details}


# ---------------------------------------------------------------------------
# allowlist / policy
# ---------------------------------------------------------------------------
class P2Policy:
    def __init__(
        self,
        *,
        path: str,
        version: str = "",
        hash_value: str = "",
        rules_version: str = "",
        rules_hash: str = "",
        entries: Optional[dict[str, dict]] = None,
        enabled: bool = False,
        code: str = "",
        message: str = "",
        environment: Optional[dict] = None,
        errors: Optional[list[str]] = None,
    ) -> None:
        self.path = path
        self.version = version
        self.hash = hash_value
        self.rules_version = rules_version
        self.rules_hash = rules_hash
        self.entries = dict(entries or {})
        self.enabled = bool(enabled)
        self.code = code
        self.message = message
        self.environment = environment or {}
        self.errors = list(errors or [])

    def status(self) -> dict:
        counts = {"A": 0, "B": 0}
        for entry in self.entries.values():
            key = entry.get("action_class", "B")
            counts[key] = counts.get(key, 0) + 1
        return {
            "schema": P2_ALLOWLIST_SCHEMA,
            "path": self.path,
            "enabled": self.enabled,
            "code": self.code,
            "message": self.message,
            "version": self.version,
            "hash": self.hash,
            "rules_version": self.rules_version,
            "rules_hash": self.rules_hash,
            "entries": len(self.entries),
            "action_classes": counts,
            "environment": self.environment,
            "errors": list(self.errors),
        }

    def green_rules(self, snapshot) -> list[Rule]:
        if not self.enabled:
            return []
        return [
            rule
            for rule in snapshot.green_rules
            if rule.id in self.entries and rule.id not in P2_EXCLUDED_RULES
        ]

    def entry(self, rule_id: str) -> Optional[dict]:
        return self.entries.get(rule_id) if self.enabled else None


def default_allowlist_path() -> Path:
    if not is_packaged():
        override = os.environ.get("CLEANTOOL_P2_ALLOWLIST")
        if override:
            return Path(override)
    return resource_path("release") / "p2_allowlist.json"


def _disabled_policy(
    path: str,
    code: str,
    message: str,
    *,
    environment: Optional[dict] = None,
    version: str = "",
    hash_value: str = "",
    rules_version: str = "",
    rules_hash: str = "",
    errors: Optional[list[str]] = None,
) -> P2Policy:
    return P2Policy(
        path=path,
        version=version,
        hash_value=hash_value,
        rules_version=rules_version,
        rules_hash=rules_hash,
        enabled=False,
        code=code,
        message=message,
        environment=environment,
        errors=errors,
    )


def load_policy(
    snapshot,
    *,
    path: Optional[str] = None,
    environment: Optional[dict] = None,
) -> P2Policy:
    allowlist_path = str(path or default_allowlist_path())
    env = environment if environment is not None else inspect_environment()
    if not env.get("ok", False):
        return _disabled_policy(
            allowlist_path,
            "ENVIRONMENT_UNSUPPORTED",
            "当前环境不满足 P2 公测范围，清理已禁用；只读功能可用。",
            environment=env,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    try:
        st = Path(allowlist_path).stat()
    except OSError as exc:
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_MISSING",
            f"P2 可清理集缺失或不可读：{exc}",
            environment=env,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    if st.st_size > 4 * 1024 * 1024:
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_TOO_LARGE",
            "P2 可清理集文件过大，拒绝加载。",
            environment=env,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    try:
        raw = Path(allowlist_path).read_text(encoding="utf-8")
    except OSError as exc:
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_MISSING",
            f"P2 可清理集缺失或不可读：{exc}",
            environment=env,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    if len(raw.encode("utf-8")) > 4 * 1024 * 1024:
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_TOO_LARGE",
            "P2 可清理集文件过大，拒绝加载。",
            environment=env,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_INVALID_JSON",
            f"P2 可清理集不是合法 JSON：{exc}",
            environment=env,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    if not isinstance(payload, dict):
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_INVALID",
            "P2 可清理集顶层必须是对象。",
            environment=env,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    if payload.get("schema") != P2_ALLOWLIST_SCHEMA:
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_SCHEMA_UNKNOWN",
            f"P2 可清理集 schema 不识别：{payload.get('schema')!r}",
            environment=env,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    version = str(payload.get("version", "") or "").strip()
    rules_version = str(payload.get("rules_version", "") or "")
    rules_hash = str(payload.get("rules_hash", "") or "")
    hash_value = allowlist_hash(payload)
    if not version:
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_VERSION_MISSING",
            "P2 可清理集缺少版本号，拒绝加载。",
            environment=env,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
    if rules_version != snapshot.version or rules_hash != snapshot.hash:
        return _disabled_policy(
            allowlist_path,
            "RULES_CHANGED",
            "规则包已更新，但 P2 可清理集未更新，清理已暂停；请更新程序或等待新版本。",
            environment=env,
            version=version,
            hash_value=hash_value,
            rules_version=rules_version,
            rules_hash=rules_hash,
        )
    entries_raw = payload.get("entries")
    if not isinstance(entries_raw, list):
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_ENTRIES_INVALID",
            "P2 可清理集 entries 必须是数组。",
            environment=env,
            version=version,
            hash_value=hash_value,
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
        action_class = str(raw_entry.get("action_class", "") or "").upper()
        fingerprint = str(raw_entry.get("rule_fingerprint", "") or "")
        if not rule_id or action_class not in ("A", "B"):
            errors.append(f"entry 字段无效：{raw_entry!r}")
            continue
        if rule_id in entries:
            errors.append(f"重复规则：{rule_id}")
            continue
        if rule_id in P2_EXCLUDED_RULES:
            errors.append(f"不允许开放的规则：{rule_id}")
            continue
        rule = rules_by_id.get(rule_id)
        if rule is None:
            errors.append(f"规则不存在：{rule_id}")
            continue
        if rule.tier.value != "green" or not rule.deletable or not rule.p0_actionable:
            errors.append(f"规则不是可操作绿区：{rule_id}")
            continue
        if fingerprint != rule_fingerprint(rule):
            errors.append(f"规则指纹不一致：{rule_id}")
            continue
        if action_class_for(rule_id) != action_class:
            errors.append(f"动作级别与发布定义不一致：{rule_id}")
            continue
        entries[rule_id] = {
            "rule_id": rule_id,
            "action_class": action_class,
            "rule_fingerprint": fingerprint,
            "note": str(raw_entry.get("note", "") or ""),
        }
    if errors:
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_RULE_MISMATCH",
            "P2 可清理集与规则包不一致，清理已禁用：" + "；".join(errors[:5]),
            environment=env,
            version=version,
            hash_value=hash_value,
            rules_version=rules_version,
            rules_hash=rules_hash,
            errors=errors,
        )
    if not entries:
        return _disabled_policy(
            allowlist_path,
            "ALLOWLIST_EMPTY",
            "P2 可清理集为空，清理已禁用。",
            environment=env,
            version=version,
            hash_value=hash_value,
            rules_version=rules_version,
            rules_hash=rules_hash,
        )
    return P2Policy(
        path=allowlist_path,
        version=version,
        hash_value=hash_value,
        rules_version=rules_version,
        rules_hash=rules_hash,
        entries=entries,
        enabled=True,
        code="OK",
        message=f"P2 可清理集 {version} 已加载（{len(entries)} 条）。",
        environment=env,
    )


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------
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


def _run_result(
    *,
    kind: str,
    status: str,
    code: str = "",
    message: str = "",
    plan_id: str = "",
    run_id: str = "",
    scan_id: str = "",
    rules_version: str = "",
    rules_hash: str = "",
    allowlist_version: str = "",
    allowlist_hash: str = "",
    started_at: str = "",
    finished_at: str = "",
    items: Optional[list[dict]] = None,
    summary: Optional[dict] = None,
    batches: int = 0,
    deleted_anything: bool = False,
    bytes_released: int = 0,
) -> dict:
    return {
        "schema": P2_RUN_SCHEMA,
        "kind": kind,
        "status": status,
        "code": code,
        "message": message,
        "plan_id": plan_id,
        "run_id": run_id,
        "scan_id": scan_id,
        "scan_mode": P2_MODE,
        "rules_version": rules_version,
        "rules_hash": rules_hash,
        "allowlist_version": allowlist_version,
        "allowlist_hash": allowlist_hash,
        "started_at": started_at,
        "finished_at": finished_at,
        "items": list(items or []),
        "summary": dict(summary or _empty_summary()),
        "batches": int(batches),
        "deleted_anything": bool(deleted_anything),
        "bytes_released": int(bytes_released),
    }


class P2CleanupService:
    """Plan/apply wrapper over BatchService; no move or delete primitive here."""

    def __init__(
        self,
        rules,
        batch,
        quarantine: QuarantineService,
        *,
        index_dir: Optional[str] = None,
        allowlist_path: Optional[str] = None,
        environment: Optional[dict] = None,
    ) -> None:
        self._rules = rules
        self._batch = batch
        self._quarantine = quarantine
        self._index_dir = Path(index_dir) if index_dir else None
        self._allowlist_path = str(allowlist_path) if allowlist_path else str(default_allowlist_path())
        self._environment = environment
        self._lock = threading.RLock()
        self._policy: Optional[P2Policy] = None
        self._plans: dict[str, dict] = {}
        self._runs: dict[str, dict] = {}
        self._current_report: Optional[ScanReportV2] = None
        self._current_index_path = ""
        self.refresh_policy()

    # -- policy ------------------------------------------------------------
    def refresh_policy(self) -> P2Policy:
        # Always re-read the allowlist: a changed file must invalidate an
        # existing plan, even when the rules package itself did not move.
        # Reading is bounded (<=4 MiB) and validation is fail-closed.
        snapshot = self._rules.snapshot()
        policy = load_policy(
            snapshot,
            path=self._allowlist_path,
            environment=self._environment,
        )
        with self._lock:
            self._policy = policy
        return policy

    def policy_status(self) -> dict:
        return self.refresh_policy().status()

    def green_rules(self) -> list[Rule]:
        return self.refresh_policy().green_rules(self._rules.snapshot())

    # -- scan hand-off -----------------------------------------------------
    def set_current_scan(self, report: ScanReportV2) -> None:
        with self._lock:
            self._current_report = report
            self._current_index_path = str(report.index_path or "")

    def current_scan_id(self) -> str:
        with self._lock:
            return self._current_report.scan_id if self._current_report else ""

    def attach_scan(self, scan_id: str) -> dict:
        """Re-attach one published P2 index from disk (CLI/GUI restart).

        Only the index metadata is read; the allowlist/rules hashes must still
        match the current snapshot, and the index mode must be p2_cleanup.
        """
        if not scan_id or not all(ch.isalnum() or ch in "-_" for ch in scan_id):
            raise P2Error("BAD_SCAN_ID", "scan_id 不合法。")
        if self._index_dir is None:
            raise P2Error("INDEX_INTERNAL", "未配置索引目录。")
        path = self._index_dir / f"{scan_id}.sqlite"
        if not path.is_file():
            raise P2Error("NO_P2_SCAN", "找不到该 P2 扫描索引。")
        snapshot = self._rules.snapshot()
        try:
            index = ScanIndex(path)
        except Exception as exc:  # noqa: BLE001
            raise P2Error("INDEX_UNAVAILABLE", f"无法打开索引：{exc}") from exc
        try:
            meta = index.meta()
            file_rows = index.count()
        finally:
            index.close()
        if str(meta.get("mode", "")) != P2_MODE:
            raise P2Error("NOT_P2_SCOPE", "该索引不是 P2 清理范围。")
        if str(meta.get("status", "")) != "complete":
            raise P2Error("SCAN_NOT_COMPLETE", "该 P2 扫描未完成。")
        if str(meta.get("scan_id", "")) != scan_id:
            raise P2Error("SCAN_CHANGED", "索引的 scan_id 不一致。")
        if str(meta.get("rules_hash", "")) != snapshot.hash:
            raise P2Error("RULES_CHANGED", "规则包已更新，该 P2 索引已过期。")
        report = ScanReportV2(
            scan_id=scan_id,
            started_at=str(meta.get("started_at", "")),
            finished_at=str(meta.get("finished_at", "")),
            duration_s=float(meta.get("duration_ms", 0)) / 1000.0,
            mode=P2_MODE,
            status="complete",
            coverage=str(meta.get("coverage", "partial")),
            rules_version=str(meta.get("rules_version", snapshot.version)),
            rules_hash=str(meta.get("rules_hash", snapshot.hash)),
            tool_version=str(meta.get("tool_version", "")),
            drive_path="",
            drive_total=0,
            drive_used=0,
            drive_free=0,
            max_seconds=0.0,
            max_files=0,
            index_path=str(path),
            index_file_rows=file_rows,
            index_complete=str(meta.get("coverage", "partial")) == "complete",
        )
        with self._lock:
            self._current_report = report
            self._current_index_path = str(path)
        return {
            "schema": "cleantool.p2.attach.v1",
            "status": "attached",
            "scan_id": scan_id,
            "scan_mode": P2_MODE,
            "coverage": report.coverage,
            "index_path": str(path),
            "deleted_anything": False,
        }

    def candidates(
        self,
        *,
        offset: int = 0,
        limit: int = 200,
        rule_id: Optional[str] = None,
        order: str = "size_desc",
    ) -> dict:
        """Page the P2 scan's green candidates with their release action class.

        Read-only: every row is annotated for display only.  ``plan`` still
        re-validates each record from scratch; nothing here is a deletion path.
        """
        policy = self.refresh_policy()
        with self._lock:
            report = self._current_report
            index_path = self._current_index_path
        if report is None or not index_path:
            raise P2Error("NO_P2_SCAN", "当前没有 P2 清理扫描；请先执行只读扫描。")
        if report.mode != P2_MODE:
            raise P2Error("NOT_P2_SCOPE", "当前索引不是 P2 清理范围。")
        try:
            index = ScanIndex(index_path)
        except Exception as exc:  # noqa: BLE001 - surface as data, not a crash
            raise P2Error("INDEX_UNAVAILABLE", f"无法打开索引：{exc}") from exc
        try:
            page = index.page(
                tier="green",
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
        allow_entries = policy.entries if policy.enabled else {}
        for item in page.get("items", []):
            rule = str(item.get("rule_id", ""))
            entry = allow_entries.get(rule)
            item["allowlisted"] = entry is not None
            item["action_class"] = (entry or {}).get("action_class", "")
            item["app"] = app_name_for(rule)
            item["deletable"] = False
            item["auto_select"] = False
        page["schema"] = "cleantool.p2.candidates.v1"
        page["scan_id"] = report.scan_id
        page["scan_mode"] = P2_MODE
        page["policy"] = policy.status()
        page["facets"] = facets
        page["totals"] = totals
        page["deleted_anything"] = False
        return page

    # -- plan --------------------------------------------------------------
    def plan(
        self,
        scan_id: str,
        record_ids: Iterable[int],
        *,
        apps_closed: bool = False,
    ) -> dict:
        policy = self.refresh_policy()
        started = _utc_now()
        if not policy.enabled:
            return self._plan_rejected(policy, scan_id, started, policy.code, policy.message)

        snapshot = self._rules.snapshot()
        if policy.rules_hash != snapshot.hash:
            return self._plan_rejected(
                policy,
                scan_id,
                started,
                "RULES_CHANGED",
                "规则包已更新，P2 可清理集未更新，清理已暂停。",
            )
        with self._lock:
            report = self._current_report
            index_path = self._current_index_path
        if report is None or not index_path:
            return self._plan_rejected(
                policy, scan_id, started, "NO_P2_SCAN", "当前没有可用的 P2 清理扫描。"
            )
        if report.mode != P2_MODE:
            return self._plan_rejected(
                policy,
                scan_id,
                started,
                "NOT_P2_SCOPE",
                "当前索引不是 P2 清理范围；P1 candidate/occupancy 索引不能进入 P2 计划。",
            )
        if report.status != "complete":
            return self._plan_rejected(
                policy, scan_id, started, "SCAN_NOT_COMPLETE", "P2 扫描未完成，不能生成计划。"
            )
        if scan_id != report.scan_id:
            return self._plan_rejected(
                policy,
                scan_id,
                started,
                "SCAN_CHANGED",
                "扫描索引已被替换，请重新扫描后生成计划。",
            )
        try:
            index = ScanIndex(index_path)
        except Exception as exc:
            return self._plan_rejected(
                policy, scan_id, started, "INDEX_UNAVAILABLE", f"无法打开索引：{exc}"
            )
        try:
            meta = index.meta()
            if meta.get("mode") != P2_MODE or meta.get("scan_id") != report.scan_id:
                return self._plan_rejected(
                    policy,
                    scan_id,
                    started,
                    "INDEX_MODE_MISMATCH",
                    "索引的 mode/scan_id 与 P2 清理扫描不一致。",
                )
            ids: list[int] = []
            seen: set[int] = set()
            for value in record_ids:
                try:
                    record_id = int(value)
                except (TypeError, ValueError):
                    return self._plan_rejected(
                        policy, scan_id, started, "INVALID_RECORD_ID", "record_id 必须是整数。"
                    )
                if record_id in seen:
                    continue
                seen.add(record_id)
                ids.append(record_id)
            if not ids:
                return self._plan_rejected(
                    policy, scan_id, started, "EMPTY_SELECTION", "没有选择任何文件。"
                )
            if len(ids) > MAX_PLAN_ITEMS:
                return self._plan_rejected(
                    policy,
                    scan_id,
                    started,
                    "TOO_MANY_ITEMS",
                    f"单次最多 {MAX_PLAN_ITEMS} 个文件，本次选择 {len(ids)} 个；请减少选择或分次。",
                )
            items: list[dict] = []
            errors: list[dict] = []
            seen_paths: dict[str, int] = {}
            for record_id in ids:
                record = index.record(record_id)
                if record is None:
                    errors.append(
                        {
                            "record_id": record_id,
                            "code": "RECORD_NOT_FOUND",
                            "message": "索引中没有该文件。",
                        }
                    )
                    continue
                ok, code, message = self._check_record(
                    record,
                    snapshot,
                    policy,
                    apps_closed=apps_closed,
                    index_path=index_path,
                    expected_scan_id=report.scan_id,
                )
                if not ok:
                    errors.append(
                        {
                            "record_id": record_id,
                            "path": record.path,
                            "code": code,
                            "message": message,
                        }
                    )
                    continue
                path_key = normcase(record.path)
                first = seen_paths.get(path_key)
                if first is not None:
                    errors.append(
                        {
                            "record_id": record.record_id,
                            "path": record.path,
                            "code": "DUPLICATE_PATH",
                            "message": (
                                f"与 record_id {first} 指向同一路径；"
                                "为防结果映射丢失，整份计划已拒绝。"
                            ),
                        }
                    )
                    continue
                seen_paths[path_key] = record.record_id
                entry = policy.entry(record.rule_id) or {}
                items.append(
                    {
                        "record_id": record.record_id,
                        "path": record.path,
                        "size": int(record.size),
                        "mtime_ns": int(record.mtime_ns),
                        "rule_id": record.rule_id,
                        "action_class": entry.get("action_class", "B"),
                        "app": app_name_for(record.rule_id),
                        "status": "planned",
                    }
                )
            if errors:
                result = self._plan_rejected(
                    policy,
                    scan_id,
                    started,
                    "INVALID_SELECTION",
                    f"{len(errors)} 个文件未通过校验；整份计划已拒绝，没有移动任何文件。",
                )
                result["item_errors"] = errors[:200]
                return result
        finally:
            index.close()

        plan_id = uuid.uuid4().hex
        expires = started + timedelta(seconds=PLAN_TTL_SECONDS)
        summary = {
            "count": len(items),
            "bytes": sum(item["size"] for item in items),
            "a_count": sum(1 for item in items if item["action_class"] == "A"),
            "b_count": sum(1 for item in items if item["action_class"] == "B"),
            "batches": (len(items) + BATCH_SIZE - 1) // BATCH_SIZE,
            "batch_size": BATCH_SIZE,
        }
        apps = sorted({item["app"] for item in items if item["app"]})
        plan = {
            "schema": P2_PLAN_SCHEMA,
            "status": "planned",
            "code": "OK",
            "message": "计划已生成；尚未移动任何文件。",
            "plan_id": plan_id,
            "created_at": _iso(started),
            "expires_at": _iso(expires),
            "scan_id": report.scan_id,
            "scan_mode": P2_MODE,
            "index_path": index_path,
            "rules_version": snapshot.version,
            "rules_hash": snapshot.hash,
            "allowlist_version": policy.version,
            "allowlist_hash": policy.hash,
            "apps": apps,
            "items": items,
            "summary": summary,
            "deleted_anything": False,
        }
        with self._lock:
            self._plans[plan_id] = plan
        return plan

    def _plan_rejected(
        self, policy: P2Policy, scan_id: str, started: datetime, code: str, message: str
    ) -> dict:
        return {
            "schema": P2_PLAN_SCHEMA,
            "status": "rejected",
            "code": code,
            "message": message,
            "plan_id": "",
            "created_at": _iso(started),
            "expires_at": "",
            "scan_id": scan_id,
            "scan_mode": P2_MODE,
            "index_path": "",
            "rules_version": policy.rules_version,
            "rules_hash": policy.rules_hash,
            "allowlist_version": policy.version,
            "allowlist_hash": policy.hash,
            "apps": [],
            "items": [],
            "summary": {
                "count": 0,
                "bytes": 0,
                "a_count": 0,
                "b_count": 0,
                "batches": 0,
                "batch_size": BATCH_SIZE,
            },
            "deleted_anything": False,
        }

    def _check_record(
        self,
        record: FileRecord,
        snapshot,
        policy: P2Policy,
        *,
        apps_closed: bool,
        index_path: str,
        expected_scan_id: str,
    ) -> tuple[bool, str, str]:
        if record.scan_id != expected_scan_id:
            return False, "SCAN_CHANGED", "记录不属于当前 P2 扫描。"
        if record.status != "candidate":
            return False, "NOT_CANDIDATE", f"记录状态为 {record.status}，不是候选。"
        if record.tier != "green" or record.is_dir:
            return False, "NOT_GREEN_FILE", "记录不是绿区普通文件。"
        if record.is_reparse:
            return False, "REPARSE", "记录是重解析点，P2 不跟随。"
        rule = next((item for item in snapshot.rules if item.id == record.rule_id), None)
        if rule is None:
            return False, "RULE_MISSING", "规则已不存在。"
        entry = policy.entry(rule.id)
        if entry is None:
            return False, "NOT_IN_ALLOWLIST", "规则不在 P2 可清理集中。"
        if rule.tier.value != "green" or not rule.deletable or not rule.p0_actionable:
            return False, "RULE_NOT_ACTIONABLE", "规则不是可操作绿区。"
        if entry.get("rule_fingerprint") != rule_fingerprint(rule):
            return False, "FINGERPRINT_CHANGED", "规则指纹已变化。"
        if entry.get("action_class") == "B" and not apps_closed:
            return False, "APPS_CLOSED_REQUIRED", "B 类要求先确认相关应用已关闭。"

        normalized, error = try_normalize(record.path)
        if normalized is None:
            return False, "PATH_INVALID", f"路径无法规范化：{error}"
        if not is_under(normalized, scan_root_for(rule)):
            return False, "OUTSIDE_RULE_ROOT", "路径不在规则扫描根下。"
        verdict = classify(normalized, snapshot.rules, verify_reparse=True)
        if verdict.tier.value != "green" or verdict.rule_id != rule.id:
            return False, "RECLASSIFIED", (
                f"当前分类为 {verdict.tier.value}/{verdict.rule_id}，不再是该绿区规则。"
            )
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
        started = _utc_now()
        with self._lock:
            plan = self._plans.get(plan_id)
        if plan is None:
            return _run_result(
                kind="quarantine",
                status="rejected",
                code="PLAN_NOT_FOUND",
                message="计划不存在或已被替换；请重新生成计划。",
                plan_id=plan_id,
                started_at=_iso(started),
                finished_at=_iso(started),
            )
        if not policy.enabled:
            return self._reject_run(plan, policy, "POLICY_DISABLED", policy.message, started)
        expires = _parse_iso(plan.get("expires_at", ""))
        if expires is None or _utc_now() > expires:
            return self._reject_run(
                plan, policy, "PLAN_EXPIRED", "计划已过期；请重新生成计划。", started
            )
        with self._lock:
            report = self._current_report
            index_path = self._current_index_path
        if report is None or report.scan_id != plan["scan_id"] or index_path != plan["index_path"]:
            return self._reject_run(
                plan, policy, "SCAN_CHANGED", "扫描索引已变化；整份计划拒绝，不执行半批。", started
            )
        if report.mode != P2_MODE:
            return self._reject_run(plan, policy, "NOT_P2_SCOPE", "当前索引不是 P2 清理范围。", started)
        snapshot = self._rules.snapshot()
        if policy.rules_hash != snapshot.hash or plan["rules_hash"] != snapshot.hash:
            return self._reject_run(plan, policy, "RULES_CHANGED", "规则包已变化；整份计划拒绝。", started)
        if plan["allowlist_hash"] != policy.hash:
            return self._reject_run(
                plan, policy, "ALLOWLIST_CHANGED", "P2 可清理集已变化；整份计划拒绝。", started
            )

        if not apply:
            items = [
                {**item, "batch_index": index // BATCH_SIZE + 1, "status": "planned"}
                for index, item in enumerate(plan["items"])
            ]
            summary = _empty_summary()
            summary.update(
                {
                    "requested": len(items),
                    "unique": len(items),
                    "bytes": sum(item["size"] for item in items),
                    "batches": (len(items) + BATCH_SIZE - 1) // BATCH_SIZE,
                }
            )
            return _run_result(
                kind="quarantine",
                status="planned",
                code="OK",
                message=f"将把 {len(items)} 个文件移入隔离区；这是预览，没有移动任何文件。",
                plan_id=plan_id,
                scan_id=plan["scan_id"],
                rules_version=plan["rules_version"],
                rules_hash=plan["rules_hash"],
                allowlist_version=plan["allowlist_version"],
                allowlist_hash=plan["allowlist_hash"],
                started_at=_iso(started),
                finished_at=_iso(_utc_now()),
                items=items,
                summary=summary,
                batches=summary["batches"],
            )

        with self._lock:
            state = plan.get("_state", "ready")
            if state == "applying":
                return self._reject_run(
                    plan, policy, "PLAN_IN_PROGRESS", "该计划正在执行中，禁止并发重复提交。", started
                )
            if state == "applied":
                return self._reject_run(
                    plan, policy, "PLAN_ALREADY_APPLIED", "该计划已经执行过，请重新生成计划。", started
                )
            plan["_state"] = "applying"

        try:
            try:
                index = ScanIndex(index_path)
            except Exception as exc:
                with self._lock:
                    plan["_state"] = "ready"
                return self._reject_run(plan, policy, "INDEX_UNAVAILABLE", f"无法打开索引：{exc}", started)
            valid: list[dict] = []
            invalid: list[dict] = []
            try:
                for item in plan["items"]:
                    record = index.record(int(item["record_id"]))
                    if record is None:
                        invalid.append(
                            {
                                **item,
                                "status": "rejected",
                                "code": "RECORD_NOT_FOUND",
                                "message": "索引中没有该文件。",
                            }
                        )
                        continue
                    ok, code, message = self._check_record(
                        record,
                        snapshot,
                        policy,
                        apps_closed=True,
                        index_path=index_path,
                        expected_scan_id=plan["scan_id"],
                    )
                    if not ok:
                        invalid.append({**item, "status": "rejected", "code": code, "message": message})
                        continue
                    valid.append(
                        {
                            **item,
                            "path": record.path,
                            "size": int(record.size),
                            "mtime_ns": int(record.mtime_ns),
                        }
                    )
            finally:
                index.close()

            run_id = uuid.uuid4().hex
            items_out: list[dict] = [{**item, "batch_index": 0} for item in invalid]
            executed_batches = 0
            stop = False
            cancelled = False
            for offset in range(0, len(valid), BATCH_SIZE):
                batch_no = offset // BATCH_SIZE + 1
                if stop:
                    for item in valid[offset:]:
                        items_out.append(
                            {
                                **item,
                                "batch_index": batch_no,
                                "status": "skipped",
                                "code": "STOPPED",
                                "message": "前序批次需要检查，后续未执行。",
                            }
                        )
                    break
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    for item in valid[offset:]:
                        items_out.append(
                            {
                                **item,
                                "batch_index": batch_no,
                                "status": "skipped",
                                "code": "CANCELLED",
                                "message": "已取消；当前批次之后不再开始。",
                            }
                        )
                    break
                chunk = valid[offset : offset + BATCH_SIZE]
                by_path = {normcase(item["path"]): item for item in chunk}
                batch_result = self._batch.quarantine_paths([item["path"] for item in chunk], apply=True)
                executed_batches += 1
                if not isinstance(batch_result, dict):
                    batch_result = {}
                seen_paths: set[str] = set()
                for raw_item in batch_result.get("items", []) or []:
                    key = normcase(str(raw_item.get("input", "") or ""))
                    seen_paths.add(key)
                    source = by_path.get(key, {})
                    entry = raw_item.get("entry") if isinstance(raw_item.get("entry"), dict) else {}
                    status = str(raw_item.get("status", "") or "error")
                    if status == "quarantined":
                        item_status = "quarantined"
                    elif status == "rejected":
                        item_status = "rejected"
                    elif status == "needs_review":
                        item_status = "needs_review"
                        stop = True
                    elif status == "error":
                        item_status = "failed"
                    else:
                        item_status = status
                    items_out.append(
                        {
                            **source,
                            "batch_index": batch_no,
                            "status": item_status,
                            "code": str(raw_item.get("code", "") or ""),
                            "message": str(raw_item.get("message", "") or ""),
                            "entry_id": str(entry.get("entry_id", "") or ""),
                            "quarantine_path": str(entry.get("quarantine_path", "") or ""),
                            "result": raw_item,
                        }
                    )
                for item in chunk:
                    if normcase(item["path"]) not in seen_paths:
                        items_out.append(
                            {
                                **item,
                                "batch_index": batch_no,
                                "status": "failed",
                                "code": str(batch_result.get("code", "") or "BATCH_FAILED"),
                                "message": str(
                                    batch_result.get("message", "") or "批次未能执行，文件保留原位。"
                                ),
                                "entry_id": "",
                                "quarantine_path": "",
                            }
                        )
                if batch_result.get("status") in ("error", "busy"):
                    stop = True

            summary = self._summarize_run(items_out)
            succeeded = summary["succeeded"]
            retention = self._quarantine.retention_days
            if succeeded == 0:
                status = "rejected"
                if cancelled:
                    code = "CANCELLED"
                    message = "已取消；没有文件被隔离。"
                else:
                    code = "NO_ITEM_QUARANTINED"
                    message = "没有任何文件被隔离；请查看逐条原因。"
            elif succeeded < summary["requested"]:
                status = "partial"
                code = "PARTIAL"
                message = (
                    f"已隔离 {succeeded} 个，未隔离 {summary['requested'] - succeeded} 个；尚未释放空间。"
                )
            else:
                status = "completed"
                code = "OK"
                message = f"已隔离 {succeeded} 个文件；尚未释放空间，{retention} 天内可回档。"
            result = _run_result(
                kind="quarantine",
                status=status,
                code=code,
                message=message,
                plan_id=plan_id,
                run_id=run_id,
                scan_id=plan["scan_id"],
                rules_version=plan["rules_version"],
                rules_hash=plan["rules_hash"],
                allowlist_version=plan["allowlist_version"],
                allowlist_hash=plan["allowlist_hash"],
                started_at=_iso(started),
                finished_at=_iso(_utc_now()),
                items=items_out,
                summary=summary,
                batches=executed_batches,
                deleted_anything=False,
            )
            with self._lock:
                plan["_state"] = "applied"
                self._runs[run_id] = result
            return result
        except Exception:
            with self._lock:
                if plan.get("_state") == "applying":
                    plan["_state"] = "applied"
            raise

    def _reject_run(
        self, plan: dict, policy: P2Policy, code: str, message: str, started: datetime
    ) -> dict:
        return _run_result(
            kind="quarantine",
            status="rejected",
            code=code,
            message=message,
            plan_id=str(plan.get("plan_id", "")),
            scan_id=str(plan.get("scan_id", "")),
            rules_version=policy.rules_version,
            rules_hash=policy.rules_hash,
            allowlist_version=policy.version,
            allowlist_hash=policy.hash,
            started_at=_iso(started),
            finished_at=_iso(_utc_now()),
        )

    @staticmethod
    def _summarize_run(items: list[dict]) -> dict:
        summary = _empty_summary()
        summary["requested"] = len(items)
        summary["unique"] = len(items)
        summary["batches"] = len(
            {item.get("batch_index") for item in items if item.get("batch_index")}
        )
        for item in items:
            status = item.get("status")
            if status == "quarantined":
                summary["succeeded"] += 1
                summary["bytes"] += int(item.get("size", 0) or 0)
            elif status == "rejected":
                summary["rejected"] += 1
            elif status == "needs_review":
                summary["needs_review"] += 1
            elif status == "failed":
                summary["failed"] += 1
            elif status == "skipped":
                summary["skipped"] += 1
        return summary

    # -- undo / restore ----------------------------------------------------
    def undo_run(self, run_id: str, *, apply: bool = False) -> dict:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None:
            return _run_result(
                kind="undo",
                status="rejected",
                code="RUN_NOT_FOUND",
                message="本次运行记录不存在；只能撤销当前进程内的隔离运行。",
            )
        entry_ids: list[str] = []
        for item in run.get("items", []):
            if item.get("status") == "quarantined" and item.get("entry_id"):
                if item["entry_id"] not in entry_ids:
                    entry_ids.append(item["entry_id"])
        if not entry_ids:
            return _run_result(
                kind="undo",
                status="rejected",
                code="NOTHING_TO_UNDO",
                message="本次运行没有仍为 quarantined 的条目可撤销。",
                plan_id=run.get("plan_id", ""),
                scan_id=run.get("scan_id", ""),
            )
        if not apply:
            summary = _empty_summary()
            summary["requested"] = len(entry_ids)
            summary["unique"] = len(entry_ids)
            return _run_result(
                kind="undo",
                status="planned",
                code="OK",
                message=f"将恢复本次运行的 {len(entry_ids)} 个隔离条目；这是预览。",
                plan_id=run.get("plan_id", ""),
                scan_id=run.get("scan_id", ""),
                rules_version=run.get("rules_version", ""),
                rules_hash=run.get("rules_hash", ""),
                allowlist_version=run.get("allowlist_version", ""),
                allowlist_hash=run.get("allowlist_hash", ""),
                summary=summary,
            )
        return self._run_chunked_batch("undo", entry_ids, self._batch.restore_entries, run=run)

    def restore_entries(self, entry_ids: Iterable[str], *, apply: bool = False) -> dict:
        ids = list(dict.fromkeys(str(item) for item in entry_ids))
        if not apply:
            summary = _empty_summary()
            summary["requested"] = len(ids)
            summary["unique"] = len(ids)
            return _run_result(
                kind="restore",
                status="planned",
                code="OK",
                message=f"将恢复 {len(ids)} 个隔离条目；这是预览。",
                summary=summary,
            )
        return self._run_chunked_batch("restore", ids, self._batch.restore_entries)

    def _run_chunked_batch(
        self, kind: str, ids: list[str], runner, *, run: Optional[dict] = None
    ) -> dict:
        unique_ids = list(dict.fromkeys(str(item) for item in ids))
        if len(unique_ids) <= BATCH_SIZE:
            batch_result = runner(unique_ids, apply=True)
            return self._wrap_batch_run(kind, batch_result, run=run)
        all_items: list[dict] = []
        total_succeeded = 0
        total_rejected = 0
        total_failed = 0
        total_needs_review = 0
        total_errors = 0
        total_bytes = 0
        total_bytes_released = 0
        deleted_anything = False
        last_code = "OK"
        last_message = ""
        executed_batches = 0
        for offset in range(0, len(unique_ids), BATCH_SIZE):
            chunk = unique_ids[offset : offset + BATCH_SIZE]
            batch_result = runner(chunk, apply=True)
            executed_batches += 1
            if not isinstance(batch_result, dict):
                batch_result = {}
            chunk_items = list(batch_result.get("items", []) or [])
            all_items.extend(chunk_items)
            bs = batch_result.get("summary", {}) or {}
            total_succeeded += int(bs.get("succeeded", 0) or 0)
            total_rejected += int(bs.get("rejected", 0) or 0)
            total_failed += int(bs.get("failed", 0) or 0)
            total_needs_review += int(bs.get("needs_review", 0) or 0)
            total_errors += int(bs.get("errors", 0) or 0)
            if kind == "purge":
                total_bytes += int(bs.get("bytes_released", 0) or 0)
            else:
                total_bytes += int(
                    bs.get("bytes_restored", 0) or bs.get("bytes_moved", 0) or 0
                )
            total_bytes_released += int(batch_result.get("bytes_released", 0) or 0)
            if batch_result.get("deleted_anything"):
                deleted_anything = True
            last_code = str(batch_result.get("code", "") or last_code)
            last_message = str(batch_result.get("message", "") or last_message)
            if batch_result.get("status") in ("error", "busy"):
                break
        summary = _empty_summary()
        summary["requested"] = len(unique_ids)
        summary["unique"] = len(unique_ids)
        summary["succeeded"] = total_succeeded
        summary["rejected"] = total_rejected
        summary["failed"] = total_failed
        summary["needs_review"] = total_needs_review
        summary["skipped"] = total_errors + max(0, len(unique_ids) - len(all_items))
        summary["bytes"] = total_bytes
        summary["batch_size"] = BATCH_SIZE
        summary["batches"] = executed_batches
        if total_succeeded == len(unique_ids) and total_succeeded > 0:
            status = "completed"
            code = "OK"
            message = last_message or f"已完成全部 {total_succeeded} 项。"
        elif total_succeeded > 0:
            status = "partial"
            code = "PARTIAL"
            message = f"已完成 {total_succeeded}/{len(unique_ids)} 项，请查看逐条结果。"
        else:
            status = "rejected" if total_failed == 0 and total_errors == 0 else "failed"
            code = last_code or "FAILED"
            message = last_message or "没有任何条目完成，请查看逐条原因。"
        return _run_result(
            kind=kind,
            status=status,
            code=code,
            message=message,
            plan_id=str((run or {}).get("plan_id", "")),
            scan_id=str((run or {}).get("scan_id", "")),
            rules_version=str((run or {}).get("rules_version", "")),
            rules_hash=str((run or {}).get("rules_hash", "")),
            allowlist_version=str((run or {}).get("allowlist_version", "")),
            allowlist_hash=str((run or {}).get("allowlist_hash", "")),
            items=all_items,
            summary=summary,
            batches=executed_batches,
            deleted_anything=deleted_anything,
            bytes_released=total_bytes_released,
        )

    def _wrap_batch_run(self, kind: str, batch_result: dict, *, run: Optional[dict] = None) -> dict:
        batch_status = str(batch_result.get("status", "") or "")
        if batch_status == "completed":
            status = "completed"
        elif batch_status == "partial":
            status = "partial"
        elif batch_status == "planned":
            status = "planned"
        elif batch_status == "busy":
            status = "busy"
        elif batch_status == "failed":
            status = "failed"
        else:
            status = "rejected"
        items = list(batch_result.get("items", []) or [])
        batch_summary = batch_result.get("summary", {}) or {}
        summary = _empty_summary()
        summary["requested"] = int(batch_result.get("requested", len(items)) or len(items))
        summary["unique"] = int(batch_result.get("unique", len(items)) or len(items))
        summary["succeeded"] = int(batch_summary.get("succeeded", 0) or 0)
        summary["rejected"] = int(batch_summary.get("rejected", 0) or 0)
        summary["failed"] = int(batch_summary.get("failed", 0) or 0)
        summary["needs_review"] = int(batch_summary.get("needs_review", 0) or 0)
        summary["skipped"] = int(batch_summary.get("errors", 0) or 0)
        if kind == "purge":
            summary["bytes"] = int(batch_summary.get("bytes_released", 0) or 0)
        else:
            summary["bytes"] = int(
                batch_summary.get("bytes_restored", 0) or batch_summary.get("bytes_moved", 0) or 0
            )
        summary["batch_size"] = BATCH_SIZE
        summary["batches"] = 0 if not items else (len(items) + BATCH_SIZE - 1) // BATCH_SIZE
        return _run_result(
            kind=kind,
            status=status,
            code=str(batch_result.get("code", "") or ""),
            message=str(batch_result.get("message", "") or ""),
            plan_id=str((run or {}).get("plan_id", "")),
            scan_id=str((run or {}).get("scan_id", "")),
            rules_version=str((run or {}).get("rules_version", "")),
            rules_hash=str((run or {}).get("rules_hash", "")),
            allowlist_version=str((run or {}).get("allowlist_version", "")),
            allowlist_hash=str((run or {}).get("allowlist_hash", "")),
            items=items,
            summary=summary,
            deleted_anything=bool(batch_result.get("deleted_anything", False)),
            bytes_released=int(batch_result.get("bytes_released", 0) or 0),
        )

    # -- due / release -----------------------------------------------------
    def due_entries(self) -> dict:
        listing = self._quarantine.list_entries()
        due = [entry for entry in listing.get("entries", []) if entry.get("can_purge")]
        return {
            "schema": "cleantool.p2.due.v1",
            "root": listing.get("root", ""),
            "entries": due,
            "count": len(due),
            "bytes": sum(int(entry.get("size", 0) or 0) for entry in due),
            "deleted_anything": False,
        }

    def release_entries(self, entry_ids: Iterable[str], *, confirm: str, apply: bool = False) -> dict:
        ids = list(dict.fromkeys(str(item) for item in entry_ids))
        if confirm != "释放":
            return _run_result(
                kind="purge",
                status="rejected",
                code="CONFIRM_REQUIRED",
                message="永久释放需要输入“释放”两个字并再次确认。",
            )
        if not ids:
            return _run_result(
                kind="purge",
                status="rejected",
                code="EMPTY_SELECTION",
                message="没有选择任何到期条目。",
            )
        listing = self._quarantine.list_entries()
        by_id = {str(entry.get("entry_id", "")): entry for entry in listing.get("entries", [])}
        for entry_id in ids:
            entry = by_id.get(entry_id)
            if entry is None or not entry.get("can_purge"):
                return _run_result(
                    kind="purge",
                    status="rejected",
                    code="NOT_DUE",
                    message="所选条目中有未满保障期或状态不允许释放的项；整单拒绝，没有删除任何文件。",
                )
        if not apply:
            summary = _empty_summary()
            summary["requested"] = len(ids)
            summary["unique"] = len(ids)
            return _run_result(
                kind="purge",
                status="planned",
                code="OK",
                message=f"将永久删除 {len(ids)} 个已隔离文件，不可回档；这是预览。",
                summary=summary,
                deleted_anything=False,
            )
        return self._run_chunked_batch("purge", ids, self._batch.purge_entries)

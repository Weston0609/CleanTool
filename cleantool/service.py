from __future__ import annotations

import logging
import os
import stat
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .batch import BatchService
from .cache import (
    CACHE_MODE,
    CacheEntry,
    CacheLoad,
    build_cache_entry,
    default_cache_path,
    read_cache,
    write_cache,
)
from .catalog import GREEN_RULES, RULES
from .index import ScanIndex, default_index_dir, prune_index_dir
from .logs import default_log_dir, log_status
from .indexer import (
    RULES_VERSION,
    TOOL_VERSION,
    ScanOptions,
    ScanProgress,
    rules_fingerprint,
    scan_candidates,
)
from .models import (
    QUARANTINE_SCHEMA_V12,
    QUARANTINE_STATUSES,
    OccupancyReport,
    Operation,
    Rule,
    ScanReportV2,
)
from .occupancy import (
    OccupancyIndex,
    OccupancyOptions,
    OccupancyProgress,
    occupancy_index_path,
    scan_occupancy,
)
from .p3 import P3_OPERATION_ID, P3_RESULT_SCHEMA, P3Service
from .p323 import P323_OPERATION_ID, P323_RESULT_SCHEMA, P323Service
from .p4 import P4Service
from .settings import (
    DEFAULT_UNINSTALL_MODE,
    DEFAULT_UPDATE_CHANNEL,
    DEFAULT_UPDATE_URL,
    MAX_RETENTION_DAYS,
    QUOTA_CHOICES,
    RETENTION_CHOICES,
    SETTINGS_SCHEMA,
    UNINSTALL_MODES,
    UPDATE_CHANNELS,
    load_settings,
    normalize as normalize_settings,
    save_settings,
    settings_path,
)
from .updater import (
    check_update as _check_update,
    download_update as _download_update,
    verify_installation_integrity as _verify_install,
)
from .p324_store import StoreCacheService, route_map as p324_route_map
from .p2 import (
    P2_MODE,
    P2CleanupService,
    default_allowlist_path,
    inspect_environment,
)
from .paths import classify as classify_path, normalize_path
from .ownership import describe_space_item
from .preflight import run_data_dir_preflight
from .purge import PurgeService, purge_user_stash_entry
from .quarantine import QuarantineError, QuarantineService
from .user_stash import UserStashError, UserStashService, default_user_stash_root
from .qcrypt import (
    decrypt_file as efs_decrypt_file,
    encrypt_file as efs_encrypt_file,
    probe as efs_probe,
)
from .resources import is_packaged
from .rules_store import RuleLoader, RulePackage, load_default_package, validate_rule_set
from .yellowmap import YELLOW_INVENTORY_SCHEMA, scan_yellow
from .yellow_cleanup import (
    P321_MODE,
    P321_PLAN_SCHEMA,
    P321_RUN_SCHEMA,
    P321_SCAN_SCHEMA,
    YELLOW_RULE_IDS,
    YellowCleanupService,
    default_yellow_allowlist_path,
    default_yellow_quarantine_root,
    load_yellow_policy,
)

_LOG = logging.getLogger("cleantool.service")

# A summary is only allowed to show numbers for tiers that the scan actually
# looked at.  Candidate and P2 scans descend only into green allowlisted roots,
# so red/yellow/unknown are unscanned -- not zero.  Occupancy scans cover all
# four tiers but only as metadata.  An unknown mode yields an empty scope and
# the UI must say "scope unknown" instead of inventing zeros.
_SCOPE_TIERS_BY_MODE = {
    "candidate": ("green",),
    P2_MODE: ("green",),
    "occupancy": ("red", "yellow", "green", "unknown"),
}


def _scope_tiers(mode: str) -> list[str]:
    return list(_SCOPE_TIERS_BY_MODE.get(str(mode), ()))


@dataclass(frozen=True)
class RuleSnapshot:
    rules: tuple[Rule, ...]
    green_rules: tuple[Rule, ...]
    version: str
    hash: str = ""
    operations: tuple[Operation, ...] = ()
    source: str = "catalog"


@dataclass(frozen=True)
class ReloadResult:
    status: str  # reloaded | rejected
    code: str = ""
    message: str = ""
    active_version: str = ""
    scan_id: str = ""

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "code": self.code,
            "message": self.message,
            "active_version": self.active_version,
            "scan_id": self.scan_id,
        }


def _preflight_timed_out(result: dict[str, Any]) -> bool:
    for item in result.get("checks") or []:
        if isinstance(item, dict) and item.get("code") == "TIMEOUT":
            return True
    return False


@dataclass(frozen=True)
class StartResult:
    status: str  # started | busy
    scan_id: str = ""
    message: str = ""
    code: str = ""

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "scan_id": self.scan_id,
            "message": self.message,
            "code": self.code,
        }


class RuleService:
    """Holds one immutable rule snapshot.

    The default constructor loads rules/manifest.json.  A source checkout may
    fall back to the built-in catalog when the manifest is absent; a packaged
    tree (packaged.json / CLEANTOOL_PACKAGED) must raise instead.  A
    present-but-invalid package always raises: it is never silently replaced.
    Explicit rules keep the lightweight validation for tests and embedding; a
    managed package uses the full fail-closed validator.
    """

    def __init__(
        self,
        rules: Optional[Iterable[Rule]] = None,
        green_rules: Optional[Iterable[Rule]] = None,
        version: Optional[str] = None,
        *,
        operations: Iterable[Operation] = (),
        source: str = "",
        strict: bool = False,
        overlay_path: Optional[str] = None,
    ) -> None:
        self._lock = threading.RLock()
        explicit_rules = rules is not None
        if rules is None:
            package = load_default_package(required=is_packaged())
            if package is not None:
                rules = package.rules
                green_rules = package.green_rules
                version = package.version
                operations = package.operations
                source = source or f"json:{package.manifest_path}"
                strict = True
            else:
                rules = RULES
                green_rules = GREEN_RULES
                version = version or RULES_VERSION
                source = source or "catalog"
        else:
            rules = tuple(rules)
            if green_rules is None:
                green_rules = tuple(rule for rule in rules if rule.tier.value == "green")
            else:
                green_rules = tuple(green_rules)
            if version is None:
                version = RULES_VERSION
            source = source or "explicit"
        if not source:
            source = "catalog"
        from .rulepack import apply_overlay, load_overlay

        base_rules = tuple(rules)
        base_hash = rules_fingerprint(base_rules)
        # Only load the default user overlay when loading the default catalog/
        # package or when an explicit overlay_path was supplied.
        self._overlay = (
            load_overlay(overlay_path)
            if (overlay_path is not None or not explicit_rules)
            else None
        )
        self._overlay_applied = 0
        if self._overlay:
            green_ids = {rule.id for rule in green_rules}
            updated, self._overlay_applied = apply_overlay(base_rules, self._overlay)
            rules = updated
            green_rules = tuple(rule for rule in updated if rule.id in green_ids)
        self._strict = bool(strict)
        self._snapshot = self._validate(
            rules,
            green_rules,
            version,
            operations=operations,
            source=source,
            strict=self._strict,
            rules_hash=base_hash,
        )

    @staticmethod
    def _validate(
        rules: Iterable[Rule],
        green_rules: Iterable[Rule],
        version: str,
        *,
        operations: Iterable[Operation] = (),
        source: str = "catalog",
        strict: bool = False,
        rules_hash: Optional[str] = None,
    ) -> RuleSnapshot:
        rule_tuple = tuple(rules)
        green_tuple = tuple(green_rules)
        operation_tuple = tuple(operations)
        if not rule_tuple:
            raise ValueError("rule set must not be empty")
        if not green_tuple:
            raise ValueError("green rule set must not be empty")
        if not str(version).strip():
            raise ValueError("rule version must not be empty")
        ids = [rule.id for rule in rule_tuple]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate rule id")
        green_ids = {rule.id for rule in green_tuple}
        missing = green_ids - set(ids)
        if missing:
            raise ValueError(f"green rule not in full rule set: {sorted(missing)}")
        for rule in rule_tuple:
            if not isinstance(rule, Rule):
                raise TypeError("rules must be Rule instances")
        for rule in green_tuple:
            if rule.tier.value != "green":
                raise ValueError(f"green rule {rule.id} is not green")
            if not rule.p0_actionable or not rule.deletable:
                raise ValueError(f"green rule {rule.id} is not P0-actionable")
        if strict:
            errors = validate_rule_set(rule_tuple, green_tuple, operation_tuple)
            if errors:
                raise ValueError("invalid rule set: " + "; ".join(errors[:20]))
        return RuleSnapshot(
            rules=rule_tuple,
            green_rules=green_tuple,
            version=str(version),
            hash=rules_hash or rules_fingerprint(rule_tuple),
            operations=operation_tuple,
            source=source,
        )

    @property
    def overlay(self) -> Optional[dict]:
        return self._overlay

    @property
    def overlay_applied(self) -> int:
        return self._overlay_applied

    def snapshot(self) -> RuleSnapshot:
        with self._lock:
            return self._snapshot

    def reload(
        self,
        rules: Iterable[Rule],
        green_rules: Iterable[Rule],
        version: str,
        *,
        operations: Optional[Iterable[Operation]] = None,
        source: Optional[str] = None,
        strict: Optional[bool] = None,
    ) -> RuleSnapshot:
        from .rulepack import apply_overlay

        current = self.snapshot()
        base_rules = tuple(rules)
        base_green = tuple(green_rules)
        base_hash = rules_fingerprint(base_rules)
        applied_count = 0
        if self._overlay:
            green_ids = {rule.id for rule in base_green}
            updated, applied_count = apply_overlay(base_rules, self._overlay)
            effective_rules: Iterable[Rule] = updated
            effective_green: Iterable[Rule] = tuple(rule for rule in updated if rule.id in green_ids)
        else:
            effective_rules = base_rules
            effective_green = base_green
        snapshot = self._validate(
            effective_rules,
            effective_green,
            version,
            operations=current.operations if operations is None else operations,
            source=current.source if source is None else source,
            strict=self._strict if strict is None else strict,
            rules_hash=base_hash,
        )
        with self._lock:
            self._overlay_applied = applied_count
            self._snapshot = snapshot
            return snapshot

    def reload_from_manifest(self, manifest_path: Optional[str] = None) -> RuleSnapshot:
        package = RuleLoader(manifest_path).load()
        return self.reload_from_package(package)

    def reload_from_package(self, package: RulePackage) -> RuleSnapshot:
        return self.reload(
            package.rules,
            package.green_rules,
            package.version,
            operations=package.operations,
            source=f"json:{package.manifest_path}",
            strict=True,
        )


class ScanCoordinator:
    """Single-slot read-only scan coordinator.

    - At most one scan can run.  A second start returns BUSY; it never queues.
    - Cancellation is cooperative and never publishes a partial index.
    - Rule reload is rejected while a scan is running.
    - The coordinator never deletes or modifies user files.
    """

    def __init__(
        self,
        rules: Optional[RuleService] = None,
        *,
        on_complete: Optional[Callable[[ScanReportV2], None]] = None,
        on_occupancy_complete: Optional[Callable[[OccupancyReport], None]] = None,
    ) -> None:
        self._rules = rules or RuleService()
        self._on_complete = on_complete
        self._on_occupancy_complete = on_occupancy_complete
        self._lock = threading.RLock()
        self._state = "idle"  # idle | running | cancelling
        self._thread: Optional[threading.Thread] = None
        self._cancel: Optional[threading.Event] = None
        self._progress: Any = None
        self._scan_id = ""
        self._scan_mode = ""  # candidate | occupancy
        self._last_report: Optional[ScanReportV2] = None
        self._last_occupancy: Optional[OccupancyReport] = None
        self._last_error = ""
        self._started_at = 0.0
        self._finished_at = 0.0
        self._active_snapshot: Optional[RuleSnapshot] = None
        self._cleanup_kind = ""

    @property
    def rules(self) -> RuleService:
        return self._rules

    def start_candidate_scan(
        self,
        options: Optional[ScanOptions] = None,
        *,
        mode: str = "candidate",
        green_rules: Optional[Iterable[Rule]] = None,
    ) -> StartResult:
        """Start a read-only candidate scan in the single scan slot.

        ``mode`` is written into the index and report; ``p2_cleanup`` is the
        only non-default mode and is requested with the P2 allowlist roots.
        """
        if mode not in ("candidate", P2_MODE):
            raise ValueError(f"unsupported scan mode: {mode!r}")
        with self._lock:
            if self._state != "idle":
                return StartResult(
                    status="busy",
                    scan_id=self._scan_id,
                    message="已有扫描在进行中；P1 不排队、不并发。",
                )
            if self._cleanup_kind:
                return StartResult(
                    status="busy",
                    scan_id="",
                    message="清理操作正在进行中；完成或取消后再开始扫描。",
                )
            snapshot = self._rules.snapshot()
            scan_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
            cancel = threading.Event()
            self._state = "running"
            self._scan_id = scan_id
            self._scan_mode = mode
            self._cancel = cancel
            self._progress = None
            self._last_error = ""
            self._last_report = None
            self._started_at = time.monotonic()
            self._finished_at = 0.0
            self._active_snapshot = snapshot
            thread = threading.Thread(
                target=self._run,
                name="cleantool-scan",
                args=(
                    scan_id,
                    snapshot,
                    options or ScanOptions(),
                    cancel,
                    mode,
                    list(green_rules) if green_rules is not None else None,
                ),
                daemon=True,
            )
            self._thread = thread
            try:
                thread.start()
            except Exception as exc:  # noqa: BLE001
                self._state = "idle"
                self._thread = None
                self._last_error = f"{type(exc).__name__}: {exc}"
                return StartResult(status="busy", message=self._last_error)
            return StartResult(status="started", scan_id=scan_id)

    def start_occupancy_scan(self, options: Optional[OccupancyOptions] = None) -> StartResult:
        """Start the read-only full-volume occupancy index in the same slot.

        Candidate scans and occupancy scans are mutually exclusive; a busy
        coordinator returns BUSY and never queues a second scan.
        """
        with self._lock:
            if self._state != "idle":
                return StartResult(
                    status="busy",
                    scan_id=self._scan_id,
                    message="已有扫描在进行中；P1 不排队、不并发。",
                )
            if self._cleanup_kind:
                return StartResult(
                    status="busy",
                    scan_id="",
                    message="清理操作正在进行中；完成或取消后再开始扫描。",
                )
            snapshot = self._rules.snapshot()
            scan_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
            cancel = threading.Event()
            self._state = "running"
            self._scan_id = scan_id
            self._scan_mode = "occupancy"
            self._cancel = cancel
            self._progress = None
            self._last_error = ""
            self._last_occupancy = None
            self._started_at = time.monotonic()
            self._finished_at = 0.0
            self._active_snapshot = snapshot
            thread = threading.Thread(
                target=self._run_occupancy,
                name="cleantool-occupancy",
                args=(scan_id, snapshot, options or OccupancyOptions(), cancel),
                daemon=True,
            )
            self._thread = thread
            try:
                thread.start()
            except Exception as exc:  # noqa: BLE001
                self._state = "idle"
                self._thread = None
                self._last_error = f"{type(exc).__name__}: {exc}"
                return StartResult(status="busy", message=self._last_error)
            return StartResult(status="started", scan_id=scan_id)

    def _run(
        self,
        scan_id: str,
        snapshot: RuleSnapshot,
        options: ScanOptions,
        cancel: threading.Event,
        mode: str,
        green_rules: Optional[list[Rule]],
    ) -> None:
        try:
            report = scan_candidates(
                scan_id=scan_id,
                rules=snapshot.rules,
                green_rules=green_rules if green_rules is not None else snapshot.green_rules,
                rules_version=snapshot.version,
                rules_hash=snapshot.hash,
                options=options,
                cancel_event=cancel,
                progress=self._on_progress,
                mode=mode,
            )
        except Exception as exc:  # noqa: BLE001 - a failed scan must return to idle
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"
                self._progress = None
                self._finished_at = time.monotonic()
                self._state = "idle"
                self._active_snapshot = None
            return
        with self._lock:
            self._last_report = report
            self._progress = None
            self._finished_at = time.monotonic()
            self._state = "idle"
            self._active_snapshot = None
            callback = self._on_complete
        if callback is not None:
            try:
                callback(report)
            except Exception:  # noqa: BLE001 - a display/cache callback must not kill the scan thread
                _LOG.exception("scan completion callback failed")

    def _run_occupancy(
        self,
        scan_id: str,
        snapshot: RuleSnapshot,
        options: OccupancyOptions,
        cancel: threading.Event,
    ) -> None:
        try:
            report = scan_occupancy(
                scan_id=scan_id,
                rules=snapshot.rules,
                rules_version=snapshot.version,
                rules_hash=snapshot.hash,
                options=options,
                cancel_event=cancel,
                progress=self._on_occupancy_progress,
            )
        except Exception as exc:  # noqa: BLE001 - a failed scan must return to idle
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"
                self._progress = None
                self._finished_at = time.monotonic()
                self._state = "idle"
                self._active_snapshot = None
            return
        with self._lock:
            self._last_occupancy = report
            self._progress = None
            self._finished_at = time.monotonic()
            self._state = "idle"
            self._active_snapshot = None
            callback = self._on_occupancy_complete
        if callback is not None:
            try:
                callback(report)
            except Exception:  # noqa: BLE001 - display callbacks must not kill the scan thread
                _LOG.exception("occupancy completion callback failed")

    def _on_progress(self, progress: ScanProgress) -> None:
        with self._lock:
            self._progress = progress

    def _on_occupancy_progress(self, progress: OccupancyProgress) -> None:
        with self._lock:
            self._progress = progress

    def cancel(self) -> bool:
        with self._lock:
            if self._state != "running" or self._cancel is None:
                return False
            self._state = "cancelling"
            self._cancel.set()
            return True

    def wait(self, timeout: Optional[float] = None) -> Optional[ScanReportV2]:
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
            if thread.is_alive():
                return None
        with self._lock:
            return self._last_report

    def wait_occupancy(self, timeout: Optional[float] = None) -> Optional[OccupancyReport]:
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
            if thread.is_alive():
                return None
        with self._lock:
            return self._last_occupancy

    def begin_cleanup(self, kind: str) -> bool:
        """Reserve the cleanup slot; returns False if a scan or cleanup is active."""
        with self._lock:
            if self._state != "idle" or self._cleanup_kind:
                return False
            self._cleanup_kind = kind or "cleanup"
            return True

    def end_cleanup(self) -> None:
        with self._lock:
            self._cleanup_kind = ""

    def cleanup_busy(self) -> bool:
        with self._lock:
            return bool(self._cleanup_kind)

    def status(self) -> dict:
        with self._lock:
            elapsed = 0.0
            if self._started_at:
                end = self._finished_at or time.monotonic()
                elapsed = max(0.0, end - self._started_at)
            return {
                "state": self._state,
                "scan_id": self._scan_id,
                "scan_mode": self._scan_mode,
                "mode": self._scan_mode,
                "busy": self._state != "idle",
                "cleanup_busy": bool(self._cleanup_kind),
                "cleanup_kind": self._cleanup_kind,
                "can_start": self._state == "idle" and not self._cleanup_kind,
                "elapsed_s": round(elapsed, 3),
                "progress": self._progress.to_dict() if self._progress else None,
                "last_error": self._last_error,
                "last_scan_id": getattr(self._last_report, "scan_id", "") if self._last_report else "",
                "last_status": getattr(self._last_report, "status", "") if self._last_report else "",
                "last_coverage": getattr(self._last_report, "coverage", "") if self._last_report else "",
                "last_occupancy_scan_id": (
                    getattr(self._last_occupancy, "scan_id", "") if self._last_occupancy else ""
                ),
                "last_occupancy_status": (
                    getattr(self._last_occupancy, "status", "") if self._last_occupancy else ""
                ),
                "last_occupancy_coverage": (
                    getattr(self._last_occupancy, "coverage", "") if self._last_occupancy else ""
                ),
                "rules_version": (
                    self._active_snapshot.version if self._active_snapshot else self._rules.snapshot().version
                ),
                "rules_hash": (
                    self._active_snapshot.hash if self._active_snapshot else self._rules.snapshot().hash
                ),
                "rules_source": (
                    self._active_snapshot.source if self._active_snapshot else self._rules.snapshot().source
                ),
            }

    def reload_rules(
        self,
        rules: Iterable[Rule],
        green_rules: Iterable[Rule],
        version: str,
        *,
        operations: Optional[Iterable[Operation]] = None,
        source: Optional[str] = None,
    ) -> ReloadResult:
        with self._lock:
            if self._state != "idle":
                active = self._active_snapshot.version if self._active_snapshot else self._rules.snapshot().version
                return ReloadResult(
                    status="rejected",
                    code="SCAN_IN_PROGRESS",
                    message=f"扫描进行中，仍在使用规则版本 {active}；扫描结束后可重新加载。",
                    active_version=active,
                    scan_id=self._scan_id,
                )
            if self._cleanup_kind:
                active = self._active_snapshot.version if self._active_snapshot else self._rules.snapshot().version
                return ReloadResult(
                    status="rejected",
                    code="CLEANUP_IN_PROGRESS",
                    message=f"清理操作进行中，仍在使用规则版本 {active}；结束后可重新加载。",
                    active_version=active,
                )
            try:
                snapshot = self._rules.reload(
                    rules,
                    green_rules,
                    version,
                    operations=operations,
                    source=source,
                )
            except Exception as exc:  # noqa: BLE001 - reject invalid snapshots, keep LKG
                active = self._rules.snapshot().version
                return ReloadResult(
                    status="rejected",
                    code="INVALID_RULES",
                    message=f"{type(exc).__name__}: {exc}",
                    active_version=active,
                )
            return ReloadResult(
                status="reloaded",
                code="OK",
                message=f"规则版本 {snapshot.version} 已加载；新扫描使用该版本。",
                active_version=snapshot.version,
            )

    def reload_rules_from_manifest(self, manifest_path: Optional[str] = None) -> ReloadResult:
        with self._lock:
            if self._state != "idle":
                active = self._active_snapshot.version if self._active_snapshot else self._rules.snapshot().version
                return ReloadResult(
                    status="rejected",
                    code="SCAN_IN_PROGRESS",
                    message=f"扫描进行中，仍在使用规则版本 {active}；扫描结束后可重新加载。",
                    active_version=active,
                    scan_id=self._scan_id,
                )
            if self._cleanup_kind:
                active = self._active_snapshot.version if self._active_snapshot else self._rules.snapshot().version
                return ReloadResult(
                    status="rejected",
                    code="CLEANUP_IN_PROGRESS",
                    message=f"清理操作进行中，仍在使用规则版本 {active}；结束后可重新加载。",
                    active_version=active,
                )
            try:
                package = RuleLoader(manifest_path).load()
                snapshot = self._rules.reload_from_package(package)
            except Exception as exc:  # noqa: BLE001 - reject invalid packages, keep LKG
                active = self._rules.snapshot().version
                return ReloadResult(
                    status="rejected",
                    code="INVALID_RULES",
                    message=f"{type(exc).__name__}: {exc}",
                    active_version=active,
                )
            return ReloadResult(
                status="reloaded",
                code="OK",
                message=f"规则包 {snapshot.version} 已加载；新扫描使用该版本。",
                active_version=snapshot.version,
            )


class ServiceError(RuntimeError):
    """A pure-data service error; the UI renders it, it never deletes anything."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


class ScanService:
    """UI-independent facade over rules, scans, the SQLite index, and cache.

    Every public method returns plain dictionaries/lists.  This module never
    imports tkinter, so a future HTTP adapter can call the same methods without
    duplicating a single classification or pagination rule.  Scans are
    read-only; write paths are the explicit quarantine move, restore, and the
    explicit entry-id-only purge.  No scan or classification call deletes.
    """

    def __init__(
        self,
        rules: Optional[RuleService] = None,
        *,
        index_dir: Optional[str] = None,
        cache_path: Optional[str] = None,
        quarantine_root: Optional[str] = None,
        quarantine_retention_days: Optional[int] = None,
        quarantine_quota_bytes: Optional[int] = None,
        quarantine_encrypt: Optional[bool] = None,
        quarantine_encryptor: Optional[Callable[[str], tuple[bool, str]]] = None,
        quarantine_decryptor: Optional[Callable[[str], tuple[bool, str]]] = None,
        settings_path: Optional[str] = None,
        load_cache: bool = True,
        p2_allowlist_path: Optional[str] = None,
        p3_state_dir: Optional[str] = None,
        p3_launcher: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        p323_state_dir: Optional[str] = None,
        p323_launcher: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        p323_probe: Optional[Callable[[], bool]] = None,
        p4_state_dir: Optional[str] = None,
        p4_space_reader: Optional[Callable[[], tuple[int, int]]] = None,
        p4_uninstall_mode: Optional[str] = None,
        p324_state_dir: Optional[str] = None,
        p3_yellow_allowlist_path: Optional[str] = None,
        quarantine_yellow_root: Optional[str] = None,
        user_stash_root: Optional[str] = None,
        logs_dir: Optional[str] = None,
        preflight_runner: Optional[Callable[..., dict[str, Any]]] = None,
    ) -> None:
        self._rules = rules or RuleService()
        self._settings_path = str(settings_path or "")
        self._settings = load_settings(self._settings_path or None)
        effective_retention = (
            self._settings["retention_days"]
            if quarantine_retention_days is None
            else quarantine_retention_days
        )
        effective_quota = (
            self._settings["quota_bytes"]
            if quarantine_quota_bytes is None
            else quarantine_quota_bytes
        )
        self._injected_encryptor = quarantine_encryptor
        self._injected_decryptor = quarantine_decryptor
        effective_encrypt = (
            bool(self._settings.get("encrypt_quarantine", False))
            if quarantine_encrypt is None
            else bool(quarantine_encrypt)
        )
        self._index_dir = Path(index_dir) if index_dir else default_index_dir()
        self._logs_dir = Path(logs_dir) if logs_dir else default_log_dir()
        self._preflight_runner = preflight_runner or run_data_dir_preflight
        self._preflight_result: dict[str, Any] = {}
        self._cache_path = Path(cache_path) if cache_path else default_cache_path(CACHE_MODE)
        self._lock = threading.RLock()
        self._current_report: Optional[ScanReportV2] = None
        self._current_index_path: Optional[str] = None
        self._occupancy_report: Optional[OccupancyReport] = None
        self._occupancy_index_path: Optional[str] = None
        self._p2_report: Optional[ScanReportV2] = None
        self._p2_index_path: Optional[str] = None
        self._yellow_inventory: Optional[dict[str, Any]] = None
        self._cache_load: Optional[CacheLoad] = None
        self._last_outcome: dict[str, Any] = {}
        self._occupancy_last_outcome: dict[str, Any] = {}
        self._events: list[dict[str, Any]] = []
        self._prune_result: dict[str, Any] = {}
        self._quarantine = QuarantineService(
            self._rules,
            root=quarantine_root,
            retention_days=effective_retention,
            quota_bytes=effective_quota,
            encryptor=self._pick_encryptor(effective_encrypt),
            decryptor=self._pick_decryptor(effective_encrypt),
        )
        self._purge = PurgeService(self._quarantine)
        self._batch = BatchService(self._quarantine, self._purge)
        self._yellow_allowlist_path = str(
            p3_yellow_allowlist_path or default_yellow_allowlist_path()
        )
        self._yellow_policy = load_yellow_policy(
            self._rules.snapshot(), path=self._yellow_allowlist_path
        )
        self._yellow_quarantine = QuarantineService(
            self._rules,
            root=quarantine_yellow_root or default_yellow_quarantine_root(),
            retention_days=effective_retention,
            quota_bytes=effective_quota,
            encryptor=self._pick_encryptor(effective_encrypt),
            decryptor=self._pick_decryptor(effective_encrypt),
            schema=QUARANTINE_SCHEMA_V12,
            tier="yellow",
            policy_id=self._yellow_policy.policy_id,
            policy_version=self._yellow_policy.policy_version,
            allowlist_version=self._yellow_policy.version,
            allowlist_hash=self._yellow_policy.hash,
            allowed_rule_ids=YELLOW_RULE_IDS if self._yellow_policy.enabled else (),
        )
        self._user_stash = UserStashService(
            self._rules,
            root=user_stash_root or default_user_stash_root(),
            retention_days=effective_retention,
            protected_roots=(self._quarantine.root, self._yellow_quarantine.root),
        )
        # Share combined staging usage across green, yellow, and user staging so
        # total staged bytes never silently exceed the configured quota.
        self._quarantine.set_extra_usage(
            lambda: self._yellow_quarantine.usage_bytes() + self._user_stash.usage_bytes()
        )
        self._yellow_quarantine.set_extra_usage(
            lambda: self._quarantine.usage_bytes() + self._user_stash.usage_bytes()
        )
        self._yellow_purge = PurgeService(self._yellow_quarantine)
        self._p321 = YellowCleanupService(
            self._rules,
            self._yellow_quarantine,
            self._yellow_purge,
            index_dir=str(self._index_dir),
            allowlist_path=self._yellow_allowlist_path,
        )
        self._p2 = P2CleanupService(
            self._rules,
            self._batch,
            self._quarantine,
            index_dir=str(self._index_dir),
            allowlist_path=p2_allowlist_path or default_allowlist_path(),
            environment=inspect_environment(),
        )
        self._quarantine_reconcile: dict[str, Any] = {}
        self._p3 = P3Service(
            state_dir=p3_state_dir,
            launcher=p3_launcher,
            on_finish=self._on_p3_finish,
        )
        self._p323 = P323Service(
            state_dir=p323_state_dir,
            launcher=p323_launcher,
            probe=p323_probe,
            on_finish=self._on_p323_finish,
        )
        self._p4 = P4Service(
            state_dir=p4_state_dir,
            space_reader=p4_space_reader,
            uninstall_mode=p4_uninstall_mode
            if p4_uninstall_mode is not None
            else str(self._settings.get("uninstall_mode") or ""),
        )
        self._p324_state_dir = p324_state_dir
        self._coordinator = ScanCoordinator(
            self._rules,
            on_complete=self._on_scan_complete,
            on_occupancy_complete=self._on_occupancy_complete,
        )
        if load_cache:
            self.load_last_good()
        else:
            with self._lock:
                self._cache_load = CacheLoad(
                    status="disabled",
                    path=str(self._cache_path),
                    reason="cache loading disabled",
                )
        self.prune_old_indexes()
        try:
            self._quarantine_reconcile = self.reconcile_quarantine()
        except Exception as exc:  # noqa: BLE001 - startup must not be blocked by quarantine metadata
            self._quarantine_reconcile = {
                "schema": "cleantool.quarantine.reconcile.v1",
                "root": self._quarantine.root,
                "errors": [f"{type(exc).__name__}: {exc}"],
                "deleted_anything": False,
            }
            self._log_event(
                "quarantine_reconcile_failed",
                level="warning",
                reason=f"{type(exc).__name__}: {exc}",
            )
        self._yellow_quarantine_reconcile: dict[str, Any] = {}
        if Path(self._yellow_quarantine.root).is_dir():
            try:
                self._yellow_quarantine_reconcile = self._yellow_quarantine.reconcile()
            except Exception as exc:  # noqa: BLE001 - yellow metadata must not block startup
                self._yellow_quarantine_reconcile = {
                    "schema": "cleantool.quarantine.reconcile.v1",
                    "root": self._yellow_quarantine.root,
                    "errors": [f"{type(exc).__name__}: {exc}"],
                    "deleted_anything": False,
                }
                self._log_event(
                    "yellow_quarantine_reconcile_failed",
                    level="warning",
                    reason=f"{type(exc).__name__}: {exc}",
                )

    # -- cache ------------------------------------------------------------
    def load_last_good(self) -> CacheLoad:
        snapshot = self._rules.snapshot()
        load = read_cache(
            self._cache_path,
            mode=CACHE_MODE,
            tool_version=TOOL_VERSION,
            rules_version=snapshot.version,
            rules_hash=snapshot.hash,
        )
        with self._lock:
            self._cache_load = load
        if load.status == "ok":
            self._log_event("cache_loaded", scan_id=load.entry.scan_id, warnings=list(load.warnings))
        elif load.status == "invalid":
            self._log_event("cache_rejected", level="warning", reason=load.reason)
        return load

    def _on_scan_complete(self, report: ScanReportV2) -> None:
        outcome = {
            "scan_id": report.scan_id,
            "mode": report.mode,
            "status": report.status,
            "coverage": report.coverage,
            "complete": report.complete,
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        with self._lock:
            self._last_outcome = outcome
            if report.status == "complete" and report.mode != P2_MODE:
                self._current_report = report
                self._current_index_path = report.index_path
        if report.status != "complete":
            self._log_event("scan_finished", level="warning", **outcome)
            return
        if report.mode == P2_MODE:
            # P2 uses its own published index and never feeds the P1 start-up.
            with self._lock:
                self._p2_report = report
                self._p2_index_path = report.index_path
            try:
                self._p2.set_current_scan(report)
            except Exception as exc:  # noqa: BLE001 - a stale P2 index is not a crash
                self._log_event(
                    "p2_scan_register_failed",
                    level="warning",
                    scan_id=report.scan_id,
                    reason=f"{type(exc).__name__}: {exc}",
                )
            self._log_event(
                "p2_scan_finished",
                scan_id=report.scan_id,
                coverage=report.coverage,
                files=int(report.totals.get("files", 0)),
                bytes=int(report.totals.get("bytes", 0)),
            )
            return
        entry = build_cache_entry(report)
        if entry is None:
            self._log_event("scan_cached_skipped", scan_id=report.scan_id, reason="not-cacheable")
            return
        try:
            write_cache(self._cache_path, entry)
        except Exception as exc:  # noqa: BLE001 - cache is a convenience, never a scan failure
            self._log_event(
                "cache_write_failed",
                level="warning",
                scan_id=report.scan_id,
                reason=f"{type(exc).__name__}: {exc}",
            )
            return
        self._log_event("scan_cached", scan_id=report.scan_id, coverage=report.coverage)
        self.load_last_good()

    def _on_occupancy_complete(self, report: OccupancyReport) -> None:
        outcome = {
            "mode": "occupancy",
            "scan_id": report.scan_id,
            "status": report.status,
            "coverage": report.coverage,
            "complete": report.complete,
            "index_complete": report.index_complete,
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        with self._lock:
            self._occupancy_last_outcome = outcome
            if report.status == "complete":
                self._occupancy_report = report
                self._occupancy_index_path = report.index_path
        if report.status != "complete":
            self._log_event("occupancy_finished", level="warning", **outcome)
            return
        self._log_event(
            "occupancy_indexed",
            scan_id=report.scan_id,
            coverage=report.coverage,
            dirs=report.index_dir_rows,
            top=report.index_top_rows,
        )

    def _on_p3_finish(self, result: dict[str, Any]) -> None:
        """Release the cleanup slot when the elevated DISM process ends."""
        self._coordinator.end_cleanup()
        self._log_event(
            "p3_finished",
            level="info" if result.get("status") == "completed" else "warning",
            run_id=result.get("run_id", ""),
            status=result.get("status", ""),
            exit_code=result.get("exit_code"),
            reboot_required=result.get("reboot_required", False),
            free_delta=result.get("free_delta"),
        )

    def _on_p323_finish(self, result: dict[str, Any]) -> None:
        """Release the cleanup slot when the elevated DO command ends."""
        self._coordinator.end_cleanup()
        self._log_event(
            "p323_finished",
            level="info" if result.get("status") == "completed" else "warning",
            run_id=result.get("run_id", ""),
            status=result.get("status", ""),
            exit_code=result.get("exit_code"),
            free_delta=result.get("free_delta"),
        )

    def prune_old_indexes(self, *, keep: int = 3, dry_run: bool = False) -> dict:
        """Apply the fixed retention policy to tool-owned index files only."""
        if not self._index_dir.is_dir():
            result = {
                "index_dir": str(self._index_dir),
                "keep": keep,
                "dry_run": dry_run,
                "scanned": 0,
                "kept": 0,
                "protected": 0,
                "removed": [],
                "errors": [],
            }
            with self._lock:
                self._prune_result = result
            return result
        with self._lock:
            protect = {
                item
                for item in (
                    self._current_report.scan_id if self._current_report else "",
                    self._cache_load.entry.scan_id
                    if self._cache_load is not None and self._cache_load.entry is not None
                    else "",
                    self._occupancy_report.scan_id if self._occupancy_report else "",
                )
                if item
            }
        try:
            result = prune_index_dir(
                self._index_dir, keep=keep, protect=protect, dry_run=dry_run
            )
        except Exception as exc:  # noqa: BLE001 - retention never blocks a scan
            result = {
                "index_dir": str(self._index_dir),
                "keep": keep,
                "dry_run": dry_run,
                "scanned": 0,
                "kept": 0,
                "protected": 0,
                "removed": [],
                "errors": [f"{type(exc).__name__}: {exc}"],
            }
        with self._lock:
            self._prune_result = result
        if result.get("removed"):
            self._log_event(
                "index_pruned",
                keep=keep,
                removed=len(result["removed"]),
                dry_run=dry_run,
            )
        if result.get("errors"):
            self._log_event(
                "index_prune_failed",
                level="warning",
                errors=list(result["errors"])[:10],
            )
        return result

    # -- data directory preflight ------------------------------------------
    def data_dir_preflight(
        self,
        *,
        refresh: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Return the cached or fresh writability report for tool data dirs.

        A timed-out probe is sticky: re-probing a blocked path on every scan
        would leak one abandoned thread per attempt and can hang startup.  The
        user has to restart the tool (or call with force=True) to retry.
        """
        with self._lock:
            cached = dict(self._preflight_result) if self._preflight_result else {}
        if cached and not refresh:
            return cached
        if cached and not force and _preflight_timed_out(cached):
            return cached
        try:
            result = self._preflight_runner(
                index_dir=str(self._index_dir),
                logs_dir=str(self._logs_dir),
                quarantine_root=str(self._quarantine.root),
            )
            if not isinstance(result, dict) or "ok" not in result:
                raise ValueError("preflight runner returned an invalid result")
        except Exception as exc:  # noqa: BLE001 - preflight must not crash the UI
            result = {
                "schema": "cleantool.preflight.v1",
                "ok": False,
                "checked_at_utc": "",
                "checks": [],
                "message": f"数据目录预检失败：{type(exc).__name__}: {exc}",
                "deleted_anything": False,
            }
        with self._lock:
            self._preflight_result = dict(result)
        return dict(result)

    def _scan_preflight_block(self) -> Optional[dict[str, Any]]:
        result = self.data_dir_preflight(refresh=True)
        return None if result.get("ok") else result

    # -- scan lifecycle ---------------------------------------------------
    def rulepack_status(self) -> dict:
        from .rulepack import overlay_path

        overlay = self._rules.overlay or {}
        return {
            "schema": "cleantool.rulepack.status.v1",
            "active": bool(overlay),
            "name": overlay.get("name", ""),
            "version": overlay.get("version", ""),
            "applied_at": overlay.get("applied_at", ""),
            "entries": len(overlay.get("entries") or []),
            "applied_rules": self._rules.overlay_applied,
            "overlay_path": str(overlay_path()),
            "deleted_anything": False,
        }

    def apply_rulepack(self, path: str) -> dict:
        from datetime import datetime, timezone

        from .rulepack import load_pack, save_overlay

        ids = [rule.id for rule in self._rules.snapshot().rules]
        pack = load_pack(path, ids)
        pack["applied_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        target = save_overlay(pack)
        return {
            "schema": "cleantool.rulepack.status.v1",
            "status": "applied",
            "entries": len(pack["entries"]),
            "name": pack["name"],
            "version": pack["version"],
            "overlay_path": str(target),
            "deleted_anything": False,
        }

    def clear_rulepack(self) -> dict:
        from .rulepack import clear_overlay

        removed = clear_overlay()
        return {
            "schema": "cleantool.rulepack.status.v1",
            "status": "cleared" if removed else "absent",
            "deleted_anything": False,
        }

    def start_candidate_scan(self, options: Optional[ScanOptions] = None) -> dict:
        blocked = self._scan_preflight_block()
        if blocked is not None:
            return StartResult(
                status="busy",
                code="DATA_DIR_UNWRITABLE",
                message=str(blocked.get("message", "数据目录不可写。")),
            ).to_dict()
        if options is None:
            options = ScanOptions(index_dir=str(self._index_dir))
        elif options.index_dir is None:
            options.index_dir = str(self._index_dir)
        result = self._coordinator.start_candidate_scan(options)
        self._log_event("scan_start", status=result.status, scan_id=result.scan_id)
        return result.to_dict()

    def start_occupancy_scan(self, options: Optional[OccupancyOptions] = None) -> dict:
        blocked = self._scan_preflight_block()
        if blocked is not None:
            return StartResult(
                status="busy",
                code="DATA_DIR_UNWRITABLE",
                message=str(blocked.get("message", "数据目录不可写。")),
            ).to_dict()
        if options is None:
            options = OccupancyOptions(index_dir=str(self._index_dir))
        elif options.index_dir is None:
            options.index_dir = str(self._index_dir)
        result = self._coordinator.start_occupancy_scan(options)
        self._log_event(
            "occupancy_start", status=result.status, scan_id=result.scan_id
        )
        return result.to_dict()

    def cancel_scan(self) -> bool:
        cancelled = self._coordinator.cancel()
        if cancelled:
            self._log_event("scan_cancel_requested", scan_id=self._coordinator.status().get("scan_id", ""))
        return cancelled

    def wait_scan(self, timeout: Optional[float] = None) -> Optional[ScanReportV2]:
        return self._coordinator.wait(timeout)

    def wait_occupancy_scan(self, timeout: Optional[float] = None) -> Optional[OccupancyReport]:
        return self._coordinator.wait_occupancy(timeout)

    def status(self) -> dict:
        data = self._coordinator.status()
        with self._lock:
            load = self._cache_load
            data.update(
                {
                    "tool_version": TOOL_VERSION,
                    "has_result": self._current_report is not None,
                    "has_occupancy_result": self._occupancy_report is not None,
                    "occupancy_scan_id": (
                        self._occupancy_report.scan_id if self._occupancy_report else ""
                    ),
                    "last_outcome": dict(self._last_outcome),
                    "last_occupancy_outcome": dict(self._occupancy_last_outcome),
                    "cache_status": load.status if load else "missing",
                    "cache_scan_id": load.entry.scan_id if load and load.entry else "",
                    "cache_warnings": list(load.warnings) if load else [],
                    "index_dir": str(self._index_dir),
                    "index_prune": dict(self._prune_result),
                }
            )
        return data

    # -- quarantine / purge (P1.4b) ---------------------------------------
    def _quarantine_busy(self, action: str) -> dict:
        active = self._coordinator.status().get("scan_id", "")
        return {
            "schema": "cleantool.quarantine.result.v1",
            "status": "rejected",
            "code": "SCAN_IN_PROGRESS",
            "message": f"扫描进行中（{active}），拒绝{action}；扫描结束后再试。",
            "root": self._quarantine.root,
            "dry_run": False,
            "batch_id": "",
            "entry": None,
            "target_path": "",
            "quarantined_anything": False,
            "restored_anything": False,
            "deleted_anything": False,
            "rules_version": "",
            "rules_hash": "",
            "rules_known": False,
        }

    def _purge_busy(self, action: str) -> dict:
        active = self._coordinator.status().get("scan_id", "")
        return {
            "schema": "cleantool.purge.result.v1",
            "status": "rejected",
            "code": "SCAN_IN_PROGRESS",
            "message": f"扫描进行中（{active}），拒绝{action}；扫描结束后再试。",
            "root": self._quarantine.root,
            "dry_run": False,
            "batch_id": "",
            "entry": None,
            "target_path": "",
            "bytes_to_release": 0,
            "bytes_released": 0,
            "deleted_anything": False,
            "rules_version": "",
            "rules_hash": "",
            "rules_known": False,
        }

    def quarantine_file(self, path: str, *, apply: bool = False) -> dict:
        """Move one explicitly named green file into the same-volume quarantine."""
        if self._coordinator.status().get("busy"):
            return self._quarantine_busy("隔离操作")
        try:
            result = self._quarantine.quarantine_file(path, apply=apply)
        except Exception as exc:  # noqa: BLE001 - return a data error, never crash the UI
            result = {
                "schema": "cleantool.quarantine.result.v1",
                "status": "error",
                "code": "QUARANTINE_INTERNAL",
                "message": f"{type(exc).__name__}: {exc}",
                "root": self._quarantine.root,
                "dry_run": not apply,
                "batch_id": "",
                "entry": None,
                "target_path": "",
                "quarantined_anything": False,
                "restored_anything": False,
                "deleted_anything": False,
                "rules_version": "",
                "rules_hash": "",
                "rules_known": False,
            }
        self._log_event(
            "quarantine_file",
            status=result.get("status", ""),
            code=result.get("code", ""),
            apply=apply,
            path=path,
            batch_id=result.get("batch_id", ""),
        )
        return result

    def quarantine_entries(self, status: Optional[str] = None) -> dict:
        try:
            return self._quarantine.list_entries(status=status)
        except ValueError as exc:
            raise ServiceError("BAD_STATUS", str(exc)) from exc

    def _pick_encryptor(self, enabled: bool) -> Optional[Callable[[str], tuple[bool, str]]]:
        if not enabled:
            return None
        return self._injected_encryptor or efs_encrypt_file

    def _pick_decryptor(self, enabled: bool) -> Optional[Callable[[str], tuple[bool, str]]]:
        # Keep decryption available even when encrypting *new* files is turned
        # off, so previously encrypted entries can still be restored cleanly.
        return self._injected_decryptor or efs_decrypt_file

    def quarantine_settings(self) -> dict:
        """Current retention/quota/encryption policy plus live staging usage."""
        with self._lock:
            capacity = self._quarantine.capacity()
            return {
                "schema": SETTINGS_SCHEMA,
                "retention_days": self._quarantine.retention_days,
                "quota_bytes": self._quarantine.quota_bytes,
                "encrypt_quarantine": bool(self._quarantine.encryption_enabled()),
                "encryption_probe": efs_probe(self._quarantine.root),
                "used_bytes": capacity["used_bytes"],
                "remaining_bytes": capacity["remaining_bytes"],
                "unlimited": capacity["unlimited"],
                "retention_choices": list(RETENTION_CHOICES),
                "quota_choices": list(QUOTA_CHOICES),
                "settings_path": str(settings_path(self._settings_path or None)),
            }

    def update_quarantine_settings(
        self,
        *,
        retention_days: Optional[int] = None,
        quota_bytes: Optional[int] = None,
        encrypt_quarantine: Optional[bool] = None,
    ) -> dict:
        """Change retention/quota/encryption, persist, apply in place."""
        if retention_days is not None and not 0 <= int(retention_days) <= MAX_RETENTION_DAYS:
            raise ValueError(f"保留天数必须在 0–{MAX_RETENTION_DAYS} 之间（最长 {MAX_RETENTION_DAYS} 天）")
        if quota_bytes is not None and int(quota_bytes) < 0:
            raise ValueError("暂存上限不能为负数")
        with self._lock:
            encrypt = (
                self._quarantine.encryption_enabled()
                if encrypt_quarantine is None
                else bool(encrypt_quarantine)
            )
            data = normalize_settings(
                {
                    "schema": SETTINGS_SCHEMA,
                    "retention_days": (
                        self._quarantine.retention_days
                        if retention_days is None
                        else int(retention_days)
                    ),
                    "quota_bytes": (
                        self._quarantine.quota_bytes
                        if quota_bytes is None
                        else int(quota_bytes)
                    ),
                    "encrypt_quarantine": encrypt,
                    "uninstall_mode": self._settings.get("uninstall_mode", DEFAULT_UNINSTALL_MODE),
                    "update_channel": self._settings.get("update_channel", DEFAULT_UPDATE_CHANNEL),
                    "update_url": self._settings.get("update_url", DEFAULT_UPDATE_URL),
                    "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
            )
            for service in (self._quarantine, self._yellow_quarantine):
                service.set_policy(
                    retention_days=data["retention_days"],
                    quota_bytes=data["quota_bytes"],
                )
                service.set_encryption(
                    self._pick_encryptor(bool(data["encrypt_quarantine"])),
                    self._pick_decryptor(bool(data["encrypt_quarantine"])),
                )
            self._user_stash.set_policy(retention_days=data["retention_days"])
            save_settings(data, self._settings_path or None)
            self._settings = data
            return self.quarantine_settings()

    def quarantine_summary(self) -> dict:
        try:
            return self._quarantine.summary()
        except Exception as exc:  # noqa: BLE001 - diagnostics must stay usable
            return {
                "schema": "cleantool.quarantine.summary.v1",
                "root": self._quarantine.root,
                "exists": False,
                "status": "error",
                "batches": 0,
                "entries": 0,
                "counts": {state: 0 for state in QUARANTINE_STATUSES},
                "bytes_by_state": {},
                "bytes_quarantined": 0,
                "bytes_needs_review": 0,
                "bytes_restored": 0,
                "bytes_released": 0,
                "bytes_on_disk": 0,
                "needs_review": 0,
                "can_restore": 0,
                "can_purge": 0,
                "purge_due": 0,
                "rules_unknown": 0,
                "aborted_unconfirmed": 0,
                "orphan_count": 0,
                "orphans": [],
                "errors": [f"{type(exc).__name__}: {exc}"],
                "deleted_anything": False,
            }

    def restore_quarantine(self, entry_id: str, *, apply: bool = False) -> dict:
        if self._coordinator.status().get("busy"):
            return self._quarantine_busy("恢复操作")
        try:
            result = self._quarantine.restore(entry_id, apply=apply)
        except Exception as exc:  # noqa: BLE001 - return a data error, never crash the UI
            result = {
                "schema": "cleantool.quarantine.result.v1",
                "status": "error",
                "code": "RESTORE_INTERNAL",
                "message": f"{type(exc).__name__}: {exc}",
                "root": self._quarantine.root,
                "dry_run": not apply,
                "batch_id": "",
                "entry": None,
                "target_path": "",
                "quarantined_anything": False,
                "restored_anything": False,
                "deleted_anything": False,
                "rules_version": "",
                "rules_hash": "",
                "rules_known": False,
            }
        self._log_event(
            "quarantine_restore",
            status=result.get("status", ""),
            code=result.get("code", ""),
            apply=apply,
            entry_id=entry_id,
        )
        return result

    def purge_quarantine(self, entry_id: str, *, apply: bool = False) -> dict:
        """Explicitly purge one quarantined entry, by id only, dry-run by default."""
        if self._coordinator.status().get("busy"):
            return self._purge_busy("永久释放操作")
        try:
            result = self._purge.purge_entry(entry_id, apply=apply)
        except Exception as exc:  # noqa: BLE001 - return a data error, never crash the UI
            result = {
                "schema": "cleantool.purge.result.v1",
                "status": "error",
                "code": "PURGE_INTERNAL",
                "message": f"{type(exc).__name__}: {exc}",
                "root": self._quarantine.root,
                "dry_run": not apply,
                "batch_id": "",
                "entry": None,
                "target_path": "",
                "bytes_to_release": 0,
                "bytes_released": 0,
                "deleted_anything": False,
                "rules_version": "",
                "rules_hash": "",
                "rules_known": False,
            }
        self._log_event(
            "quarantine_purge",
            level="warning" if result.get("deleted_anything") else "info",
            status=result.get("status", ""),
            code=result.get("code", ""),
            apply=apply,
            entry_id=entry_id,
            bytes_released=result.get("bytes_released", 0),
        )
        return result


    # -- P1.5 explicit batch operations ----------------------------------
    def quarantine_batch(self, paths: Iterable[str], *, apply: bool = False) -> dict:
        """Run an explicit path list through the single-file quarantine service."""
        inputs = list(paths)
        if self._coordinator.status().get("busy"):
            return self._batch.busy_result("quarantine", inputs)
        try:
            result = self._batch.quarantine_paths(inputs, apply=apply)
        except Exception as exc:  # noqa: BLE001 - return a batch-level data error
            result = self._batch.error_result("quarantine", inputs, exc)
        self._log_event(
            "quarantine_batch",
            status=result.get("status", ""),
            code=result.get("code", ""),
            apply=apply,
            requested=result.get("requested", 0),
            unique=result.get("unique", 0),
            quarantined=((result.get("summary") or {}).get("succeeded", 0)),
        )
        return result

    def restore_quarantine_batch(
        self, entry_ids: Iterable[str], *, apply: bool = False
    ) -> dict:
        """Restore an explicit entry_id list; one failure never stops the batch."""
        inputs = list(entry_ids)
        if self._coordinator.status().get("busy"):
            return self._batch.busy_result("restore", inputs)
        try:
            result = self._batch.restore_entries(inputs, apply=apply)
        except Exception as exc:  # noqa: BLE001 - return a batch-level data error
            result = self._batch.error_result("restore", inputs, exc)
        self._log_event(
            "quarantine_restore_batch",
            status=result.get("status", ""),
            code=result.get("code", ""),
            apply=apply,
            requested=result.get("requested", 0),
            unique=result.get("unique", 0),
            restored=((result.get("summary") or {}).get("succeeded", 0)),
        )
        return result

    def purge_quarantine_batch(
        self, entry_ids: Iterable[str], *, apply: bool = False
    ) -> dict:
        """Permanently release an explicit entry_id list; dry-run by default."""
        inputs = list(entry_ids)
        if self._coordinator.status().get("busy"):
            return self._batch.busy_result("purge", inputs)
        try:
            result = self._batch.purge_entries(inputs, apply=apply)
        except Exception as exc:  # noqa: BLE001 - return a batch-level data error
            result = self._batch.error_result("purge", inputs, exc)
        self._log_event(
            "quarantine_purge_batch",
            level="warning" if result.get("deleted_anything") else "info",
            status=result.get("status", ""),
            code=result.get("code", ""),
            apply=apply,
            requested=result.get("requested", 0),
            unique=result.get("unique", 0),
            bytes_released=result.get("bytes_released", 0),
        )
        return result

    def confirm_quarantine_aborted(self, entry_id: str, *, apply: bool = False) -> dict:
        """Acknowledge an aborted move after re-proving it had no effect."""
        if self._coordinator.status().get("busy"):
            return self._quarantine_busy("确认 aborted")
        try:
            result = self._quarantine.confirm_aborted(entry_id, apply=apply)
        except Exception as exc:  # noqa: BLE001 - return a data error, never crash the UI
            result = {
                "schema": "cleantool.quarantine.result.v1",
                "status": "error",
                "code": "ABORT_CONFIRM_INTERNAL",
                "message": f"{type(exc).__name__}: {exc}",
                "root": self._quarantine.root,
                "dry_run": not apply,
                "batch_id": "",
                "entry": None,
                "target_path": "",
                "quarantined_anything": False,
                "restored_anything": False,
                "deleted_anything": False,
                "rules_version": "",
                "rules_hash": "",
                "rules_known": False,
            }
        self._log_event(
            "quarantine_abort_confirm",
            status=result.get("status", ""),
            code=result.get("code", ""),
            apply=apply,
            entry_id=entry_id,
        )
        return result

    def reconcile_quarantine(self) -> dict:
        result = self._quarantine.reconcile()
        try:
            user_rec = self._user_stash.reconcile()
        except Exception as exc:  # noqa: BLE001
            user_rec = {
                "schema": "cleantool.user_stash.reconcile.v1",
                "errors": [str(exc)],
                "orphan_count": 0,
                "changed_entries": 0,
                "deleted_anything": False,
            }
        result["user_stash"] = user_rec
        with self._lock:
            self._quarantine_reconcile = result
        if result.get("changed_entries") or result.get("errors") or user_rec.get("changed_entries") or user_rec.get("orphan_count"):
            self._log_event(
                "quarantine_reconciled",
                level="warning" if (result.get("errors") or user_rec.get("orphan_count")) else "info",
                changed_entries=int(result.get("changed_entries", 0)) + int(user_rec.get("changed_entries", 0)),
                orphans=int(result.get("orphan_count", 0)) + int(user_rec.get("orphan_count", 0)),
                errors=len(result.get("errors", [])) + len(user_rec.get("errors", [])),
            )
        return result

    # -- P2 explicit cleanup (plan / batched quarantine / undo) -----------
    def p2_policy(self) -> dict:
        return self._p2.policy_status()

    def p2_current_scan_id(self) -> str:
        return self._p2.current_scan_id()

    def p2_attach(self, scan_id: str) -> dict:
        try:
            return self._p2.attach_scan(scan_id)
        except Exception as exc:  # noqa: BLE001 - expose as structured service error
            code = getattr(exc, "code", "P2_INTERNAL")
            raise ServiceError(str(code), str(exc)) from exc

    def p2_scan(self, options: Optional[ScanOptions] = None) -> dict:
        """Start the read-only P2 scope scan using the frozen allowlist roots."""
        blocked = self._scan_preflight_block()
        if blocked is not None:
            return {
                "status": "rejected",
                "scan_id": "",
                "message": str(blocked.get("message", "数据目录不可写。")),
                "code": "DATA_DIR_UNWRITABLE",
            }
        policy = self._p2.policy_status()
        if not policy.get("enabled"):
            return {
                "status": "rejected",
                "scan_id": "",
                "message": policy.get("message", "P2 可清理集不可用，清理已禁用。"),
                "code": policy.get("code", "ALLOWLIST_UNAVAILABLE"),
            }
        if options is None:
            options = ScanOptions(index_dir=str(self._index_dir))
        elif options.index_dir is None:
            options.index_dir = str(self._index_dir)
        snapshot = self._rules.snapshot()
        green_rules = self._p2.green_rules()
        if not green_rules:
            return {
                "status": "rejected",
                "scan_id": "",
                "message": "P2 可清理集为空，清理已禁用。",
                "code": "ALLOWLIST_EMPTY",
            }
        result = self._coordinator.start_candidate_scan(
            options, mode=P2_MODE, green_rules=green_rules
        )
        self._log_event(
            "p2_scan_start",
            status=result.status,
            scan_id=result.scan_id,
            rules_version=snapshot.version,
            green_rules=len(green_rules),
        )
        return result.to_dict()

    def p2_candidates(
        self,
        *,
        offset: int = 0,
        limit: int = 200,
        rule_id: Optional[str] = None,
        order: str = "size_desc",
    ) -> dict:
        try:
            return self._p2.candidates(
                offset=offset, limit=limit, rule_id=rule_id, order=order
            )
        except Exception as exc:  # noqa: BLE001 - expose as structured service error
            code = getattr(exc, "code", "P2_INTERNAL")
            raise ServiceError(str(code), str(exc)) from exc

    def p2_plan(self, record_ids: Iterable[int], *, apps_closed: bool = False) -> dict:
        status = self._coordinator.status()
        if status.get("busy"):
            return self._p2_busy_plan()
        if status.get("cleanup_busy"):
            return self._p2_busy_plan(code="CLEANUP_IN_PROGRESS")
        return self._p2.plan(
            self._p2.current_scan_id(), list(record_ids), apps_closed=apps_closed
        )

    def p2_apply(
        self,
        plan_id: str,
        *,
        apply: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p2_busy_run("quarantine", "SCAN_IN_PROGRESS")
        if apply and not self._coordinator.begin_cleanup("p2_quarantine"):
            return self._p2_busy_run("quarantine", "CLEANUP_IN_PROGRESS")
        try:
            result = self._p2.apply(plan_id, apply=apply, cancel_event=cancel_event)
        finally:
            if apply:
                self._coordinator.end_cleanup()
        self._log_event(
            "p2_apply",
            level="warning" if result.get("status") in ("partial", "failed") else "info",
            plan_id=plan_id,
            status=result.get("status", ""),
            apply=apply,
            quarantined=int((result.get("summary") or {}).get("succeeded", 0)),
        )
        return result

    def p2_restore_entries(self, entry_ids: Iterable[str], *, apply: bool = False) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p2_busy_run("restore", "SCAN_IN_PROGRESS")
        if apply and not self._coordinator.begin_cleanup("p2_restore"):
            return self._p2_busy_run("restore", "CLEANUP_IN_PROGRESS")
        try:
            return self._p2.restore_entries(list(entry_ids), apply=apply)
        finally:
            if apply:
                self._coordinator.end_cleanup()

    def p2_undo(self, run_id: str, *, apply: bool = False) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p2_busy_run("undo", "SCAN_IN_PROGRESS")
        if apply and not self._coordinator.begin_cleanup("p2_undo"):
            return self._p2_busy_run("undo", "CLEANUP_IN_PROGRESS")
        try:
            return self._p2.undo_run(run_id, apply=apply)
        finally:
            if apply:
                self._coordinator.end_cleanup()

    def p2_due(self) -> dict:
        return self._p2.due_entries()

    def p2_release(
        self, entry_ids: Iterable[str], *, confirm: str, apply: bool = False
    ) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p2_busy_run("purge", "SCAN_IN_PROGRESS")
        if apply and not self._coordinator.begin_cleanup("p2_release"):
            return self._p2_busy_run("purge", "CLEANUP_IN_PROGRESS")
        try:
            return self._p2.release_entries(list(entry_ids), confirm=confirm, apply=apply)
        finally:
            if apply:
                self._coordinator.end_cleanup()

    # -- P3 official maintenance (DISM) ---------------------------------
    def p3_preview(self) -> dict:
        return self._p3.preview()

    def p3_status(self) -> dict:
        data = self._p3.status()
        coordinator = self._coordinator.status()
        data["cleanup_busy"] = bool(coordinator.get("cleanup_busy"))
        data["cleanup_kind"] = coordinator.get("cleanup_kind", "")
        return data

    def p3_start(self, operation_id: str, *, confirmed: bool) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p3_rejected("SCAN_IN_PROGRESS", "扫描进行中，不能运行官方维护。")
        if not self._coordinator.begin_cleanup("p3_official"):
            return self._p3_rejected("CLEANUP_IN_PROGRESS", "已有清理/隔离/释放操作进行中。")
        try:
            result = self._p3.start(operation_id, confirmed=confirmed)
        except Exception as exc:  # noqa: BLE001 - never leave the slot held
            self._coordinator.end_cleanup()
            return self._p3_rejected("P3_INTERNAL", f"{type(exc).__name__}: {exc}")
        if result.get("status") != "started":
            self._coordinator.end_cleanup()
        return result


    # -- P3.2.3 Delivery Optimization (official cmdlet) ------------------
    def p323_preview(self) -> dict:
        return self._p323.preview()

    def p323_status(self) -> dict:
        data = self._p323.status()
        coordinator = self._coordinator.status()
        data["cleanup_busy"] = bool(coordinator.get("cleanup_busy"))
        data["cleanup_kind"] = coordinator.get("cleanup_kind", "")
        return data

    def p323_start(self, operation_id: str, *, confirmed: bool) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p323_rejected("SCAN_IN_PROGRESS", "扫描进行中，不能运行 DO 清理。")
        if not self._coordinator.begin_cleanup("p3_do"):
            return self._p323_rejected("CLEANUP_IN_PROGRESS", "已有清理/隔离/释放操作进行中。")
        try:
            result = self._p323.start(operation_id, confirmed=confirmed)
        except Exception as exc:  # noqa: BLE001 - never leave the slot held
            self._coordinator.end_cleanup()
            return self._p323_rejected("P323_INTERNAL", f"{type(exc).__name__}: {exc}")
        if result.get("status") != "started":
            self._coordinator.end_cleanup()
        return result

    # -- P4 capacity watermark / uninstall baseline (read-only) ----------
    def p4_watermark(self) -> dict:
        return self._p4.watermark()

    def p4_snapshot(self, *, label: str = "") -> dict:
        return self._p4.snapshot(label=label, kind="manual")

    def p4_snapshots(self, *, limit: int = 20) -> dict:
        return self._p4.snapshots(limit=limit)

    def p4_uninstall_begin(self, app: str) -> dict:
        return self._p4.uninstall_begin(app)

    def p4_uninstall_end(self) -> dict:
        return self._p4.uninstall_end()

    def p4_mode(self) -> dict:
        return {
            "schema": "cleantool.p4.mode.v1",
            "uninstall_mode": self._p4.uninstall_mode,
            "choices": list(UNINSTALL_MODES),
            "deleted_anything": False,
        }

    def set_p4_mode(self, mode: str) -> dict:
        text = str(mode or "").strip().lower()
        if text not in UNINSTALL_MODES:
            raise ValueError(f"uninstall_mode 必须是 {', '.join(UNINSTALL_MODES)} 之一")
        self._p4.set_uninstall_mode(text)
        self._settings["uninstall_mode"] = text
        save_settings(dict(self._settings), self._settings_path or None)
        return self.p4_mode()

    # -- P3.4 store caches (official commands) ---------------------------
    def _p324_service(self, manager: str) -> StoreCacheService:
        return StoreCacheService(manager, state_dir=self._p324_state_dir)

    def p324_status(self, manager: str) -> dict:
        return self._p324_service(manager).status()

    def p324_clean(self, manager: str, *, apply: bool = False, confirmed: bool = False) -> dict:
        return self._p324_service(manager).clean(apply=apply, confirmed=confirmed)

    def p324_route_map(self, *, measure: bool = True) -> dict:
        return p324_route_map(measure=measure)

    # -- P3.2.0 yellow inventory (read-only) -----------------------------
    def p32_status(self) -> dict:
        with self._lock:
            last = self._yellow_inventory
        coordinator = self._coordinator.status()
        return {
            "schema": "cleantool.p3.yellow_inventory_status.v1",
            "busy": bool(coordinator.get("busy")),
            "cleanup_busy": bool(coordinator.get("cleanup_busy")),
            "cleanup_kind": coordinator.get("cleanup_kind", ""),
            "has_last": last is not None,
            "scan_id": (last or {}).get("scan_id", ""),
            "status": (last or {}).get("status", ""),
            "coverage": (last or {}).get("coverage", ""),
            "yellow_rules": (last or {}).get("yellow_rules", 0),
            "finished_at": (last or {}).get("finished_at", ""),
            "deleted_anything": False,
        }

    def p32_scan(
        self,
        *,
        max_seconds: float = 120.0,
        max_files: int = 200_000,
        cancel_event: Optional[object] = None,
    ) -> dict:
        coordinator = self._coordinator.status()
        if coordinator.get("busy"):
            return self._p32_busy("SCAN_IN_PROGRESS", "扫描进行中，不能生成谨慎区地图。")
        if not self._coordinator.begin_cleanup("p32_inventory"):
            return self._p32_busy("CLEANUP_IN_PROGRESS", "已有清理/隔离/释放操作进行中。")
        try:
            snapshot = self._rules.snapshot()
            inventory = scan_yellow(
                rules=snapshot.rules,
                rules_version=snapshot.version,
                rules_hash=snapshot.hash,
                max_seconds=max_seconds,
                max_files=max_files,
                cancel_event=cancel_event,
            )
            with self._lock:
                self._yellow_inventory = inventory
            return inventory
        except Exception as exc:  # noqa: BLE001 - never leave the slot held
            return {
                "schema": YELLOW_INVENTORY_SCHEMA,
                "status": "error",
                "code": "P32_INTERNAL",
                "message": f"{type(exc).__name__}: {exc}",
                "deleted_anything": False,
            }
        finally:
            self._coordinator.end_cleanup()

    def p32_last(self) -> Optional[dict]:
        with self._lock:
            return self._yellow_inventory

    def p32_list(self, *, route: str = "", limit: int = 500) -> dict:
        with self._lock:
            inventory = self._yellow_inventory
        if inventory is None:
            return {
                "schema": "cleantool.p3.yellow_list.v1",
                "status": "empty",
                "code": "NO_INVENTORY",
                "message": "本进程尚未生成谨慎区地图。p32-scan CLI 直接输出报告；读取已导出报告请用 p32-list --in <报告>。",
                "items": [],
                "total": 0,
                "deleted_anything": False,
            }
        items = list(inventory.get("items") or [])
        if route:
            items = [item for item in items if item.get("route") == route]
        total = len(items)
        limited = items[: max(0, int(limit))]
        return {
            "schema": "cleantool.p3.yellow_list.v1",
            "status": "ok",
            "scan_id": inventory.get("scan_id", ""),
            "rules_version": inventory.get("rules_version", ""),
            "rules_hash": inventory.get("rules_hash", ""),
            "coverage": inventory.get("coverage", ""),
            "route": route,
            "total": total,
            "items": limited,
            "deleted_anything": False,
        }

    # -- P3.2.1 yellow app-cache cleanup --------------------------------
    def p321_status(self) -> dict:
        data = self._p321.status()
        coordinator = self._coordinator.status()
        data["busy"] = bool(coordinator.get("busy"))
        data["cleanup_busy"] = bool(coordinator.get("cleanup_busy"))
        data["cleanup_kind"] = coordinator.get("cleanup_kind", "")
        return data

    def p321_scan(
        self,
        *,
        max_seconds: float = 120.0,
        max_files: int = 200_000,
        cancel_event: Optional[object] = None,
    ) -> dict:
        blocked = self._scan_preflight_block()
        if blocked is not None:
            return self._p321_busy_scan(
                "DATA_DIR_UNWRITABLE", str(blocked.get("message", "数据目录不可写。"))
            )
        coordinator = self._coordinator.status()
        if coordinator.get("busy"):
            return self._p321_busy_scan(
                "SCAN_IN_PROGRESS", "扫描进行中，不能生成黄色缓存索引。"
            )
        if not self._coordinator.begin_cleanup("p321_scan"):
            return self._p321_busy_scan(
                "CLEANUP_IN_PROGRESS", "已有清理/隔离/释放操作进行中。"
            )
        try:
            result = self._p321.scan(
                max_seconds=max_seconds,
                max_files=max_files,
                cancel_event=cancel_event,
            )
            self._log_event(
                "p321_scan",
                scan_id=result.get("scan_id", ""),
                status=result.get("status", ""),
                coverage=result.get("coverage", ""),
                files=int((result.get("totals") or {}).get("files", 0)),
                bytes=int((result.get("totals") or {}).get("bytes", 0)),
            )
            return result
        except Exception as exc:  # noqa: BLE001 - expose structured failure
            return {
                "schema": P321_SCAN_SCHEMA,
                "scan_id": "",
                "mode": P321_MODE,
                "status": "error",
                "coverage": "partial",
                "code": getattr(exc, "code", "P321_INTERNAL"),
                "message": f"{type(exc).__name__}: {exc}",
                "deleted_anything": False,
            }
        finally:
            self._coordinator.end_cleanup()

    def p321_candidates(
        self,
        *,
        scan_id: Optional[str] = None,
        offset: int = 0,
        limit: int = 200,
        rule_id: Optional[str] = None,
        order: str = "size_desc",
    ) -> dict:
        try:
            return self._p321.candidates(
                scan_id=scan_id,
                offset=offset,
                limit=limit,
                rule_id=rule_id,
                order=order,
            )
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", "P321_INTERNAL")
            raise ServiceError(str(code), str(exc)) from exc

    def p321_plan(
        self, record_ids: Iterable[int], *, scan_id: Optional[str] = None
    ) -> dict:
        coordinator = self._coordinator.status()
        if coordinator.get("busy"):
            return self._p321_busy_plan("SCAN_IN_PROGRESS")
        if coordinator.get("cleanup_busy"):
            return self._p321_busy_plan("CLEANUP_IN_PROGRESS")
        target = scan_id or self._p321.current_scan_id()
        try:
            return self._p321.plan(target, list(record_ids))
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", "P321_INTERNAL")
            return self._p321_error_plan(str(code), str(exc))

    def p321_apply(
        self,
        plan_id: str,
        *,
        apply: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p321_busy_run("quarantine", "SCAN_IN_PROGRESS")
        if apply and not self._coordinator.begin_cleanup("p321_quarantine"):
            return self._p321_busy_run("quarantine", "CLEANUP_IN_PROGRESS")
        try:
            result = self._p321.apply(
                plan_id, apply=apply, cancel_event=cancel_event
            )
        finally:
            if apply:
                self._coordinator.end_cleanup()
        self._log_event(
            "p321_apply",
            level="warning" if result.get("status") in ("partial", "failed") else "info",
            plan_id=plan_id,
            status=result.get("status", ""),
            apply=apply,
            quarantined=int((result.get("summary") or {}).get("succeeded", 0)),
        )
        return result

    def p321_entries(self, status: Optional[str] = None, *, limit: int = 500) -> dict:
        try:
            result = self._yellow_quarantine.list_entries(status)
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", "P321_INTERNAL")
            raise ServiceError(str(code), str(exc)) from exc
        entries = list(result.get("entries") or [])
        capped = max(0, min(int(limit), 2000))
        result["entries"] = entries[:capped]
        result["total"] = len(entries)
        result["truncated"] = len(entries) > capped
        result["deleted_anything"] = False
        return result

    def p321_restore(self, entry_ids: Iterable[str], *, apply: bool = False) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p321_busy_run("restore", "SCAN_IN_PROGRESS")
        if apply and not self._coordinator.begin_cleanup("p321_restore"):
            return self._p321_busy_run("restore", "CLEANUP_IN_PROGRESS")
        try:
            return self._p321.restore_entries(list(entry_ids), apply=apply)
        finally:
            if apply:
                self._coordinator.end_cleanup()

    def p321_undo(self, run_id: str, *, apply: bool = False) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p321_busy_run("undo", "SCAN_IN_PROGRESS")
        if apply and not self._coordinator.begin_cleanup("p321_undo"):
            return self._p321_busy_run("undo", "CLEANUP_IN_PROGRESS")
        try:
            return self._p321.undo_run(run_id, apply=apply)
        finally:
            if apply:
                self._coordinator.end_cleanup()

    def p321_release(
        self, entry_ids: Iterable[str], *, confirm: str, apply: bool = False
    ) -> dict:
        if self._coordinator.status().get("busy"):
            return self._p321_busy_run("release", "SCAN_IN_PROGRESS")
        if apply and not self._coordinator.begin_cleanup("p321_release"):
            return self._p321_busy_run("release", "CLEANUP_IN_PROGRESS")
        try:
            return self._p321.release_entries(
                list(entry_ids), confirm=confirm, apply=apply
            )
        finally:
            if apply:
                self._coordinator.end_cleanup()

    def _p321_busy_scan(self, code: str, message: str) -> dict:
        return {
            "schema": P321_SCAN_SCHEMA,
            "scan_id": "",
            "mode": P321_MODE,
            "status": "busy",
            "coverage": "partial",
            "code": code,
            "message": message,
            "deleted_anything": False,
        }

    def _p321_busy_plan(self, code: str) -> dict:
        return self._p321_error_plan(
            code,
            (
                "扫描进行中，不能生成黄色清理计划。"
                if code == "SCAN_IN_PROGRESS"
                else "清理操作进行中，不能生成新的黄色清理计划。"
            ),
        )

    def _p321_error_plan(self, code: str, message: str) -> dict:
        policy = self._p321.policy_status()
        return {
            "schema": P321_PLAN_SCHEMA,
            "status": "rejected",
            "code": code,
            "message": message,
            "plan_id": "",
            "created_at": "",
            "expires_at": "",
            "scan_id": self._p321.current_scan_id(),
            "scan_mode": P321_MODE,
            "policy_id": policy.get("policy_id", ""),
            "policy_version": policy.get("policy_version", ""),
            "allowlist_version": policy.get("version", ""),
            "allowlist_hash": policy.get("hash", ""),
            "rules_version": self._rules.snapshot().version,
            "rules_hash": self._rules.snapshot().hash,
            "app_check": {},
            "items": [],
            "summary": {
                "requested": 0,
                "unique": 0,
                "count": 0,
                "bytes": 0,
                "batches": 0,
                "batch_size": 100,
            },
            "deleted_anything": False,
        }

    def _p321_busy_run(self, kind: str, code: str) -> dict:
        return {
            "schema": P321_RUN_SCHEMA,
            "kind": kind,
            "status": "rejected",
            "code": code,
            "message": (
                "扫描进行中，拒绝黄色清理操作。"
                if code == "SCAN_IN_PROGRESS"
                else "清理操作进行中，拒绝黄色清理操作。"
            ),
            "plan_id": "",
            "run_id": "",
            "scan_id": self._p321.current_scan_id(),
            "scan_mode": P321_MODE,
            "items": [],
            "batches": [],
            "summary": {
                "requested": 0,
                "unique": 0,
                "succeeded": 0,
                "rejected": 0,
                "failed": 0,
                "needs_review": 0,
                "skipped": 0,
                "bytes": 0,
                "batches": 0,
                "batch_size": 100,
            },
            "deleted_anything": False,
            "bytes_released": 0,
        }

    def _p32_busy(self, code: str, message: str) -> dict:
        return {
            "schema": YELLOW_INVENTORY_SCHEMA,
            "status": "busy",
            "code": code,
            "message": message,
            "deleted_anything": False,
        }

    def _p3_rejected(self, code: str, message: str) -> dict:
        return {
            "schema": P3_RESULT_SCHEMA,
            "status": "rejected",
            "code": code,
            "message": message,
            "operation_id": P3_OPERATION_ID,
            "deleted_anything": False,
        }

    def _p323_rejected(self, code: str, message: str) -> dict:
        return {
            "schema": P323_RESULT_SCHEMA,
            "status": "rejected",
            "code": code,
            "message": message,
            "operation_id": P323_OPERATION_ID,
            "deleted_anything": False,
        }

    def _p2_busy_plan(self, *, code: str = "SCAN_IN_PROGRESS") -> dict:
        active = self._coordinator.status().get("scan_id", "")
        message = (
            f"扫描进行中（{active}），不能生成清理计划。"
            if code == "SCAN_IN_PROGRESS"
            else "清理操作进行中，不能生成新的清理计划。"
        )
        return {
            "schema": "cleantool.p2.plan.v1",
            "status": "rejected",
            "code": code,
            "message": message,
            "plan_id": "",
            "created_at": "",
            "expires_at": "",
            "scan_id": active,
            "scan_mode": P2_MODE,
            "index_path": "",
            "rules_version": self._rules.snapshot().version,
            "rules_hash": self._rules.snapshot().hash,
            "allowlist_version": "",
            "allowlist_hash": "",
            "apps": [],
            "items": [],
            "summary": {
                "count": 0,
                "bytes": 0,
                "a_count": 0,
                "b_count": 0,
                "batches": 0,
                "batch_size": 100,
            },
            "deleted_anything": False,
        }

    def _p2_busy_run(self, kind: str, code: str) -> dict:
        active = self._coordinator.status().get("scan_id", "")
        return {
            "schema": "cleantool.p2.run.v1",
            "kind": kind,
            "status": "rejected",
            "code": code,
            "message": (
                f"扫描进行中（{active}），拒绝 P2 {kind} 操作。"
                if code == "SCAN_IN_PROGRESS"
                else f"清理操作进行中，拒绝 P2 {kind} 操作。"
            ),
            "plan_id": "",
            "run_id": "",
            "scan_id": active,
            "scan_mode": P2_MODE,
            "rules_version": self._rules.snapshot().version,
            "rules_hash": self._rules.snapshot().hash,
            "allowlist_version": "",
            "allowlist_hash": "",
            "started_at": "",
            "finished_at": "",
            "items": [],
            "summary": {
                "requested": 0,
                "unique": 0,
                "succeeded": 0,
                "rejected": 0,
                "failed": 0,
                "needs_review": 0,
                "skipped": 0,
                "bytes": 0,
                "batches": 0,
                "batch_size": 100,
            },
            "batches": [],
            "deleted_anything": False,
            "bytes_released": 0,
        }

    # -- summaries --------------------------------------------------------
    def summary(self, scan_id: Optional[str] = None) -> dict:
        coordinator = self._coordinator.status()
        with self._lock:
            report = self._current_report
            load = self._cache_load
        if scan_id:
            if report is not None and report.scan_id == scan_id:
                return self._summary_from_report(report, coordinator)
            if load is not None and load.entry is not None and load.entry.scan_id == scan_id:
                return self._summary_from_cache(load, coordinator)
            path = self._index_for_scan(scan_id)
            if path is not None:
                return self._summary_from_index(path, coordinator)
            return self._empty_summary(coordinator, requested_scan_id=scan_id)
        if report is not None:
            return self._summary_from_report(report, coordinator)
        if load is not None and load.entry is not None:
            return self._summary_from_cache(load, coordinator)
        return self._empty_summary(coordinator)

    def _summary_from_report(self, report: ScanReportV2, coordinator: dict) -> dict:
        snapshot = self._rules.snapshot()
        return {
            "schema": "cleantool.summary.v1",
            "status": report.status,
            "source": "scan",
            "scan_id": report.scan_id,
            "scanned_at": report.finished_at or report.started_at,
            "duration_s": round(float(report.duration_s), 3),
            "coverage": report.coverage,
            "complete": bool(report.complete),
            "record_complete": report.status == "complete",
            "deleted_anything": False,
            "rules": {
                "version": report.rules_version,
                "hash": report.rules_hash,
                "source": snapshot.source,
            },
            "mode": report.mode,
            "scope_tiers": _scope_tiers(report.mode),
            "by_tier": {tier: dict(report.by_tier.get(tier, {})) for tier in ("red", "yellow", "green", "unknown")},
            "totals": dict(report.totals),
            "denied_dirs": int(report.totals.get("denied_dirs", 0)),
            "facets": report.facets,
            "index_path": report.index_path,
            "warnings": [],
            "cache_age_s": None,
            "updating": bool(coordinator.get("busy")),
            "scan_state": coordinator.get("state", "idle"),
            "last_error": coordinator.get("last_error", ""),
        }

    def _summary_from_cache(self, load: CacheLoad, coordinator: dict) -> dict:
        assert load.entry is not None
        entry = load.entry
        snapshot = self._rules.snapshot()
        path = self._index_for_scan(entry.scan_id)
        return {
            "schema": "cleantool.summary.v1",
            "status": "complete",
            "source": "cache",
            "scan_id": entry.scan_id,
            "scanned_at": entry.scanned_at,
            "duration_s": round(entry.duration_ms / 1000.0, 3),
            "coverage": entry.coverage,
            "complete": entry.coverage == "complete",
            "record_complete": True,
            "deleted_anything": False,
            "rules": {
                "version": entry.rules_version,
                "hash": entry.rules_hash,
                "source": snapshot.source,
            },
            "mode": entry.mode,
            "scope_tiers": _scope_tiers(entry.mode),
            "by_tier": {tier: dict(entry.by_tier.get(tier, {})) for tier in ("red", "yellow", "green", "unknown")},
            "totals": dict(entry.totals),
            "denied_dirs": int(entry.denied_dirs),
            "facets": None,
            "index_path": str(path) if path is not None else "",
            "warnings": list(load.warnings),
            "cache_age_s": load.age_s,
            "updating": bool(coordinator.get("busy")),
            "scan_state": coordinator.get("state", "idle"),
            "last_error": coordinator.get("last_error", ""),
        }

    def _summary_from_index(self, path: Path, coordinator: dict) -> dict:
        with ScanIndex(path) as index:
            meta = index.summary_meta()
            by_tier = index.by_tier()
            totals = index.totals()
            facets = index.facets()
        coverage = str(meta.get("coverage", "partial"))
        status = str(meta.get("status", "complete"))
        return {
            "schema": "cleantool.summary.v1",
            "status": status,
            "source": "index",
            "scan_id": str(meta.get("scan_id", path.stem)),
            "scanned_at": str(meta.get("finished_at", "")),
            "duration_s": round(int(meta.get("duration_ms", 0)) / 1000.0, 3),
            "coverage": coverage,
            "complete": status == "complete" and coverage == "complete",
            "record_complete": status == "complete",
            "deleted_anything": False,
            "rules": {
                "version": str(meta.get("rules_version", "")),
                "hash": str(meta.get("rules_hash", "")),
                "source": self._rules.snapshot().source,
            },
            "mode": str(meta.get("mode", "")),
            "scope_tiers": _scope_tiers(str(meta.get("mode", ""))),
            "by_tier": by_tier,
            "totals": totals,
            "denied_dirs": int(totals.get("denied_dirs", 0)),
            "facets": facets,
            "index_path": str(path),
            "warnings": [],
            "cache_age_s": None,
            "updating": bool(coordinator.get("busy")),
            "scan_state": coordinator.get("state", "idle"),
            "last_error": coordinator.get("last_error", ""),
        }

    def _empty_summary(self, coordinator: dict, requested_scan_id: str = "") -> dict:
        return {
            "schema": "cleantool.summary.v1",
            "status": "running" if coordinator.get("busy") else "no_result",
            "source": "none",
            "scan_id": requested_scan_id,
            "scanned_at": "",
            "duration_s": 0.0,
            "coverage": "none",
            "complete": False,
            "record_complete": False,
            "deleted_anything": False,
            "rules": {
                "version": self._rules.snapshot().version,
                "hash": self._rules.snapshot().hash,
                "source": self._rules.snapshot().source,
            },
            "mode": "",
            "scope_tiers": [],
            "by_tier": None,
            "totals": None,
            "denied_dirs": 0,
            "facets": None,
            "index_path": "",
            "warnings": [],
            "cache_age_s": None,
            "updating": bool(coordinator.get("busy")),
            "scan_state": coordinator.get("state", "idle"),
            "last_error": coordinator.get("last_error", ""),
        }

    # -- index queries ----------------------------------------------------
    def _index_for_scan(self, scan_id: str) -> Optional[Path]:
        if not scan_id or not all(ch.isalnum() or ch in "-_" for ch in scan_id):
            return None
        with self._lock:
            if (
                self._current_report is not None
                and self._current_report.scan_id == scan_id
                and self._current_index_path
            ):
                return Path(self._current_index_path)
        candidate = self._index_dir / f"{scan_id}.sqlite"
        return candidate if candidate.is_file() else None

    def _current_scan_id(self) -> str:
        with self._lock:
            if self._current_report is not None:
                return self._current_report.scan_id
            if self._cache_load is not None and self._cache_load.entry is not None:
                return self._cache_load.entry.scan_id
        return ""

    def page(
        self,
        tier: Optional[str] = None,
        status: Optional[str] = None,
        offset: int = 0,
        limit: int = 100,
        order: str = "size_desc",
        *,
        scan_id: Optional[str] = None,
        include_dirs: bool = False,
    ) -> dict:
        target_scan = scan_id or self._current_scan_id()
        path = self._index_for_scan(target_scan) if target_scan else None
        if path is None:
            raise ServiceError(
                "NO_INDEX",
                "上次索引已过期，点击重新扫描可查看文件列表。",
            )
        with ScanIndex(path) as index:
            result = index.page(
                tier=tier,
                status=status,
                offset=offset,
                limit=limit,
                order=order,
                files_only=not include_dirs,
            )
        result["source"] = "index"
        result["deleted_anything"] = False
        return result

    def top(self, limit: int = 50) -> list[dict]:
        target_scan = self._current_scan_id()
        path = self._index_for_scan(target_scan) if target_scan else None
        if path is None:
            raise ServiceError(
                "NO_INDEX",
                "上次索引已过期，点击重新扫描可查看文件列表。",
            )
        with ScanIndex(path) as index:
            return [record.to_dict() for record in index.top_candidates(limit)]

    # -- occupancy --------------------------------------------------------
    def _occupancy_index_for_scan(self, scan_id: str) -> Optional[Path]:
        if not scan_id or not all(ch.isalnum() or ch in "-_" for ch in scan_id):
            return None
        with self._lock:
            if (
                self._occupancy_report is not None
                and self._occupancy_report.scan_id == scan_id
                and self._occupancy_index_path
            ):
                return Path(self._occupancy_index_path)
        candidate = occupancy_index_path(self._index_dir, scan_id)
        return candidate if candidate.is_file() else None

    def _current_occupancy_scan_id(self) -> str:
        with self._lock:
            if self._occupancy_report is not None:
                return self._occupancy_report.scan_id
        return ""

    def occupancy_summary(self, scan_id: Optional[str] = None) -> dict:
        with self._lock:
            report = self._occupancy_report
        if report is not None and (not scan_id or report.scan_id == scan_id):
            return self._occupancy_summary_from_report(report)
        target = scan_id or self._current_occupancy_scan_id()
        path = self._occupancy_index_for_scan(target) if target else None
        if path is not None:
            return self._occupancy_summary_from_index(path)
        coordinator = self._coordinator.status()
        return {
            "schema": "cleantool.occupancy.summary.v1",
            "mode": "occupancy",
            "status": (
                "running"
                if coordinator.get("busy") and coordinator.get("scan_mode") == "occupancy"
                else "no_result"
            ),
            "source": "none",
            "scan_id": scan_id or "",
            "scanned_at": "",
            "duration_s": 0.0,
            "coverage": "none",
            "complete": False,
            "deleted_anything": False,
            "root": "",
            "drive": {"path": "", "total": 0, "used": 0, "free": 0},
            "totals": {},
            "top_by_tier": {},
            "denied_dirs": 0,
            "index_path": "",
            "top_count": 0,
            "warnings": [],
            "scan_state": coordinator.get("state", "idle"),
            "last_error": coordinator.get("last_error", ""),
        }

    def _occupancy_summary_from_report(self, report: OccupancyReport) -> dict:
        coordinator = self._coordinator.status()
        return {
            "schema": "cleantool.occupancy.summary.v1",
            "mode": "occupancy",
            "status": report.status,
            "source": "occupancy",
            "scan_id": report.scan_id,
            "scanned_at": report.finished_at or report.started_at,
            "duration_s": round(float(report.duration_s), 3),
            "coverage": report.coverage,
            "complete": bool(report.complete),
            "deleted_anything": False,
            "root": report.root,
            "drive": {
                "path": report.drive_path,
                "total": int(report.drive_total),
                "used": int(report.drive_used),
                "free": int(report.drive_free),
            },
            "totals": dict(report.totals),
            "top_by_tier": {
                tier: dict(report.top_by_tier.get(tier, {}))
                for tier in ("red", "yellow", "green", "unknown")
            },
            "denied_dirs": int(report.totals.get("denied_dirs", 0)),
            "index_path": report.index_path or "",
            "top_count": len(report.top_files),
            "warnings": [],
            "scan_state": coordinator.get("state", "idle"),
            "last_error": coordinator.get("last_error", ""),
        }

    def _occupancy_summary_from_index(self, path: Path) -> dict:
        with OccupancyIndex(path) as index:
            meta = index.summary_meta()
            top = index.top(50)
        totals = meta.get("totals") if isinstance(meta.get("totals"), dict) else {}
        by_tier = (
            meta.get("top_by_tier")
            if isinstance(meta.get("top_by_tier"), dict)
            else {}
        )
        if not by_tier:
            by_tier = {
                tier: {"files": 0, "bytes": 0}
                for tier in ("red", "yellow", "green", "unknown")
            }
            for item in top:
                tier = str(item.get("tier", "unknown"))
                if tier in by_tier:
                    by_tier[tier]["files"] += 1
                    by_tier[tier]["bytes"] += int(item.get("size", 0))
        coordinator = self._coordinator.status()
        coverage = str(meta.get("coverage", "partial"))
        status = str(meta.get("status", "complete"))
        return {
            "schema": "cleantool.occupancy.summary.v1",
            "mode": "occupancy",
            "status": status,
            "source": "occupancy_index",
            "scan_id": str(meta.get("scan_id", path.name.split(".")[0])),
            "scanned_at": str(meta.get("finished_at", "")),
            "duration_s": round(int(meta.get("duration_ms", 0)) / 1000.0, 3),
            "coverage": coverage,
            "complete": status == "complete" and coverage == "complete",
            "deleted_anything": False,
            "root": str(meta.get("root", "")),
            "drive": {
                "path": str(meta.get("drive_path", "")),
                "total": int(meta.get("drive_total", 0)),
                "used": int(meta.get("drive_used", 0)),
                "free": int(meta.get("drive_free", 0)),
            },
            "totals": totals,
            "top_by_tier": {
                tier: dict(by_tier.get(tier, {}))
                for tier in ("red", "yellow", "green", "unknown")
            },
            "denied_dirs": int(totals.get("denied_dirs", 0)),
            "index_path": str(path),
            "top_count": int(meta.get("top_rows", len(top))),
            "warnings": [],
            "scan_state": coordinator.get("state", "idle"),
            "last_error": coordinator.get("last_error", ""),
        }

    def occupancy_top(self, limit: int = 50, *, scan_id: Optional[str] = None) -> list[dict]:
        if not (1 <= limit <= 1000):
            raise ValueError("limit must be between 1 and 1000")
        target = scan_id or self._current_occupancy_scan_id()
        path = self._occupancy_index_for_scan(target) if target else None
        if path is None:
            raise ServiceError(
                "NO_OCCUPANCY_INDEX",
                "尚无全盘占用索引；点击“全盘占用索引”生成只读统计。",
            )
        with OccupancyIndex(path) as index:
            return index.top(limit)

    def occupancy_tree(
        self, parent: str = "", limit: int = 500, *, scan_id: Optional[str] = None
    ) -> dict:
        target = scan_id or self._current_occupancy_scan_id()
        path = self._occupancy_index_for_scan(target) if target else None
        if path is None:
            raise ServiceError(
                "NO_OCCUPANCY_INDEX",
                "尚无全盘占用索引；点击“全盘占用索引”生成只读统计。",
            )
        with OccupancyIndex(path) as index:
            return index.tree(parent, limit)

    # -- rules ------------------------------------------------------------
    def rules(self, tier: Optional[str] = None) -> list[dict]:
        if tier is not None and tier not in ("red", "yellow", "green", "unknown"):
            raise ValueError(f"bad tier: {tier!r}")
        snapshot = self._rules.snapshot()
        return [
            {**rule.to_dict(), "tier_label": rule.tier.label, "tier_color": rule.tier.color}
            for rule in snapshot.rules
            if tier is None or rule.tier.value == tier
        ]

    def rule(self, rule_id: str) -> Optional[dict]:
        snapshot = self._rules.snapshot()
        for rule in snapshot.rules:
            if rule.id == rule_id:
                return {**rule.to_dict(), "tier_label": rule.tier.label, "tier_color": rule.tier.color}
        return None

    def operations(self) -> list[dict]:
        return [operation.to_dict() for operation in self._rules.snapshot().operations]

    def reload_rules(self, manifest_path: Optional[str] = None) -> dict:
        result = self._coordinator.reload_rules_from_manifest(manifest_path)
        if result.status == "reloaded":
            self.load_last_good()
            self._log_event("rules_reloaded", version=result.active_version)
        else:
            self._log_event(
                "rules_reload_rejected",
                level="warning",
                code=result.code,
                active_version=result.active_version,
                scan_id=result.scan_id,
            )
        return result.to_dict()

    # -- explanation ------------------------------------------------------
    def classify(self, path: str) -> dict:
        snapshot = self._rules.snapshot()
        verdict = classify_path(path, snapshot.rules)
        data = verdict.to_dict()
        if (
            self._quarantine.contains(verdict.normalized_path)
            or self._yellow_quarantine.contains(verdict.normalized_path)
            or self._user_stash.contains(verdict.normalized_path)
        ):
            # The quarantine root is created by this tool, so no catalog rule
            # owns it.  Treat it as RED for every read-only view: it must never
            # be offered for cleaning, and the only exit is the restore entry.
            data.update(
                {
                    "tier": "red",
                    "risk_level": "red",
                    "risk_label": "禁碰区",
                    "category": "quarantine",
                    "rule_id": "QUARANTINE-INTERNAL",
                    "rule_title": "清理助手隔离区",
                    "reason": "这是清理助手的同盘隔离区；请使用“恢复”入口原样放回，不要直接删除或清理。",
                    "deletable": False,
                    "auto_select": False,
                    "match_kind": "internal",
                }
            )
            data["rule"] = None
        else:
            data["rule"] = self.rule(verdict.rule_id) if verdict.rule_id else None
        data["rules_version"] = snapshot.version
        data["deleted_anything"] = False
        return data

    # -- consumer-friendly unified stash, explanation & safe delete -------
    def explain_file(self, path: str, *, rule_id: Optional[str] = None) -> dict:
        """Return plain-Chinese explanation (what / impact / can_delete) for one file."""
        info = self.classify(path)
        rule = info.get("rule") if isinstance(info.get("rule"), dict) else None
        if rule is None and rule_id:
            rule = self.rule(rule_id)
        effective_rule_id = str(
            (rule or {}).get("id") or info.get("rule_id") or rule_id or ""
        )
        tier = str(info.get("tier", "unknown") or "unknown")
        policy = self._p2.refresh_policy()
        policy_entry = policy.entry(effective_rule_id) if effective_rule_id else None
        action_class = str((policy_entry or {}).get("action_class", "") or "")
        requires_closed = action_class == "B"

        rule_title = str(
            (rule or {}).get("title") or info.get("rule_title") or "未登记的文件"
        )
        raw_explain = str((rule or {}).get("explain") or "").strip()
        raw_why = str((rule or {}).get("why") or info.get("reason") or "").strip()
        category = str((rule or {}).get("category") or info.get("category") or "")

        if tier == "green" and policy_entry is not None:
            can_delete = True
            safety_label = (
                "可安全清理（建议先关闭对应软件）"
                if requires_closed
                else "可安全清理"
            )
            what = raw_explain or f"{rule_title}（软件或系统自动生成的临时/缓存文件）。"
            if raw_why:
                impact = (
                    f"{raw_why} 下次打开对应软件时会自动重新生成，不会影响你的个人文档或账号数据。"
                    if "重新生成" not in raw_why and "重建" not in raw_why
                    else raw_why
                )
            else:
                impact = "清理后软件下次使用时会按需重新生成，可能会有短暂加载，不影响你的个人文件与设置。"
            if requires_closed:
                impact += " 清理前请先关闭对应的浏览器或软件，避免文件被占用。"
        elif tier == "green":
            can_delete = False
            safety_label = "仅查看（当前未纳入一键清理范围）"
            what = raw_explain or f"{rule_title}（缓存或临时文件）。"
            impact = raw_why or "该目录当前仅用于空间查看，不会在本工具中被直接删除。"
        elif tier == "yellow":
            can_delete = False
            safety_label = "建议核对后再手动处理"
            what = raw_explain or f"{rule_title}（系统或软件保存的数据/缓存）。"
            impact = (
                raw_why
                or "可能影响软件记录、系统更新回退或本地缓存；请先确认不再需要，或前往“设置 → 高级工具”按指引处理。"
            )
        elif tier == "red":
            can_delete = False
            safety_label = "系统关键 · 已保护"
            what = raw_explain or f"{rule_title}（Windows 系统运行或关键用户数据目录）。"
            impact = (
                raw_why
                or "删除可能导致 Windows 无法启动、软件报错或重要个人数据丢失。本工具已强制保护，禁止清理。"
            )
        else:
            can_delete = False
            safety_label = "个人或未知文件 · 已保护"
            what = "未能识别为已知软件缓存，可能是你的个人文件、工作文档或自装程序数据。"
            impact = "为了避免误删重要文件，本工具默认严格保护未知文件，仅允许在“空间总览”中查看和定位。"

        return {
            "path": str(info.get("normalized_path") or path),
            "name": Path(str(info.get("normalized_path") or path)).name or str(path),
            "tier": tier,
            "rule_id": effective_rule_id,
            "rule_title": rule_title,
            "category": category,
            "what": what,
            "impact": impact,
            "can_delete": can_delete,
            "requires_closed": requires_closed,
            "action_class": action_class,
            "safety_label": safety_label,
        }

    def _stash_remaining_info(self, qsvc: QuarantineService, entry: dict) -> tuple[bool, int, str]:
        is_expired = bool(qsvc.is_purge_due(entry))
        purge_after_raw = qsvc.purge_after_utc(entry)
        if is_expired:
            return True, 0, "已到期（可彻底清理）"
        if not purge_after_raw:
            return False, -1, f"保留 {qsvc.retention_days} 天"
        try:
            due = datetime.fromisoformat(purge_after_raw.replace("Z", "+00:00"))
            now = datetime.now(timezone.utc)
            seconds = max(0, int((due - now).total_seconds()))
        except ValueError:
            return False, -1, f"保留 {qsvc.retention_days} 天"
        if seconds <= 0:
            return True, 0, "已到期（可彻底清理）"
        days = seconds // 86400
        hours = max(1, (seconds % 86400 + 3599) // 3600)
        if days >= 1:
            return False, seconds, f"剩余 {days} 天"
        return False, seconds, f"剩余约 {hours} 小时"

    def stash_list(self) -> dict:
        """Unified view of all active stashed files across green and yellow staging."""
        now_settings = self.quarantine_settings()
        items: list[dict] = []
        expired_count = 0
        expired_bytes = 0
        total_bytes = 0
        for bucket, qsvc in (("green", self._quarantine), ("yellow", self._yellow_quarantine)):
            try:
                listing = qsvc.list_entries()
            except Exception:  # noqa: BLE001
                continue
            for raw in listing.get("entries", []) or []:
                status = str(raw.get("status", "") or "")
                if status not in ("quarantined", "needs_review"):
                    continue
                size = max(0, int(raw.get("size", 0) or 0))
                is_expired, rem_sec, rem_text = self._stash_remaining_info(qsvc, raw)
                rule_id = str(raw.get("rule_id", "") or "")
                rule = self.rule(rule_id) if rule_id else None
                original_path = str(raw.get("original_path", "") or "")
                item = {
                    "entry_id": str(raw.get("entry_id", "") or ""),
                    "bucket": bucket,
                    "original_path": original_path,
                    "file_name": Path(original_path).name or original_path,
                    "size": size,
                    "status": status,
                    "status_label": "已暂存（可还原）" if status == "quarantined" else "需人工核对",
                    "moved_at": str(raw.get("moved_at", "") or raw.get("created_at", "") or ""),
                    "purge_after_utc": str(qsvc.purge_after_utc(raw) or ""),
                    "is_expired": is_expired,
                    "remaining_seconds": rem_sec,
                    "remaining_text": rem_text,
                    "can_restore": status == "quarantined",
                    "can_purge": status == "quarantined",
                    "rule_id": rule_id,
                    "rule_title": str((rule or {}).get("title") or rule_id or "暂存文件"),
                    "what": str((rule or {}).get("explain") or "之前清理时移入暂存箱的缓存文件。"),
                    "impact": str((rule or {}).get("why") or "还原后会放回原位置；永久删除后将彻底释放空间且无法找回。"),
                    "error": str(raw.get("error", "") or ""),
                }
                items.append(item)
                total_bytes += size
                if is_expired and status == "quarantined":
                    expired_count += 1
                    expired_bytes += size
        # Also include user-chosen files & folders staged from Space Lens
        # (including needs_review & crash-orphan items so nothing silently vanishes)
        for raw in self._user_stash.list_entries(include_orphans=True):
            u_status = str(raw.get("status", "") or "")
            if u_status not in ("quarantined", "needs_review", "pending"):
                continue
            size = max(0, int(raw.get("size", 0) or 0))
            is_expired, rem_sec, rem_text = self._stash_remaining_info(self._user_stash, raw)
            kind = str(raw.get("kind", "file") or "file")
            original_path = str(raw.get("original_path", "") or "")
            fname = str(raw.get("file_name", "") or Path(original_path).name or original_path)
            display_name = f"[文件夹] {fname}" if (kind == "dir" and not fname.startswith("[")) else fname
            integrity_status = str(raw.get("integrity_status", "legacy_unverified") or "legacy_unverified")
            is_orphan = bool(raw.get("orphan", False))
            if u_status == "needs_review" or is_orphan:
                status_label = "需人工核对（原样保留）"
                can_restore = False
                can_purge = False
            elif u_status == "pending":
                status_label = "中断待对账（请先核对）"
                can_restore = False
                can_purge = False
            elif integrity_status == "legacy_unverified":
                status_label = "旧版暂存（无哈希·需核对）"
                can_restore = True
                # Never auto-include unverified legacy items in one-click expired purge
                can_purge = False
            else:
                status_label = "已暂存（已校验·可还原）"
                can_restore = True
                can_purge = True
            item = {
                "entry_id": str(raw.get("entry_id", "") or ""),
                "bucket": "user",
                "kind": kind,
                "original_path": original_path or str(raw.get("stash_path", "") or ""),
                "stash_path": str(raw.get("stash_path", "") or ""),
                "file_name": display_name,
                "size": size,
                "status": u_status,
                "status_label": status_label,
                "integrity_status": integrity_status,
                "orphan": is_orphan,
                "moved_at": str(raw.get("moved_at", "") or ""),
                "purge_after_utc": str(self._user_stash.purge_after_utc(raw) or ""),
                "is_expired": is_expired if u_status == "quarantined" else False,
                "remaining_seconds": rem_sec,
                "remaining_text": rem_text if u_status == "quarantined" else "需人工核对",
                "can_restore": can_restore,
                "can_purge": can_purge,
                "rule_id": "",
                "rule_title": str(raw.get("owner") or "自选文件/目录"),
                "what": str(raw.get("what") or "你在「空间透视」中手动移入暂存箱的项目。"),
                "impact": str(raw.get("impact") or "还原后会原样放回原位置；永久删除将彻底释放空间且不可找回。"),
                "error": str(raw.get("error", "") or ""),
            }
            items.append(item)
            total_bytes += size
            if item["is_expired"] and item["can_purge"]:
                expired_count += 1
                expired_bytes += size
        items.sort(key=lambda row: (not row["is_expired"], row["moved_at"]), reverse=False)
        return {
            "schema": "cleantool.stash.list.v1",
            "items": items,
            "total_count": len(items),
            "total_bytes": total_bytes,
            "expired_count": expired_count,
            "expired_bytes": expired_bytes,
            "retention_days": int(now_settings["retention_days"]),
            "quota_bytes": int(now_settings["quota_bytes"]),
            "used_bytes": int(now_settings["used_bytes"]),
            "remaining_bytes": now_settings["remaining_bytes"],
            "unlimited": bool(now_settings["unlimited"]),
        }

    def _entry_bucket(self, entry_id: str) -> Optional[str]:
        if str(entry_id).startswith("usr-"):
            try:
                self._user_stash.find_entry(entry_id)
                return "user"
            except UserStashError:
                return None
        for bucket, qsvc in (("green", self._quarantine), ("yellow", self._yellow_quarantine)):
            try:
                qsvc._find_entry(entry_id)
                return bucket
            except QuarantineError:
                continue
        try:
            self._user_stash.find_entry(entry_id)
            return "user"
        except UserStashError:
            return None

    def stash_restore(
        self,
        entry_ids: Iterable[str],
        *,
        allow_unverified_legacy: bool = False,
    ) -> dict:
        """Restore one or more stashed entries back to their original locations."""
        ids = [str(x).strip() for x in entry_ids if str(x).strip()]
        if not ids:
            return {
                "status": "rejected",
                "code": "EMPTY_SELECTION",
                "message": "请先选择要还原的文件。",
                "restored": 0,
                "failed": 0,
                "restored_bytes": 0,
                "items": [],
            }
        if self._coordinator.status().get("busy"):
            return {
                "status": "rejected",
                "code": "SCAN_IN_PROGRESS",
                "message": "正在扫描磁盘，请等待扫描完成后再还原。",
                "restored": 0,
                "failed": len(ids),
                "restored_bytes": 0,
                "items": [],
            }
        if not self._coordinator.begin_cleanup("stash_restore"):
            return {
                "status": "rejected",
                "code": "CLEANUP_IN_PROGRESS",
                "message": "当前有其他清理或恢复操作正在进行，请稍候。",
                "restored": 0,
                "failed": len(ids),
                "restored_bytes": 0,
                "items": [],
            }
        restored = 0
        failed = 0
        restored_bytes = 0
        items: list[dict] = []
        try:
            for eid in ids:
                bucket = self._entry_bucket(eid)
                if bucket is None:
                    failed += 1
                    items.append(
                        {"entry_id": eid, "status": "rejected", "code": "ENTRY_NOT_FOUND", "message": "暂存箱中找不到该条目。"}
                    )
                    continue
                if bucket == "user":
                    res = self._user_stash.restore(
                        eid,
                        allow_unverified_legacy=allow_unverified_legacy,
                    )
                else:
                    qsvc = self._quarantine if bucket == "green" else self._yellow_quarantine
                    res = qsvc.restore(eid, apply=True)
                items.append(res)
                if res.get("status") == "restored":
                    restored += 1
                    entry = res.get("entry") if isinstance(res.get("entry"), dict) else {}
                    restored_bytes += max(0, int(entry.get("size", 0) or 0))
                else:
                    failed += 1
        finally:
            self._coordinator.end_cleanup()
        status = "completed" if failed == 0 else ("partial" if restored > 0 else "failed")
        message = (
            f"已成功还原 {restored} 个文件到原位置。"
            if failed == 0
            else f"已还原 {restored} 个文件，{failed} 个未能还原（可能原位置已有同名文件）。"
        )
        self._log_event("stash_restore", status=status, restored=restored, failed=failed)
        return {
            "status": status,
            "code": "OK" if failed == 0 else "PARTIAL",
            "message": message,
            "restored": restored,
            "failed": failed,
            "restored_bytes": restored_bytes,
            "items": items,
        }

    def stash_purge_permanent(
        self,
        entry_ids: Iterable[str],
        *,
        confirm_permanent: bool = False,
        allow_unverified_legacy: bool = False,
    ) -> dict:
        """Permanently delete user-confirmed stashed entries (irreversible)."""
        ids = [str(x).strip() for x in entry_ids if str(x).strip()]
        if not confirm_permanent:
            return {
                "status": "rejected",
                "code": "CONFIRM_REQUIRED",
                "message": "永久删除无法找回，必须先由用户明确确认风险。",
                "purged": 0,
                "failed": 0,
                "bytes_released": 0,
                "deleted_anything": False,
                "items": [],
            }
        if not ids:
            return {
                "status": "rejected",
                "code": "EMPTY_SELECTION",
                "message": "请先选择要永久删除的文件。",
                "purged": 0,
                "failed": 0,
                "bytes_released": 0,
                "deleted_anything": False,
                "items": [],
            }
        if self._coordinator.status().get("busy"):
            return {
                "status": "rejected",
                "code": "SCAN_IN_PROGRESS",
                "message": "正在扫描磁盘，请等待扫描完成后再执行删除。",
                "purged": 0,
                "failed": len(ids),
                "bytes_released": 0,
                "deleted_anything": False,
                "items": [],
            }
        if not self._coordinator.begin_cleanup("stash_purge"):
            return {
                "status": "rejected",
                "code": "CLEANUP_IN_PROGRESS",
                "message": "当前有其他清理或恢复操作正在进行，请稍候。",
                "purged": 0,
                "failed": len(ids),
                "bytes_released": 0,
                "deleted_anything": False,
                "items": [],
            }
        purged = 0
        failed = 0
        bytes_released = 0
        deleted_anything = False
        items: list[dict] = []
        try:
            for eid in ids:
                bucket = self._entry_bucket(eid)
                if bucket is None:
                    failed += 1
                    items.append(
                        {"entry_id": eid, "status": "rejected", "code": "ENTRY_NOT_FOUND", "message": "暂存箱中找不到该条目。"}
                    )
                    continue
                if bucket == "user":
                    res = purge_user_stash_entry(
                        self._user_stash,
                        eid,
                        apply=True,
                        ignore_retention=True,
                        allow_unverified_legacy=allow_unverified_legacy,
                    )
                else:
                    psvc = self._purge if bucket == "green" else self._yellow_purge
                    res = psvc.purge_entry_confirmed(eid, apply=True)
                items.append(res)
                if res.get("deleted_anything"):
                    deleted_anything = True
                if res.get("status") == "purged":
                    purged += 1
                    bytes_released += max(0, int(res.get("bytes_released", 0) or 0))
                else:
                    failed += 1
        finally:
            self._coordinator.end_cleanup()
        status = "completed" if failed == 0 else ("partial" if purged > 0 else "failed")
        message = (
            f"已永久删除 {purged} 个文件，释放空间完成（不可恢复）。"
            if failed == 0
            else f"已永久删除 {purged} 个文件，{failed} 个未能删除。"
        )
        self._log_event(
            "stash_purge_permanent",
            status=status,
            purged=purged,
            failed=failed,
            bytes_released=bytes_released,
        )
        return {
            "status": status,
            "code": "OK" if failed == 0 else "PARTIAL",
            "message": message,
            "purged": purged,
            "failed": failed,
            "bytes_released": bytes_released,
            "deleted_anything": deleted_anything,
            "items": items,
        }

    def stash_purge_expired(self, *, confirm_permanent: bool = False) -> dict:
        """Permanently delete all stashed entries whose retention period has expired."""
        if not confirm_permanent:
            return {
                "status": "rejected",
                "code": "CONFIRM_REQUIRED",
                "message": "清理已到期文件为永久删除，需用户确认后执行。",
                "purged": 0,
                "failed": 0,
                "bytes_released": 0,
                "deleted_anything": False,
                "items": [],
            }
        listing = self.stash_list()
        expired_ids = [
            row["entry_id"]
            for row in listing.get("items", [])
            if row.get("is_expired") and row.get("can_purge")
        ]
        if not expired_ids:
            return {
                "status": "completed",
                "code": "NOTHING_EXPIRED",
                "message": "当前没有已到期的暂存文件。",
                "purged": 0,
                "failed": 0,
                "bytes_released": 0,
                "deleted_anything": False,
                "items": [],
            }
        return self.stash_purge_permanent(expired_ids, confirm_permanent=True)

    def direct_permanent_delete(
        self,
        record_ids: Iterable[int],
        *,
        apps_closed: bool = False,
        confirm_permanent: bool = False,
    ) -> dict:
        """Permanently delete allowlist-verified P2 files via quarantine -> purge.

        Never bypasses the P2 allowlist, red-rule blocks, reparse checks, or
        the single PurgeService deletion owner.
        """
        ids = [int(x) for x in record_ids]
        if not confirm_permanent:
            return {
                "status": "rejected",
                "code": "CONFIRM_REQUIRED",
                "message": "永久删除无法找回，必须先由用户确认风险。",
                "purged": 0,
                "quarantined_left": 0,
                "failed": 0,
                "bytes_released": 0,
                "deleted_anything": False,
                "items": [],
            }
        if not ids:
            return {
                "status": "rejected",
                "code": "EMPTY_SELECTION",
                "message": "请先选择要删除的文件。",
                "purged": 0,
                "quarantined_left": 0,
                "failed": 0,
                "bytes_released": 0,
                "deleted_anything": False,
                "items": [],
            }
        plan = self.p2_plan(ids, apps_closed=apps_closed)
        if plan.get("status") not in ("planned", "ready"):
            return {
                "status": "rejected",
                "code": str(plan.get("code", "PLAN_REJECTED")),
                "message": str(plan.get("message", "所选文件未通过安全核验，拒绝删除。")),
                "purged": 0,
                "quarantined_left": 0,
                "failed": len(ids),
                "bytes_released": 0,
                "deleted_anything": False,
                "items": plan.get("rejected", []),
            }
        apply_result = self.p2_apply(str(plan.get("plan_id", "")), apply=True)
        quarantined_ids: list[str] = []
        apply_failed = 0
        for item in apply_result.get("items", []) or []:
            if item.get("status") == "quarantined" and item.get("entry_id"):
                quarantined_ids.append(str(item["entry_id"]))
            elif item.get("status") not in ("planned",):
                apply_failed += 1
        if not quarantined_ids:
            return {
                "status": "failed",
                "code": str(apply_result.get("code", "NO_FILE_STAGED")),
                "message": str(
                    apply_result.get("message", "未能安全隔离所选文件，未执行永久删除。")
                ),
                "purged": 0,
                "quarantined_left": 0,
                "failed": max(apply_failed, len(ids)),
                "bytes_released": 0,
                "deleted_anything": False,
                "items": apply_result.get("items", []),
            }
        purge_result = self.stash_purge_permanent(quarantined_ids, confirm_permanent=True)
        purged = int(purge_result.get("purged", 0))
        purge_failed = int(purge_result.get("failed", 0))
        total_failed = apply_failed + purge_failed
        status = (
            "completed"
            if total_failed == 0 and purged == len(quarantined_ids)
            else ("partial" if purged > 0 else "failed")
        )
        if total_failed == 0:
            message = f"已永久删除 {purged} 个文件并释放空间（不可恢复）。"
        elif purge_failed > 0:
            message = (
                f"已永久删除 {purged} 个文件；另有 {purge_failed} 个保留在恢复区，"
                f"{apply_failed} 个未能处理（可能正被占用）。"
            )
        else:
            message = f"已永久删除 {purged} 个文件，{apply_failed} 个文件跳过或被占用。"
        return {
            "status": status,
            "code": "OK" if total_failed == 0 else "PARTIAL",
            "message": message,
            "purged": purged,
            "quarantined_left": purge_failed,
            "failed": total_failed,
            "bytes_released": int(purge_result.get("bytes_released", 0)),
            "deleted_anything": bool(purge_result.get("deleted_anything", False)),
            "items": purge_result.get("items", []),
        }

    # -- P5 manual update check & installation integrity ------------------
    def update_settings(self) -> dict:
        with self._lock:
            return {
                "schema": SETTINGS_SCHEMA,
                "tool_version": TOOL_VERSION,
                "update_channel": str(
                    self._settings.get("update_channel", DEFAULT_UPDATE_CHANNEL)
                    or DEFAULT_UPDATE_CHANNEL
                ),
                "update_url": str(
                    self._settings.get("update_url", DEFAULT_UPDATE_URL) or ""
                ),
                "channels": list(UPDATE_CHANNELS),
                "auto_check": False,
                "deleted_anything": False,
            }

    def set_update_settings(
        self,
        *,
        update_url: Optional[str] = None,
        update_channel: Optional[str] = None,
    ) -> dict:
        with self._lock:
            url = (
                str(self._settings.get("update_url", "") or "")
                if update_url is None
                else str(update_url).strip()
            )
            if url and url.lower().startswith("http://"):
                raise ValueError("更新源仅支持 https:// 安全地址或本地清单文件路径，不支持 http://。")
            channel = (
                str(self._settings.get("update_channel", DEFAULT_UPDATE_CHANNEL) or DEFAULT_UPDATE_CHANNEL)
                if update_channel is None
                else str(update_channel).strip().lower()
            )
            if channel not in UPDATE_CHANNELS:
                raise ValueError(f"更新通道必须是 {', '.join(UPDATE_CHANNELS)} 之一。")
            data = normalize_settings(
                {
                    **self._settings,
                    "update_url": url,
                    "update_channel": channel,
                    "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
            )
            save_settings(data, self._settings_path or None)
            self._settings = data
            return self.update_settings()

    def check_for_update(
        self,
        *,
        source: Optional[str] = None,
        channel: Optional[str] = None,
        fetcher: Optional[Callable[[str], bytes]] = None,
    ) -> dict:
        """Explicit user-triggered update check (HTTPS manifest or local file)."""
        cfg = self.update_settings()
        target = str(source if source is not None else cfg["update_url"]).strip()
        chosen_channel = str(channel if channel is not None else cfg["update_channel"]).strip().lower()
        result = _check_update(
            target,
            current_version=TOOL_VERSION,
            channel=chosen_channel,
            fetcher=fetcher,
        )
        self._log_event(
            "update_checked",
            status=result.get("status", ""),
            code=result.get("code", ""),
            update_available=bool(result.get("update_available")),
        )
        return result

    def download_verified_update(
        self,
        manifest: dict,
        dest_dir: str,
        *,
        downloader: Optional[Callable[[str], bytes]] = None,
    ) -> dict:
        """Download and SHA-256 verify a release archive without auto-executing it."""
        result = _download_update(manifest, dest_dir, downloader=downloader)
        self._log_event(
            "update_downloaded",
            status=result.get("status", ""),
            code=result.get("code", ""),
            ok=bool(result.get("ok")),
        )
        return result

    def verify_installation_integrity(self, install_dir: Optional[str] = None) -> dict:
        """Verify SHA256SUMS.txt file integrity & Authenticode signature status."""
        return _verify_install(install_dir)

    # -- Space Lens: ownership table + user-chosen stash & safe purge -----
    def _resolve_lens_scope_path(self, scope: str, custom_path: str = "") -> tuple[str, str]:
        sc = str(scope or "home").strip().lower()
        if custom_path:
            try:
                norm = normalize_path(custom_path)
            except Exception:
                norm = custom_path
            return norm, norm
        user_home = os.environ.get("USERPROFILE", "") or str(Path.home())
        local_app = os.environ.get("LOCALAPPDATA", "") or str(Path(user_home) / "AppData" / "Local")
        roaming_app = os.environ.get("APPDATA", "") or str(Path(user_home) / "AppData" / "Roaming")
        sys_drive = (os.environ.get("SystemDrive", "C:").rstrip("\\/") or "C:") + "\\"
        mapping = {
            "home": (user_home, f"用户主目录 ({user_home})"),
            "local": (local_app, f"AppData\\Local ({local_app})"),
            "roaming": (roaming_app, f"AppData\\Roaming ({roaming_app})"),
            "croot": (sys_drive, f"C 盘根目录 ({sys_drive})"),
            "files": ("", "全盘大文件排行"),
        }
        raw, label = mapping.get(sc, (user_home, f"用户主目录 ({user_home})"))
        if raw:
            try:
                raw = normalize_path(raw)
            except Exception:
                pass
        return raw, label

    def space_lens_view(
        self,
        *,
        scope: str = "home",
        path: str = "",
        min_bytes: int = 0,
        limit: int = 200,
    ) -> dict:
        """Return size-sorted folders & files with owner, purpose, and actionability."""
        sc = str(scope or "home").strip().lower()
        target_path, scope_label = self._resolve_lens_scope_path(sc, path)
        min_sz = max(0, int(min_bytes or 0))
        max_items = max(1, min(int(limit or 200), 1000))

        scan_id = self._current_occupancy_scan_id()
        index_path = self._occupancy_index_for_scan(scan_id) if scan_id else None
        has_index = index_path is not None

        rows: list[dict[str, Any]] = []
        if sc == "files" and not path:
            if not has_index:
                return {
                    "schema": "cleantool.space_lens.v1",
                    "has_index": False,
                    "scope": sc,
                    "current_path": "",
                    "parent_path": "",
                    "scope_label": scope_label,
                    "items": [],
                    "total_bytes": 0,
                    "message": "请先点击上方「一键扫描 C 盘空间」生成空间透视表。",
                }
            with OccupancyIndex(index_path) as index:
                top_files = index.top(limit=max_items)
            for item in top_files:
                fpath = str(item.get("path", "") or "")
                size = max(0, int(item.get("size", 0) or 0))
                if size < min_sz or not fpath or not os.path.lexists(fpath):
                    continue
                cls_info = self.classify(fpath)
                described = describe_space_item(
                    fpath,
                    is_dir=False,
                    size=size,
                    tier=str(cls_info.get("tier", "unknown")),
                    rule=cls_info.get("rule"),
                )
                described["files"] = 1
                rows.append(described)
        else:
            seen_keys: set[str] = set()
            if has_index and target_path:
                with OccupancyIndex(index_path) as index:
                    tree = index.tree(target_path, limit=max_items)
                    dir_nodes = tree.get("items") or []
                    for node in dir_nodes:
                        dpath = str(node.get("path", "") or "")
                        size = max(0, int(node.get("size", 0) or 0))
                        if not dpath or size < min_sz or not os.path.lexists(dpath):
                            continue
                        # Fetch top 3 children for rich breakdown like "VS Code 2.0G / WorkBuddy 1.3G"
                        top_children: list[tuple[str, int]] = []
                        try:
                            sub = index.tree(dpath, limit=5)
                            for child in (sub.get("items") or [])[:3]:
                                cpath = str(child.get("path", "") or "")
                                csize = max(0, int(child.get("size", 0) or 0))
                                cname = Path(cpath).name or cpath
                                if cname and csize > 0:
                                    top_children.append((cname, csize))
                        except Exception:
                            pass
                        cls_info = self.classify(dpath)
                        described = describe_space_item(
                            dpath,
                            is_dir=True,
                            size=size,
                            tier=str(cls_info.get("tier", "unknown")),
                            rule=cls_info.get("rule"),
                            top_children=top_children,
                        )
                        described["files"] = int(node.get("files", 0) or 0)
                        rows.append(described)
                        seen_keys.add(dpath.lower())

            # Also include direct files inside target_path (fast single-level scandir)
            if target_path and os.path.isdir(target_path):
                try:
                    with os.scandir(target_path) as it:
                        for entry in it:
                            try:
                                if entry.is_symlink():
                                    continue
                                st = entry.stat(follow_symlinks=False)
                                if not stat.S_ISREG(st.st_mode):
                                    continue
                                fsize = max(0, int(st.st_size))
                                if fsize < min_sz:
                                    continue
                                fpath = normalize_path(entry.path)
                                if fpath.lower() in seen_keys:
                                    continue
                                cls_info = self.classify(fpath)
                                described = describe_space_item(
                                    fpath,
                                    is_dir=False,
                                    size=fsize,
                                    tier=str(cls_info.get("tier", "unknown")),
                                    rule=cls_info.get("rule"),
                                )
                                described["files"] = 1
                                rows.append(described)
                            except OSError:
                                continue
                except OSError:
                    pass

            rows.sort(key=lambda r: (-int(r.get("size", 0)), str(r.get("name", "")).lower()))
            rows = rows[:max_items]

        parent_path = ""
        if target_path:
            p = Path(target_path)
            if p.parent != p:
                parent_path = str(p.parent)

        return {
            "schema": "cleantool.space_lens.v1",
            "has_index": has_index,
            "scope": sc,
            "current_path": target_path,
            "parent_path": parent_path,
            "scope_label": scope_label,
            "items": rows,
            "total_count": len(rows),
            "total_bytes": sum(int(r.get("size", 0) or 0) for r in rows),
            "message": "" if (has_index or rows) else "请先点击上方「一键扫描 C 盘空间」生成各目录准确大小。",
        }

    def user_stash_items(self, items: Iterable[dict[str, Any] | str]) -> dict:
        """Move user-chosen non-system files or folders into recoverable staging."""
        normalized: list[tuple[str, Optional[int]]] = []
        for entry in items:
            if isinstance(entry, dict):
                p = str(entry.get("path", "") or "").strip("\r\n\t")
                sz = entry.get("size")
                normalized.append((p, int(sz) if sz is not None else None))
            else:
                p = str(entry or "").strip("\r\n\t")
                normalized.append((p, None))
        normalized = [(p, sz) for p, sz in normalized if p.strip()]
        if not normalized:
            return {
                "status": "rejected",
                "code": "EMPTY_SELECTION",
                "message": "请先勾选要处理的目录或文件。",
                "stashed": 0,
                "failed": 0,
                "stashed_bytes": 0,
                "items": [],
                "deleted_anything": False,
            }
        if self._coordinator.status().get("busy"):
            return {
                "status": "rejected",
                "code": "SCAN_IN_PROGRESS",
                "message": "正在扫描磁盘，请等待扫描完成后再操作。",
                "stashed": 0,
                "failed": len(normalized),
                "stashed_bytes": 0,
                "items": [],
                "deleted_anything": False,
            }
        if not self._coordinator.begin_cleanup("user_stash"):
            return {
                "status": "rejected",
                "code": "CLEANUP_IN_PROGRESS",
                "message": "当前有其他清理或恢复操作正在进行，请稍候。",
                "stashed": 0,
                "failed": len(normalized),
                "stashed_bytes": 0,
                "items": [],
                "deleted_anything": False,
            }
        stashed = 0
        failed = 0
        stashed_bytes = 0
        results: list[dict[str, Any]] = []
        try:
            for path, known_size in normalized:
                res = self._user_stash.stash_path(path, known_size=known_size)
                results.append(res)
                if res.get("status") == "quarantined":
                    stashed += 1
                    ent = res.get("entry") or {}
                    stashed_bytes += max(0, int(ent.get("size", 0) or 0))
                else:
                    failed += 1
        finally:
            self._coordinator.end_cleanup()
        status = "completed" if failed == 0 else ("partial" if stashed > 0 else "failed")
        if failed == 0:
            msg = f"已将 {stashed} 项移入暂存箱（随时可在「恢复区」一键原样还原）。"
        elif stashed > 0:
            first_err = next((r.get("message", "") for r in results if r.get("status") != "quarantined"), "")
            msg = f"已将 {stashed} 项移入暂存箱，另有 {failed} 项未能移动（{first_err}）。"
        else:
            first_err = results[0].get("message", "未能移入暂存箱。") if results else "未能移入暂存箱。"
            msg = first_err
        self._log_event("user_stash_items", status=status, stashed=stashed, failed=failed)
        return {
            "status": status,
            "code": "OK" if failed == 0 else "PARTIAL",
            "message": msg,
            "stashed": stashed,
            "failed": failed,
            "stashed_bytes": stashed_bytes,
            "items": results,
            "deleted_anything": False,
        }

    def user_permanent_delete_items(
        self,
        items: Iterable[dict[str, Any] | str],
        *,
        confirm_permanent: bool = False,
    ) -> dict:
        """Permanently delete user-confirmed non-system files/folders via stash -> purge."""
        if not confirm_permanent:
            return {
                "status": "rejected",
                "code": "CONFIRM_REQUIRED",
                "message": "永久删除无法找回，必须先由用户明确确认风险。",
                "purged": 0,
                "failed": 0,
                "bytes_released": 0,
                "deleted_anything": False,
                "items": [],
            }
        staged = self.user_stash_items(items)
        entry_ids = [
            str((r.get("entry") or {}).get("entry_id", ""))
            for r in staged.get("items", [])
            if r.get("status") == "quarantined" and (r.get("entry") or {}).get("entry_id")
        ]
        stage_failed = int(staged.get("failed", 0) or 0)
        if not entry_ids:
            return {
                "status": "failed",
                "code": str(staged.get("code", "STAGE_FAILED")),
                "message": str(staged.get("message", "目标受保护或正被占用，未执行删除。")),
                "purged": 0,
                "failed": max(stage_failed, 1),
                "bytes_released": 0,
                "deleted_anything": False,
                "items": staged.get("items", []),
            }
        purged_res = self.stash_purge_permanent(entry_ids, confirm_permanent=True)
        purged = int(purged_res.get("purged", 0) or 0)
        purge_failed = int(purged_res.get("failed", 0) or 0)
        total_failed = stage_failed + purge_failed
        status = "completed" if total_failed == 0 else ("partial" if purged > 0 else "failed")
        msg = (
            f"已永久删除 {purged} 项并释放空间（不可恢复）。"
            if total_failed == 0
            else f"已永久删除 {purged} 项，另有 {total_failed} 项未能删除（可能被程序占用或受保护）。"
        )
        return {
            "status": status,
            "code": "OK" if total_failed == 0 else "PARTIAL",
            "message": msg,
            "purged": purged,
            "failed": total_failed,
            "bytes_released": int(purged_res.get("bytes_released", 0) or 0),
            "deleted_anything": bool(purged_res.get("deleted_anything", False)),
            "items": purged_res.get("items", []),
        }

    def clear_old_indexes(self) -> dict:
        """Prune old scan index SQLite files while keeping only the latest active index."""
        protected: set[str] = set()
        with self._lock:
            for p in (self._current_index_path, self._occupancy_index_path, self._p2_index_path):
                if p:
                    protected.add(Path(p).name)
        result = prune_index_dir(
            self._index_dir,
            keep_recent=1,
            max_total_bytes=64 * 1024 * 1024,
            protected_names=protected,
        )
        removed = int(result.get("removed", 0) or 0)
        freed = int(result.get("freed_bytes", 0) or 0)
        return {
            **result,
            "message": (
                f"已清理 {removed} 个旧扫描索引，释放空间。"
                if removed > 0
                else "当前没有多余的旧扫描索引需要清理。"
            ),
            "freed_bytes": freed,
        }

    # -- diagnostics ------------------------------------------------------
    def describe(self) -> dict:
        snapshot = self._rules.snapshot()
        counts = {"red": 0, "yellow": 0, "green": 0, "unknown": 0}
        for rule in snapshot.rules:
            counts[rule.tier.value] = counts.get(rule.tier.value, 0) + 1
        with self._lock:
            load = self._cache_load
            events = list(self._events[-20:])
        return {
            "schema": "cleantool.service.v1",
            "tool_version": TOOL_VERSION,
            "rules": {
                "version": snapshot.version,
                "hash": snapshot.hash,
                "source": snapshot.source,
                "counts": counts,
                "operations": len(snapshot.operations),
            },
            "cache": {
                "path": str(self._cache_path),
                "status": load.status if load else "missing",
                "scan_id": load.entry.scan_id if load and load.entry else "",
                "warnings": list(load.warnings) if load else [],
                "age_s": load.age_s if load else None,
            },
            "index_dir": str(self._index_dir),
            "logs": log_status(),
            "capabilities": {
                "read_only": False,
                "scan_read_only": True,
                "delete": False,
                "quarantine": True,
                "purge": True,
                "restore": True,
                "occupancy_scan": True,
                "p2_cleanup": True,
                "official_maintenance": True,
                "delivery_optimization": True,
                "yellow_inventory": True,
                "quarantine_root": self._quarantine.root,
            },
            "p3": self.p3_preview(),
            "p2": self.p2_policy(),
            "occupancy": self.occupancy_summary(),
            "quarantine": self.quarantine_summary(),
            "scan": self.status(),
            "events": events,
        }

    def events(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return list(self._events[-max(1, min(limit, 200)):])

    def _log_event(self, event: str, *, level: str = "info", **fields: Any) -> None:
        record = {
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "event": event,
            **fields,
        }
        with self._lock:
            self._events.append(record)
            if len(self._events) > 200:
                del self._events[:50]
        log = _LOG.warning if level == "warning" else _LOG.info
        log("%s %s", event, fields)

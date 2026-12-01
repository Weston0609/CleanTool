"""P4: capacity watermark and uninstall baselines.

Hard boundaries:
- Read-only with respect to the file system: this module has no delete, move,
  truncate, or rename primitive, and it never launches a process.  It only
  reads free/total bytes of the system volume and appends JSON lines to a
  per-user state directory.
- No elevation, no system restore point, no scheduled task, no retry loop.
- ``deleted_anything`` is always ``false``: the numbers here are observations,
  never cleanup volume, and are kept out of the four quarantine counters.
- The observed volume is derived from the Windows directory, never from the
  user-writable ``%SystemDrive%`` (same rule as P3.1/P3.2.3).
"""
from __future__ import annotations

import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .logs import default_data_dir
from .p3 import system_drive_root
from .settings import DEFAULT_UNINSTALL_MODE, UNINSTALL_MODES
from .version import TOOL_VERSION

P4_WATERMARK_SCHEMA = "cleantool.p4.watermark.v1"
P4_SNAPSHOT_SCHEMA = "cleantool.p4.snapshot.v1"
P4_SNAPSHOTS_SCHEMA = "cleantool.p4.snapshots.v1"
P4_RESULT_SCHEMA = "cleantool.p4.result.v1"
P4_STATE_DIR_NAME = "p4"

GIB = 1024**3
LOW_MIN_BYTES = 5 * GIB
CRITICAL_MIN_BYTES = 2 * GIB
LOW_RATIO_DIVISOR = 10  # 10% of total
CRITICAL_RATIO_DIVISOR = 20  # 5% of total

STATUS_HEALTHY = "healthy"
STATUS_LOW = "low"
STATUS_CRITICAL = "critical"
STATUS_UNKNOWN = "unknown"

STATUS_TEXT = {
    STATUS_HEALTHY: "健康",
    STATUS_LOW: "偏低",
    STATUS_CRITICAL: "危急",
    STATUS_UNKNOWN: "无法读取",
}

ADVICE_TEXT = {
    STATUS_HEALTHY: "可用空间充足。",
    STATUS_LOW: "可用空间偏低：先做只读扫描，分清哪些是缓存、哪些还是隔离区保留期内的回档副本，再决定隔离或官方清理。",
    STATUS_CRITICAL: "可用空间已低于危急线：先做只读扫描与官方维护；不要因为着急而跳过确认框或手动删系统目录。",
    STATUS_UNKNOWN: "无法读取系统盘可用空间；本页只提示，不做任何清理。",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _new_snapshot_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def default_state_dir() -> Path:
    return default_data_dir() / P4_STATE_DIR_NAME


def drive_root() -> str:
    return system_drive_root()


def read_space(root: Optional[str] = None) -> tuple[int, int]:
    """Return ``(total_bytes, free_bytes)`` for the observed volume.

    Raises ``OSError`` when the volume cannot be read; callers turn that into
    ``status=unknown`` instead of inventing a zero.
    """
    usage = shutil.disk_usage(root or drive_root())
    return int(usage.total), int(usage.free)


def thresholds(total_bytes: int) -> dict[str, Any]:
    low = max(LOW_MIN_BYTES, total_bytes // LOW_RATIO_DIVISOR)
    critical = max(CRITICAL_MIN_BYTES, total_bytes // CRITICAL_RATIO_DIVISOR)
    if critical > low:  # extremely small volumes: keep the ordering meaningful
        critical = low
    return {
        "low_bytes": low,
        "critical_bytes": critical,
        "low_rule": "max(5 GiB, 10% total)",
        "critical_rule": "max(2 GiB, 5% total)",
    }


def classify(free_bytes: int, total_bytes: int) -> str:
    limits = thresholds(total_bytes)
    if free_bytes < limits["critical_bytes"]:
        return STATUS_CRITICAL
    if free_bytes < limits["low_bytes"]:
        return STATUS_LOW
    return STATUS_HEALTHY


def waterline(total_bytes: Optional[int], free_bytes: Optional[int]) -> dict[str, Any]:
    """Build the watermark body without any I/O."""
    if total_bytes is None or free_bytes is None or total_bytes <= 0:
        return {
            "status": STATUS_UNKNOWN,
            "status_text": STATUS_TEXT[STATUS_UNKNOWN],
            "total_bytes": None,
            "free_bytes": None,
            "used_bytes": None,
            "used_ratio": None,
            "free_ratio": None,
            "thresholds": None,
            "advice": ADVICE_TEXT[STATUS_UNKNOWN],
        }
    total = int(total_bytes)
    free = int(free_bytes)
    limits = thresholds(total)
    status = classify(free, total)
    return {
        "status": status,
        "status_text": STATUS_TEXT[status],
        "total_bytes": total,
        "free_bytes": free,
        "used_bytes": total - free,
        "used_ratio": round((total - free) / total, 4),
        "free_ratio": round(free / total, 4),
        "thresholds": limits,
        "advice": ADVICE_TEXT[status],
    }


def format_gib(value: Optional[int]) -> str:
    if value is None:
        return "未知"
    return f"{value / GIB:.1f} GB"


class P4Service:
    """Read-only watermark plus the uninstall baseline log."""

    def __init__(
        self,
        *,
        state_dir: Optional[os.PathLike[str] | str] = None,
        space_reader: Optional[Callable[[], tuple[int, int]]] = None,
        root: Optional[str] = None,
        uninstall_mode: str = DEFAULT_UNINSTALL_MODE,
    ) -> None:
        self.state_dir = Path(state_dir) if state_dir else default_state_dir()
        self._uninstall_mode = (
            uninstall_mode if uninstall_mode in UNINSTALL_MODES else DEFAULT_UNINSTALL_MODE
        )
        self.snapshots_path = self.state_dir / "p4-snapshots.jsonl"
        self.root = root or None
        self._read_space = space_reader or (lambda: read_space(self.root))

    @property
    def uninstall_mode(self) -> str:
        return self._uninstall_mode

    def set_uninstall_mode(self, mode: str) -> str:
        """Validate and switch the tracking mode; returns the effective one."""
        text = str(mode or "").strip().lower()
        self._uninstall_mode = text if text in UNINSTALL_MODES else DEFAULT_UNINSTALL_MODE
        return self._uninstall_mode

    # -- reading ------------------------------------------------------
    def _measure(self) -> dict[str, Any]:
        try:
            total, free = self._read_space()
        except OSError as exc:
            body = waterline(None, None)
            body["error"] = f"{type(exc).__name__}: {exc}"
            return body
        return waterline(total, free)

    def watermark(self) -> dict[str, Any]:
        body = self._measure()
        return {
            "schema": P4_WATERMARK_SCHEMA,
            "taken_at": _utc_now(),
            "tool_version": TOOL_VERSION,
            "drive": str(self.root or drive_root()),
            **body,
            "deleted_anything": False,
        }

    # -- snapshot log -------------------------------------------------
    def _read_entries(self) -> tuple[list[dict[str, Any]], int]:
        try:
            text = self.snapshots_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return [], 0
        except (OSError, UnicodeDecodeError):
            return [], 1
        entries: list[dict[str, Any]] = []
        skipped = 0
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                skipped += 1
                continue
            if isinstance(item, dict):
                entries.append(item)
            else:
                skipped += 1
        return entries, skipped

    def _append_entry(self, entry: dict[str, Any]) -> bool:
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with self.snapshots_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            return True
        except OSError:
            return False

    def snapshot(self, *, label: str = "", kind: str = "manual") -> dict[str, Any]:
        body = self._measure()
        entry = {
            "schema": P4_SNAPSHOT_SCHEMA,
            "snapshot_id": _new_snapshot_id(),
            "taken_at": _utc_now(),
            "kind": kind,
            "label": label,
            "drive": str(self.root or drive_root()),
            "status": body["status"],
            "total_bytes": body["total_bytes"],
            "free_bytes": body["free_bytes"],
            "used_ratio": body["used_ratio"],
            "tool_version": TOOL_VERSION,
            "deleted_anything": False,
        }
        if not self._append_entry(entry):
            return {
                "schema": P4_RESULT_SCHEMA,
                "status": "rejected",
                "code": "STATE_UNWRITABLE",
                "message": f"无法写入快照目录 {self.state_dir}；未记录任何快照。",
                "deleted_anything": False,
            }
        return {"schema": P4_RESULT_SCHEMA, "status": "recorded", "entry": entry, "deleted_anything": False}

    def snapshots(self, *, limit: int = 20) -> dict[str, Any]:
        entries, skipped = self._read_entries()
        take = max(0, int(limit))
        recent = entries[-take:] if take else []
        return {
            "schema": P4_SNAPSHOTS_SCHEMA,
            "entries": recent,
            "total": len(entries),
            "skipped_lines": skipped,
            "path": str(self.snapshots_path),
            "deleted_anything": False,
        }

    # -- uninstall baseline -------------------------------------------
    def _open_baseline(self, entries: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
        closed = {
            str(item.get("opened_snapshot_id"))
            for item in entries
            if item.get("kind") == "uninstall-end"
        }
        for item in reversed(entries):
            if item.get("kind") != "uninstall-begin":
                continue
            snapshot_id = str(item.get("snapshot_id") or "")
            if snapshot_id and snapshot_id not in closed:
                return item
            return None
        return None

    def uninstall_begin(self, app: str) -> dict[str, Any]:
        name = (app or "").strip()
        if not name:
            return {
                "schema": P4_RESULT_SCHEMA,
                "status": "rejected",
                "code": "APP_REQUIRED",
                "message": "需要提供要卸载的软件名称，作为基线标签。",
                "deleted_anything": False,
            }
        entries, _ = self._read_entries()
        opened = self._open_baseline(entries)
        if (
            opened is not None
            and self._uninstall_mode != "baseline"
            and opened.get("uninstall_mode") != "baseline"
        ):
            return {
                "schema": P4_RESULT_SCHEMA,
                "status": "rejected",
                "code": "UNINSTALL_ALREADY_OPEN",
                "message": f"上一次卸载基线还没有对比（{opened.get('label') or opened.get('snapshot_id')}）；先运行 p4-uninstall-end。",
                "open_snapshot_id": opened.get("snapshot_id"),
                "deleted_anything": False,
            }
        body = self._measure()
        entry = {
            "schema": P4_SNAPSHOT_SCHEMA,
            "snapshot_id": _new_snapshot_id(),
            "taken_at": _utc_now(),
            "kind": "uninstall-begin",
            "label": f"uninstall:{name}",
            "uninstall_mode": self._uninstall_mode,
            "drive": str(self.root or drive_root()),
            "status": body["status"],
            "total_bytes": body["total_bytes"],
            "free_bytes": body["free_bytes"],
            "used_ratio": body["used_ratio"],
            "tool_version": TOOL_VERSION,
            "deleted_anything": False,
        }
        if not self._append_entry(entry):
            return {
                "schema": P4_RESULT_SCHEMA,
                "status": "rejected",
                "code": "STATE_UNWRITABLE",
                "message": f"无法写入快照目录 {self.state_dir}；未记录任何快照。",
                "deleted_anything": False,
            }
        return {
            "schema": P4_RESULT_SCHEMA,
            "status": "recorded",
            "code": "BASELINE_RECORDED",
            "message": (
                f"已记录卸载前基线：{name}。本次只记录基线，不做对比。"
                if self._uninstall_mode == "baseline"
                else (
                    f"已记录卸载前基线：{name}。卸载完成后运行 p4-uninstall-end，会生成前后对比并自动写一份完整报告。"
                    if self._uninstall_mode == "report"
                    else f"已记录卸载前基线：{name}。现在去卸载，完成后运行 p4-uninstall-end。"
                )
            ),
            "uninstall_mode": self._uninstall_mode,
            "baseline": entry,
            "deleted_anything": False,
        }

    def uninstall_end(self) -> dict[str, Any]:
        entries, _ = self._read_entries()
        opened = self._open_baseline(entries)
        if opened is None:
            return {
                "schema": P4_RESULT_SCHEMA,
                "status": "rejected",
                "code": "NO_OPEN_BASELINE",
                "message": "没有未对比的卸载基线；先运行 p4-uninstall-begin --app <名称>。",
                "deleted_anything": False,
            }
        label = str(opened.get("label") or "")
        name = label.split("uninstall:", 1)[-1] if label.startswith("uninstall:") else label
        body = self._measure()
        entry = {
            "schema": P4_SNAPSHOT_SCHEMA,
            "snapshot_id": _new_snapshot_id(),
            "taken_at": _utc_now(),
            "kind": "uninstall-end",
            "label": label,
            "opened_snapshot_id": str(opened.get("snapshot_id") or ""),
            "drive": str(self.root or drive_root()),
            "status": body["status"],
            "total_bytes": body["total_bytes"],
            "free_bytes": body["free_bytes"],
            "used_ratio": body["used_ratio"],
            "tool_version": TOOL_VERSION,
            "deleted_anything": False,
        }
        if not self._append_entry(entry):
            return {
                "schema": P4_RESULT_SCHEMA,
                "status": "rejected",
                "code": "STATE_UNWRITABLE",
                "message": f"无法写入快照目录 {self.state_dir}；未记录卸载后快照。",
                "deleted_anything": False,
            }
        before_free = opened.get("free_bytes")
        after_free = entry.get("free_bytes")
        delta = None
        if isinstance(before_free, int) and isinstance(after_free, int):
            delta = after_free - before_free
        elapsed = _seconds_between(opened.get("taken_at"), entry.get("taken_at"))
        if delta is None:
            note = "水位读数不完整，无法比较可用空间变化。"
        elif delta > 0:
            note = f"可用空间增加 {format_gib(delta)}（观测差，不是本工具删除量）。"
        else:
            note = "可用空间没有增加：先看回收站、系统还原点、Windows 更新临时文件与卸载残留，再决定下一步；不要用数字游戏判断。"
        return {
            "schema": P4_RESULT_SCHEMA,
            "status": "recorded",
            "code": "UNINSTALL_COMPARED",
            "message": f"已生成 {name or '本次卸载'} 的前后对比。",
            "uninstall_mode": self._uninstall_mode,
            "report_suggested": self._uninstall_mode == "report",
            "app": name,
            "baseline": opened,
            "after": entry,
            "free_before": before_free,
            "free_after": after_free,
            "free_delta": delta,
            "waterline_before": opened.get("status"),
            "waterline_after": entry.get("status"),
            "elapsed_seconds": elapsed,
            "note": note,
            "deleted_anything": False,
        }


def _seconds_between(start: Any, end: Any) -> Optional[int]:
    def parse(value: Any) -> Optional[datetime]:
        if not isinstance(value, str) or not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    first, second = parse(start), parse(end)
    if first is None or second is None:
        return None
    return max(0, int((second - first).total_seconds()))

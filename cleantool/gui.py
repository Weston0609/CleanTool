"""P2 Tkinter 前端：只消费 ScanService / P2 服务 / 隔离区，不包含删除逻辑。

设计约束（P2）：
- 进程内直接调用 ScanService，服务层返回纯 dict/list，不 import tkinter。
- 清理页只处理 P2 扫描发布索引中的 record_id；用户显式勾选、确认后才分批移入同盘隔离区。
- 永久释放仍需输入“释放”并二次确认；到期不会自动删除，隔离区仍占磁盘。
- 启动先显示 last_good 摘要缓存；没有缓存时显示“首次扫描中”，绝不显示假 0。
- 扫描完成才刷新；2 秒只是 UI 等待预算，不是扫描正确性预算。
- Tk 只做渲染、按钮和 200ms after 轮询；后台操作只回传 dict，不碰 Tk。
"""
from __future__ import annotations

import os
import queue
import threading
import time
import tkinter as tk
from datetime import datetime, tzinfo
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Optional

from .diagnostics import build_diagnostics, render_preview, write_diagnostics
from .full_report import build_report as build_full_report, write_report as write_full_report
from .logs import default_data_dir, log_status, setup_logging
from .models import FILE_STATUSES, QUARANTINE_STATUSES
from .p3 import P3_OPERATION_ID
from .p323 import P323_OPERATION_ID
from .p322 import NpmCacheService, P322_OPERATION_ID
from .p322_pip import PIP_OPERATION_ID, PipCacheService
from .p2 import P2_MODE
from .report import format_bytes, format_duration
from .service import ScanService, ServiceError
from .version import TOOL_VERSION

TIER_ORDER = ("red", "yellow", "green", "unknown")
TIER_TITLES = {
    "red": "禁碰区 · 红色",
    "yellow": "谨慎区 · 黄色",
    "green": "放心区 · 绿色",
    "unknown": "未知区 · 灰色",
}
TIER_SHORT = {"red": "红", "yellow": "黄", "green": "绿", "unknown": "未知"}
TIER_HINTS = {
    "red": "硬保护，不提供直接删除入口",
    "yellow": "只展示与解释，P0 只定义不执行",
    "green": "可清理候选；P2 仍需显式勾选并确认",
    "unknown": "未命中任何规则，默认保护",
}
TIER_COLORS = {
    "red": "#B42318",
    "yellow": "#B54708",
    "green": "#067647",
    "unknown": "#475467",
}
TIER_BG = {
    "red": "#FEF3F2",
    "yellow": "#FFFAEB",
    "green": "#ECFDF3",
    "unknown": "#F2F4F7",
}
STATUS_LABELS = {
    "candidate": "可清理候选",
    "protected_red": "红色保护",
    "protected_yellow": "黄色保护",
    "unknown": "未知（保护）",
    "skipped_denied": "权限拒绝",
    "skipped_reparse": "重解析点跳过",
    "skipped_truncated": "截断",
    "error": "错误",
}
STATUS_ORDER = tuple(FILE_STATUSES)
QUARANTINE_STATUS_LABELS = {
    "pending": "待移动",
    "quarantined": "已隔离",
    "aborted": "已中止",
    "purged": "已释放",
    "restored": "已恢复",
    "failed": "失败",
    "needs_review": "需复核",
}
QUARANTINE_STATUS_COLORS = {
    "pending": "#B54708",
    "quarantined": "#1D4ED8",
    "aborted": "#475467",
    "purged": "#067647",
    "restored": "#067647",
    "failed": "#B42318",
    "needs_review": "#B42318",
}
TIER_FILTERS = {
    "全部等级": None,
    "红区 · 禁碰": "red",
    "黄区 · 谨慎": "yellow",
    "绿区 · 放心": "green",
    "未知区 · 保护": "unknown",
}
STATUS_FILTERS = {"全部状态": None}
STATUS_FILTERS.update({STATUS_LABELS.get(s, s): s for s in STATUS_ORDER})
ORDER_FILTERS = {
    "大小从大到小": "size_desc",
    "大小从小到大": "size_asc",
    "路径 A→Z": "path_asc",
}
PAGE_LIMITS = ("50", "100", "200")


def _now_text() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _format_time(value: str) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return value
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return value


def _scan_scope_description(summary: dict[str, Any]) -> str:
    """Describe what the numbers actually cover.

    Candidate/P2 scans walk only green allowlisted roots.  Red, yellow and
    unknown were never visited, so their cards must say "not scanned" rather
    than a fabricated 0 B / 0 files.
    """
    mode = str(summary.get("mode") or "")
    if mode == "candidate":
        return "绿色放心区候选（P1 白名单；红/黄/未知区未扫描）"
    if mode == P2_MODE:
        return "P2 放心区白名单（红/黄/未知区未扫描）"
    if mode == "occupancy":
        return "全盘只读元数据（四区）"
    return "未声明"


def _scan_scope_short(summary: dict[str, Any]) -> str:
    mode = str(summary.get("mode") or "")
    if mode == "candidate":
        return "绿色候选"
    if mode == P2_MODE:
        return "P2 白名单"
    if mode == "occupancy":
        return "全盘四区"
    return "范围未知"


def tier_card_state(tier: str, summary: dict[str, Any]) -> tuple[str, str, bool]:
    """Return (value, subtext, muted) for one risk card.

    A tier outside the declared scan scope is "not scanned", never "0 B".
    The "≥" prefix is reserved for a scanned tier whose coverage is partial.
    """
    scope = summary.get("scope_tiers")
    scope = scope if isinstance(scope, list) else []
    if not scope:
        return "范围未知", "摘要未声明本次扫描范围", True
    if tier not in scope:
        return "未扫描", "本次扫描不覆盖此区", True
    data = (summary.get("by_tier") or {}).get(tier) or {}
    partial = summary.get("coverage") == "partial"
    prefix = "≥ " if partial else ""
    sub = (
        f"{int(data.get('files', 0)):,} 文件 · "
        f"{int(data.get('dirs', 0)):,} 目录"
    )
    if partial:
        sub += "（已测得下限）"
    return prefix + format_bytes(int(data.get("bytes", 0))), sub, False


def p3_status_bar_text(state: str) -> tuple[str, str]:
    """Return (text, level) for the bottom status bar after a P3 state change."""
    state = str(state or "")
    if state == "starting":
        return "已请求 UAC；请在 Windows 提示中确认。DISM 运行中不要关闭窗口。", "warn"
    if state == "running":
        return "DISM 正在运行；请不要关闭窗口或关机。", "warn"
    if state == "completed":
        return "官方维护已完成；结果见“官方维护”页。", "ok"
    if state == "failed":
        return "官方维护失败；请查看退出码和日志。", "error"
    if state == "cancelled":
        return "已取消 UAC；DISM 未启动，未改动任何文件。", "warn"
    if state == "unknown":
        return "官方维护结果未知；请人工复核，不要重复运行。", "warn"
    return "", "info"


P32_STATUS_NOTES = {
    "complete": "",
    "partial": "达到文件上限，后续规则未扫描",
    "timeout": "超时，后续规则未扫描",
    "cancelled": "已取消，后续规则未扫描",
    "error": "生成失败",
}


def p32_status_note(status: str) -> str:
    """Explain a non-complete yellow inventory status without inventing data."""
    return P32_STATUS_NOTES.get(status, "状态未知" if status else "")


def _parse_aware_datetime(value: Any) -> Optional[datetime]:
    """Parse an ISO timestamp only when it carries a timezone.

    A naive timestamp cannot be converted to local time honestly, so it is
    treated as unknown.  This mirrors the quarantine layer's fail-closed
    handling of empty or invalid moved_at values.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def format_release_time(
    value: str, *, local_zone: Optional[tzinfo] = None
) -> str:
    """Render an aware UTC timestamp in local time; invalid values return ""."""
    parsed = _parse_aware_datetime(value)
    if parsed is None:
        return ""
    local = (
        parsed.astimezone(local_zone)
        if local_zone is not None
        else parsed.astimezone()
    )
    return local.strftime("%Y-%m-%d %H:%M")


def release_time_text(
    entry: dict[str, Any], *, local_zone: Optional[tzinfo] = None
) -> str:
    """One table cell describing when an entry can be released.

    Due/not-due comes from entry["can_purge"], which the quarantine service
    derives from is_purge_due().  The GUI never recomputes the 72h threshold.
    """
    status = str(entry.get("status") or "")
    if status != "quarantined":
        return "—"
    if not entry.get("exists"):
        return "文件缺失，需复核"
    if entry.get("can_purge"):
        return "已可释放"
    rendered = format_release_time(
        str(entry.get("purge_after_utc") or ""), local_zone=local_zone
    )
    return rendered or "保障期未知，可恢复，不可释放"


def release_schedule(
    entries: list[dict[str, Any]], *, local_zone: Optional[tzinfo] = None
) -> dict[str, Any]:
    """Summarize earliest/latest release dates without inventing unknown ones."""
    active = [entry for entry in entries if entry.get("status") == "quarantined"]
    releaseable = [entry for entry in active if entry.get("exists")]
    due = [entry for entry in releaseable if entry.get("can_purge")]
    missing = len(active) - len(releaseable)
    unknown = 0
    future: list[datetime] = []
    for entry in releaseable:
        if entry.get("can_purge"):
            continue
        parsed = _parse_aware_datetime(entry.get("purge_after_utc"))
        if parsed is None:
            unknown += 1
        else:
            future.append(parsed)
    if due:
        earliest = "已可释放"
    elif future:
        earliest = format_release_time(
            min(future).isoformat(), local_zone=local_zone
        )
    else:
        earliest = None
    if not releaseable or unknown:
        all_text = None
    elif due and not future:
        all_text = "已可释放"
    elif future:
        all_text = format_release_time(
            max(future).isoformat(), local_zone=local_zone
        )
    else:
        all_text = "已可释放"
    return {
        "active": len(active),
        "releaseable": len(releaseable),
        "due": len(due),
        "unknown": unknown,
        "missing": missing,
        "earliest": earliest,
        "all": all_text,
        "due_bytes": sum(int(entry.get("size", 0) or 0) for entry in due),
    }


def release_completion_text(moved_bytes: int, schedule: dict[str, Any]) -> str:
    """Post-quarantine status: size, first release date, no auto-delete."""
    prefix = f"已隔离 {format_bytes(int(moved_bytes or 0))}"
    if int(schedule.get("active", 0) or 0) == 0:
        return f"{prefix}；可在“隔离与回档”页查看可释放时间；不会自动删除。"
    earliest = schedule.get("earliest")
    if not earliest:
        return f"{prefix}；保障期未知，可恢复，暂不可释放；不会自动删除。"
    if earliest == "已可释放":
        return f"{prefix}；已可释放；不会自动删除。"
    return f"{prefix}；最早 {earliest} 后可释放；不会自动删除。"


def _collect_result_entry_ids(value: Any, out: set[str]) -> None:
    """Collect entry ids this result says were actually quarantined."""
    if isinstance(value, dict):
        entry_id = str(value.get("entry_id", "") or "")
        if entry_id and str(value.get("status", "") or "") == "quarantined":
            out.add(entry_id)
        entry = value.get("entry")
        if isinstance(entry, dict):
            _collect_result_entry_ids(entry, out)
        for key in ("items", "result"):
            child = value.get(key)
            if isinstance(child, (dict, list)):
                _collect_result_entry_ids(child, out)
    elif isinstance(value, list):
        for item in value:
            _collect_result_entry_ids(item, out)


def release_schedule_for_result(
    entries: list[dict[str, Any]],
    result: dict[str, Any],
    *,
    local_zone: Optional[tzinfo] = None,
) -> dict[str, Any]:
    """Schedule for the entries this run actually moved, not the whole store."""
    entry_ids: set[str] = set()
    _collect_result_entry_ids(result, entry_ids)
    if not entry_ids:
        return release_schedule([])
    selected = [
        entry
        for entry in entries
        if str(entry.get("entry_id", "") or "") in entry_ids
        and str(entry.get("status", "") or "") == "quarantined"
    ]
    return release_schedule(selected, local_zone=local_zone)


def release_hint_text(schedule: dict[str, Any]) -> str:
    """Human-readable release calendar; never prints a date for unknown data."""
    releaseable = int(schedule.get("releaseable", 0) or 0)
    active = int(schedule.get("active", 0) or 0)
    missing = int(schedule.get("missing", 0) or 0)
    unknown = int(schedule.get("unknown", 0) or 0)
    if releaseable == 0:
        if active == 0:
            return "暂无可释放时间（隔离区为空）；不会自动删除。"
        if missing == active:
            return (
                f"暂无可释放时间；{missing:,} 条文件缺失，需复核；"
                "不会自动删除。"
            )
        return "暂无可释放时间；不会自动删除。"
    parts: list[str] = []
    if schedule.get("earliest"):
        parts.append(f"最早可释放：{schedule['earliest']}")
    else:
        parts.append("最早可释放：保障期未知")
    if schedule.get("all"):
        parts.append(f"全部可释放：{schedule['all']}")
    else:
        parts.append("全部可释放：保障期未知，无法计算")
    if unknown:
        parts.append(f"含保障期未知条目 {unknown:,} 条（可恢复，不可释放）")
    if missing:
        parts.append(f"文件缺失 {missing:,} 条，需复核")
    due = int(schedule.get("due", 0) or 0)
    if due:
        parts.append(
            f"已到期 {due:,} 条 · {format_bytes(int(schedule.get('due_bytes', 0) or 0))}"
        )
    parts.append("不会自动删除；到期后仍需显式释放")
    return "；".join(parts) + "。"


def _format_age(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    value = max(0, int(seconds))
    if value < 60:
        return "刚刚"
    minutes = value // 60
    if minutes < 60:
        return f"{minutes} 分钟前"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} 小时前"
    return f"{hours // 24} 天前"


def _format_ns(value: int) -> str:
    try:
        stamp = int(value) / 1_000_000_000
        return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "—"


class CleanToolApp(tk.Tk):
    """C 盘清理助手桌面主窗口。"""

    def __init__(self, service: Optional[ScanService] = None) -> None:
        super().__init__()
        self.title(
            f"C 盘清理助手 · {TOOL_VERSION} · 只读扫描 / 放心区回档 / 官方维护 / 容量水位"
        )
        self.geometry("1320x860")
        self.minsize(1080, 700)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Dependency injection keeps the Tk shell testable without touching the
        # real %LOCALAPPDATA% cache/index; production uses the default service.
        self.service = service or ScanService()
        self._summary: dict[str, Any] = {}
        self._last_seen_error = ""
        self._displayed_scan_id = ""
        self._handled_outcomes: set[str] = set()
        self._closing = False
        self._preflight: dict[str, Any] = {}
        self._data_dir_ok = True
        self._budget_expired = False
        self._startup_started = time.monotonic()
        self._poll_after: Optional[str] = None
        self._budget_after: Optional[str] = None
        self._page_fix_guard = False
        self._page_rows: dict[str, dict[str, Any]] = {}
        self._top_rows: dict[str, dict[str, Any]] = {}
        self._rule_rows: dict[str, dict[str, Any]] = {}
        self._occupancy_summary: dict[str, Any] = {}
        self._occ_scan_id = ""
        self._occ_nodes: dict[str, str] = {}
        self._occ_top_rows: dict[str, dict[str, Any]] = {}
        self._occ_counter = 0
        self._handled_occ_outcomes: set[str] = set()
        self._quarantine_summary: dict[str, Any] = {}
        self._quarantine_entries: list[dict[str, Any]] = []
        self._release_schedule: dict[str, Any] = {}
        self._quarantine_rows: dict[str, dict[str, Any]] = {}
        self._p2_policy: dict[str, Any] = {}
        self._p2_scan_id = ""
        self._p2_scan_pending = False
        self._p2_rows: dict[str, dict[str, Any]] = {}
        self._p2_offset = 0
        self._p2_page_limit = 200
        self._p2_plan: Optional[dict[str, Any]] = None
        self._p2_last_run: Optional[dict[str, Any]] = None
        self._p2_action_queue: Optional[queue.Queue] = None
        self._p321_policy: dict[str, Any] = {}
        self._p321_scan_id = ""
        self._p321_rows: dict[str, dict[str, Any]] = {}
        self._p321_offset = 0
        self._p321_page_limit = 200
        self._p321_plan: Optional[dict[str, Any]] = None
        self._p321_last_run: Optional[dict[str, Any]] = None
        self._p321_action_queue: Optional[queue.Queue] = None
        self._p321_scan_queue: Optional[queue.Queue] = None
        self._p321_entry_rows: dict[str, dict[str, Any]] = {}
        self._p322_service = NpmCacheService(state_dir=default_data_dir() / "p322")
        self._p322_status: dict[str, Any] = {}
        self._p322_queue: Optional[queue.Queue] = None
        self._p322_thread: Optional[threading.Thread] = None
        self._p322_pip_service = PipCacheService(state_dir=default_data_dir() / "p322-pip")
        self._p322_pip_status: dict[str, Any] = {}
        self._p322_pip_queue: Optional[queue.Queue] = None
        self._p322_pip_thread: Optional[threading.Thread] = None
        self._p324_manager: str = "pnpm"
        self._p324_status: dict[str, Any] = {}
        self._p324_queue: Optional[queue.Queue] = None
        self._p324_thread: Optional[threading.Thread] = None
        self._support_report: Optional[dict[str, Any]] = None
        self._offset = 0
        self._page_limit = 100
        self._defer_probes = True
        self._startup_probe_queue: queue.Queue = queue.Queue()

        self._configure_style()
        self._build_ui()
        self._apply_preflight()
        self._refresh_p2_policy()
        self._refresh_all()
        self._refresh_header()
        self._populate_rules()
        if self._data_dir_ok:
            self._set_status("就绪：P2 清理默认只读；移入隔离区需勾选并确认；到期不自动释放。", "info")
        self.after(30, self._start_startup_probes)
        self.after(120, self._startup_scan)
        self._poll_after = self.after(220, self._poll)

    # ------------------------------------------------------------------
    # style / layout
    # ------------------------------------------------------------------
    def _configure_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        base = ("Microsoft YaHei UI", 9)
        style.configure(".", font=base)
        style.configure("Treeview", rowheight=25, font=base)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("TNotebook.Tab", padding=(14, 7))
        style.configure("TCombobox", padding=3)

    def _button(
        self,
        parent: tk.Misc,
        text: str,
        command,
        *,
        bg: str = "#2563EB",
        fg: str = "#FFFFFF",
        width: int = 10,
        state: str = "normal",
    ) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,
            width=width,
            bg=bg,
            fg=fg,
            activebackground=bg,
            activeforeground=fg,
            relief="flat",
            bd=0,
            padx=10,
            pady=6,
            cursor="hand2",
            font=("Microsoft YaHei UI", 9, "bold"),
            state=state,
        )

    def _make_text(self, parent: tk.Misc, *, height: int = 10) -> tuple[ttk.Frame, tk.Text]:
        frame = ttk.Frame(parent)
        text = tk.Text(
            frame,
            height=height,
            wrap="word",
            relief="flat",
            bg="#FBFCFD",
            fg="#1F2937",
            padx=10,
            pady=8,
            font=("Microsoft YaHei UI", 9),
            state="disabled",
            cursor="arrow",
        )
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        text.tag_configure("title", font=("Microsoft YaHei UI", 10, "bold"), foreground="#0F172A")
        text.tag_configure("muted", foreground="#667085")
        text.tag_configure("red", foreground=TIER_COLORS["red"])
        text.tag_configure("yellow", foreground=TIER_COLORS["yellow"])
        text.tag_configure("green", foreground=TIER_COLORS["green"])
        text.tag_configure("unknown", foreground=TIER_COLORS["unknown"])
        return frame, text

    def _set_text(self, widget: tk.Text, content: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)
        widget.configure(state="disabled")

    def _make_tree(
        self,
        parent: tk.Misc,
        columns: tuple[str, ...],
        headings: tuple[str, ...],
        widths: tuple[int, ...],
        *,
        stretch_column: Optional[str] = None,
        selectmode: str = "browse",
    ) -> tuple[ttk.Frame, ttk.Treeview]:
        frame = ttk.Frame(parent)
        tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode=selectmode)
        for name, heading, width in zip(columns, headings, widths):
            tree.heading(name, text=heading)
            tree.column(
                name,
                width=width,
                minwidth=max(50, min(width, 90)),
                anchor="w" if name == "path" else "center",
                stretch=(name == stretch_column),
            )
        vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        hsb = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        for tier in TIER_ORDER:
            tree.tag_configure(f"tier_{tier}", foreground=TIER_COLORS[tier])
        tree.tag_configure("denied", foreground="#B54708")
        tree.tag_configure("error", foreground="#B42318")
        tree.tag_configure("muted", foreground="#667085")
        return frame, tree

    def _build_ui(self) -> None:
        self._build_header()
        self._build_toolbar()
        self._build_info_bar()
        self._build_statusbar()
        self._build_notebook()

    def _build_header(self) -> None:
        header = tk.Frame(self, bg="#0F172A", height=88)
        header.pack(fill="x")
        header.pack_propagate(False)

        left = tk.Frame(header, bg="#0F172A")
        left.pack(side="left", fill="y", padx=20)
        tk.Label(
            left,
            text="C 盘清理助手",
            bg="#0F172A",
            fg="#F8FAFC",
            font=("Microsoft YaHei UI", 20, "bold"),
        ).pack(anchor="w", pady=(14, 0))
        tk.Label(
            left,
            text="只读扫描 · 逐文件索引 · 放心区隔离 · P3 官方维护 · npm/pip 显式确认",
            bg="#0F172A",
            fg="#94A3B8",
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w")

        right = tk.Frame(header, bg="#0F172A")
        right.pack(side="right", fill="y", padx=20)
        tk.Label(
            right,
            text="P2 可回档 · P3 官方维护 · npm/pip 需确认",
            bg="#065F46",
            fg="#D1FAE5",
            padx=12,
            pady=5,
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(anchor="e", pady=(20, 4))
        tk.Label(
            right,
            text="未知 ≠ 可删   未知 = 保护",
            bg="#0F172A",
            fg="#FCA5A5",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(anchor="e")

    def _build_toolbar(self) -> None:
        bar = tk.Frame(self, bg="#F8FAFC")
        bar.pack(fill="x", padx=18, pady=(10, 0))

        self.cache_banner = tk.Label(
            bar,
            text="正在读取上次扫描摘要…",
            bg="#E2E8F0",
            fg="#0F172A",
            anchor="w",
            padx=12,
            pady=7,
            font=("Microsoft YaHei UI", 9),
        )
        self.cache_banner.pack(side="left", fill="x", expand=True)

        buttons = tk.Frame(bar, bg="#F8FAFC")
        buttons.pack(side="right", padx=(10, 0))
        self.btn_rescan = self._button(buttons, "重新扫描", self._start_scan, width=9)
        self.btn_rescan.pack(side="left", padx=4)
        self.btn_occupancy = self._button(
            buttons, "全盘占用索引", self._start_occupancy_scan, bg="#0F766E", width=13
        )
        self.btn_occupancy.pack(side="left", padx=4)
        self.btn_cancel = self._button(
            buttons, "取消扫描", self._cancel_scan, bg="#B45309", width=9
        )
        self.btn_cancel.pack(side="left", padx=4)
        self.btn_cancel.configure(state="disabled")
        self.btn_reload_rules = self._button(
            buttons, "重新加载规则", self._reload_rules, bg="#334155", width=11
        )
        self.btn_reload_rules.pack(side="left", padx=4)

    def _build_info_bar(self) -> None:
        info = tk.Frame(self, bg="#F8FAFC")
        info.pack(fill="x", padx=18, pady=(8, 0))
        self.rules_badge = tk.Label(
            info,
            text="规则：读取中…",
            bg="#F8FAFC",
            fg="#475467",
            anchor="w",
            font=("Microsoft YaHei UI", 9),
        )
        self.rules_badge.pack(side="left")

        right = tk.Frame(info, bg="#F8FAFC")
        right.pack(side="right")
        self.progress_label = tk.Label(
            right,
            text="未开始",
            bg="#F8FAFC",
            fg="#475467",
            font=("Microsoft YaHei UI", 9),
        )
        self.progress_label.pack(side="right", padx=(10, 0))
        self.progress = ttk.Progressbar(right, length=240, mode="determinate", maximum=100)
        self.progress.pack(side="right")

    def _build_statusbar(self) -> None:
        bar = tk.Frame(self, bg="#0F172A", height=30)
        bar.pack(side="bottom", fill="x")
        bar.pack_propagate(False)
        self.status_label = tk.Label(
            bar,
            text="就绪",
            bg="#0F172A",
            fg="#E5E7EB",
            anchor="w",
            font=("Microsoft YaHei UI", 9),
        )
        self.status_label.pack(side="left", padx=18)
        self.footer_label = tk.Label(
            bar,
            text="扫描只读 · 无任意路径删除入口 · 清理/回档/释放需显式确认 · 官方维护仅固定 DISM/DO · npm/pip 仅官方命令",
            bg="#0F172A",
            fg="#94A3B8",
            font=("Microsoft YaHei UI", 9),
        )
        self.footer_label.pack(side="right", padx=18)
        self.watermark_label = tk.Label(
            bar,
            text="C: 水位 读取中…",
            bg="#0F172A",
            fg="#94A3B8",
            font=("Microsoft YaHei UI", 9),
        )
        self.watermark_label.pack(side="right", padx=(0, 18))

    def _build_notebook(self) -> None:
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=14, pady=(8, 8))

        self.tab_overview = ttk.Frame(self.notebook, padding=14)
        self.tab_clean = ttk.Frame(self.notebook, padding=10)
        self.tab_files = ttk.Frame(self.notebook, padding=10)
        self.tab_top = ttk.Frame(self.notebook, padding=10)
        self.tab_occupancy = ttk.Frame(self.notebook, padding=10)
        self.tab_p32 = ttk.Frame(self.notebook, padding=10)
        self.tab_p321 = ttk.Frame(self.notebook, padding=10)
        self.tab_p322 = ttk.Frame(self.notebook, padding=10)
        self.tab_p322_pip = ttk.Frame(self.notebook, padding=10)
        self.tab_dashboard = ttk.Frame(self.notebook, padding=10)
        self.tab_official = ttk.Frame(self.notebook, padding=10)
        self.tab_p323 = ttk.Frame(self.notebook, padding=10)
        self.tab_rules = ttk.Frame(self.notebook, padding=10)
        self.tab_paths = ttk.Frame(self.notebook, padding=14)
        self.tab_boundary = ttk.Frame(self.notebook, padding=14)
        self.tab_p4 = ttk.Frame(self.notebook, padding=10)
        self.tab_p324 = ttk.Frame(self.notebook, padding=10)
        self.tab_support = ttk.Frame(self.notebook, padding=14)

        self.notebook.add(self.tab_overview, text="风险摘要")
        self.notebook.add(self.tab_clean, text="清理")
        self.notebook.add(self.tab_files, text="文件列表")
        self.notebook.add(self.tab_top, text="Top 50")
        self.notebook.add(self.tab_occupancy, text="全盘占用")
        self.notebook.add(self.tab_p32, text="谨慎区（只读）")
        self.notebook.add(self.tab_p321, text="谨慎区清理（P3.2.1）")
        self.notebook.add(self.tab_p322, text="npm 缓存（P3.2.2）")
        self.notebook.add(self.tab_p322_pip, text="pip 缓存（P3.2.2）")
        self.notebook.add(self.tab_dashboard, text="隔离与回档")
        self.notebook.add(self.tab_official, text="官方维护")
        self.notebook.add(self.tab_p323, text="DO 缓存（P3.2.3）")
        self.notebook.add(self.tab_p4, text="容量水位（P4）")
        self.notebook.add(self.tab_p324, text="开发缓存（P3.4）")
        self.notebook.add(self.tab_rules, text="规则库")
        self.notebook.add(self.tab_paths, text="路径检查")
        self.notebook.add(self.tab_boundary, text="边界说明")
        self.notebook.add(self.tab_support, text="支持与诊断")

        self._build_overview_tab()
        self._build_clean_tab()
        self._build_files_tab()
        self._build_top_tab()
        self._build_occupancy_tab()
        self._build_p32_tab()
        self._build_p321_tab()
        self._build_p322_tab()
        self._build_p322_pip_tab()
        self._build_dashboard_tab()
        self._build_official_tab()
        self._build_p323_tab()
        self._build_p4_tab()
        self._build_p324_tab()
        self._build_rules_tab()
        self._build_paths_tab()
        self._build_boundary_tab()
        self._build_support_tab()
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    # ------------------------------------------------------------------
    # overview
    # ------------------------------------------------------------------
    def _build_overview_tab(self) -> None:
        cards = tk.Frame(self.tab_overview, bg="#FFFFFF")
        cards.pack(fill="x")
        self.card_labels: dict[str, tuple[tk.Label, tk.Label]] = {}
        for index, tier in enumerate(TIER_ORDER):
            card = tk.Frame(
                cards,
                bg="#FFFFFF",
                highlightbackground=TIER_COLORS[tier],
                highlightthickness=1,
                bd=0,
            )
            card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 10, 0))
            cards.columnconfigure(index, weight=1, uniform="cards")
            accent = tk.Frame(card, bg=TIER_COLORS[tier], height=4)
            accent.pack(fill="x")
            body = tk.Frame(card, bg=TIER_BG[tier])
            body.pack(fill="both", expand=True)
            title = tk.Label(
                body,
                text=TIER_TITLES[tier],
                bg=TIER_BG[tier],
                fg=TIER_COLORS[tier],
                anchor="w",
                font=("Microsoft YaHei UI", 10, "bold"),
            )
            title.pack(anchor="w", padx=14, pady=(10, 0))
            value = tk.Label(
                body,
                text="—",
                bg=TIER_BG[tier],
                fg="#101828",
                anchor="w",
                font=("Microsoft YaHei UI", 21, "bold"),
            )
            value.pack(anchor="w", padx=14)
            sub = tk.Label(
                body,
                text="等待扫描",
                bg=TIER_BG[tier],
                fg="#475467",
                anchor="w",
                font=("Microsoft YaHei UI", 9),
            )
            sub.pack(anchor="w", padx=14)
            hint = tk.Label(
                body,
                text=TIER_HINTS[tier],
                bg=TIER_BG[tier],
                fg="#667085",
                anchor="w",
                wraplength=250,
                justify="left",
                font=("Microsoft YaHei UI", 8),
            )
            hint.pack(anchor="w", padx=14, pady=(2, 12))
            for widget in (card, accent, body, title, value, sub, hint):
                widget.configure(cursor="hand2")
                widget.bind("<Button-1>", lambda _event, t=tier: self._on_card_click(t))
            self.card_labels[tier] = (value, sub)

        self.scope_label = tk.Label(
            self.tab_overview,
            text="扫描范围：等待扫描。未扫描的区不会显示为 0。",
            bg="#F8FAFC",
            fg="#475467",
            anchor="w",
            justify="left",
            wraplength=1040,
            padx=12,
            pady=8,
            font=("Microsoft YaHei UI", 9),
        )
        self.scope_label.pack(fill="x", pady=(10, 0))

        lower = ttk.Frame(self.tab_overview)
        lower.pack(fill="both", expand=True, pady=(14, 0))
        lower.columnconfigure(0, weight=3)
        lower.columnconfigure(1, weight=1)
        lower.rowconfigure(0, weight=1)

        left = ttk.LabelFrame(lower, text="扫描摘要（只读）")
        left.grid(row=0, column=0, sticky="nsew")
        text_frame, self.overview_text = self._make_text(left, height=12)
        text_frame.pack(fill="both", expand=True, padx=8, pady=8)

        right = tk.Frame(lower, bg="#052E16", bd=0)
        right.grid(row=0, column=1, sticky="nsew", padx=(12, 0))
        tk.Label(
            right,
            text="绿色可清理候选",
            bg="#052E16",
            fg="#86EFAC",
            anchor="w",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(anchor="w", padx=16, pady=(16, 0))
        self.candidate_value = tk.Label(
            right,
            text="—",
            bg="#052E16",
            fg="#FFFFFF",
            anchor="w",
            font=("Microsoft YaHei UI", 24, "bold"),
        )
        self.candidate_value.pack(anchor="w", padx=16)
        self.candidate_sub = tk.Label(
            right,
            text="等待扫描",
            bg="#052E16",
            fg="#BBF7D0",
            anchor="w",
            font=("Microsoft YaHei UI", 9),
        )
        self.candidate_sub.pack(anchor="w", padx=16)
        tk.Label(
            right,
            text="P1 只读候选统计：这里不移动、不删除。\nP2 清理请到“清理”页；未知区永远不计入候选。",
            bg="#052E16",
            fg="#D1FAE5",
            anchor="w",
            justify="left",
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", padx=16, pady=(14, 10))
        self._button(
            right,
            "查看候选文件",
            self._show_candidates,
            bg="#16A34A",
            width=13,
        ).pack(anchor="w", padx=16, pady=(0, 14))
        self._button(
            right,
            "查看边界说明",
            lambda: self.notebook.select(self.tab_boundary),
            bg="#334155",
            width=13,
        ).pack(anchor="w", padx=16, pady=(0, 14))

    def _on_card_click(self, tier: str) -> None:
        scope = self._summary.get("scope_tiers") if isinstance(self._summary, dict) else None
        if isinstance(scope, list) and scope and tier not in scope:
            self._set_status(
                f"本次扫描范围不含{TIER_SHORT.get(tier, tier)}区；未扫描不等于 0。"
                "红/黄/未知区的占用请用“全盘占用索引”查看。",
                "warn",
            )
            return
        label = next((key for key, value in TIER_FILTERS.items() if value == tier), "全部等级")
        self.tier_filter_var.set(label)
        self._offset = 0
        self.notebook.select(self.tab_files)
        self._refresh_page()

    def _show_candidates(self) -> None:
        self.tier_filter_var.set("绿区 · 放心")
        self.status_filter_var.set("可清理候选")
        self.include_dirs_var.set(False)
        self._offset = 0
        self.notebook.select(self.tab_files)
        self._refresh_page()

    # ------------------------------------------------------------------
    # quarantine dashboard (read-only)
    # ------------------------------------------------------------------
    def _build_clean_tab(self) -> None:
        tk.Label(
            self.tab_clean,
            text="P2 放心区清理：扫描 → 勾选 → 计划 → 移入同盘隔离区（可回档）",
            fg="#0F172A",
            font=("Microsoft YaHei UI", 13, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            self.tab_clean,
            text=(
                "只处理 P2 扫描发布的 82 条放心区白名单根；红/黄/未知永不出现。"
                "移入隔离区不等于释放空间；3 天内可一键回档，到期不会自动删除。"
            ),
            fg="#475467",
            anchor="w",
            justify="left",
            wraplength=1200,
        ).pack(fill="x", pady=(2, 6))

        policy_bar = ttk.Frame(self.tab_clean)
        policy_bar.pack(fill="x", pady=(0, 4))
        self.p2_policy_label = tk.Label(
            policy_bar,
            text="正在读取 P2 可清理集…",
            fg="#475467",
            anchor="w",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.p2_policy_label.pack(side="left", fill="x", expand=True)
        self.p2_scan_btn = self._button(
            policy_bar, "P2 只读扫描", self._start_p2_scan, bg="#067647", width=13
        )
        self.p2_scan_btn.pack(side="right")
        self.p2_scan_info = tk.Label(
            self.tab_clean, text="尚未进行 P2 扫描。", fg="#475467", anchor="w"
        )
        self.p2_scan_info.pack(fill="x", pady=(0, 4))

        bar = ttk.Frame(self.tab_clean)
        bar.pack(fill="x", pady=(0, 4))
        self._button(bar, "刷新候选", self._load_p2_candidates, bg="#334155", width=10).pack(
            side="left"
        )
        self._button(bar, "选择本页 A 类", self._p2_select_a_page, bg="#067647", width=13).pack(
            side="left", padx=(6, 0)
        )
        self._button(bar, "清空选择", self._p2_clear_selection, bg="#475467", width=9).pack(
            side="left", padx=(6, 0)
        )
        self._button(bar, "上一页", lambda: self._p2_page(-1), bg="#475467", width=7).pack(
            side="left", padx=(14, 0)
        )
        self._button(bar, "下一页", lambda: self._p2_page(1), bg="#475467", width=7).pack(
            side="left", padx=(6, 0)
        )
        self.p2_page_label = tk.Label(bar, text="", fg="#475467")
        self.p2_page_label.pack(side="left", padx=12)
        self.p2_apps_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            bar,
            text="我已关闭列表中的 B 类应用（浏览器/Electron）",
            variable=self.p2_apps_var,
            bg="#FFFFFF",
            activebackground="#FFFFFF",
            fg="#B54708",
            selectcolor="#FFFFFF",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="right")

        frame, self.p2_tree = self._make_tree(
            self.tab_clean,
            ("class", "size", "app", "rule", "path", "record"),
            ("类别", "大小", "应用", "规则", "路径", "record_id"),
            (55, 90, 120, 230, 620, 100),
            stretch_column="path",
            selectmode="extended",
        )
        frame.pack(fill="both", expand=True)
        self.p2_tree.tag_configure("p2_a", foreground="#067647")
        self.p2_tree.tag_configure("p2_b", foreground="#1D4ED8")
        self.p2_tree.bind("<<TreeviewSelect>>", self._p2_on_select)

        self.p2_selection_label = tk.Label(
            self.tab_clean,
            text="未选择文件。默认不勾选；A 类可推荐选择，B 类需确认应用已关闭。",
            fg="#475467",
            anchor="w",
        )
        self.p2_selection_label.pack(fill="x", pady=(4, 2))

        # 操作按钮先于计划文本框布局：默认窗口高度下按钮必须可见，
        # 计划正文可以滚动，不能把“生成计划/执行计划”裁到状态栏后面。
        action = ttk.Frame(self.tab_clean)
        action.pack(fill="x")
        self.p2_plan_btn = self._button(
            action, "生成计划（不移动）", self._make_p2_plan, bg="#2563EB", width=15
        )
        self.p2_plan_btn.pack(side="left")
        self.p2_confirm_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            action,
            text="我确认将计划内文件移入同盘隔离区（可回档）",
            variable=self.p2_confirm_var,
            command=self._p2_update_actions,
            bg="#FFFFFF",
            activebackground="#FFFFFF",
            fg="#0F172A",
            selectcolor="#FFFFFF",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=10)
        self.p2_apply_btn = self._button(
            action, "执行计划", self._apply_p2_plan, bg="#B42318", width=10
        )
        self.p2_apply_btn.configure(state="disabled")
        self.p2_apply_btn.pack(side="left")
        self.p2_undo_btn = self._button(
            action, "撤销本次隔离", self._undo_p2_run, bg="#1D4ED8", width=13
        )
        self.p2_undo_btn.configure(state="disabled")
        self.p2_undo_btn.pack(side="left", padx=(10, 0))

        plan_frame, self.p2_plan_text = self._make_text(self.tab_clean, height=5)
        plan_frame.pack(fill="x", pady=(6, 4))
        self._p2_write("尚未生成计划。计划只是一份预览，不会移动文件。")

    def _p2_write(self, text: str) -> None:
        self._set_text(self.p2_plan_text, text)

    def _refresh_p2_policy(self) -> None:
        try:
            policy = self.service.p2_policy()
        except Exception as exc:  # noqa: BLE001 - policy display must not crash the UI
            self.p2_policy_label.configure(
                text=f"P2 可清理集读取失败：{type(exc).__name__}: {exc}", fg="#B42318"
            )
            self.p2_scan_btn.configure(state="disabled")
            return
        self._p2_policy = policy
        counts = policy.get("action_classes") or {}
        if policy.get("enabled") and self._data_dir_ok:
            self.p2_policy_label.configure(
                text=(
                    f"P2 可清理集可用：{policy.get('version', '')} · "
                    f"{int(policy.get('entries', 0)):,} 条规则 "
                    f"(A {int(counts.get('A', 0))} / B {int(counts.get('B', 0))}) · "
                    f"规则 {policy.get('rules_version', '')}"
                ),
                fg="#067647",
            )
            self.p2_scan_btn.configure(state="normal")
        elif policy.get("enabled"):
            self.p2_policy_label.configure(
                text="P2 可清理集可用，但数据目录不可写，扫描已禁用；请检查 %LOCALAPPDATA%\\CleanTool 的写权限。",
                fg="#B42318",
            )
            self.p2_scan_btn.configure(state="disabled")
        else:
            self.p2_policy_label.configure(
                text=(
                    f"P2 清理已禁用：{policy.get('code', '')} · "
                    f"{policy.get('message', '可清理集不可用')}；只读功能仍可使用。"
                ),
                fg="#B42318",
            )
            self.p2_scan_btn.configure(state="disabled")

    def _start_p2_scan(self) -> None:
        if not self._scan_allowed():
            return
        if self.service.status().get("cleanup_busy"):
            self._set_status("清理操作进行中，完成后再扫描。", "warn")
            return
        result = self.service.p2_scan()
        if result.get("status") == "started":
            self._p2_scan_pending = True
            self._p2_scan_id = str(result.get("scan_id", "") or "")
            self.p2_scan_info.configure(
                text=f"P2 只读扫描已开始：{self._p2_scan_id}；不会移动任何文件。",
                fg="#067647",
            )
            self._set_status("P2 只读扫描已开始；不会移动任何文件。", "info")
        else:
            self._p2_scan_pending = False
            message = str(result.get("message", "") or "P2 扫描未开始")
            self.p2_scan_info.configure(text=f"P2 扫描未开始：{message}", fg="#B42318")
            self._set_status(f"P2 扫描未开始：{message}", "warn")

    def _on_p2_scan_done(self, outcome: dict[str, Any]) -> None:
        self._p2_scan_pending = False
        status = str(outcome.get("status", "") or "")
        scan_id = str(outcome.get("scan_id", "") or self._p2_scan_id)
        if status != "complete":
            self.p2_scan_info.configure(
                text=f"P2 扫描未完成（{status}）；上次候选未被替换。", fg="#B42318"
            )
            self._set_status(f"P2 扫描未完成：{status}", "error")
            return
        try:
            self.service.p2_attach(scan_id)
        except Exception as exc:  # noqa: BLE001 - stale index is shown, not fatal
            self.p2_scan_info.configure(
                text=f"P2 索引不可用：{type(exc).__name__}: {exc}", fg="#B42318"
            )
            return
        self._p2_scan_id = scan_id
        self._p2_plan = None
        self._p2_last_run = None
        self.p2_confirm_var.set(False)
        self.p2_scan_info.configure(
            text=f"P2 扫描完成：{scan_id} · 覆盖 {outcome.get('coverage', '')}；候选来自该索引。",
            fg="#067647",
        )
        self._load_p2_candidates()
        self._set_status(f"P2 扫描完成（只读）：{scan_id}", "ok")

    def _load_p2_candidates(self, *, reset: bool = False) -> None:
        if reset:
            self._p2_offset = 0
        try:
            page = self.service.p2_candidates(
                offset=self._p2_offset, limit=self._p2_page_limit, order="size_desc"
            )
        except Exception as exc:  # noqa: BLE001 - no P2 scan is a normal UI state
            self._p2_scan_id = ""
            self._p2_rows.clear()
            for row in self.p2_tree.get_children():
                self.p2_tree.delete(row)
            self.p2_page_label.configure(text="")
            self._p2_write(
                f"当前没有可用的 P2 候选：{type(exc).__name__}: {exc}\n"
                "先点击“P2 只读扫描”。P1 候选索引不会进入 P2 清理。"
            )
            return
        self._p2_scan_id = str(page.get("scan_id", "") or self._p2_scan_id)
        items = list(page.get("items") or [])
        total = int(page.get("total", 0) or 0)
        for row in self.p2_tree.get_children():
            self.p2_tree.delete(row)
        self._p2_rows.clear()
        for item in items:
            action_class = str(item.get("action_class", "") or "?")
            tag = "p2_a" if action_class == "A" else "p2_b"
            iid = self.p2_tree.insert(
                "",
                "end",
                values=(
                    action_class,
                    format_bytes(int(item.get("size", 0) or 0)),
                    str(item.get("app", "") or ""),
                    str(item.get("rule_id", "") or ""),
                    str(item.get("path", "") or ""),
                    str(item.get("record_id", "") or ""),
                ),
                tags=(tag,),
            )
            self._p2_rows[iid] = item
        self.p2_page_label.configure(
            text=(
                f"{self._p2_offset + 1 if items else 0}-{self._p2_offset + len(items)} / "
                f"{total:,} 条"
            )
        )
        self.p2_scan_info.configure(
            text=f"P2 扫描：{self._p2_scan_id} · 共 {total:,} 个候选文件；默认不勾选。",
            fg="#067647",
        )
        self._p2_on_select()

    def _p2_page(self, delta: int) -> None:
        try:
            total = int(((self.service.p2_candidates(offset=0, limit=1) or {}).get("total", 0)) or 0)
        except Exception as exc:  # noqa: BLE001 - no P2 scan is a normal UI state
            self._set_status(
                f"当前没有可用的 P2 候选（{type(exc).__name__}）；请先做 P2 只读扫描。",
                "warn",
            )
            return
        if total <= 0:
            return
        target = self._p2_offset + delta * self._p2_page_limit
        if target < 0:
            target = 0
        if target >= total:
            return
        self._p2_offset = target
        self._load_p2_candidates()

    def _p2_selected_ids(self) -> list[int]:
        ids: list[int] = []
        for iid in self.p2_tree.selection():
            item = self._p2_rows.get(iid)
            if not item:
                continue
            try:
                record_id = int(item.get("record_id", 0) or 0)
            except (TypeError, ValueError):
                continue
            if record_id > 0 and record_id not in ids:
                ids.append(record_id)
        return ids

    def _p2_on_select(self, _event=None) -> None:
        ids = self._p2_selected_ids()
        selected = [self._p2_rows[iid] for iid in self.p2_tree.selection() if iid in self._p2_rows]
        total_bytes = sum(int(item.get("size", 0) or 0) for item in selected)
        a_count = sum(1 for item in selected if item.get("action_class") == "A")
        b_count = len(selected) - a_count
        self.p2_selection_label.configure(
            text=(
                f"已选择 {len(ids)} 个文件 · {format_bytes(total_bytes)} · A {a_count} / B {b_count}。"
                "计划会逐条重新校验；已变化的文件会被拒绝。"
            )
        )
        self._p2_update_actions()

    def _p2_select_a_page(self) -> None:
        ids = [iid for iid, item in self._p2_rows.items() if item.get("action_class") == "A"]
        self.p2_tree.selection_set(ids)
        self._p2_on_select()

    def _p2_clear_selection(self) -> None:
        self.p2_tree.selection_remove(*self.p2_tree.selection())
        self._p2_on_select()

    def _p2_update_actions(self) -> None:
        ready = bool(self._p2_plan and self._p2_plan.get("status") == "planned")
        if ready and self.p2_confirm_var.get():
            self.p2_apply_btn.configure(state="normal")
        else:
            self.p2_apply_btn.configure(state="disabled")
        has_run = False
        if self._p2_last_run:
            has_run = any(
                item.get("status") == "quarantined" and item.get("entry_id")
                for item in self._p2_last_run.get("items", [])
            )
        self.p2_undo_btn.configure(state="normal" if has_run else "disabled")

    def _make_p2_plan(self) -> None:
        ids = self._p2_selected_ids()
        if not ids:
            self._set_status("没有选择任何 P2 候选；计划未生成。", "warn")
            return
        selected = [self._p2_rows[iid] for iid in self.p2_tree.selection() if iid in self._p2_rows]
        if any(item.get("action_class") == "B" for item in selected) and not self.p2_apps_var.get():
            self._set_status("所选包含 B 类文件；请先关闭对应应用并勾选确认。", "warn")
            self._p2_write(
                "计划未生成：B 类文件要求先关闭应用并勾选“我已关闭列表中的 B 类应用”。"
            )
            return
        result = self.service.p2_plan(ids, apps_closed=bool(self.p2_apps_var.get()))
        self._p2_plan = result if result.get("status") == "planned" else None
        self.p2_confirm_var.set(False)
        self._p2_update_actions()
        self._p2_write(self._p2_result_text("P2 计划", result))
        if result.get("status") == "planned":
            summary = result.get("summary") or {}
            self._set_status(
                f"计划已生成：{int(summary.get('count', 0)):,} 个文件 · "
                f"{format_bytes(int(summary.get('bytes', 0) or 0))}；尚未移动。",
                "ok",
            )
        else:
            self._set_status(
                f"计划被拒绝：{result.get('code', '')} · {result.get('message', '')}", "error"
            )

    def _apply_p2_plan(self) -> None:
        if not self._p2_plan or self._p2_plan.get("status") != "planned":
            self._set_status("没有可用计划；请先生成计划。", "warn")
            return
        if not self.p2_confirm_var.get():
            self._set_status("请先勾选确认，才会移入隔离区。", "warn")
            return
        plan_id = str(self._p2_plan.get("plan_id", "") or "")
        if not plan_id:
            return
        self.p2_apply_btn.configure(state="disabled")
        self._set_status("正在按 100 个/批移入同盘隔离区…", "info")
        started = self._run_p2_async(
            "quarantine", lambda: self.service.p2_apply(plan_id, apply=True)
        )
        if not started:
            self._p2_update_actions()

    def _undo_p2_run(self) -> None:
        if not self._p2_last_run or not self._p2_last_run.get("run_id"):
            self._set_status("没有本次运行的隔离记录可撤销。", "warn")
            return
        run_id = str(self._p2_last_run.get("run_id", "") or "")
        self._set_status("正在撤销本次隔离并回档…", "info")
        self._run_p2_async("undo", lambda: self.service.p2_undo(run_id, apply=True))

    def _run_p2_async(self, kind: str, fn) -> bool:
        if self._p2_action_queue is not None:
            self._set_status("已有清理操作在后台进行，请稍候。", "warn")
            return False
        result_queue: queue.Queue = queue.Queue()
        self._p2_action_queue = result_queue

        def worker() -> None:
            try:
                result_queue.put(("ok", fn()))
            except BaseException as exc:  # noqa: BLE001 - report to UI thread
                result_queue.put(("error", exc))

        threading.Thread(target=worker, name=f"cleantool-p2-{kind}", daemon=True).start()
        return True

    def _poll_p2_action(self) -> None:
        result_queue = self._p2_action_queue
        if result_queue is None:
            return
        try:
            tag, payload = result_queue.get_nowait()
        except queue.Empty:
            return
        self._p2_action_queue = None
        if tag == "error":
            self._set_status(f"清理操作失败：{type(payload).__name__}: {payload}", "error")
            self._p2_write(f"清理操作失败：{type(payload).__name__}: {payload}")
            self._p2_update_actions()
            return
        self._p2_action_done(payload)

    def _p2_action_done(self, result: dict[str, Any]) -> None:
        kind = str(result.get("kind", "") or "quarantine")
        status = str(result.get("status", "") or "")
        self._p2_write(self._p2_result_text(f"P2 {kind}", result))
        summary = result.get("summary") or {}
        if kind == "quarantine":
            if status in ("completed", "partial") and result.get("run_id"):
                self._p2_last_run = result
            self._p2_plan = None
            self.p2_confirm_var.set(False)
            self._load_p2_candidates()
            self._refresh_dashboard(force=True)
        elif kind == "undo":
            self._p2_last_run = None
            self._refresh_dashboard(force=True)
        else:
            self._refresh_dashboard(force=True)
        level = "ok" if status in ("completed", "planned") else "warn"
        if kind == "quarantine" and status in ("completed", "partial"):
            text = release_completion_text(
                int(summary.get("bytes", 0) or 0),
                release_schedule_for_result(self._quarantine_entries, result),
            )
            if status == "partial":
                text += f" 未完成 {int(summary.get('failed', 0) or 0):,} 条，请查看日志。"
            self._set_status(text, level)
        else:
            self._set_status(
                f"P2 {kind}：{status} · 成功 {int(summary.get('succeeded', 0) or 0):,} / "
                f"请求 {int(summary.get('requested', 0) or 0):,}；deleted={result.get('deleted_anything', False)}",
                level,
            )
        self._p2_update_actions()

    def _p2_result_text(self, heading: str, result: dict[str, Any]) -> str:
        summary = result.get("summary") or {}
        lines = [
            f"{heading}：{result.get('status', '')} / {result.get('code', '')}",
            str(result.get("message", "") or ""),
            (
                f"请求 {int(summary.get('requested', 0) or 0):,} · "
                f"成功 {int(summary.get('succeeded', 0) or 0):,} · "
                f"拒绝 {int(summary.get('rejected', 0) or 0):,} · "
                f"失败 {int(summary.get('failed', 0) or 0):,} · "
                f"需复核 {int(summary.get('needs_review', 0) or 0):,} · "
                f"跳过 {int(summary.get('skipped', 0) or 0):,} · "
                f"字节 {format_bytes(int(summary.get('bytes', 0) or 0))} · "
                f"批次 {int(summary.get('batches', 0) or 0):,}"
            ),
            f"deleted_anything = {result.get('deleted_anything', False)}",
        ]
        if result.get("run_id"):
            lines.append(f"run_id = {result.get('run_id')}（仅本次进程内可撤销）")
        errors = result.get("item_errors") or []
        for item in errors[:30]:
            lines.append(
                f"  · record {item.get('record_id', '')} {item.get('code', '')}: "
                f"{item.get('message', '')}"
            )
        items = result.get("items") or []
        for item in items[:50]:
            path = item.get("path") or item.get("input") or ""
            detail = f"{item.get('status', '')}"
            if item.get("code"):
                detail += f" / {item.get('code')}"
            if item.get("entry_id"):
                detail += f" / entry {item.get('entry_id')}"
            lines.append(f"  - {detail}  {path}")
        if len(items) > 50:
            lines.append(f"… 其余 {len(items) - 50:,} 条未在界面展开。")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # P3.2.0 yellow inventory (read-only)
    # ------------------------------------------------------------------
    def _build_p32_tab(self) -> None:
        title = tk.Label(
            self.tab_p32,
            text="谨慎区（只读地图）",
            font=("Microsoft YaHei UI", 15, "bold"),
            anchor="w",
            fg="#0F172A",
        )
        title.pack(fill="x")
        tk.Label(
            self.tab_p32,
            text=(
                "只读统计：不移动、不删除、不执行命令、不请求管理员权限。"
                "黄色区仍没有清理入口；红色区仍不可碰；未知仍受保护。"
            ),
            anchor="w",
            justify="left",
            wraplength=1120,
            fg="#475467",
        ).pack(fill="x", pady=(4, 6))
        tk.Label(
            self.tab_p32,
            text=(
                "这里展示当前规则包中黄色规则的路线、覆盖与阻塞原因，不进入总览页的四个数字。"
                "“应用可能正在运行”是静态提示；P3.2.0 不检测进程。"
            ),
            anchor="w",
            justify="left",
            wraplength=1120,
            fg="#667085",
        ).pack(fill="x", pady=(0, 8))

        actions = ttk.Frame(self.tab_p32)
        actions.pack(fill="x", pady=(0, 6))
        self.p32_scan_btn = ttk.Button(
            actions, text="生成谨慎区只读地图", command=self._p32_start
        )
        self.p32_scan_btn.pack(side="left")
        self.p32_summary_var = tk.StringVar(value="尚未生成。点击上面的按钮开始只读统计。")
        tk.Label(
            actions,
            textvariable=self.p32_summary_var,
            anchor="w",
            fg="#475467",
        ).pack(side="left", padx=(12, 0), fill="x", expand=True)

        self.p32_footer = tk.Label(
            self.tab_p32,
            text=(
                "合计按规范化路径跨规则去重；单行大小可能重叠，不能相加当总量。"
                "coverage=partial 表示有拒绝目录、重解析点或超时，合计是已测得下限。"
            ),
            anchor="w",
            justify="left",
            wraplength=1120,
            fg="#667085",
        )
        self.p32_footer.pack(side="bottom", fill="x", pady=(6, 0))
        frame, self.p32_tree = self._make_tree(
            self.tab_p32,
            ("route", "rule", "size", "files", "dirs", "coverage", "path"),
            ("路线", "规则", "大小", "文件", "目录", "覆盖", "路径"),
            (210, 190, 100, 70, 70, 90, 560),
            stretch_column="path",
        )
        frame.pack(fill="both", expand=True)

        self._p32_queue: queue.Queue = queue.Queue()
        self._p32_scanning = False

    def _p32_start(self) -> None:
        if self._p32_scanning:
            return
        self._p32_scanning = True
        self.p32_scan_btn.configure(state="disabled")
        self.p32_summary_var.set("正在只读统计谨慎区；不移动、不删除、不执行命令。")
        self._set_status("正在生成谨慎区只读地图……", "info")
        threading.Thread(target=self._p32_worker, daemon=True).start()
        self.after(200, self._p32_poll)

    def _p32_worker(self) -> None:
        try:
            result = self.service.p32_scan()
        except Exception as exc:  # noqa: BLE001 - show the error, never fake data
            result = {
                "schema": "cleantool.p3.yellow_inventory.v1",
                "status": "error",
                "code": "P32_INTERNAL",
                "message": f"{type(exc).__name__}: {exc}",
                "deleted_anything": False,
            }
        self._p32_queue.put(result)

    def _p32_poll(self) -> None:
        try:
            result = self._p32_queue.get_nowait()
        except queue.Empty:
            if self._p32_scanning:
                self.after(200, self._p32_poll)
            return
        self._p32_scanning = False
        self.p32_scan_btn.configure(state="normal")
        self._p32_render(result)

    def _p32_load_last(self) -> None:
        if self.p32_tree.get_children():
            return
        last = self.service.p32_last()
        if last:
            self._p32_render(last)

    def _p32_render(self, data: dict) -> None:
        status = str(data.get("status", ""))
        if status == "busy":
            self.p32_summary_var.set(
                f"未生成：{data.get('message', '当前有扫描或清理操作进行中。')}"
            )
            self._set_status("谨慎区地图未生成：当前忙。", "warn")
            return
        if status == "error":
            self.p32_summary_var.set(f"生成失败：{data.get('message', '未知错误')}")
            self._set_status("谨慎区地图生成失败。", "error")
            return
        items = list(data.get("items") or [])
        totals = data.get("totals") or {}
        coverage = data.get("coverage", "")
        prefix = "≥ " if coverage == "partial" else ""
        parts = [
            f"{int(data.get('yellow_rules', 0))} 条黄色规则 · {len(items)} 项",
            f"{prefix}{format_bytes(int(totals.get('bytes', 0)))}",
            f"coverage={coverage}",
        ]
        note = p32_status_note(status)
        if note:
            parts.append(f"status={status}（{note}）")
        generated = format_release_time(str(data.get("finished_at", "")))
        if generated:
            parts.append(f"生成于 {generated}")
        parts.append(f"规则 {data.get('rules_version', '')}")
        self.p32_summary_var.set(" · ".join(parts))
        self.p32_tree.delete(*self.p32_tree.get_children())
        for index, item in enumerate(items):
            item_coverage = str(item.get("coverage", ""))
            tags = []
            if item_coverage in ("missing", "blocked"):
                tags.append("muted")
            if int(item.get("denied_count", 0)):
                tags.append("denied")
            if int(item.get("error_count", 0)):
                tags.append("error")
            self.p32_tree.insert(
                "",
                "end",
                iid=f"p32-{index}",
                values=(
                    item.get("route_label", ""),
                    item.get("rule_id", ""),
                    format_bytes(int(item.get("size_bytes", 0))),
                    int(item.get("file_count", 0)),
                    int(item.get("dir_count", 0)),
                    item_coverage,
                    item.get("path", ""),
                ),
                tags=tuple(tags),
            )
        if status != "complete" or coverage == "partial":
            self._set_status(
                "谨慎区只读地图已生成，但覆盖不完整或提前结束；没有移动或删除任何文件。",
                "warn",
            )
        else:
            self._set_status("谨慎区只读地图已生成；没有移动或删除任何文件。", "ok")


    # ------------------------------------------------------------------
    # P3.2.1 yellow app-cache cleanup
    # ------------------------------------------------------------------
    def _build_p321_tab(self) -> None:
        tk.Label(
            self.tab_p321,
            text="P3.2.1 谨慎区应用缓存：6 条独立黄名单，可隔离、回档、显式释放",
            font=("Microsoft YaHei UI", 14, "bold"),
            anchor="w",
            fg="#0F172A",
        ).pack(fill="x")
        tk.Label(
            self.tab_p321,
            text=(
                "只处理冻结的 6 条黄色应用缓存规则；其他黄色、红色、未知永不出现。"
                "应用必须完全关闭；搬入隔离区不等于释放空间；72 小时内可回档，到期不会自动删除。"
            ),
            anchor="w",
            justify="left",
            wraplength=1180,
            fg="#475467",
        ).pack(fill="x", pady=(3, 8))

        self.p321_notebook = ttk.Notebook(self.tab_p321)
        self.p321_notebook.pack(fill="both", expand=True)
        self.p321_candidates_tab = ttk.Frame(self.p321_notebook, padding=8)
        self.p321_entries_tab = ttk.Frame(self.p321_notebook, padding=8)
        self.p321_notebook.add(self.p321_candidates_tab, text="候选与隔离")
        self.p321_notebook.add(self.p321_entries_tab, text="黄色隔离区（回档/释放）")

        page = self.p321_candidates_tab
        policy_bar = ttk.Frame(page)
        policy_bar.pack(fill="x", pady=(0, 4))
        self.p321_policy_label = tk.Label(
            policy_bar,
            text="正在读取 P3.2.1 黄色可清理集…",
            fg="#475467",
            anchor="w",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.p321_policy_label.pack(side="left", fill="x", expand=True)
        self.p321_scan_btn = self._button(
            policy_bar, "黄色只读扫描", self._p321_start_scan, bg="#B54708", width=13
        )
        self.p321_scan_btn.pack(side="right")
        self.p321_scan_info = tk.Label(
            page, text="尚未进行 P3.2.1 扫描。", fg="#475467", anchor="w"
        )
        self.p321_scan_info.pack(fill="x", pady=(0, 4))

        bar = ttk.Frame(page)
        bar.pack(fill="x", pady=(0, 4))
        self._button(bar, "刷新候选", self._p321_load_candidates, bg="#334155", width=10).pack(
            side="left"
        )
        self._button(bar, "全选本页", self._p321_select_page, bg="#B54708", width=10).pack(
            side="left", padx=(6, 0)
        )
        self._button(bar, "清空选择", self._p321_clear_selection, bg="#475467", width=9).pack(
            side="left", padx=(6, 0)
        )
        self._button(bar, "上一页", lambda: self._p321_page(-1), bg="#475467", width=7).pack(
            side="left", padx=(14, 0)
        )
        self._button(bar, "下一页", lambda: self._p321_page(1), bg="#475467", width=7).pack(
            side="left", padx=(6, 0)
        )
        self.p321_page_label = tk.Label(bar, text="", fg="#475467")
        self.p321_page_label.pack(side="left", padx=12)

        frame, self.p321_tree = self._make_tree(
            page,
            ("size", "app", "rule", "path", "record"),
            ("大小", "需关闭应用", "规则", "路径", "record_id"),
            (95, 150, 240, 660, 100),
            stretch_column="path",
            selectmode="extended",
        )
        frame.pack(fill="both", expand=True)
        self.p321_tree.tag_configure("p321", foreground="#B54708")
        self.p321_tree.bind("<<TreeviewSelect>>", self._p321_on_select)

        self.p321_selection_label = tk.Label(
            page,
            text="未选择文件。默认不勾选；应用必须完全关闭，计划与执行会再次检测。",
            fg="#475467",
            anchor="w",
        )
        self.p321_selection_label.pack(fill="x", pady=(4, 2))

        action = ttk.Frame(page)
        action.pack(fill="x")
        self.p321_plan_btn = self._button(
            action, "生成计划（不移动）", self._p321_make_plan, bg="#2563EB", width=15
        )
        self.p321_plan_btn.pack(side="left")
        self.p321_confirm_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            action,
            text="我确认将计划内文件移入黄色隔离区（可回档）",
            variable=self.p321_confirm_var,
            command=self._p321_update_actions,
            bg="#FFFFFF",
            activebackground="#FFFFFF",
            fg="#0F172A",
            selectcolor="#FFFFFF",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=10)
        self.p321_apply_btn = self._button(
            action, "执行计划", self._p321_apply_plan, bg="#B42318", width=10
        )
        self.p321_apply_btn.configure(state="disabled")
        self.p321_apply_btn.pack(side="left")
        self.p321_undo_btn = self._button(
            action, "撤销本次隔离", self._p321_undo_run, bg="#1D4ED8", width=13
        )
        self.p321_undo_btn.configure(state="disabled")
        self.p321_undo_btn.pack(side="left", padx=(10, 0))

        plan_frame, self.p321_plan_text = self._make_text(page, height=5)
        plan_frame.pack(fill="x", pady=(6, 4))
        self._p321_write("尚未生成计划。计划只是一份预览，不会移动文件。")

        entries = self.p321_entries_tab
        entries_bar = ttk.Frame(entries)
        entries_bar.pack(fill="x", pady=(0, 4))
        self._button(entries_bar, "刷新黄色隔离区", self._p321_load_entries, bg="#334155", width=15).pack(
            side="left"
        )
        self.p321_restore_btn = self._button(
            entries_bar, "恢复所选", self._p321_restore_selected, bg="#1D4ED8", width=9
        )
        self.p321_restore_btn.configure(state="disabled")
        self.p321_restore_btn.pack(side="left", padx=(6, 0))
        self.p321_release_btn = self._button(
            entries_bar, "永久释放所选", self._p321_release_selected, bg="#B42318", width=12
        )
        self.p321_release_btn.configure(state="disabled")
        self.p321_release_btn.pack(side="left", padx=(6, 0))
        tk.Label(entries_bar, text="释放确认：输入“释放”", fg="#B42318").pack(
            side="left", padx=(12, 4)
        )
        self.p321_release_var = tk.StringVar(value="")
        tk.Entry(entries_bar, textvariable=self.p321_release_var, width=8).pack(side="left")
        self.p321_release_var.trace_add("write", lambda *_a: self._p321_entry_on_select())

        self.p321_entries_label = tk.Label(
            entries,
            text=(
                "黄色隔离区是独立目录，不混入绿色隔离记录。"
                "只有仍为 quarantined、文件存在且满 72 小时的条目才能释放；不会自动删除。"
            ),
            fg="#475467",
            anchor="w",
            justify="left",
            wraplength=1120,
        )
        self.p321_entries_label.pack(fill="x", pady=(0, 4))

        entries_frame, self.p321_entry_tree = self._make_tree(
            entries,
            ("status", "size", "release", "path", "entry"),
            ("状态", "大小", "可释放时间（本地）", "原路径", "entry_id"),
            (120, 95, 230, 660, 250),
            stretch_column="path",
            selectmode="extended",
        )
        entries_frame.pack(fill="both", expand=True)
        self.p321_entry_tree.bind("<<TreeviewSelect>>", lambda _e: self._p321_entry_on_select())

        self._p321_scan_queue = None
        self._p321_action_queue = None
        self._refresh_p321_policy()

    def _p321_write(self, text: str) -> None:
        self._set_text(self.p321_plan_text, text)

    def _refresh_p321_policy(self) -> None:
        try:
            status = self.service.p321_status()
        except Exception as exc:  # noqa: BLE001 - policy display must not crash the UI
            self.p321_policy_label.configure(
                text=f"P3.2.1 黄色可清理集读取失败：{type(exc).__name__}: {exc}",
                fg="#B42318",
            )
            self.p321_scan_btn.configure(state="disabled")
            return
        self._p321_policy = status.get("policy") or {}
        policy = self._p321_policy
        data_dir_ok = bool(getattr(self, "_data_dir_ok", True))
        if policy.get("enabled") and data_dir_ok:
            self.p321_policy_label.configure(
                text=(
                    f"黄色可清理集可用：{policy.get('version', '')} · "
                    f"{int(policy.get('entries', 0)):,} 条规则 · "
                    f"策略 {policy.get('policy_id', '')} · 规则 {policy.get('rules_version', '')}"
                ),
                fg="#067647",
            )
            self.p321_scan_btn.configure(state="normal")
        elif policy.get("enabled"):
            self.p321_policy_label.configure(
                text="黄色可清理集可用，但数据目录不可写，扫描已禁用；请检查 %LOCALAPPDATA%\\CleanTool 的写权限。",
                fg="#B42318",
            )
            self.p321_scan_btn.configure(state="disabled")
        else:
            self.p321_policy_label.configure(
                text=(
                    f"P3.2.1 已禁用：{policy.get('code', '')} · "
                    f"{policy.get('message', '黄色可清理集不可用')}；只读功能仍可使用。"
                ),
                fg="#B42318",
            )
            self.p321_scan_btn.configure(state="disabled")

    def _p321_start_scan(self) -> None:
        if not self._scan_allowed():
            return
        if self._p321_scan_queue is not None:
            return
        self.p321_scan_btn.configure(state="disabled")
        self.p321_scan_info.configure(
            text="正在只读扫描 6 条黄色应用缓存；不会移动任何文件。", fg="#B54708"
        )
        self._set_status("P3.2.1 黄色只读扫描已开始；不会移动任何文件。", "info")
        result_queue: queue.Queue = queue.Queue()
        self._p321_scan_queue = result_queue

        def worker() -> None:
            try:
                result_queue.put(("ok", self.service.p321_scan()))
            except BaseException as exc:  # noqa: BLE001 - report to UI thread
                result_queue.put(("error", exc))

        threading.Thread(target=worker, name="cleantool-p321-scan", daemon=True).start()
        self.after(200, self._p321_scan_poll)

    def _p321_scan_poll(self) -> None:
        result_queue = self._p321_scan_queue
        if result_queue is None:
            return
        try:
            tag, payload = result_queue.get_nowait()
        except queue.Empty:
            self.after(200, self._p321_scan_poll)
            return
        self._p321_scan_queue = None
        if tag == "error":
            self.p321_scan_btn.configure(state="normal")
            self.p321_scan_info.configure(
                text=f"扫描失败：{type(payload).__name__}: {payload}", fg="#B42318"
            )
            self._set_status("P3.2.1 黄色扫描失败。", "error")
            return
        result = payload if isinstance(payload, dict) else {}
        status = str(result.get("status", "") or "")
        if status == "complete" and result.get("scan_id"):
            self._p321_scan_id = str(result["scan_id"])
            self._p321_plan = None
            self._p321_last_run = None
            self.p321_confirm_var.set(False)
            coverage = str(result.get("coverage", "") or "")
            totals = result.get("totals") or {}
            self.p321_scan_info.configure(
                text=(
                    f"扫描完成：{self._p321_scan_id} · 覆盖 {coverage} · "
                    f"{int(totals.get('files', 0)):,} 文件 / "
                    f"{format_bytes(int(totals.get('bytes', 0) or 0))}；默认不勾选。"
                ),
                fg="#067647",
            )
            self._p321_load_candidates(reset=True)
            self._set_status(f"P3.2.1 黄色扫描完成（只读）：{self._p321_scan_id}", "ok")
        else:
            message = str(result.get("message", "") or "扫描未完成")
            self.p321_scan_info.configure(
                text=f"扫描未完成（{status}）：{message}", fg="#B42318"
            )
            self._set_status(f"P3.2.1 黄色扫描未完成：{status}", "error")
        self.p321_scan_btn.configure(state="normal")

    def _p321_load_candidates(self, *, reset: bool = False) -> None:
        if reset:
            self._p321_offset = 0
        try:
            page = self.service.p321_candidates(
                scan_id=self._p321_scan_id or None,
                offset=self._p321_offset,
                limit=self._p321_page_limit,
                order="size_desc",
            )
        except Exception as exc:  # noqa: BLE001 - no yellow scan is a normal state
            self._p321_rows.clear()
            for row in self.p321_tree.get_children():
                self.p321_tree.delete(row)
            self.p321_page_label.configure(text="")
            self._p321_write(
                f"当前没有可用的 P3.2.1 候选：{type(exc).__name__}: {exc}\n"
                "先点击“黄色只读扫描”。P2/P3.2.0 的索引不会进入 P3.2.1。"
            )
            return
        self._p321_scan_id = str(page.get("scan_id", "") or self._p321_scan_id)
        items = list(page.get("items") or [])
        total = int(page.get("total", 0) or 0)
        for row in self.p321_tree.get_children():
            self.p321_tree.delete(row)
        self._p321_rows.clear()
        for item in items:
            iid = self.p321_tree.insert(
                "",
                "end",
                values=(
                    format_bytes(int(item.get("size", 0) or 0)),
                    ", ".join(item.get("requires_closed") or []) or "—",
                    str(item.get("rule_id", "") or ""),
                    str(item.get("path", "") or ""),
                    str(item.get("record_id", "") or ""),
                ),
                tags=("p321",),
            )
            self._p321_rows[iid] = item
        self.p321_page_label.configure(
            text=(
                f"{self._p321_offset + 1 if items else 0}-{self._p321_offset + len(items)} / "
                f"{total:,} 条"
            )
        )
        self._p321_on_select()

    def _p321_page(self, delta: int) -> None:
        try:
            total = int((self.service.p321_candidates(
                scan_id=self._p321_scan_id or None, offset=0, limit=1
            ) or {}).get("total", 0))
        except Exception:  # noqa: BLE001
            return
        target = self._p321_offset + delta * self._p321_page_limit
        if target < 0:
            target = 0
        if target >= total:
            return
        self._p321_offset = target
        self._p321_load_candidates()

    def _p321_selected_ids(self) -> list[int]:
        ids: list[int] = []
        for iid in self.p321_tree.selection():
            item = self._p321_rows.get(iid)
            if not item:
                continue
            try:
                record_id = int(item.get("record_id", 0) or 0)
            except (TypeError, ValueError):
                continue
            if record_id > 0 and record_id not in ids:
                ids.append(record_id)
        return ids

    def _p321_on_select(self, _event=None) -> None:
        ids = self._p321_selected_ids()
        selected = [self._p321_rows[iid] for iid in self.p321_tree.selection() if iid in self._p321_rows]
        total_bytes = sum(int(item.get("size", 0) or 0) for item in selected)
        apps = sorted({name for item in selected for name in (item.get("requires_closed") or [])})
        self.p321_selection_label.configure(
            text=(
                f"已选择 {len(ids)} 个文件 · {format_bytes(total_bytes)}。"
                f"需关闭：{', '.join(apps) if apps else '—'}；计划会重新校验并检测应用。"
            )
        )
        self._p321_update_actions()

    def _p321_select_page(self) -> None:
        self.p321_tree.selection_set(list(self._p321_rows.keys()))
        self._p321_on_select()

    def _p321_clear_selection(self) -> None:
        self.p321_tree.selection_remove(*self.p321_tree.selection())
        self._p321_on_select()

    def _p321_update_actions(self) -> None:
        ready = bool(self._p321_plan and self._p321_plan.get("status") == "planned")
        self.p321_apply_btn.configure(
            state="normal" if ready and self.p321_confirm_var.get() else "disabled"
        )
        has_run = False
        if self._p321_last_run:
            has_run = any(
                item.get("status") == "quarantined" and item.get("entry_id")
                for item in self._p321_last_run.get("items", [])
            )
        self.p321_undo_btn.configure(state="normal" if has_run else "disabled")

    def _p321_make_plan(self) -> None:
        ids = self._p321_selected_ids()
        if not ids:
            self._set_status("没有选择任何 P3.2.1 候选；计划未生成。", "warn")
            return
        result = self.service.p321_plan(ids, scan_id=self._p321_scan_id or None)
        self._p321_plan = result if result.get("status") == "planned" else None
        self.p321_confirm_var.set(False)
        self._p321_update_actions()
        self._p321_write(self._p321_result_text("P3.2.1 计划", result))
        if result.get("status") == "planned":
            summary = result.get("summary") or {}
            self._set_status(
                f"黄色计划已生成：{int(summary.get('count', 0)):,} 个文件 · "
                f"{format_bytes(int(summary.get('bytes', 0) or 0))}；尚未移动。",
                "ok",
            )
        else:
            self._set_status(
                f"黄色计划被拒绝：{result.get('code', '')} · {result.get('message', '')}",
                "error",
            )

    def _p321_apply_plan(self) -> None:
        if not self._p321_plan or self._p321_plan.get("status") != "planned":
            self._set_status("没有可用的黄色计划；请先生成计划。", "warn")
            return
        if not self.p321_confirm_var.get():
            self._set_status("请先勾选确认，才会移入黄色隔离区。", "warn")
            return
        plan_id = str(self._p321_plan.get("plan_id", "") or "")
        if not plan_id:
            return
        self.p321_apply_btn.configure(state="disabled")
        self._set_status("正在按 100 个/批移入黄色隔离区；应用必须保持关闭…", "info")
        if not self._run_p321_async("quarantine", lambda: self.service.p321_apply(plan_id, apply=True)):
            self._p321_update_actions()

    def _p321_undo_run(self) -> None:
        if not self._p321_last_run or not self._p321_last_run.get("run_id"):
            self._set_status("没有本次黄色运行的隔离记录可撤销。", "warn")
            return
        run_id = str(self._p321_last_run.get("run_id", "") or "")
        self._set_status("正在撤销本次黄色隔离并回档…", "info")
        self._run_p321_async("undo", lambda: self.service.p321_undo(run_id, apply=True))

    def _run_p321_async(self, kind: str, fn) -> bool:
        if self._p321_action_queue is not None:
            self._set_status("已有 P3.2.1 操作在后台进行，请稍候。", "warn")
            return False
        result_queue: queue.Queue = queue.Queue()
        self._p321_action_queue = result_queue

        def worker() -> None:
            try:
                result_queue.put(("ok", fn()))
            except BaseException as exc:  # noqa: BLE001 - report to UI thread
                result_queue.put(("error", exc))

        threading.Thread(target=worker, name=f"cleantool-p321-{kind}", daemon=True).start()
        self.after(200, self._p321_action_poll)
        return True

    def _p321_action_poll(self) -> None:
        result_queue = self._p321_action_queue
        if result_queue is None:
            return
        try:
            tag, payload = result_queue.get_nowait()
        except queue.Empty:
            self.after(200, self._p321_action_poll)
            return
        self._p321_action_queue = None
        if tag == "error":
            self._set_status(f"P3.2.1 操作失败：{type(payload).__name__}: {payload}", "error")
            self._p321_write(f"P3.2.1 操作失败：{type(payload).__name__}: {payload}")
            self._p321_update_actions()
            return
        self._p321_action_done(payload if isinstance(payload, dict) else {})

    def _p321_action_done(self, result: dict[str, Any]) -> None:
        kind = str(result.get("kind", "") or "quarantine")
        status = str(result.get("status", "") or "")
        self._p321_write(self._p321_result_text(f"P3.2.1 {kind}", result))
        summary = result.get("summary") or {}
        if kind in ("quarantine", "undo", "restore", "release"):
            self._p321_load_entries()
        if kind == "quarantine":
            if status in ("completed", "partial") and result.get("run_id"):
                self._p321_last_run = result
            self._p321_plan = None
            self.p321_confirm_var.set(False)
            self._p321_load_candidates()
        elif kind == "undo":
            self._p321_last_run = None
        level = "ok" if status in ("completed", "planned") else "warn"
        self._set_status(
            f"P3.2.1 {kind}：{status} · 成功 {int(summary.get('succeeded', 0) or 0):,} / "
            f"请求 {int(summary.get('requested', 0) or 0):,}；"
            f"deleted={result.get('deleted_anything', False)}",
            level,
        )
        self._p321_update_actions()

    def _p321_result_text(self, heading: str, result: dict[str, Any]) -> str:
        summary = result.get("summary") or {}
        lines = [
            f"{heading}：{result.get('status', '')} / {result.get('code', '')}",
            str(result.get("message", "") or ""),
            (
                f"请求 {int(summary.get('requested', 0) or 0):,} · "
                f"成功 {int(summary.get('succeeded', 0) or 0):,} · "
                f"拒绝 {int(summary.get('rejected', 0) or 0):,} · "
                f"失败 {int(summary.get('failed', 0) or 0):,} · "
                f"需复核 {int(summary.get('needs_review', 0) or 0):,} · "
                f"跳过 {int(summary.get('skipped', 0) or 0):,} · "
                f"字节 {format_bytes(int(summary.get('bytes', 0) or 0))} · "
                f"批次 {int(summary.get('batches', 0) or 0):,}"
            ),
            f"deleted_anything = {result.get('deleted_anything', False)}",
        ]
        app_check = result.get("app_check") or {}
        if app_check:
            lines.append(
                f"应用检测：{app_check.get('state', '')} · "
                f"{', '.join(app_check.get('process_names') or []) or '—'}"
            )
        if result.get("run_id"):
            lines.append(f"run_id = {result.get('run_id')}（仅本次进程内可撤销）")
        for item in (result.get("item_errors") or [])[:30]:
            lines.append(
                f"  · record {item.get('record_id', '')} {item.get('code', '')}: "
                f"{item.get('message', '')}"
            )
        items = result.get("items") or []
        for item in items[:50]:
            path = item.get("path") or item.get("original_path") or item.get("entry_id") or ""
            detail = f"{item.get('status', '')}"
            if item.get("code"):
                detail += f" / {item.get('code')}"
            if item.get("entry_id"):
                detail += f" / entry {item.get('entry_id')}"
            lines.append(f"  - {detail}  {path}")
        if len(items) > 50:
            lines.append(f"… 其余 {len(items) - 50:,} 条未在界面展开。")
        return "\n".join(lines)

    def _p321_load_entries(self) -> None:
        try:
            result = self.service.p321_entries(limit=500)
        except Exception as exc:  # noqa: BLE001 - show no fake data
            self._p321_entry_rows.clear()
            for row in self.p321_entry_tree.get_children():
                self.p321_entry_tree.delete(row)
            self.p321_entries_label.configure(
                text=f"黄色隔离区读取失败：{type(exc).__name__}: {exc}", fg="#B42318"
            )
            return
        entries = list(result.get("entries") or [])
        for row in self.p321_entry_tree.get_children():
            self.p321_entry_tree.delete(row)
        self._p321_entry_rows.clear()
        for entry in entries:
            iid = self.p321_entry_tree.insert(
                "",
                "end",
                values=(
                    str(entry.get("status", "")),
                    format_bytes(int(entry.get("size", 0) or 0)),
                    release_time_text(entry),
                    str(entry.get("original_path", "") or ""),
                    str(entry.get("entry_id", "") or ""),
                ),
                tags=("tier_yellow",),
            )
            self._p321_entry_rows[iid] = entry
        self.p321_entries_label.configure(
            text=(
                f"黄色隔离条目 {int(result.get('total', 0)):,} 条"
                f"{'（界面仅显示前 500 条）' if result.get('truncated') else ''}。"
                "只有 quarantined、文件存在且满 72 小时才能释放；不会自动删除。"
            ),
            fg="#475467",
        )
        self._p321_entry_on_select()

    def _p321_entry_on_select(self) -> None:
        selection = self.p321_entry_tree.selection()
        ids = [
            str(self._p321_entry_rows[iid].get("entry_id", ""))
            for iid in selection
            if iid in self._p321_entry_rows
        ]
        can_restore = any(self._p321_entry_rows[iid].get("can_restore") for iid in selection if iid in self._p321_entry_rows)
        can_purge = bool(ids) and all(
            self._p321_entry_rows[iid].get("can_purge") for iid in selection if iid in self._p321_entry_rows
        )
        self.p321_restore_btn.configure(state="normal" if can_restore else "disabled")
        release_ok = can_purge and self.p321_release_var.get().strip() == "释放"
        self.p321_release_btn.configure(state="normal" if release_ok else "disabled")

    def _p321_selected_entry_ids(self) -> list[str]:
        ids: list[str] = []
        for iid in self.p321_entry_tree.selection():
            entry = self._p321_entry_rows.get(iid) or {}
            entry_id = str(entry.get("entry_id", "") or "")
            if entry_id and entry_id not in ids:
                ids.append(entry_id)
        return ids

    def _p321_restore_selected(self) -> None:
        ids = self._p321_selected_entry_ids()
        if not ids:
            self._set_status("没有选择黄色隔离条目。", "warn")
            return
        self._set_status(f"正在恢复 {len(ids)} 个黄色隔离条目…", "info")
        self._run_p321_async("restore", lambda: self.service.p321_restore(ids, apply=True))

    def _p321_release_selected(self) -> None:
        ids = self._p321_selected_entry_ids()
        if not ids:
            self._set_status("没有选择黄色隔离条目。", "warn")
            return
        if self.p321_release_var.get().strip() != "释放":
            self._set_status("永久释放需要输入“释放”确认。", "warn")
            return
        self._set_status(f"正在永久释放 {len(ids)} 个黄色隔离条目…", "info")
        self._run_p321_async(
            "release",
            lambda: self.service.p321_release(ids, confirm="释放", apply=True),
        )

    # ------------------------------------------------------------------
    # P3.2.2 npm 官方缓存命令
    # ------------------------------------------------------------------
    def _build_p322_tab(self) -> None:
        tk.Label(
            self.tab_p322,
            text="P3.2.2 npm 缓存：只调用官方命令，不直接删除文件",
            font=("Microsoft YaHei UI", 14, "bold"),
            anchor="w",
            fg="#0F172A",
        ).pack(fill="x")
        tk.Label(
            self.tab_p322,
            text=(
                "固定执行 node.exe + npm-cli.js 的 cache clean --force；不经过 shell，不接受路径或自定义参数。"
                "清理后，后续安装依赖可能需要联网重新下载。不会请求管理员权限。"
            ),
            anchor="w",
            justify="left",
            wraplength=1180,
            fg="#475467",
        ).pack(fill="x", pady=(3, 8))

        warn = tk.Label(
            self.tab_p322,
            text=(
                "注意：这是第三方命令执行面，不是隔离区。npm 会删除它自己的缓存，本工具无法回档 npm 缓存；"
                "结果中的 deleted_anything 仍为 False，因为本工具没有直接删除文件。"
            ),
            anchor="w",
            justify="left",
            wraplength=1180,
            bg="#FFFAEB",
            fg="#B54708",
            padx=10,
            pady=8,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        warn.pack(fill="x", pady=(0, 8))

        info = ttk.Frame(self.tab_p322)
        info.pack(fill="x", pady=(0, 6))
        self.p322_state_var = tk.StringVar(value="正在读取 npm 状态…")
        self.p322_node_var = tk.StringVar(value="node.exe：—")
        self.p322_npm_var = tk.StringVar(value="npm-cli.js：—")
        self.p322_cache_var = tk.StringVar(value="缓存目录（推断）：—")
        for var in (self.p322_state_var, self.p322_node_var, self.p322_npm_var, self.p322_cache_var):
            tk.Label(
                info,
                textvariable=var,
                anchor="w",
                justify="left",
                fg="#475467",
                font=("Microsoft YaHei UI", 9),
            ).pack(fill="x")

        actions = ttk.Frame(self.tab_p322)
        actions.pack(fill="x", pady=(4, 6))
        self.p322_refresh_btn = self._button(
            actions, "刷新状态", self._refresh_p322, bg="#475467", width=11
        )
        self.p322_refresh_btn.pack(side="left", padx=(0, 6))
        self.p322_preview_btn = self._button(
            actions, "预览命令", self._p322_preview, bg="#1D4ED8", width=11
        )
        self.p322_preview_btn.pack(side="left", padx=(0, 6))
        self.p322_run_btn = self._button(
            actions,
            "执行 npm 清理",
            self._p322_run,
            bg="#B42318",
            width=14,
            state="disabled",
        )
        self.p322_run_btn.pack(side="left", padx=(0, 10))
        self.p322_confirm_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            actions,
            text="我明白这会清空 npm 缓存，后续安装可能需要重新下载依赖",
            variable=self.p322_confirm_var,
            command=self._p322_sync_run_state,
            cursor="hand2",
            bg="#FFFFFF",
            activebackground="#FFFFFF",
            fg="#344054",
            anchor="w",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", fill="x", expand=True)

        output_frame, self.p322_output = self._make_text(self.tab_p322, height=14)
        output_frame.pack(fill="both", expand=True)
        self._set_text(
            self.p322_output,
            "尚未执行。\n"
            "预览只显示固定命令和推断的缓存目录；执行才会调用 npm。\n"
            "npm 官方命令失败时不会重试；超时为 300 秒。\n",
        )
        self._refresh_p322()

    def _refresh_p322(self) -> None:
        try:
            status = self._p322_service.status()
        except Exception as exc:  # noqa: BLE001 - status must not kill the UI
            self.p322_state_var.set(f"读取 npm 状态失败：{type(exc).__name__}: {exc}")
            self.p322_run_btn.configure(state="disabled")
            return
        self._p322_status = status
        available = bool(status.get("available"))
        elevated = bool(status.get("elevated"))
        if available and not elevated:
            state = "可用：npm 命令已找到，当前不是管理员进程。"
        elif elevated:
            state = "已禁用：当前进程已提升；P3.2.2 不允许在管理员进程中运行 npm。"
        else:
            state = "已禁用：未找到 node.exe 或 npm-cli.js；不会下载或猜测。"
        self.p322_state_var.set(state)
        self.p322_node_var.set(f"node.exe：{status.get('node_path') or '未找到'}")
        self.p322_npm_var.set(f"npm-cli.js：{status.get('npm_cli_path') or '未找到'}")
        self.p322_cache_var.set(
            f"缓存目录（推断）：{status.get('cache_path') or '未知'}  存在={bool(status.get('cache_exists'))}"
        )
        busy = bool(self._p322_thread and self._p322_thread.is_alive())
        self._p322_sync_run_state()
        self.p322_state_var.set(
            f"{self.p322_state_var.get()}；执行前必须勾选右侧确认"
        )
        self.p322_preview_btn.configure(state="disabled" if busy else "normal")

    def _p322_sync_run_state(self) -> None:
        status = self._p322_status or {}
        busy = bool(self._p322_thread and self._p322_thread.is_alive())
        ready = bool(status.get("available")) and not bool(status.get("elevated"))
        confirmed = bool(self.p322_confirm_var.get())
        self.p322_run_btn.configure(
            state="normal" if ready and confirmed and not busy else "disabled"
        )

    def _p322_render(self, result: dict[str, Any]) -> None:
        lines = [
            f"状态：{result.get('status')}  代码：{result.get('code')}",
            f"说明：{result.get('message')}",
        ]
        argv = result.get("argv") or []
        lines.append("命令：" + (" ".join(str(part) for part in argv) if argv else "（未解析到命令）"))
        lines.append(f"缓存目录（推断）：{result.get('cache_path') or '未知'}")
        if result.get("exit_code") is not None:
            lines.append(
                f"退出码：{result.get('exit_code')}  用时：{result.get('duration_ms')} ms"
            )
        if result.get("stdout_tail"):
            lines.append("")
            lines.append("stdout（末尾）：")
            lines.append(str(result["stdout_tail"]))
        if result.get("stderr_tail"):
            lines.append("")
            lines.append("stderr（末尾）：")
            lines.append(str(result["stderr_tail"]))
        lines.append("")
        lines.append("deleted_anything=False；npm 内部可能删除它自己的缓存，不计入本工具文件删除。")
        self._set_text(self.p322_output, "\n".join(lines))

    def _p322_preview(self) -> None:
        try:
            result = self._p322_service.plan()
        except Exception as exc:  # noqa: BLE001
            self._set_text(self.p322_output, f"预览失败：{type(exc).__name__}: {exc}")
            return
        self._p322_render(result)
        if result.get("status") == "planned":
            self._set_status("npm 预览完成：尚未执行任何命令。", "info")
        else:
            self._set_status(
                f"npm 预览被拒绝：{result.get('code')} {result.get('message')}", "warn"
            )

    def _p322_run(self) -> None:
        if self._p322_thread is not None and self._p322_thread.is_alive():
            self._set_status("npm 命令正在运行；不会并发执行。", "warn")
            return
        if not bool(self.p322_confirm_var.get()):
            self._set_status("请先勾选“我明白这会清空 npm 缓存”。", "warn")
            return
        status = self._p322_status or self._p322_service.status()
        if not status.get("available"):
            self._set_status("未找到 node.exe 或 npm-cli.js；不能执行。", "warn")
            return
        if status.get("elevated"):
            self._set_status("当前进程已提升；P3.2.2 不允许在管理员进程中执行。", "warn")
            return
        result_queue: queue.Queue = queue.Queue()
        self._p322_queue = result_queue
        self.p322_run_btn.configure(state="disabled")
        self.p322_preview_btn.configure(state="disabled")
        self._set_status("正在执行 npm cache clean --force；不会重试。", "info")

        def worker() -> None:
            try:
                result = self._p322_service.clean(apply=True, confirmed=True)
            except Exception as exc:  # noqa: BLE001 - report, never retry
                result = {
                    "status": "failed",
                    "code": "INTERNAL_ERROR",
                    "message": f"{type(exc).__name__}: {exc}",
                    "deleted_anything": False,
                }
            result_queue.put(result)

        self._p322_thread = threading.Thread(target=worker, name="p322-npm", daemon=True)
        self._p322_thread.start()

    def _poll_p322(self) -> None:
        thread = self._p322_thread
        if thread is None or thread.is_alive():
            return
        self._p322_thread = None
        result: dict[str, Any] = {}
        if self._p322_queue is not None:
            try:
                result = self._p322_queue.get_nowait()
            except queue.Empty:
                result = {}
        self._p322_queue = None
        if not result:
            self._set_status("npm 命令结束，但没有返回结果；请刷新状态。", "error")
            self._refresh_p322()
            return
        self._p322_render(result)
        status = result.get("status")
        if status == "completed":
            self._set_status("npm cache clean 已完成；不会重试。", "ok")
        else:
            self._set_status(
                f"npm 命令未成功：{result.get('code')} {result.get('message')}", "error"
            )
        self.p322_confirm_var.set(False)
        self._refresh_p322()

    # P3.2.2 pip 官方缓存命令
    # ------------------------------------------------------------------
    def _build_p322_pip_tab(self) -> None:
        tk.Label(
            self.tab_p322_pip,
            text="P3.2.2 pip 缓存：只调用官方命令，不直接删除文件",
            font=("Microsoft YaHei UI", 14, "bold"),
            anchor="w",
            fg="#0F172A",
        ).pack(fill="x")
        tk.Label(
            self.tab_p322_pip,
            text=(
                "固定执行 py.exe -3 -m pip … 或 python.exe -m pip … 的 cache purge；不经过 shell，"
                "不接受路径或自定义参数。清理后，后续安装依赖可能需要联网重新下载。不会请求管理员权限。"
            ),
            anchor="w",
            justify="left",
            wraplength=1180,
            fg="#475467",
        ).pack(fill="x", pady=(3, 8))

        tk.Label(
            self.tab_p322_pip,
            text=(
                "注意：这是第三方命令执行面，不是隔离区。pip 会删除它自己的缓存，本工具无法回档 pip 缓存；"
                "结果中的 deleted_anything 仍为 False，因为本工具没有直接删除文件。"
            ),
            anchor="w",
            justify="left",
            wraplength=1180,
            bg="#FFFAEB",
            fg="#B54708",
            padx=10,
            pady=8,
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(fill="x", pady=(0, 8))

        info = ttk.Frame(self.tab_p322_pip)
        info.pack(fill="x", pady=(0, 6))
        self.p322_pip_state_var = tk.StringVar(value="正在读取 pip 状态…")
        self.p322_pip_interp_var = tk.StringVar(value="解释器：—")
        self.p322_pip_version_var = tk.StringVar(value="pip 版本：—")
        self.p322_pip_cache_var = tk.StringVar(value="缓存目录（pip 自报）：—")
        for var in (
            self.p322_pip_state_var,
            self.p322_pip_interp_var,
            self.p322_pip_version_var,
            self.p322_pip_cache_var,
        ):
            tk.Label(
                info,
                textvariable=var,
                anchor="w",
                justify="left",
                fg="#475467",
                font=("Microsoft YaHei UI", 9),
            ).pack(fill="x")

        actions = ttk.Frame(self.tab_p322_pip)
        actions.pack(fill="x", pady=(4, 6))
        self.p322_pip_refresh_btn = self._button(
            actions, "刷新状态", self._refresh_p322_pip, bg="#475467", width=11
        )
        self.p322_pip_refresh_btn.pack(side="left", padx=(0, 6))
        self.p322_pip_preview_btn = self._button(
            actions, "预览命令", self._p322_pip_preview, bg="#1D4ED8", width=11
        )
        self.p322_pip_preview_btn.pack(side="left", padx=(0, 6))
        self.p322_pip_run_btn = self._button(
            actions,
            "执行 pip 清理",
            self._p322_pip_run,
            bg="#B42318",
            width=14,
            state="disabled",
        )
        self.p322_pip_run_btn.pack(side="left", padx=(0, 10))
        self.p322_pip_confirm_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            actions,
            text="我明白这会清空 pip 缓存，后续安装可能需要重新下载依赖",
            variable=self.p322_pip_confirm_var,
            command=self._p322_pip_sync_run_state,
            cursor="hand2",
            bg="#FFFFFF",
            activebackground="#FFFFFF",
            fg="#344054",
            anchor="w",
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left", fill="x", expand=True)

        output_frame, self.p322_pip_output = self._make_text(self.tab_p322_pip, height=12)
        output_frame.pack(fill="both", expand=True)
        self._set_text(
            self.p322_pip_output,
            "尚未执行。\n"
            "预览只显示固定命令和 pip 自报的缓存目录；执行才会调用 pip。\n"
            "pip 官方命令失败时不会重试；超时为 300 秒。\n",
        )
        if getattr(self, "_defer_probes", False):
            self.p322_pip_state_var.set("正在后台探测 pip 状态…")
            self.p322_pip_interp_var.set("解释器：探测中…")
            self.p322_pip_version_var.set("pip 版本：探测中…")
            self.p322_pip_cache_var.set("缓存目录（pip 自报）：探测中…")
            self.p322_pip_run_btn.configure(state="disabled")
        else:
            self._refresh_p322_pip()

    def _apply_p322_pip_status(self, status: dict[str, Any]) -> None:
        self._p322_pip_status = status
        available = bool(status.get("available"))
        elevated = bool(status.get("elevated"))
        if available and not elevated:
            state = "可用：pip 命令已找到，当前不是管理员进程。"
        elif elevated:
            state = "已禁用：当前进程已提升；P3.2.2 不允许在管理员进程中运行 pip。"
        else:
            reasons = status.get("reasons") or []
            detail = str(reasons[0].get("message")) if reasons else "未找到可用的 pip。"
            state = f"已禁用：{detail}"
        self.p322_pip_state_var.set(f"{state}；执行前必须勾选右侧确认")
        self.p322_pip_interp_var.set(
            f"解释器：{status.get('interpreter_path') or '未找到'}"
            f"  ({status.get('launcher_kind') or '—'})"
        )
        self.p322_pip_version_var.set(f"pip 版本：{status.get('pip_version') or '未知'}")
        self.p322_pip_cache_var.set(
            f"缓存目录（pip 自报）：{status.get('cache_path') or '未知'}"
            f"  存在={bool(status.get('cache_exists'))}"
        )
        busy = bool(self._p322_pip_thread and self._p322_pip_thread.is_alive())
        self._p322_pip_sync_run_state()
        self.p322_pip_preview_btn.configure(state="disabled" if busy else "normal")

    def _refresh_p322_pip(self) -> None:
        try:
            status = self._p322_pip_service.status()
        except Exception as exc:  # noqa: BLE001 - status must not kill the UI
            self.p322_pip_state_var.set(f"读取 pip 状态失败：{type(exc).__name__}: {exc}")
            self.p322_pip_run_btn.configure(state="disabled")
            return
        CleanToolApp._apply_p322_pip_status(self, status)

    def _p322_pip_sync_run_state(self) -> None:
        status = self._p322_pip_status or {}
        busy = bool(self._p322_pip_thread and self._p322_pip_thread.is_alive())
        ready = bool(status.get("available")) and not bool(status.get("elevated"))
        confirmed = bool(self.p322_pip_confirm_var.get())
        self.p322_pip_run_btn.configure(
            state="normal" if ready and confirmed and not busy else "disabled"
        )

    def _p322_pip_render(self, result: dict[str, Any]) -> None:
        lines = [
            f"状态：{result.get('status')}  代码：{result.get('code')}",
            f"说明：{result.get('message')}",
        ]
        argv = result.get("argv") or []
        lines.append("命令：" + (" ".join(str(part) for part in argv) if argv else "（未解析到命令）"))
        lines.append(f"解释器：{result.get('interpreter_path') or '未找到'}"
                     f"  ({result.get('launcher_kind') or '—'})")
        lines.append(f"pip 版本：{result.get('pip_version') or '未知'}")
        lines.append(f"缓存目录（pip 自报）：{result.get('cache_path') or '未知'}")
        if result.get("exit_code") is not None:
            lines.append(
                f"退出码：{result.get('exit_code')}  用时：{result.get('duration_ms')} ms"
            )
        if result.get("stdout_tail"):
            lines.append("")
            lines.append("stdout（末尾）：")
            lines.append(str(result["stdout_tail"]))
        if result.get("stderr_tail"):
            lines.append("")
            lines.append("stderr（末尾）：")
            lines.append(str(result["stderr_tail"]))
        lines.append("")
        lines.append("deleted_anything=False；pip 内部可能删除它自己的缓存，不计入本工具文件删除。")
        self._set_text(self.p322_pip_output, "\n".join(lines))

    def _p322_pip_preview(self) -> None:
        try:
            result = self._p322_pip_service.plan()
        except Exception as exc:  # noqa: BLE001
            self._set_text(self.p322_pip_output, f"预览失败：{type(exc).__name__}: {exc}")
            return
        self._p322_pip_render(result)
        if result.get("status") == "planned":
            self._set_status("pip 预览完成：尚未执行任何命令。", "info")
        else:
            self._set_status(
                f"pip 预览被拒绝：{result.get('code')} {result.get('message')}", "warn"
            )

    def _p322_pip_run(self) -> None:
        if self._p322_pip_thread is not None and self._p322_pip_thread.is_alive():
            self._set_status("pip 命令正在运行；不会并发执行。", "warn")
            return
        if not bool(self.p322_pip_confirm_var.get()):
            self._set_status("请先勾选“我明白这会清空 pip 缓存”。", "warn")
            return
        status = self._p322_pip_status or self._p322_pip_service.status()
        if not status.get("available"):
            reasons = status.get("reasons") or []
            detail = str(reasons[0].get("message")) if reasons else "pip 不可用。"
            self._set_status(f"不能执行：{detail}", "warn")
            return
        if status.get("elevated"):
            self._set_status("当前进程已提升；P3.2.2 不允许在管理员进程中执行。", "warn")
            return
        result_queue: queue.Queue = queue.Queue()
        self._p322_pip_queue = result_queue
        self.p322_pip_run_btn.configure(state="disabled")
        self.p322_pip_preview_btn.configure(state="disabled")
        self._set_status("正在执行 pip cache purge；不会重试。", "info")

        def worker() -> None:
            try:
                result = self._p322_pip_service.clean(apply=True, confirmed=True)
            except Exception as exc:  # noqa: BLE001 - report, never retry
                result = {
                    "status": "failed",
                    "code": "INTERNAL_ERROR",
                    "message": f"{type(exc).__name__}: {exc}",
                    "deleted_anything": False,
                }
            result_queue.put(result)

        self._p322_pip_thread = threading.Thread(target=worker, name="p322-pip", daemon=True)
        self._p322_pip_thread.start()

    def _poll_p322_pip(self) -> None:
        thread = self._p322_pip_thread
        if thread is None or thread.is_alive():
            return
        self._p322_pip_thread = None
        result: dict[str, Any] = {}
        if self._p322_pip_queue is not None:
            try:
                result = self._p322_pip_queue.get_nowait()
            except queue.Empty:
                result = {}
        self._p322_pip_queue = None
        if not result:
            self._set_status("pip 命令结束，但没有返回结果；请刷新状态。", "error")
            self._refresh_p322_pip()
            return
        self._p322_pip_render(result)
        status = result.get("status")
        if status == "completed":
            self._set_status("pip cache purge 已完成；不会重试。", "ok")
        else:
            self._set_status(
                f"pip 命令未成功：{result.get('code')} {result.get('message')}", "error"
            )
        self.p322_pip_confirm_var.set(False)
        self._refresh_p322_pip()

    def _sync_quarantine_policy(self) -> None:
        try:
            data = self.service.quarantine_settings()
        except Exception:  # noqa: BLE001 - settings display must not crash the UI
            return
        retention = int(data.get("retention_days", 3))
        values = [str(item) for item in data.get("retention_choices") or (3, 7, 14, 30)]
        if str(retention) not in values:
            values.insert(0, str(retention))
        self.q_retention_combo.configure(values=tuple(values))
        self.q_retention_var.set(str(retention))
        quota = data.get("quota_bytes")
        labels = {0: "不限制", 512 * 1024**2: "512 MB", 1024**3: "1 GB",
                  2 * 1024**3: "2 GB", 5 * 1024**3: "5 GB", 10 * 1024**3: "10 GB"}
        text = labels.get(int(quota or 0))
        if text is None:
            text = f"{int(quota or 0) / 1024**3:.2f} GB".rstrip("0").rstrip(".")
            choices = list(self.q_quota_combo.cget("values"))
            if text not in choices:
                self.q_quota_combo.configure(values=tuple(choices + [text]))
        self.q_quota_var.set(text)
        self.q_encrypt_var.set(bool(data.get("encrypt_quarantine")))
        used = int(data.get("used_bytes", 0) or 0)
        if data.get("unlimited") or not quota:
            cap = "不限制"
        else:
            cap = f"{int(quota) / 1024**3:.2f} GB"
        enc = "开" if data.get("encrypt_quarantine") else "关"
        probe = data.get("encryption_probe") or {}
        enc_note = "" if probe.get("available", True) else "（本卷不可用）"
        self.q_policy_label.configure(
            text=(
                f"当前：保留 {retention} 天 · 上限 {cap} · 已用 {format_bytes(used)}"
                f" · EFS 加密 {enc}{enc_note}"
            )
        )

    def _apply_quarantine_settings(self) -> None:
        labels = {"不限制": 0, "512 MB": 512 * 1024**2, "1 GB": 1024**3,
                  "2 GB": 2 * 1024**3, "5 GB": 5 * 1024**3, "10 GB": 10 * 1024**3}
        quota_text = self.q_quota_var.get()
        if quota_text in labels:
            quota = labels[quota_text]
        else:
            try:
                quota = int(float(quota_text.replace("GB", "").strip()) * 1024**3)
            except ValueError:
                self._set_status("暂存上限格式无法识别。", "error")
                return
        try:
            data = self.service.update_quarantine_settings(
                retention_days=int(self.q_retention_var.get()),
                quota_bytes=quota,
                encrypt_quarantine=bool(self.q_encrypt_var.get()),
            )
        except ValueError as exc:
            self._set_status(f"设置未应用：{exc}", "error")
            return
        self._sync_quarantine_policy()
        probe = data.get("encryption_probe") or {}
        if data.get("encrypt_quarantine") and not probe.get("available", True):
            self._set_status(
                f"EFS 在此卷不可用：{probe.get('reason', '未知原因')}；"
                "隔离仍会成功，但副本不会加密，且条目会标记为 needs_review。",
                "warn",
            )
            self._refresh_dashboard(force=True)
            return
        self._set_status(
            f"隔离策略已应用：保留 {data['retention_days']} 天，上限 "
            f"{'不限制' if data.get('unlimited') else format_bytes(int(data.get('quota_bytes') or 0))}，"
            f"EFS 加密 {'开' if data.get('encrypt_quarantine') else '关'}；到期不会自动删除。",
            "ok",
        )
        self._refresh_dashboard(force=True)

    def _build_dashboard_tab(self) -> None:
        tk.Label(
            self.tab_dashboard,
            text="隔离与回档（P2）",
            fg="#0F172A",
            font=("Microsoft YaHei UI", 13, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            self.tab_dashboard,
            text=(
                "四个数字分开显示：可清理候选 / 已隔离未释放 / 隔离区实际占用 / 已真正释放。"
                "3 天是回档保障窗口；到期不会自动删除，仍占磁盘，直到你显式永久释放。"
            ),
            fg="#475467",
            anchor="w",
            justify="left",
            wraplength=1180,
        ).pack(fill="x", pady=(2, 8))

        policy = tk.Frame(
            self.tab_dashboard,
            bg="#F8FAFC",
            highlightbackground="#E4E7EC",
            highlightthickness=1,
            bd=0,
        )
        policy.pack(fill="x", pady=(0, 8))
        tk.Label(
            policy,
            text="隔离策略",
            bg="#F8FAFC",
            fg="#0F172A",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left", padx=(12, 10), pady=8)
        tk.Label(policy, text="保留天数", bg="#F8FAFC", fg="#475467").pack(side="left")
        self.q_retention_var = tk.StringVar(value="3")
        self.q_retention_combo = ttk.Combobox(
            policy,
            textvariable=self.q_retention_var,
            values=("3", "7", "14", "30"),
            width=5,
            state="readonly",
        )
        self.q_retention_combo.pack(side="left", padx=(4, 14), pady=8)
        tk.Label(policy, text="暂存上限", bg="#F8FAFC", fg="#475467").pack(side="left")
        self.q_quota_var = tk.StringVar(value="5 GB")
        self.q_quota_combo = ttk.Combobox(
            policy,
            textvariable=self.q_quota_var,
            values=("不限制", "512 MB", "1 GB", "2 GB", "5 GB", "10 GB"),
            width=9,
            state="readonly",
        )
        self.q_quota_combo.pack(side="left", padx=(4, 10), pady=8)
        self.q_encrypt_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            policy,
            text="EFS 加密",
            variable=self.q_encrypt_var,
            bg="#F8FAFC",
            fg="#475467",
            activebackground="#F8FAFC",
        ).pack(side="left", padx=(0, 10), pady=8)
        self.q_policy_apply = ttk.Button(
            policy, text="应用", command=self._apply_quarantine_settings
        )
        self.q_policy_apply.pack(side="left", padx=(0, 12), pady=8)
        self.q_policy_label = tk.Label(
            policy, text="", bg="#F8FAFC", fg="#475467", anchor="w"
        )
        self.q_policy_label.pack(side="left", fill="x", expand=True, padx=(0, 12))

        cards = tk.Frame(self.tab_dashboard, bg="#FFFFFF")
        cards.pack(fill="x")
        specs = (
            ("candidate", "可清理候选", "#067647", "#ECFDF3", "当前绿色扫描范围"),
            ("quarantined", "已隔离未释放", "#1D4ED8", "#EFF6FF", "quarantined 逻辑大小"),
            ("on_disk", "隔离区实际占用", "#B54708", "#FFFAEB", "按磁盘实际大小统计"),
            ("released", "已真正释放", "#067647", "#ECFDF3", "仅 purge 成功后的字节"),
        )
        self.dash_values: dict[str, tuple[tk.Label, tk.Label]] = {}
        for index, (key, title, color, bg, hint) in enumerate(specs):
            card = tk.Frame(
                cards,
                bg="#FFFFFF",
                highlightbackground=color,
                highlightthickness=1,
                bd=0,
            )
            card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 10, 0))
            cards.columnconfigure(index, weight=1, uniform="dash_cards")
            tk.Frame(card, bg=color, height=4).pack(fill="x")
            body = tk.Frame(card, bg=bg)
            body.pack(fill="both", expand=True)
            tk.Label(
                body,
                text=title,
                bg=bg,
                fg=color,
                anchor="w",
                font=("Microsoft YaHei UI", 10, "bold"),
            ).pack(anchor="w", padx=14, pady=(10, 0))
            value = tk.Label(
                body,
                text="—",
                bg=bg,
                fg="#101828",
                anchor="w",
                font=("Microsoft YaHei UI", 21, "bold"),
            )
            value.pack(anchor="w", padx=14)
            sub = tk.Label(
                body,
                text=hint,
                bg=bg,
                fg="#475467",
                anchor="w",
                font=("Microsoft YaHei UI", 8),
            )
            sub.pack(anchor="w", padx=14, pady=(2, 10))
            self.dash_values[key] = (value, sub)

        self.dash_status = tk.Label(
            self.tab_dashboard,
            text="正在读取隔离区摘要…",
            fg="#475467",
            anchor="w",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.dash_status.pack(fill="x", pady=(12, 2))
        self.dash_counts = tk.Label(
            self.tab_dashboard,
            text="",
            fg="#475467",
            anchor="w",
            justify="left",
            wraplength=1180,
        )
        self.dash_counts.pack(fill="x", pady=(0, 6))

        bar = ttk.Frame(self.tab_dashboard)
        bar.pack(fill="x", pady=(0, 4))
        self._button(
            bar,
            "刷新摘要",
            lambda: self._refresh_dashboard(force=True),
            bg="#334155",
            width=10,
        ).pack(side="left")
        self._button(
            bar, "恢复所选（回档）", self._restore_selected_entries, bg="#1D4ED8", width=15
        ).pack(side="left", padx=(8, 0))
        self.dash_undo_btn = self._button(
            bar, "撤销本次隔离", self._undo_p2_run, bg="#1D4ED8", width=13
        )
        self.dash_undo_btn.configure(state="disabled")
        self.dash_undo_btn.pack(side="left", padx=(8, 0))
        tk.Label(
            bar,
            text="恢复不覆盖原路径同名文件；释放后不可回档。",
            fg="#475467",
        ).pack(side="left", padx=12)

        release_bar = ttk.Frame(self.tab_dashboard)
        release_bar.pack(fill="x", pady=(0, 6))
        tk.Label(
            release_bar,
            text="永久释放所选（仅已满 72h 且可释放）：输入“释放”确认",
            fg="#B42318",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        self.release_confirm_var = tk.StringVar(value="")
        tk.Entry(release_bar, textvariable=self.release_confirm_var, width=10).pack(
            side="left", padx=6
        )
        self._button(
            release_bar, "永久释放", self._release_selected_entries, bg="#B42318", width=10
        ).pack(side="left")
        self.release_hint = tk.Label(
            self.tab_dashboard,
            text="",
            fg="#475467",
            anchor="w",
            justify="left",
            wraplength=1180,
        )
        self.release_hint.pack(fill="x", pady=(0, 6))

        frame, self.dash_tree = self._make_tree(
            self.tab_dashboard,
            ("status", "size", "release", "created", "path", "entry"),
            ("状态", "大小", "可释放时间（本地）", "创建时间", "原路径", "entry_id"),
            (150, 90, 260, 150, 525, 250),
            stretch_column="path",
            selectmode="extended",
        )
        frame.pack(fill="both", expand=True)
        for state in QUARANTINE_STATUSES:
            self.dash_tree.tag_configure(
                f"q_{state}", foreground=QUARANTINE_STATUS_COLORS.get(state, "#475467")
            )
        self.dash_footer = tk.Label(
            self.tab_dashboard,
            text="所有隔离记录 deletable=false；释放只经 purge.py 逐条校验。",
            fg="#475467",
            anchor="w",
        )
        self.dash_footer.pack(fill="x", pady=(6, 0))

    # ------------------------------------------------------------------
    # P3 official maintenance (DISM)
    # ------------------------------------------------------------------
    def _build_official_tab(self) -> None:
        tk.Label(
            self.tab_official,
            text="官方维护（P3.1）",
            fg="#0F172A",
            font=("Microsoft YaHei UI", 14, "bold"),
            anchor="w",
        ).pack(fill="x")
        warning = tk.Frame(
            self.tab_official,
            bg="#FEF3F2",
            highlightbackground="#B42318",
            highlightthickness=1,
            bd=0,
        )
        warning.pack(fill="x", pady=(6, 8))
        tk.Label(
            warning,
            text="不可回档 · 可能需要重启 · 通常几分钟，最长可到 30 分钟 · 运行中不能取消",
            bg="#FEF3F2",
            fg="#B42318",
            anchor="w",
            font=("Microsoft YaHei UI", 11, "bold"),
        ).pack(anchor="w", padx=14, pady=(9, 2))
        tk.Label(
            warning,
            text=(
                "这里只调用 Microsoft 签名的 dism.exe 执行固定的 StartComponentCleanup，"
                "不会删除你的文档、图片、聊天记录或普通缓存；结果不进入四个隔离数字。"
                "如果你不明白这条命令的作用，请不要运行。"
            ),
            bg="#FEF3F2",
            fg="#7A271A",
            anchor="w",
            justify="left",
            wraplength=1140,
        ).pack(anchor="w", padx=14, pady=(0, 9))

        box = ttk.LabelFrame(self.tab_official, text="固定操作（没有路径、通配符或自定义命令）", padding=10)
        box.pack(fill="x")
        self.p3_command_label = tk.Label(
            box, text="正在读取 DISM 路径…", fg="#101828", anchor="w", justify="left",
            wraplength=1120, font=("Consolas", 9),
        )
        self.p3_command_label.pack(fill="x", pady=(0, 4))
        self.p3_env_label = tk.Label(
            box, text="", fg="#475467", anchor="w", justify="left", wraplength=1120
        )
        self.p3_env_label.pack(fill="x", pady=(0, 2))
        self.p3_free_label = tk.Label(
            box, text="", fg="#475467", anchor="w", justify="left", wraplength=1120
        )
        self.p3_free_label.pack(fill="x", pady=(0, 2))
        self.p3_state_label = tk.Label(
            box, text="状态：尚未运行", fg="#101828", anchor="w", justify="left",
            wraplength=1120, font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.p3_state_label.pack(fill="x", pady=(6, 2))

        actions = ttk.Frame(self.tab_official)
        actions.pack(fill="x", pady=(8, 6))
        self.p3_confirm_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            actions,
            text="我明白此操作不可回档，且可能需要重启",
            variable=self.p3_confirm_var,
            command=self._p3_confirm_changed,
        ).pack(side="left", padx=(0, 12))
        self.p3_run_button = self._button(
            actions,
            "以管理员身份运行 DISM",
            self._p3_run,
            bg="#B42318",
            width=20,
        )
        self.p3_run_button.configure(state="disabled")
        self.p3_run_button.pack(side="left", padx=(0, 8))
        self._button(actions, "刷新状态", lambda: self._refresh_p3(force=True), bg="#334155", width=10).pack(
            side="left"
        )

        frame, self.p3_text = self._make_text(self.tab_official, height=15)
        frame.pack(fill="both", expand=True, pady=(4, 0))
        self._set_text(
            self.p3_text,
            "尚未运行官方维护。\n\n"
            "执行前会先弹出 Windows UAC；取消 UAC 不会启动 DISM，也不会改动任何文件。\n"
            "运行中关闭本窗口不会停止已提升的 DISM；程序会阻止关闭，直到它结束。\n"
            "结束只显示退出码、是否需要重启和 C: 可用空间变化；不会把系统级维护算成四个隔离数字。",
        )
        self._p3_preview: Optional[dict[str, Any]] = None
        self._p3_signature: Optional[tuple[Any, ...]] = None
        self._p3_last_reported_state = ""
        self._refresh_p3(force=True)
        try:
            self._p3_last_reported_state = str(self.service.p3_status().get("state") or "")
        except Exception:  # noqa: BLE001 - startup must not fail because of P3
            self._p3_last_reported_state = ""

    def _p3_confirm_changed(self) -> None:
        self._p3_update_button()

    def _refresh_p3(self, *, force: bool = False) -> None:
        try:
            preview = self.service.p3_preview()
            status = self.service.p3_status()
        except Exception as exc:  # noqa: BLE001 - the tab must not crash the UI
            self.p3_env_label.configure(text=f"读取 P3 状态失败：{type(exc).__name__}: {exc}", fg="#B42318")
            return
        self._p3_preview = preview
        op = preview.get("operation") or {}
        env = preview.get("environment") or {}
        free = preview.get("free_bytes")
        self.p3_command_label.configure(
            text=f"{env.get('dism_path', '')} {op.get('arguments', '')}".strip()
        )
        if env.get("can_run"):
            self.p3_env_label.configure(
                text=(
                    "环境检查：通过。主程序保持普通权限；UAC 中提升的只是 Microsoft 签名的 dism.exe。"
                    f" 预计 {op.get('estimated_minutes', '1–30')} 分钟。"
                ),
                fg="#067647",
            )
        else:
            reasons = "；".join(str(r.get("message", "")) for r in env.get("reasons") or [])
            self.p3_env_label.configure(text=f"环境检查：不通过。{reasons}", fg="#B42318")
        self.p3_free_label.configure(
            text=f"C: 可用空间（操作前观测）：{format_bytes(free) if isinstance(free, int) else '未知'}"
        )
        self._render_p3_status(status, force=force)
        self._p3_update_button(status)

    def _p3_update_button(self, status: Optional[dict[str, Any]] = None) -> None:
        if status is None:
            try:
                status = self.service.p3_status()
            except Exception:  # noqa: BLE001
                status = {}
        preview = self._p3_preview or {}
        env = preview.get("environment") or {}
        running = bool(status.get("running"))
        allowed = bool(env.get("can_run")) and not running and bool(self.p3_confirm_var.get())
        try:
            self.p3_run_button.configure(state="normal" if allowed else "disabled")
        except tk.TclError:
            pass

    def _render_p3_status(self, status: dict[str, Any], *, force: bool = False) -> None:
        state = str(status.get("state") or "idle")
        last = status.get("last") or {}
        run_id = str(last.get("run_id") or "")
        signature = (
            state,
            run_id,
            last.get("message"),
            last.get("free_delta"),
            bool(status.get("running")),
        )
        if not force and signature == self._p3_signature:
            return
        self._p3_signature = signature
        labels = {
            "idle": "尚未运行",
            "starting": "正在请求 UAC",
            "running": "DISM 正在运行",
            "completed": "已完成",
            "failed": "失败",
            "cancelled": "已取消（未启动）",
            "unknown": "结果未知，需要人工复核",
        }
        color = "#B42318" if state in ("failed", "unknown") else ("#B54708" if state == "running" else "#101828")
        self.p3_state_label.configure(text=f"状态：{labels.get(state, state)}", fg=color)
        if state == "running":
            body = (
                "DISM 正在运行；请不要关闭窗口、关机或强制结束进程。\n"
                "本程序不提供取消按钮：非提升进程无权安全终止已提升的 DISM。\n"
                "关闭窗口会被阻止，直到 DISM 结束。"
            )
            self._set_text(self.p3_text, body)
            return
        if state == "idle":
            self._set_text(
                self.p3_text,
                "尚未运行官方维护。\n\n"
                "执行前会先弹出 Windows UAC；取消 UAC 不会启动 DISM，也不会改动任何文件。\n"
                "运行中关闭本窗口不会停止已提升的 DISM；程序会阻止关闭，直到它结束。\n"
                "结束只显示退出码、是否需要重启和 C: 可用空间变化；不会把系统级维护算成四个隔离数字。",
            )
            return
        lines = [
            f"run_id：{run_id or '（未知）'}",
            f"状态：{state}",
            f"退出码：{last.get('exit_code') if last.get('exit_code') is not None else '未知/未启动'}",
            f"需要重启：{'是' if last.get('reboot_required') else '否'}",
        ]
        for key, title in (("free_before", "操作前可用"), ("free_after", "操作后可用")):
            value = last.get(key)
            lines.append(f"{title}：{format_bytes(value) if isinstance(value, int) else '未知'}")
        if isinstance(last.get("free_delta"), int):
            lines.append(f"可用空间变化：{int(last['free_delta']):+d} 字节（观测值，不是清理量）")
        if last.get("message"):
            lines.append(f"说明：{last['message']}")
        lines.append(f"状态/日志：{last.get('log_path') or status.get('log_path', '')}")
        lines.append("deleted_anything=False；官方维护结果不进入四个隔离数字。")
        self._set_text(self.p3_text, "\n".join(lines))

    def _p3_run(self) -> None:
        if not self.p3_confirm_var.get():
            self._set_status("请先勾选“我明白此操作不可回档，且可能需要重启”。", "warn")
            return
        self.p3_run_button.configure(state="disabled")
        try:
            result = self.service.p3_start(P3_OPERATION_ID, confirmed=True)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"启动失败：{type(exc).__name__}: {exc}", "error")
            self._refresh_p3(force=True)
            return
        if result.get("status") == "started":
            self._set_status("已请求 UAC；请在 Windows 提示中确认。DISM 运行中不要关闭窗口。", "warn")
        else:
            self._set_status(
                f"未启动：{result.get('code', '')} {result.get('message', '')}",
                "error",
            )
        self._refresh_p3(force=True)

    def _refresh_p3_runtime(self) -> None:
        try:
            status = self.service.p3_status()
        except Exception:  # noqa: BLE001 - poll must not crash
            return
        state = str(status.get("state") or "")
        changed = bool(self._p3_last_reported_state) and state != self._p3_last_reported_state
        self._render_p3_status(status)
        self._p3_update_button(status)
        if changed:
            text, level = p3_status_bar_text(state)
            if text:
                self._set_status(text, level)
        self._p3_last_reported_state = state

    # ------------------------------------------------------------------
    # P3.2.3 Delivery Optimization (official cmdlet)
    # ------------------------------------------------------------------
    def _build_p323_tab(self) -> None:
        tk.Label(
            self.tab_p323,
            text="Delivery Optimization 缓存清理（P3.2.3）",
            fg="#0F172A",
            font=("Microsoft YaHei UI", 14, "bold"),
            anchor="w",
        ).pack(fill="x")
        warning = tk.Frame(
            self.tab_p323,
            bg="#FEF3F2",
            highlightbackground="#B42318",
            highlightthickness=1,
            bd=0,
        )
        warning.pack(fill="x", pady=(6, 8))
        tk.Label(
            warning,
            text="不可回档 · 不能取消 · 只删除未固定的 DO 缓存 · 固定文件保留",
            bg="#FEF3F2",
            fg="#B42318",
            anchor="w",
            font=("Microsoft YaHei UI", 11, "bold"),
        ).pack(anchor="w", padx=14, pady=(9, 2))
        tk.Label(
            warning,
            text=(
                "这里只调用 Microsoft 签名的 powershell.exe 执行固定的 "
                "Delete-DeliveryOptimizationCache，不删除你的文档、图片、聊天记录或普通缓存；"
                "pinned 文件不会被删除；Windows 可能在需要时重新下载；结果不进入四个隔离数字。"
            ),
            bg="#FEF3F2",
            fg="#7A271A",
            anchor="w",
            justify="left",
            wraplength=1140,
        ).pack(anchor="w", padx=14, pady=(0, 9))

        box = ttk.LabelFrame(self.tab_p323, text="固定操作（没有路径、FileId、通配符或自定义命令）", padding=10)
        box.pack(fill="x")
        self.p323_command_label = tk.Label(
            box, text="正在读取 PowerShell 路径…", fg="#101828", anchor="w", justify="left",
            wraplength=1120, font=("Consolas", 9),
        )
        self.p323_command_label.pack(fill="x", pady=(0, 4))
        self.p323_env_label = tk.Label(
            box, text="", fg="#475467", anchor="w", justify="left", wraplength=1120
        )
        self.p323_env_label.pack(fill="x", pady=(0, 2))
        self.p323_free_label = tk.Label(
            box, text="", fg="#475467", anchor="w", justify="left", wraplength=1120
        )
        self.p323_free_label.pack(fill="x", pady=(0, 2))
        self.p323_state_label = tk.Label(
            box, text="状态：尚未运行", fg="#101828", anchor="w", justify="left",
            wraplength=1120, font=("Microsoft YaHei UI", 10, "bold"),
        )
        self.p323_state_label.pack(fill="x", pady=(6, 2))

        actions = ttk.Frame(self.tab_p323)
        actions.pack(fill="x", pady=(8, 6))
        self.p323_confirm_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            actions,
            text="我明白此操作不可回档，且可能重新下载更新",
            variable=self.p323_confirm_var,
            command=self._p323_confirm_changed,
        ).pack(side="left", padx=(0, 12))
        self.p323_run_button = self._button(
            actions,
            "以管理员身份运行 DO 清理",
            self._p323_run,
            bg="#B42318",
            width=22,
        )
        self.p323_run_button.configure(state="disabled")
        self.p323_run_button.pack(side="left", padx=(0, 8))
        self._button(actions, "刷新状态", lambda: self._refresh_p323(force=True), bg="#334155", width=10).pack(
            side="left"
        )

        frame, self.p323_text = self._make_text(self.tab_p323, height=15)
        frame.pack(fill="both", expand=True, pady=(4, 0))
        self._set_text(
            self.p323_text,
            "尚未运行 DO 缓存清理。\n\n"
            "执行前会先弹出 Windows UAC；取消 UAC 不会启动命令，也不会改动任何文件。\n"
            "运行中关闭本窗口不会停止已提升的 powershell.exe；程序会阻止关闭，直到它结束。\n"
            "结束只显示退出码和 C: 可用空间变化；不会把系统级维护算成四个隔离数字。",
        )
        self._p323_preview: Optional[dict[str, Any]] = None
        self._p323_signature: Optional[tuple[Any, ...]] = None
        self._p323_last_reported_state = ""
        if getattr(self, "_defer_probes", False):
            self.p323_env_label.configure(text="环境检查：正在后台探测 DO 环境…", fg="#475467")
            self.p323_run_button.configure(state="disabled")
        else:
            self._refresh_p323(force=True)
        try:
            self._p323_last_reported_state = str(self.service.p323_status().get("state") or "")
        except Exception:  # noqa: BLE001 - startup must not fail because of P3.2.3
            self._p323_last_reported_state = ""

    def _p323_confirm_changed(self) -> None:
        self._p323_update_button()

    def _apply_p323_data(self, preview: dict[str, Any], status: dict[str, Any], *, force: bool = False) -> None:
        self._p323_preview = preview
        op = preview.get("operation") or {}
        env = preview.get("environment") or {}
        free = preview.get("free_bytes")
        self.p323_command_label.configure(
            text=f"{env.get('powershell_path', '')} {op.get('arguments', '')}".strip()
        )
        if env.get("can_run"):
            self.p323_env_label.configure(
                text=(
                    "环境检查：通过。主程序保持普通权限；UAC 中提升的只是 Microsoft 签名的 powershell.exe。"
                    f" 预计 {op.get('estimated_minutes', '1–5')} 分钟。"
                ),
                fg="#067647",
            )
        else:
            reasons = "；".join(str(r.get("message", "")) for r in env.get("reasons") or [])
            self.p323_env_label.configure(text=f"环境检查：不通过。{reasons}", fg="#B42318")
        self.p323_free_label.configure(
            text=f"C: 可用空间（操作前观测）：{format_bytes(free) if isinstance(free, int) else '未知'}"
        )
        self._render_p323_status(status, force=force)
        self._p323_update_button(status)

    def _refresh_p323(self, *, force: bool = False) -> None:
        try:
            preview = self.service.p323_preview()
            status = self.service.p323_status()
        except Exception as exc:  # noqa: BLE001 - the tab must not crash the UI
            self.p323_env_label.configure(text=f"读取 DO 状态失败：{type(exc).__name__}: {exc}", fg="#B42318")
            return
        self._apply_p323_data(preview, status, force=force)

    def _p323_update_button(self, status: Optional[dict[str, Any]] = None) -> None:
        if status is None:
            try:
                status = self.service.p323_status()
            except Exception:  # noqa: BLE001
                status = {}
        preview = self._p323_preview or {}
        env = preview.get("environment") or {}
        running = bool(status.get("running"))
        allowed = bool(env.get("can_run")) and not running and bool(self.p323_confirm_var.get())
        try:
            self.p323_run_button.configure(state="normal" if allowed else "disabled")
        except tk.TclError:
            pass

    def _render_p323_status(self, status: dict[str, Any], *, force: bool = False) -> None:
        state = str(status.get("state") or "idle")
        last = status.get("last") or {}
        run_id = str(last.get("run_id") or "")
        signature = (
            state,
            run_id,
            last.get("message"),
            last.get("free_delta"),
            bool(status.get("running")),
        )
        if not force and signature == self._p323_signature:
            return
        self._p323_signature = signature
        labels = {
            "idle": "尚未运行",
            "starting": "正在请求 UAC",
            "running": "DO 清理正在运行",
            "completed": "已完成",
            "failed": "失败",
            "cancelled": "已取消（未启动）",
            "unknown": "结果未知，需要人工复核",
        }
        color = "#B42318" if state in ("failed", "unknown") else ("#B54708" if state == "running" else "#101828")
        self.p323_state_label.configure(text=f"状态：{labels.get(state, state)}", fg=color)
        if state == "running":
            body = (
                "DO 清理正在运行；请不要关闭窗口、关机或强制结束进程。\n"
                "本程序不提供取消按钮：非提升进程无权安全终止已提升的 powershell.exe。\n"
                "关闭窗口会被阻止，直到命令结束。"
            )
            self._set_text(self.p323_text, body)
            return
        if state == "idle":
            self._set_text(
                self.p323_text,
                "尚未运行 DO 缓存清理。\n\n"
                "执行前会先弹出 Windows UAC；取消 UAC 不会启动命令，也不会改动任何文件。\n"
                "运行中关闭本窗口不会停止已提升的 powershell.exe；程序会阻止关闭，直到它结束。\n"
                "结束只显示退出码和 C: 可用空间变化；不会把系统级维护算成四个隔离数字。",
            )
            return
        lines = [
            f"run_id：{run_id or '（未知）'}",
            f"状态：{state}",
            f"退出码：{last.get('exit_code') if last.get('exit_code') is not None else '未知/未启动'}",
        ]
        for key, title in (("free_before", "操作前可用"), ("free_after", "操作后可用")):
            value = last.get(key)
            lines.append(f"{title}：{format_bytes(value) if isinstance(value, int) else '未知'}")
        if isinstance(last.get("free_delta"), int):
            lines.append(f"可用空间变化：{int(last['free_delta']):+d} 字节（观测值，不是清理量）")
        if last.get("message"):
            lines.append(f"说明：{last['message']}")
        lines.append(f"状态/日志：{last.get('log_path') or status.get('log_path', '')}")
        lines.append("deleted_anything=False；DO 清理结果不进入四个隔离数字。")
        self._set_text(self.p323_text, "\n".join(lines))

    def _p323_run(self) -> None:
        if not self.p323_confirm_var.get():
            self._set_status("请先勾选“我明白此操作不可回档，且可能重新下载更新”。", "warn")
            return
        self.p323_run_button.configure(state="disabled")
        try:
            result = self.service.p323_start(P323_OPERATION_ID, confirmed=True)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"启动失败：{type(exc).__name__}: {exc}", "error")
            self._refresh_p323(force=True)
            return
        if result.get("status") == "started":
            self._set_status("已请求 UAC；请在 Windows 提示中确认。DO 清理运行中不要关闭窗口。", "warn")
        else:
            self._set_status(
                f"未启动：{result.get('code', '')} {result.get('message', '')}",
                "error",
            )
        self._refresh_p323(force=True)

    def _refresh_p323_runtime(self) -> None:
        try:
            status = self.service.p323_status()
        except Exception:  # noqa: BLE001 - poll must not crash
            return
        state = str(status.get("state") or "")
        changed = bool(self._p323_last_reported_state) and state != self._p323_last_reported_state
        self._render_p323_status(status)
        self._p323_update_button(status)
        if changed:
            if state == "completed":
                self._set_status("DO 缓存清理已完成；pinned 文件保留。", "ok")
            elif state == "failed":
                self._set_status("DO 缓存清理失败；请查看结果和状态文件。", "error")
            elif state == "unknown":
                self._set_status("上次 DO 清理结果未知；不会自动重试，请人工复核。", "warn")
            elif state == "cancelled":
                self._set_status("已取消 UAC；未启动 DO 清理。", "warn")
        self._p323_last_reported_state = state

    def _refresh_dashboard(self, *, force: bool = False) -> None:
        try:
            listing = self.service.quarantine_entries()
        except Exception as exc:  # noqa: BLE001 - dashboard must not crash the UI
            self._quarantine_entries = []
            self._release_schedule = {}
            self.dash_status.configure(
                text=f"隔离摘要读取失败：{type(exc).__name__}: {exc}", fg="#B42318"
            )
            return
        summary = listing.get("summary") or {}
        self._quarantine_summary = summary
        entries = list(listing.get("entries") or [])
        self._quarantine_entries = entries
        counts = summary.get("counts") or {}
        errors = list(summary.get("errors") or [])

        totals = (self._summary or {}).get("totals") or {}
        has_scan = bool((self._summary or {}).get("by_tier"))
        candidate_bytes = int(totals.get("candidate_bytes", 0) or 0)
        candidate_files = int(totals.get("candidate_files", 0) or 0)
        candidate_value, candidate_sub = self.dash_values["candidate"]
        if has_scan:
            candidate_value.configure(text=format_bytes(candidate_bytes))
            candidate_sub.configure(text=f"{candidate_files:,} 个候选文件 · 不是隔离区")
        else:
            candidate_value.configure(text="—")
            candidate_sub.configure(text="等待扫描，不显示假 0")

        for key, amount, sub_text in (
            ("quarantined", int(summary.get("bytes_quarantined", 0) or 0),
             f"{int(counts.get('quarantined', 0) or 0):,} 条已隔离"),
            ("on_disk", int(summary.get("bytes_on_disk", 0) or 0),
             f"{int(summary.get('entries', 0) or 0):,} 条清单 · 隔离不释放空间"),
            ("released", int(summary.get("bytes_released", 0) or 0),
             f"{int(counts.get('purged', 0) or 0):,} 条已释放"),
        ):
            value, sub = self.dash_values[key]
            value.configure(text=format_bytes(amount))
            sub.configure(text=sub_text)

        state = str(summary.get("status") or "empty")
        if state == "needs_review":
            status_text = "隔离区状态：需复核"
            status_color = "#B42318"
        elif state == "ok":
            status_text = "隔离区状态：正常"
            status_color = "#067647"
        else:
            status_text = "隔离区状态：空"
            status_color = "#475467"
        self.dash_status.configure(text=status_text, fg=status_color)
        if hasattr(self, "q_retention_combo"):
            self._sync_quarantine_policy()

        counts_text = (
            f"条目 {int(summary.get('entries', 0) or 0):,} · "
            f"待移动 {int(counts.get('pending', 0) or 0):,} · "
            f"已隔离 {int(counts.get('quarantined', 0) or 0):,} · "
            f"已中止 {int(counts.get('aborted', 0) or 0):,} · "
            f"已恢复 {int(counts.get('restored', 0) or 0):,} · "
            f"已释放 {int(counts.get('purged', 0) or 0):,} · "
            f"需复核 {int(summary.get('needs_review', 0) or 0):,} · "
            f"可恢复 {int(summary.get('can_restore', 0) or 0):,} · "
            f"到期可释放 {int(summary.get('can_purge', 0) or 0):,} · "
            f"规则未知 {int(summary.get('rules_unknown', 0) or 0):,} · "
            f"孤儿 {int(summary.get('orphan_count', 0) or 0):,} · "
            f"错误 {len(errors):,}"
        )
        self.dash_counts.configure(text=counts_text, fg="#B42318" if state == "needs_review" else "#475467")

        for row in self.dash_tree.get_children():
            self.dash_tree.delete(row)
        self._quarantine_rows.clear()
        for entry in entries[:500]:
            state_name = str(entry.get("status") or "")
            label = QUARANTINE_STATUS_LABELS.get(state_name, state_name or "未知")
            if entry.get("can_restore"):
                label += " · 可恢复"
            if entry.get("can_purge"):
                label += " · 可释放"
            iid = self.dash_tree.insert(
                "",
                "end",
                values=(
                    label,
                    format_bytes(int(entry.get("size", 0) or 0)),
                    release_time_text(entry),
                    _format_time(str(entry.get("created_at", "") or "")),
                    str(entry.get("original_path", "") or ""),
                    str(entry.get("entry_id", "") or ""),
                ),
                tags=(f"q_{state_name}",),
            )
            self._quarantine_rows[iid] = entry
        self._release_schedule = release_schedule(entries)
        self.release_hint.configure(text=release_hint_text(self._release_schedule))
        has_run = bool(
            self._p2_last_run
            and any(
                item.get("status") == "quarantined" and item.get("entry_id")
                for item in self._p2_last_run.get("items", [])
            )
        )
        self.dash_undo_btn.configure(state="normal" if has_run else "disabled")
        if len(entries) > 500:
            self.dash_footer.configure(
                text=(
                    f"清单仅显示前 500 条（共 {len(entries):,} 条）；"
                    "更多条目请用 CLI 只读清单查看。所有隔离记录 deletable=false。"
                )
            )
        else:
            self.dash_footer.configure(
                text="所有隔离记录 deletable=false；释放只经 purge.py 逐条校验。"
            )

    def _selected_quarantine_entries(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for iid in self.dash_tree.selection():
            entry = self._quarantine_rows.get(iid)
            if entry and entry.get("entry_id"):
                result.append(entry)
        return result

    def _restore_selected_entries(self) -> None:
        entries = self._selected_quarantine_entries()
        ids = [str(entry.get("entry_id", "")) for entry in entries]
        if not ids:
            self._set_status("没有选择可恢复的隔离条目。", "warn")
            return
        self._set_status(f"正在恢复 {len(ids)} 个隔离条目…", "info")
        self._run_p2_async("restore", lambda: self.service.p2_restore_entries(ids, apply=True))

    def _release_selected_entries(self) -> None:
        entries = self._selected_quarantine_entries()
        ids = [str(entry.get("entry_id", "")) for entry in entries]
        if not ids:
            self._set_status("没有选择可释放的隔离条目。", "warn")
            return
        confirm = str(self.release_confirm_var.get() or "").strip()
        if confirm != "释放":
            self._set_status("永久释放需要输入“释放”两个字。", "warn")
            return
        bad = [entry for entry in entries if not entry.get("can_purge")]
        if bad:
            self._set_status(
                f"所选中有 {len(bad)} 条未满 72h 或状态不允许释放；整单拒绝，未删除任何文件。",
                "error",
            )
            return
        self.release_confirm_var.set("")
        self._set_status(f"正在永久释放 {len(ids)} 个已隔离文件（不可回档）…", "warn")
        self._run_p2_async(
            "purge",
            lambda: self.service.p2_release(ids, confirm="释放", apply=True),
        )

    # ------------------------------------------------------------------
    # files tab
    # ------------------------------------------------------------------
    def _build_files_tab(self) -> None:
        ttk.Label(
            self.tab_files,
            text="仅列出绿色白名单扫描范围内的记录，不是全盘清单。权限拒绝记录为目录行；未知区永远保护。",
            foreground="#475467",
        ).pack(anchor="w", pady=(0, 8))

        filters = ttk.Frame(self.tab_files)
        filters.pack(fill="x", pady=(0, 8))
        ttk.Label(filters, text="等级").pack(side="left")
        self.tier_filter_var = tk.StringVar(value="全部等级")
        tier_box = ttk.Combobox(
            filters,
            textvariable=self.tier_filter_var,
            values=tuple(TIER_FILTERS),
            state="readonly",
            width=14,
        )
        tier_box.pack(side="left", padx=(5, 12))
        tier_box.bind("<<ComboboxSelected>>", self._on_filter_changed)

        ttk.Label(filters, text="状态").pack(side="left")
        self.status_filter_var = tk.StringVar(value="全部状态")
        status_box = ttk.Combobox(
            filters,
            textvariable=self.status_filter_var,
            values=tuple(STATUS_FILTERS),
            state="readonly",
            width=14,
        )
        status_box.pack(side="left", padx=(5, 12))
        status_box.bind("<<ComboboxSelected>>", self._on_filter_changed)

        ttk.Label(filters, text="排序").pack(side="left")
        self.order_filter_var = tk.StringVar(value="大小从大到小")
        order_box = ttk.Combobox(
            filters,
            textvariable=self.order_filter_var,
            values=tuple(ORDER_FILTERS),
            state="readonly",
            width=14,
        )
        order_box.pack(side="left", padx=(5, 12))
        order_box.bind("<<ComboboxSelected>>", self._on_filter_changed)

        ttk.Label(filters, text="每页").pack(side="left")
        self.page_limit_var = tk.StringVar(value="100")
        limit_box = ttk.Combobox(
            filters,
            textvariable=self.page_limit_var,
            values=PAGE_LIMITS,
            state="readonly",
            width=5,
        )
        limit_box.pack(side="left", padx=(5, 12))
        limit_box.bind("<<ComboboxSelected>>", self._on_page_limit_changed)

        self.include_dirs_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            filters,
            text="包含目录行",
            variable=self.include_dirs_var,
            command=self._on_filter_changed,
        ).pack(side="left", padx=(0, 10))

        self.btn_page_refresh = self._button(
            filters, "刷新", self._refresh_page, bg="#334155", width=6
        )
        self.btn_page_refresh.pack(side="right")

        paned = ttk.Panedwindow(self.tab_files, orient="vertical")
        paned.pack(fill="both", expand=True)

        tree_frame = ttk.Frame(paned)
        self.file_tree_frame, self.file_tree = self._make_tree(
            tree_frame,
            ("tier", "path", "size", "status", "rule", "reason"),
            ("区", "路径", "大小", "状态", "规则", "原因"),
            (64, 640, 92, 116, 170, 220),
            stretch_column="path",
        )
        self.file_tree_frame.pack(fill="both", expand=True)
        paned.add(tree_frame, weight=4)

        detail_frame = ttk.LabelFrame(paned, text="记录详情（没有删除按钮）")
        self.file_detail_frame, self.file_detail = self._make_text(detail_frame, height=7)
        self.file_detail_frame.pack(fill="both", expand=True, padx=8, pady=8)
        paned.add(detail_frame, weight=1)
        self.file_tree.bind("<<TreeviewSelect>>", self._on_file_select)

        pager = ttk.Frame(self.tab_files)
        pager.pack(fill="x", pady=(8, 0))
        self.btn_prev = self._button(
            pager, "上一页", self._prev_page, bg="#475467", width=7
        )
        self.btn_prev.pack(side="left")
        self.btn_next = self._button(
            pager, "下一页", self._next_page, bg="#475467", width=7
        )
        self.btn_next.pack(side="left", padx=(6, 0))
        self.page_label = tk.Label(
            pager,
            text="等待扫描结果",
            fg="#475467",
            font=("Microsoft YaHei UI", 9),
        )
        self.page_label.pack(side="left", padx=14)
        self.btn_prev.configure(state="disabled")
        self.btn_next.configure(state="disabled")

    def _on_filter_changed(self, _event=None) -> None:
        if STATUS_FILTERS.get(self.status_filter_var.get()) == "skipped_denied":
            self.include_dirs_var.set(True)
        self._offset = 0
        self._refresh_page()

    def _on_page_limit_changed(self, _event=None) -> None:
        try:
            self._page_limit = int(self.page_limit_var.get())
        except (TypeError, ValueError):
            self._page_limit = 100
        self._offset = 0
        self._refresh_page()

    def _prev_page(self) -> None:
        self._offset = max(0, self._offset - self._page_limit)
        self._refresh_page()

    def _next_page(self) -> None:
        self._offset += self._page_limit
        self._refresh_page()

    def _refresh_page(self) -> None:
        if not hasattr(self, "file_tree"):
            return
        self.file_tree.delete(*self.file_tree.get_children())
        self._page_rows = {}
        summary = self._summary or {}
        scan_id = str(summary.get("scan_id") or "")
        if not summary.get("by_tier"):
            self.page_label.configure(text="等待扫描完成建立索引")
            self._set_text(self.file_detail, "当前只有摘要或还没有结果；逐文件索引不可用。")
            self.btn_prev.configure(state="disabled")
            self.btn_next.configure(state="disabled")
            return
        tier = TIER_FILTERS.get(self.tier_filter_var.get())
        status = STATUS_FILTERS.get(self.status_filter_var.get())
        order = ORDER_FILTERS.get(self.order_filter_var.get(), "size_desc")
        try:
            data = self.service.page(
                tier=tier,
                status=status,
                offset=self._offset,
                limit=self._page_limit,
                order=order,
                scan_id=scan_id or None,
                include_dirs=self.include_dirs_var.get(),
            )
        except ServiceError as exc:
            self.page_label.configure(text=f"索引不可用：{exc.code}")
            self._set_text(self.file_detail, f"{exc.code}\n{exc.message}")
            self.btn_prev.configure(state="disabled")
            self.btn_next.configure(state="disabled")
            return
        except Exception as exc:  # noqa: BLE001 - UI must explain, never crash
            self.page_label.configure(text="读取索引失败")
            self._set_text(self.file_detail, f"{type(exc).__name__}: {exc}")
            self.btn_prev.configure(state="disabled")
            self.btn_next.configure(state="disabled")
            return

        total = int(data.get("total", 0))
        if total > 0 and self._offset >= total and not self._page_fix_guard:
            self._page_fix_guard = True
            self._offset = max(0, ((total - 1) // self._page_limit) * self._page_limit)
            try:
                self._refresh_page()
            finally:
                self._page_fix_guard = False
            return

        items = data.get("items", [])
        for item in items:
            record_id = str(item.get("record_id", ""))
            if not record_id:
                continue
            self._page_rows[record_id] = item
            tier_value = str(item.get("tier", "unknown"))
            status_value = str(item.get("status", ""))
            tags = [f"tier_{tier_value}"]
            if status_value == "skipped_denied":
                tags.append("denied")
            elif status_value == "error":
                tags.append("error")
            size_text = "—" if item.get("is_dir") else format_bytes(int(item.get("size", 0)))
            reason = str(item.get("reason_text", ""))
            if len(reason) > 90:
                reason = reason[:87] + "…"
            self.file_tree.insert(
                "",
                "end",
                iid=record_id,
                values=(
                    TIER_SHORT.get(tier_value, tier_value),
                    item.get("path", ""),
                    size_text,
                    STATUS_LABELS.get(status_value, status_value),
                    item.get("rule_id", ""),
                    reason,
                ),
                tags=tuple(tags),
            )

        if total == 0:
            self.page_label.configure(text="没有匹配记录")
            self._set_text(self.file_detail, "当前筛选条件下没有记录。")
        else:
            start = self._offset + 1
            end = min(self._offset + self._page_limit, total)
            self.page_label.configure(text=f"第 {start:,}–{end:,} 条 / 共 {total:,} 条")
        self.btn_prev.configure(
            state="normal" if self._offset > 0 else "disabled"
        )
        self.btn_next.configure(
            state="normal" if self._offset + self._page_limit < total else "disabled"
        )

    def _on_file_select(self, _event=None) -> None:
        selection = self.file_tree.selection()
        if not selection:
            return
        item = self._page_rows.get(selection[0])
        if not item:
            return
        rule = self.service.rule(item.get("rule_id", "")) if item.get("rule_id") else None
        lines = [
            f"路径：{item.get('path', '')}",
            f"等级：{TIER_TITLES.get(item.get('tier'), item.get('tier'))}",
            f"状态：{STATUS_LABELS.get(item.get('status'), item.get('status'))}",
            f"大小：{'目录' if item.get('is_dir') else format_bytes(int(item.get('size', 0)))}",
            f"修改时间：{_format_ns(int(item.get('mtime_ns', 0)))}",
            f"规则：{item.get('rule_id', '—')} {item.get('category_id', '')}",
            f"原因：{item.get('reason_text', '') or '—'}",
            f"可删除：{'是' if item.get('deletable') else '否'}（P2 候选仍需显式勾选；永久释放仅限隔离清单）",
        ]
        if item.get("is_reparse"):
            lines.append("注意：这是一个重解析点记录，扫描器没有跟随它。")
        if rule:
            lines.extend(["", f"规则标题：{rule.get('title', '')}", f"解释：{rule.get('explain', '')}"])
            if rule.get("official_route"):
                lines.append(f"官方接口：{rule.get('official_route')}")
        self._set_text(self.file_detail, "\n".join(lines))

    # ------------------------------------------------------------------
    # top tab
    # ------------------------------------------------------------------
    def _build_top_tab(self) -> None:
        ttk.Label(
            self.tab_top,
            text="仅绿色可清理候选的 Top 50，不是全盘占用排行。全盘占用见“全盘占用”页签；两处都不提供删除。",
            foreground="#475467",
        ).pack(anchor="w", pady=(0, 8))
        bar = ttk.Frame(self.tab_top)
        bar.pack(fill="x", pady=(0, 8))
        self._button(bar, "刷新 Top 50", self._refresh_top, bg="#334155", width=11).pack(side="left")
        self.top_note = tk.Label(bar, text="", fg="#475467")
        self.top_note.pack(side="left", padx=12)

        self.top_tree_frame, self.top_tree = self._make_tree(
            self.tab_top,
            ("rank", "path", "size", "tier", "rule"),
            ("#", "路径", "大小", "区", "规则"),
            (50, 760, 100, 70, 200),
            stretch_column="path",
        )
        self.top_tree_frame.pack(fill="both", expand=True)
        self.top_tree.bind("<<TreeviewSelect>>", self._on_top_select)

        detail_frame = ttk.LabelFrame(self.tab_top, text="Top 记录详情")
        self.top_detail_frame, self.top_detail = self._make_text(detail_frame, height=6)
        self.top_detail_frame.pack(fill="both", expand=True, padx=8, pady=8)

    def _refresh_top(self) -> None:
        if not hasattr(self, "top_tree"):
            return
        self.top_tree.delete(*self.top_tree.get_children())
        self._top_rows = {}
        if not self._summary or not self._summary.get("by_tier"):
            self.top_note.configure(text="等待扫描完成")
            self._set_text(self.top_detail, "当前没有可查询的逐文件索引。")
            return
        try:
            records = self.service.top(50)
        except ServiceError as exc:
            self.top_note.configure(text="索引不可用")
            self._set_text(self.top_detail, f"{exc.code}\n{exc.message}")
            return
        except Exception as exc:  # noqa: BLE001
            self.top_note.configure(text="读取失败")
            self._set_text(self.top_detail, f"{type(exc).__name__}: {exc}")
            return
        for rank, item in enumerate(records, start=1):
            record_id = str(item.get("record_id", ""))
            self._top_rows[record_id] = item
            self.top_tree.insert(
                "",
                "end",
                iid=record_id,
                values=(
                    rank,
                    item.get("path", ""),
                    format_bytes(int(item.get("size", 0))),
                    TIER_SHORT.get(item.get("tier", ""), item.get("tier", "")),
                    item.get("rule_id", ""),
                ),
                tags=(f"tier_{item.get('tier', 'unknown')}",),
            )
        self.top_note.configure(text=f"{len(records)} 条 · 数据来源：本次绿色候选索引")
        if records:
            self._set_text(
                self.top_detail,
                "选择一条记录查看详情。Top 只是观察视图，不代表可删除；红色占用不会出现在这里。",
            )
        else:
            self._set_text(self.top_detail, "索引中没有绿色候选记录。")

    def _on_top_select(self, _event=None) -> None:
        selection = self.top_tree.selection()
        if not selection:
            return
        item = self._top_rows.get(selection[0])
        if not item:
            return
        rule = self.service.rule(item.get("rule_id", "")) if item.get("rule_id") else None
        lines = [
            f"路径：{item.get('path', '')}",
            f"大小：{format_bytes(int(item.get('size', 0)))}",
            f"等级：{TIER_TITLES.get(item.get('tier'), item.get('tier'))}",
            f"规则：{item.get('rule_id', '')}",
            f"状态：{STATUS_LABELS.get(item.get('status'), item.get('status'))}",
            "可删除：否（只读观察；红/黄/未知永不进入清理候选）",
        ]
        if rule:
            lines.extend(["", f"解释：{rule.get('explain', '')}", f"为什么：{rule.get('why', '')}"])
        self._set_text(self.top_detail, "\n".join(lines))


    # ------------------------------------------------------------------
    # occupancy tab (read-only full-volume observation)
    # ------------------------------------------------------------------
    def _build_occupancy_tab(self) -> None:
        self.occ_headline = tk.Label(
            self.tab_occupancy,
            text="尚未生成全盘占用索引",
            fg="#0F172A",
            font=("Microsoft YaHei UI", 13, "bold"),
            anchor="w",
        )
        self.occ_headline.pack(fill="x")
        self.occ_note = tk.Label(
            self.tab_occupancy,
            text=(
                "只读统计：不修改任何文件，不请求管理员权限。"
                "红色目录可以出现在占用视图里，但永远不可删除。"
            ),
            fg="#475467",
            anchor="w",
            justify="left",
            wraplength=1180,
        )
        self.occ_note.pack(fill="x", pady=(2, 6))
        self.occ_stats = tk.Label(
            self.tab_occupancy,
            text="点击工具栏“全盘占用索引”生成只读统计。",
            fg="#475467",
            anchor="w",
        )
        self.occ_stats.pack(fill="x", pady=(0, 6))

        bar = ttk.Frame(self.tab_occupancy)
        bar.pack(fill="x", pady=(0, 6))
        self._button(bar, "刷新占用视图", lambda: self._refresh_occupancy(force=True), bg="#334155", width=13).pack(side="left")
        self.occ_scan_state = tk.Label(bar, text="", fg="#475467")
        self.occ_scan_state.pack(side="left", padx=12)

        paned = ttk.Panedwindow(self.tab_occupancy, orient="horizontal")
        paned.pack(fill="both", expand=True)

        left = ttk.LabelFrame(paned, text="目录树（单层懒加载，只读）")
        self.occ_tree = ttk.Treeview(
            left,
            columns=("size", "tier", "state"),
            show="tree headings",
            selectmode="browse",
        )
        self.occ_tree.heading("#0", text="目录")
        self.occ_tree.heading("size", text="大小")
        self.occ_tree.heading("tier", text="区")
        self.occ_tree.heading("state", text="状态")
        self.occ_tree.column("#0", width=330, minwidth=180, anchor="w", stretch=True)
        self.occ_tree.column("size", width=100, minwidth=80, anchor="e", stretch=False)
        self.occ_tree.column("tier", width=62, minwidth=50, anchor="center", stretch=False)
        self.occ_tree.column("state", width=150, minwidth=110, anchor="w", stretch=False)
        occ_vsb = ttk.Scrollbar(left, orient="vertical", command=self.occ_tree.yview)
        self.occ_tree.configure(yscrollcommand=occ_vsb.set)
        self.occ_tree.grid(row=0, column=0, sticky="nsew")
        occ_vsb.grid(row=0, column=1, sticky="ns")
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        for tier in TIER_ORDER:
            self.occ_tree.tag_configure(f"tier_{tier}", foreground=TIER_COLORS[tier])
        self.occ_tree.tag_configure("partial", foreground="#B54708")
        self.occ_tree.bind("<<TreeviewOpen>>", self._on_occ_tree_open)
        self.occ_tree.bind("<<TreeviewSelect>>", self._on_occ_tree_select)
        paned.add(left, weight=3)

        right = ttk.LabelFrame(paned, text="全盘占用 Top 50（观察数据，不是清理候选）")
        self.occ_top_tree = ttk.Treeview(
            right,
            columns=("rank", "path", "size", "tier", "label"),
            show="headings",
            selectmode="browse",
        )
        for name, heading, width in (
            ("rank", "#", 42),
            ("path", "路径", 470),
            ("size", "大小", 95),
            ("tier", "区", 58),
            ("label", "标签", 145),
        ):
            self.occ_top_tree.heading(name, text=heading)
            self.occ_top_tree.column(
                name,
                width=width,
                minwidth=min(width, 50),
                anchor="w" if name == "path" else "center",
                stretch=(name == "path"),
            )
        top_vsb = ttk.Scrollbar(right, orient="vertical", command=self.occ_top_tree.yview)
        self.occ_top_tree.configure(yscrollcommand=top_vsb.set)
        self.occ_top_tree.grid(row=0, column=0, sticky="nsew")
        top_vsb.grid(row=0, column=1, sticky="ns")
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)
        for tier in TIER_ORDER:
            self.occ_top_tree.tag_configure(f"tier_{tier}", foreground=TIER_COLORS[tier])
        self.occ_top_tree.bind("<<TreeviewSelect>>", self._on_occ_top_select)
        paned.add(right, weight=4)

        detail_frame = ttk.LabelFrame(self.tab_occupancy, text="占用记录详情（只读）")
        self.occ_detail_frame, self.occ_detail = self._make_text(detail_frame, height=5)
        self.occ_detail_frame.pack(fill="both", expand=True, padx=8, pady=8)

    def _occ_new_iid(self) -> str:
        self._occ_counter += 1
        return f"occ{self._occ_counter}"

    def _occ_state_text(self, item: dict[str, Any]) -> str:
        tier = str(item.get("tier", "unknown"))
        if tier == "red":
            return "禁碰区/不可删除"
        if not bool(item.get("complete", True)):
            return "不完整/只读观察"
        if tier == "yellow":
            return "谨慎区/不可删除"
        if tier == "unknown":
            return "未知/保护"
        return "只读观察/不可删"

    def _insert_occ_node(self, parent_iid: str, item: dict[str, Any]) -> str:
        iid = self._occ_new_iid()
        path = str(item.get("path", ""))
        self._occ_nodes[iid] = path
        complete = bool(item.get("complete", True))
        size_text = ("" if complete else "≥ ") + format_bytes(int(item.get("size", 0)))
        self.occ_tree.insert(
            parent_iid,
            "end",
            iid=iid,
            text=str(item.get("name") or path),
            values=(
                size_text,
                TIER_SHORT.get(str(item.get("tier", "unknown")), item.get("tier", "")),
                self._occ_state_text(item),
            ),
            tags=(f"tier_{item.get('tier', 'unknown')}",) + (() if complete else ("partial",)),
        )
        if int(item.get("dirs", 0) or 0) > 0:
            self.occ_tree.insert(iid, "end", iid=iid + "-placeholder", text="展开以加载…")
        return iid

    def _populate_occ_root(self) -> None:
        self.occ_tree.delete(*self.occ_tree.get_children())
        self._occ_nodes = {}
        self._occ_loaded: set[str] = set()
        try:
            result = self.service.occupancy_tree("", 500)
        except ServiceError as exc:
            self._set_text(self.occ_detail, f"{exc.code}\n{exc.message}")
            return
        except Exception as exc:  # noqa: BLE001
            self._set_text(self.occ_detail, f"{type(exc).__name__}: {exc}")
            return
        items = result.get("items") or []
        for item in items:
            # The root row is the scan root itself; keep it collapsed but expandable.
            self._insert_occ_node("", item)
        if not items:
            self._set_text(self.occ_detail, "该索引没有目录记录。")

    def _on_occ_tree_open(self, _event=None) -> None:
        selection = self.occ_tree.focus()
        if not selection:
            return
        path = self._occ_nodes.get(selection)
        if not path or path in getattr(self, "_occ_loaded", set()):
            return
        children = self.occ_tree.get_children(selection)
        for child in children:
            self.occ_tree.delete(child)
        try:
            result = self.service.occupancy_tree(path, 500)
        except ServiceError as exc:
            self.occ_tree.insert(selection, "end", text=f"读取失败：{exc.code}")
            return
        except Exception as exc:  # noqa: BLE001
            self.occ_tree.insert(selection, "end", text=f"读取失败：{type(exc).__name__}")
            return
        items = result.get("items") or []
        for item in items:
            self._insert_occ_node(selection, item)
        self._occ_loaded.add(path)
        if result.get("truncated"):
            self.occ_tree.insert(selection, "end", text=f"仅显示前 {result.get('limit', 500)} 项")

    def _on_occ_tree_select(self, _event=None) -> None:
        selection = self.occ_tree.selection()
        if not selection:
            return
        path = self._occ_nodes.get(selection[0], "")
        if not path:
            return
        try:
            summary = self._occupancy_summary or self.service.occupancy_summary()
        except Exception as exc:  # noqa: BLE001
            self._set_text(self.occ_detail, f"{type(exc).__name__}: {exc}")
            return
        lines = [
            f"路径：{path}",
            f"标题：{self.occ_tree.item(selection[0], 'text')}",
            f"大小：{self.occ_tree.item(selection[0], 'values')[0]}（不完整时是已测得下限）",
            f"等级：{self.occ_tree.item(selection[0], 'values')[1]}",
            "可删除：否（全盘占用是只读观察数据，不是清理候选）",
        ]
        if str(summary.get("coverage")) != "complete":
            lines.append("说明：本次索引 coverage=partial，界面上限只能标为“≥”。")
        self._set_text(self.occ_detail, "\n".join(lines))

    def _refresh_occ_top(self) -> None:
        if not hasattr(self, "occ_top_tree"):
            return
        self.occ_top_tree.delete(*self.occ_top_tree.get_children())
        self._occ_top_rows = {}
        try:
            records = self.service.occupancy_top(50)
        except ServiceError as exc:
            self.occ_scan_state.configure(text=f"Top 不可用：{exc.code}")
            return
        except Exception as exc:  # noqa: BLE001
            self.occ_scan_state.configure(text=f"Top 读取失败：{type(exc).__name__}")
            return
        for rank, item in enumerate(records, start=1):
            record_id = f"occ-top-{rank}"
            self._occ_top_rows[record_id] = item
            tier = str(item.get("tier", "unknown"))
            self.occ_top_tree.insert(
                "",
                "end",
                iid=record_id,
                values=(
                    rank,
                    item.get("path", ""),
                    format_bytes(int(item.get("size", 0))),
                    TIER_SHORT.get(tier, tier),
                    self._occ_state_text(item),
                ),
                tags=(f"tier_{tier}",),
            )
        self.occ_scan_state.configure(text=f"Top {len(records)} 条 · 所有记录 deletable=false")

    def _on_occ_top_select(self, _event=None) -> None:
        selection = self.occ_top_tree.selection()
        if not selection:
            return
        item = self._occ_top_rows.get(selection[0])
        if not item:
            return
        tier = str(item.get("tier", "unknown"))
        lines = [
            f"路径：{item.get('path', '')}",
            f"大小：{format_bytes(int(item.get('size', 0)))}",
            f"等级：{TIER_TITLES.get(tier, tier)}",
            f"规则：{item.get('rule_id') or '未命中规则'}",
            f"标签：{self._occ_state_text(item)}",
            "可删除：否（全盘占用只读观察；P1.3 不提供删除入口）",
        ]
        if tier == "red":
            lines.append("红色禁碰区：硬保护，不提供直接删除入口，只能走 Windows 官方接口。")
        rule = self.service.rule(item.get("rule_id", "")) if item.get("rule_id") else None
        if rule:
            lines.extend(["", f"解释：{rule.get('explain', '')}"])
        self._set_text(self.occ_detail, "\n".join(lines))

    def _refresh_occupancy(self, *, force: bool = False) -> None:
        if not hasattr(self, "occ_tree"):
            return
        try:
            summary = self.service.occupancy_summary()
        except Exception as exc:  # noqa: BLE001
            self.occ_headline.configure(text="读取全盘占用失败")
            self.occ_note.configure(text=f"{type(exc).__name__}: {exc}")
            return
        self._occupancy_summary = summary
        status = str(summary.get("status", "no_result"))
        coverage = str(summary.get("coverage", "none"))
        scan_id = str(summary.get("scan_id") or "")
        totals = summary.get("totals") or {}
        if status == "no_result":
            self.occ_headline.configure(text="尚未生成全盘占用索引")
            self.occ_note.configure(
                text=(
                    "点击工具栏“全盘占用索引”执行一次只读统计。"
                    "该操作不修改任何文件，不请求管理员权限；红色目录只会作为观察数据出现。"
                )
            )
            self.occ_stats.configure(text="无结果")
            self.occ_scan_state.configure(text="")
            if force or scan_id != self._occ_scan_id:
                self.occ_tree.delete(*self.occ_tree.get_children())
                self.occ_top_tree.delete(*self.occ_top_tree.get_children())
                self._occ_scan_id = scan_id
            return
        if status == "running":
            self.occ_headline.configure(text="正在只读统计全盘占用…")
            self.occ_note.configure(text="扫描完成前不发布半份结果；可取消，取消不会替换上次完整索引。")
            self.occ_stats.configure(text="扫描中")
            return
        partial = coverage != "complete"
        self.occ_headline.configure(
            text="已索引占用 Top" if partial else "全盘占用索引（只读）"
        )
        self.occ_note.configure(
            text=(
                "只读统计：不修改任何文件，不请求管理员权限。"
                "红色目录可以出现在占用视图里，但永远不可删除；这不是清理候选列表。"
            )
        )
        total_bytes = int(totals.get("bytes", 0))
        prefix = "≥ " if partial else ""
        self.occ_stats.configure(
            text=(
                f"{prefix}{format_bytes(total_bytes)} · "
                f"{int(totals.get('files', 0)):,} 文件 · "
                f"{int(totals.get('dirs', 0)):,} 目录 · "
                f"拒绝目录 {int(totals.get('denied_dirs', 0)):,} · "
                f"重解析目录 {int(totals.get('reparse_dirs', 0)):,} · "
                f"用时 {format_duration(float(summary.get('duration_s', 0)))}"
            )
        )
        state_text = f"索引状态：{status} · 覆盖：{coverage}"
        if partial:
            state_text += " · 大小只能显示为下限（≥）"
        if summary.get("index_path"):
            state_text += " · 索引已落盘"
        self.occ_scan_state.configure(text=state_text)
        if force or scan_id != self._occ_scan_id:
            self._occ_scan_id = scan_id
            self._populate_occ_root()
            self._refresh_occ_top()

    def _start_occupancy_scan(self) -> None:
        if not self._scan_allowed():
            return
        status = self.service.status()
        if status.get("busy"):
            self._set_status(
                "当前已有扫描在进行，全盘占用索引按钮已禁用；请等待或先取消。", "warn"
            )
            return
        self.notebook.select(self.tab_occupancy)
        result = self.service.start_occupancy_scan()
        if result.get("status") == "started":
            self._startup_started = time.monotonic()
            self._budget_expired = False
            self._schedule_budget()
            self._set_status(
                "全盘只读统计已开始：不修改任何文件，不请求管理员权限；可随时取消。", "info"
            )
        else:
            self._set_status(f"无法开始全盘统计：{result.get('message', '')}", "warn")
        self._refresh_banner()
        self._refresh_occupancy()

    # ------------------------------------------------------------------
    # rules tab
    # ------------------------------------------------------------------
    def _build_rules_tab(self) -> None:
        bar = ttk.Frame(self.tab_rules)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Label(bar, text="等级").pack(side="left")
        self.rule_filter_var = tk.StringVar(value="全部等级")
        rule_box = ttk.Combobox(
            bar,
            textvariable=self.rule_filter_var,
            values=tuple(TIER_FILTERS),
            state="readonly",
            width=14,
        )
        rule_box.pack(side="left", padx=(5, 12))
        rule_box.bind("<<ComboboxSelected>>", lambda _e: self._populate_rules())
        self.rules_count_label = tk.Label(bar, text="", fg="#475467")
        self.rules_count_label.pack(side="left")
        self._button(bar, "重新加载规则", self._reload_rules, bg="#334155", width=11).pack(
            side="right"
        )
        self._button(bar, "清除离线包", self._clear_rulepack, bg="#B42318", width=10).pack(
            side="right", padx=(0, 8)
        )
        self._button(bar, "导入离线解释包…", self._import_rulepack, bg="#0F766E", width=14).pack(
            side="right", padx=(0, 8)
        )
        self.rule_pack_label = tk.Label(bar, text="", fg="#475467")
        self.rule_pack_label.pack(side="left", padx=(8, 0))
        self._sync_rulepack_label()

        paned = ttk.Panedwindow(self.tab_rules, orient="horizontal")
        paned.pack(fill="both", expand=True)
        left = ttk.Frame(paned)
        self.rule_tree_frame, self.rule_tree = self._make_tree(
            left,
            ("id", "tier", "category", "title"),
            ("规则 ID", "区", "类别", "标题"),
            (190, 64, 170, 360),
            stretch_column="title",
        )
        self.rule_tree_frame.pack(fill="both", expand=True)
        paned.add(left, weight=3)
        self.rule_tree.bind("<<TreeviewSelect>>", self._on_rule_select)

        right = ttk.LabelFrame(paned, text="规则解释")
        self.rule_detail_frame, self.rule_detail = self._make_text(right, height=12)
        self.rule_detail_frame.pack(fill="both", expand=True, padx=8, pady=8)
        paned.add(right, weight=2)

    def _populate_rules(self) -> None:
        if not hasattr(self, "rule_tree"):
            return
        self.rule_tree.delete(*self.rule_tree.get_children())
        self._rule_rows = {}
        tier = TIER_FILTERS.get(self.rule_filter_var.get())
        try:
            rules = self.service.rules(tier)
        except Exception as exc:  # noqa: BLE001
            self.rules_count_label.configure(text=f"读取规则失败：{exc}")
            return
        for rule in rules:
            rule_id = str(rule.get("id", ""))
            self._rule_rows[rule_id] = rule
            self.rule_tree.insert(
                "",
                "end",
                iid=rule_id,
                values=(
                    rule_id,
                    TIER_SHORT.get(rule.get("tier", ""), rule.get("tier", "")),
                    rule.get("category", ""),
                    rule.get("title", ""),
                ),
                tags=(f"tier_{rule.get('tier', 'unknown')}",),
            )
        self.rules_count_label.configure(text=f"{len(rules)} 条规则")
        self._set_text(
            self.rule_detail,
            "选择左侧规则查看命中方式、解释、为什么这样分级，以及是否有官方接口。",
        )

    def _on_rule_select(self, _event=None) -> None:
        selection = self.rule_tree.selection()
        if not selection:
            return
        rule = self._rule_rows.get(selection[0])
        if not rule:
            return
        lines = [
            f"规则 ID：{rule.get('id', '')}",
            f"等级：{TIER_TITLES.get(rule.get('tier'), rule.get('tier'))}",
            f"类别：{rule.get('category', '')}",
            f"标题：{rule.get('title', '')}",
            f"模式：{rule.get('pattern', '')}（{rule.get('match', '')}）",
            f"可删除：{'是' if rule.get('deletable') else '否'}",
            f"P0 可执行：{'是' if rule.get('p0_actionable') else '否'}",
            f"需要管理员：{'是' if rule.get('requires_admin') else '否'}",
            f"需要关闭：{', '.join(rule.get('requires_closed') or []) or '无'}",
            f"来源 / 置信度：{rule.get('source', '')} / {rule.get('confidence', '')}",
        ]
        if rule.get("official_route"):
            lines.append(f"官方接口：{rule.get('official_route')}")
        if rule.get("excludes"):
            lines.append(f"排除：{', '.join(rule.get('excludes') or [])}")
        lines.extend(
            [
                "",
                f"解释：{rule.get('explain', '')}",
                "",
                f"为什么这样分级：{rule.get('why', '')}",
                "",
                "P1.3 只展示规则；本窗口没有执行删除或清理的按钮。",
            ]
        )
        self._set_text(self.rule_detail, "\n".join(lines))

    # ------------------------------------------------------------------
    # path check tab
    # ------------------------------------------------------------------
    def _build_paths_tab(self) -> None:
        ttk.Label(
            self.tab_paths,
            text="输入任意路径做一次只读判定；不会读取文件内容，也不会删除。未知路径默认保护。",
            foreground="#475467",
        ).pack(anchor="w", pady=(0, 10))
        row = ttk.Frame(self.tab_paths)
        row.pack(fill="x")
        self.path_var = tk.StringVar(value=r"C:\Windows\System32")
        entry = ttk.Entry(row, textvariable=self.path_var, font=("Consolas", 10))
        entry.pack(side="left", fill="x", expand=True)
        entry.bind("<Return>", lambda _e: self._classify())
        self._button(row, "判定", self._classify, width=8).pack(side="left", padx=8)

        samples = ttk.Frame(self.tab_paths)
        samples.pack(fill="x", pady=(8, 10))
        ttk.Label(samples, text="示例：", foreground="#667085").pack(side="left")
        for text, path in (
            ("System32", r"C:\Windows\System32"),
            ("用户 Temp", r"%LOCALAPPDATA%\Temp"),
            ("Chrome Cache", r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Cache"),
            ("未知目录", r"C:\Users\Public\SomeRandomFolder"),
        ):
            self._button(
                samples, text, lambda p=path: self._classify_path(p), bg="#E2E8F0", fg="#1F2937", width=11
            ).pack(side="left", padx=4)

        box = ttk.LabelFrame(self.tab_paths, text="判定结果（只读）")
        box.pack(fill="both", expand=True)
        frame, self.path_detail = self._make_text(box, height=18)
        frame.pack(fill="both", expand=True, padx=8, pady=8)
        self._set_text(self.path_detail, "输入路径后按“判定”或回车。")

    def _classify_path(self, path: str) -> None:
        self.path_var.set(path)
        self._classify()

    def _classify(self) -> None:
        path = self.path_var.get().strip()
        if not path:
            self._set_status("请输入要判定的路径。", "warn")
            return
        try:
            data = self.service.classify(path)
        except Exception as exc:  # noqa: BLE001
            self._set_text(self.path_detail, f"判定失败：{type(exc).__name__}: {exc}")
            self._set_status("路径判定失败。", "error")
            return
        rule = data.get("rule") or {}
        lines = [
            f"输入：{data.get('input_path', path)}",
            f"规范化：{data.get('normalized_path', '')}",
            f"判定：{TIER_TITLES.get(data.get('tier'), data.get('risk_label', ''))}",
            f"规则：{data.get('rule_id') or '未命中任何规则'}",
            f"规则标题：{data.get('rule_title') or '—'}",
            f"类别：{data.get('category') or '—'}",
            f"命中方式：{data.get('match_kind') or '—'}",
            f"原因：{data.get('reason') or '—'}",
            f"可删除：{'是' if data.get('deletable') else '否'}",
            f"自动勾选：{'是' if data.get('auto_select') else '否'}",
            f"规则版本：{data.get('rules_version', '')}",
        ]
        if data.get("error"):
            lines.append(f"错误：{data['error']}")
        if data.get("reparse_hit"):
            lines.append(f"重解析点：{data['reparse_hit']}")
        if rule:
            lines.extend(
                [
                    "",
                    f"解释：{rule.get('explain', '')}",
                    "",
                    f"为什么这样分级：{rule.get('why', '')}",
                ]
            )
            if rule.get("official_route"):
                lines.append(f"官方接口：{rule.get('official_route')}")
        if data.get("tier") == "unknown":
            lines.extend(["", "未知 ≠ 可删：未命中规则的路径一律保护，不进入候选。"])
        lines.extend(["", "本操作只读，deleted_anything=false。"])
        self._set_text(self.path_detail, "\n".join(lines))
        self._set_status(f"已判定：{data.get('normalized_path', path)}", "info")

    # ------------------------------------------------------------------
    # boundary tab
    # ------------------------------------------------------------------
    def _build_boundary_tab(self) -> None:
        frame, text = self._make_text(self.tab_boundary, height=20)
        frame.pack(fill="both", expand=True)
        self.boundary_text = text
        self._set_text(
            text,
            "边界说明（P0–P6）\n"
            "================\n"
            "扫描只读；清理页与隔离与回档页只通过显式勾选/确认操作，没有任意路径删除或强制删除入口。\n"
            "所有扫描记录 deletable=false；永久释放只接受隔离清单里的 entry_id，GUI 必须输入“释放”二次确认。\n"
            "不创建计划任务，不写系统目录；只在 %LOCALAPPDATA%\\CleanTool 下写索引、摘要缓存、日志、隔离清单、设置和状态。\n"
            "\n"
            "四区硬逻辑（优先级：红 > 黄 > 绿 > 未知）\n"
            "红色 · 禁碰区：系统目录、启动/恢复分区、页面文件、Program Files、用户个人目录、聊天数据、凭据/证书、安全软件与 OEM 工具。\n"
            "  只提供官方接口建议，不提供直接删除入口；红区即使同时命中绿区也判红。\n"
            "黄色 · 谨慎区：DISM 组件清理、DO 缓存、Chrome 端侧 AI 模型、VS Code 缓存/日志/Crashpad、包管理器缓存、Windows Update/Windows.old/旧应用数据。\n"
            "  谨慎区必须逐项确认，优先官方接口；P3.2.1 仅开放冻结的 6 条应用缓存到独立黄色隔离区，其余无官方入口项只提供只读路线。\n"
            "绿色 · 放心区：用户临时目录、浏览器 Cache/Code Cache/GPUCache、Electron 缓存、缩略图、着色器缓存。\n"
            "  P2 只清理独立 allowlist 内的绿色规则；默认不勾选，必须显式选择。占用中的文件由扫描器跳过。\n"
            "未知 · 灰色：未命中任何规则的文件 risk_level=unknown，deletable=false，不勾选；不做全盘 AI 猜用途。\n"
            "  未知 ≠ 可删，未知 = 保护。\n"
            "\n"
            "隔离区、回档与策略（P2 / P4）\n"
            "  同盘 MoveFileExW，只移动、不复制；清单先写 pending，再移动，再校验。\n"
            "  崩溃/冲突/孤儿只标 needs_review 或 aborted，不自动清理；恢复不覆盖同名文件。\n"
            "  保留期支持 3 / 7 / 14 / 30 天可选，但只是“可释放”门槛，不是定时器，到期绝不自动删除。\n"
            "  暂存上限按绿+黄隔离区合并占用校验，超限拒绝并保留原文件；EFS 加密为可选能力，关闭后仍可解密恢复已加密旧条目。\n"
            "\n"
            "官方维护与开发缓存命令（P3）\n"
            "  DISM（StartComponentCleanup）与 DO（Delete-DeliveryOptimizationCache -Force）各自固定参数、单独 UAC 提权，不可回档、不可取消。\n"
            "  npm / pip / scoop / yarn / pnpm 均使用固定官方命令、无 shell、非提权、必须显式确认，失败不重试，结果标 external_command。\n"
            "  外部官方命令结果永不进入四个隔离数字，deleted_anything 恒为 false。\n"
            "\n"
            "容量水位、卸载安全与离线规则包（P4 / P5 / P6）\n"
            "  P4 只读观测系统盘容量水位与卸载前后空间差（支持 baseline / compare / report 三选一），不执行卸载也不删注册表。\n"
            "  P5 离线解释包只允许修改既有规则的 title/explain/why，不能扩大删除面，不改变基础 rules_hash；离线灰度评估与隐私说明均不联网、无遥测。\n"
            "  P6 支持本地完整报告导出（Markdown/JSON），外发排查请改用脱敏诊断 JSON。\n"
            "\n"
            "刻意不做\n"
            "  到期自动删除、后台常驻服务、联网自动更新器、注册表清理、全盘 AI 猜文件用途。",
        )

    def _build_p4_tab(self) -> None:
        tk.Label(
            self.tab_p4,
            text="容量水位与卸载安全（P4）",
            fg="#0F172A",
            font=("Microsoft YaHei UI", 14, "bold"),
            anchor="w",
        ).pack(fill="x")
        info = tk.Frame(
            self.tab_p4, bg="#ECFDF3", highlightbackground="#067647", highlightthickness=1, bd=0
        )
        info.pack(fill="x", pady=(6, 8))
        tk.Label(
            info,
            text="只读数 · 不清理 · 不卸载 · 不提权 · 不调用外部命令",
            bg="#ECFDF3",
            fg="#067647",
            anchor="w",
            font=("Microsoft YaHei UI", 11, "bold"),
        ).pack(anchor="w", padx=14, pady=(9, 2))
        tk.Label(
            info,
            text=(
                "本页只读取 C: 的容量读数并记录快照；不会删除任何文件、不会调用外部命令、"
                "不会请求管理员权限。卸载由你在 Windows 设置里自己完成，这里只做前后可用空间对比。"
            ),
            bg="#ECFDF3",
            fg="#054F31",
            anchor="w",
            justify="left",
            wraplength=1140,
        ).pack(anchor="w", padx=14, pady=(0, 9))

        box = ttk.LabelFrame(self.tab_p4, text="当前水位（只读）", padding=10)
        box.pack(fill="x")
        self.p4_status_label = tk.Label(
            box, text="正在读取…", fg="#101828", anchor="w", font=("Microsoft YaHei UI", 11, "bold")
        )
        self.p4_status_label.pack(fill="x", pady=(0, 2))
        self.p4_detail_label = tk.Label(
            box, text="", fg="#475467", anchor="w", justify="left", wraplength=1120
        )
        self.p4_detail_label.pack(fill="x", pady=(0, 2))
        self.p4_threshold_label = tk.Label(
            box, text="", fg="#475467", anchor="w", justify="left", wraplength=1120
        )
        self.p4_threshold_label.pack(fill="x", pady=(0, 2))
        self.p4_advice_label = tk.Label(
            box, text="", fg="#475467", anchor="w", justify="left", wraplength=1120
        )
        self.p4_advice_label.pack(fill="x", pady=(0, 2))

        actions = ttk.Frame(self.tab_p4)
        actions.pack(fill="x", pady=(8, 6))
        self._button(actions, "刷新水位", lambda: self._refresh_p4(force=True), bg="#2563EB", width=10).pack(
            side="left", padx=(0, 8)
        )
        self._button(actions, "记录快照", self._p4_snapshot, bg="#334155", width=10).pack(
            side="left", padx=(0, 8)
        )
        self.p4_note_label = tk.Label(actions, text="", fg="#067647")
        self.p4_note_label.pack(side="left", padx=(8, 0))

        uninstall = ttk.LabelFrame(
            self.tab_p4, text="卸载前后对比（本工具不替你卸载；你在系统设置里卸载后回来点对比）", padding=10
        )
        uninstall.pack(fill="x", pady=(4, 6))
        row = ttk.Frame(uninstall)
        row.pack(fill="x")
        tk.Label(row, text="软件名称：", fg="#101828").pack(side="left")
        self.p4_app_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.p4_app_var, width=36).pack(side="left", padx=(0, 8))
        self._button(row, "记录卸载前基线", self._p4_uninstall_begin, bg="#B54708", width=14).pack(
            side="left", padx=(0, 8)
        )
        self._button(row, "卸载后对比", self._p4_uninstall_end, bg="#334155", width=10).pack(side="left")

        mode_row = ttk.Frame(uninstall)
        mode_row.pack(fill="x", pady=(8, 0))
        tk.Label(mode_row, text="跟踪模式：", fg="#101828").pack(side="left")
        self.p4_mode_var = tk.StringVar(value="compare")
        for value, text in (
            ("baseline", "只记基线"),
            ("compare", "记基线并对比"),
            ("report", "对比并导出报告"),
        ):
            tk.Radiobutton(
                mode_row,
                text=text,
                value=value,
                variable=self.p4_mode_var,
                command=getattr(self, "_p4_mode_changed", None),
                bg="#F8FAFC",
                activebackground="#F8FAFC",
            ).pack(side="left", padx=(0, 8))
        self.p4_mode_label = tk.Label(mode_row, text="", fg="#475467")
        self.p4_mode_label.pack(side="left", padx=(8, 0))

        frame, self.p4_text = self._make_text(self.tab_p4, height=12)
        frame.pack(fill="both", expand=True, pady=(4, 0))
        self._set_text(
            self.p4_text,
            "尚未记录快照。\n\n"
            "点“记录快照”把当前可用空间写入数据目录下的 p4-snapshots.jsonl；\n"
            "卸载软件前点“记录卸载前基线”，卸载完成后点“卸载后对比”。\n"
            "所有读数都是观测值，不是本工具的清理量；P4 不参与四个隔离数字。",
        )
        self._refresh_p4(force=True)

    # ------------------------------------------------------------------
    # P3.4 开发缓存（scoop / yarn / pnpm 官方命令）
    # ------------------------------------------------------------------
    def _build_p324_tab(self) -> None:
        tk.Label(
            self.tab_p324,
            text="P3.4 开发缓存：scoop / yarn / pnpm 只调用官方命令，不直接删除文件",
            fg="#0F172A",
            font=("Microsoft YaHei UI", 14, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            self.tab_p324,
            text=(
                "固定 argv，不经过 shell，不接受路径或自定义参数；默认只预览，勾选确认后才执行。"
                "清理的是包管理器自己的下载缓存/内容寻址存储，后续安装可能需要联网重新下载；"
                "本工具无法回档这些缓存，deleted_anything 恒为 False。不会请求管理员权限。"
            ),
            anchor="w",
            justify="left",
            wraplength=1180,
            fg="#475467",
        ).pack(fill="x", pady=(3, 6))

        warn = tk.Label(
            self.tab_p324,
            text=(
                "注意：这是第三方命令执行面，不是隔离区；除这三个命令外，其余黄色规则只有只读路线，"
                "本页不提供任何删除或隔离按钮。"
            ),
            anchor="w",
            justify="left",
            wraplength=1180,
            bg="#FFFAEB",
            fg="#B54708",
            padx=10,
            pady=8,
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        warn.pack(fill="x", pady=(0, 8))

        picker = ttk.Frame(self.tab_p324)
        picker.pack(fill="x", pady=(0, 6))
        tk.Label(picker, text="管理器：", fg="#344054").pack(side="left")
        self.p324_manager_var = tk.StringVar(value=self._p324_manager)
        for manager, label in (("scoop", "Scoop"), ("yarn", "Yarn"), ("pnpm", "pnpm")):
            ttk.Radiobutton(
                picker,
                text=label,
                value=manager,
                variable=self.p324_manager_var,
                command=self._p324_manager_changed,
            ).pack(side="left", padx=(0, 10))

        info = ttk.Frame(self.tab_p324)
        info.pack(fill="x", pady=(0, 6))
        self.p324_state_var = tk.StringVar(value="正在读取缓存状态…")
        self.p324_script_var = tk.StringVar(value="脚本：—")
        self.p324_cache_var = tk.StringVar(value="缓存目录：—")
        self.p324_reason_var = tk.StringVar(value="")
        for var in (
            self.p324_state_var,
            self.p324_script_var,
            self.p324_cache_var,
            self.p324_reason_var,
        ):
            tk.Label(
                info,
                textvariable=var,
                anchor="w",
                justify="left",
                fg="#475467",
                font=("Microsoft YaHei UI", 9),
                wraplength=1180,
            ).pack(fill="x")

        actions = ttk.Frame(self.tab_p324)
        actions.pack(fill="x", pady=(4, 6))
        self.p324_refresh_btn = self._button(
            actions, "刷新状态", self._refresh_p324, bg="#475467", width=11
        )
        self.p324_refresh_btn.pack(side="left", padx=(0, 6))
        self.p324_preview_btn = self._button(
            actions, "预览命令", self._p324_preview, bg="#1D4ED8", width=11
        )
        self.p324_preview_btn.pack(side="left", padx=(0, 6))
        self.p324_confirm_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            actions,
            text="我明白这会清空当前管理器的缓存",
            variable=self.p324_confirm_var,
            command=self._p324_sync_run_state,
        ).pack(side="left", padx=(0, 12))
        self.p324_run_btn = self._button(
            actions,
            "执行清理",
            self._p324_run,
            bg="#B42318",
            width=12,
            state="disabled",
        )
        self.p324_run_btn.pack(side="left")

        frame, self.p324_output = self._make_text(self.tab_p324, height=9)
        frame.pack(fill="both", expand=True, pady=(0, 4))

        tk.Label(
            self.tab_p324,
            text="其余黄色规则：只读路线（不删除、不隔离）",
            fg="#0F172A",
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(4, 0))
        frame2, self.p324_route_text = self._make_text(self.tab_p324, height=9)
        frame2.pack(fill="both", expand=True)
        self._set_text(self.p324_route_text, "点击“刷新状态”读取只读路线。")
        if getattr(self, "_defer_probes", False):
            self.p324_state_var.set("正在后台探测开发缓存状态…")
            self.p324_script_var.set("脚本：探测中…")
            self.p324_cache_var.set("缓存目录：探测中…")
            self.p324_run_btn.configure(state="disabled")
            self._render_p324_routes()
        else:
            self._refresh_p324()

    def _render_p324_routes(self) -> None:
        try:
            routes = self.service.p324_route_map(measure=False)
        except Exception as exc:  # noqa: BLE001
            self._set_text(self.p324_route_text, f"读取路线失败：{type(exc).__name__}: {exc}")
            return
        lines: list[str] = []
        for route in routes.get("routes") or []:
            lines.append(f"== {route.get('title')}（{'、'.join(route.get('rules') or [])}）")
            for item in route.get("paths") or []:
                state = "存在" if item.get("exists") else "不存在"
                if not routes.get("measured"):
                    detail = "-" if not item.get("exists") else "大小未统计（见 p324-map）"
                else:
                    detail = (
                        f"{item.get('bytes')} 字节 / {item.get('files')} 个文件"
                        if item.get("exists")
                        else "-"
                    )
                lines.append(f"  路径：{item.get('path')}（{state}；{detail}）")
            lines.append(f"  为什么不由本工具执行：{route.get('why')}")
            lines.append(f"  建议：{route.get('advice')}")
        self._set_text(self.p324_route_text, "\n".join(lines) if lines else "没有可展示的路线。")

    def _apply_p324_status(self, status: dict[str, Any]) -> None:
        self._p324_status = status
        self.p324_state_var.set(
            f"可用：{'是' if status.get('available') else '否'}；"
            f"操作 ID：{status.get('operation_id')}"
        )
        script = status.get("script_path") or "未找到"
        node = status.get("node_path")
        self.p324_script_var.set(f"脚本：{script}" + (f"  node：{node}" if node else ""))
        cache = status.get("cache_path") or status.get("cache_note") or "未知"
        size = ""
        if status.get("cache_path"):
            size = f"  估算 {status.get('cache_bytes')} 字节 / {status.get('cache_files')} 个文件"
        self.p324_cache_var.set(f"缓存目录：{cache}{size}")
        reasons = status.get("reasons") or []
        self.p324_reason_var.set(
            "；".join(f"{item.get('code')}: {item.get('message')}" for item in reasons)
        )
        self._p324_sync_run_state()

    def _p324_manager_changed(self) -> None:
        self._p324_manager = str(self.p324_manager_var.get() or "pnpm")
        self._p324_status = {}
        self._refresh_p324()

    def _p324_sync_run_state(self) -> None:
        status = self._p324_status or {}
        busy = bool(self._p324_thread and self._p324_thread.is_alive())
        ready = bool(status.get("available")) and not bool(status.get("elevated"))
        confirmed = bool(self.p324_confirm_var.get())
        self.p324_run_btn.configure(
            state="normal" if ready and confirmed and not busy else "disabled"
        )
        if getattr(self, "p324_preview_btn", None) is not None:
            self.p324_preview_btn.configure(state="disabled" if busy else "normal")

    def _refresh_p324(self) -> None:
        manager = self._p324_manager
        try:
            status = self.service.p324_status(manager)
        except Exception as exc:  # noqa: BLE001
            self.p324_state_var.set(f"读取失败：{type(exc).__name__}: {exc}")
            return
        self._apply_p324_status(status)
        self._render_p324_routes()

    def _p324_render(self, result: dict[str, Any]) -> None:
        lines = [
            f"状态：{result.get('status')}  代码：{result.get('code')}",
            f"说明：{result.get('message')}",
        ]
        argv = result.get("argv") or []
        lines.append("命令：" + (" ".join(str(part) for part in argv) if argv else "（未解析到命令）"))
        if result.get("cache_path"):
            lines.append(f"缓存目录：{result.get('cache_path')}")
        if result.get("exit_code") is not None:
            lines.append(
                f"退出码：{result.get('exit_code')}  用时：{result.get('duration_ms')} ms"
            )
        if result.get("stdout_tail"):
            lines.append("")
            lines.append("stdout（末尾）：")
            lines.append(str(result["stdout_tail"]))
        if result.get("stderr_tail"):
            lines.append("")
            lines.append("stderr（末尾）：")
            lines.append(str(result["stderr_tail"]))
        lines.append("")
        lines.append("deleted_anything=False；包管理器内部删除它自己的缓存，不计入本工具文件删除。")
        self._set_text(self.p324_output, "\n".join(lines))

    def _p324_preview(self) -> None:
        try:
            result = self.service.p324_clean(self._p324_manager, apply=False)
        except Exception as exc:  # noqa: BLE001
            self._set_text(self.p324_output, f"预览失败：{type(exc).__name__}: {exc}")
            return
        self._p324_render(result)
        if result.get("status") == "planned":
            self._set_status("开发缓存预览完成：尚未执行任何命令。", "info")
        else:
            self._set_status(
                f"预览被拒绝：{result.get('code')} {result.get('message')}", "warn"
            )

    def _p324_run(self) -> None:
        if self._p324_thread is not None and self._p324_thread.is_alive():
            self._set_status("开发缓存命令正在运行；不会并发执行。", "warn")
            return
        if not bool(self.p324_confirm_var.get()):
            self._set_status("请先勾选“我明白这会清空当前管理器的缓存”。", "warn")
            return
        status = self._p324_status or self.service.p324_status(self._p324_manager)
        if not status.get("available"):
            self._set_status("当前管理器没有可用的官方命令；不能执行。", "warn")
            return
        if status.get("elevated"):
            self._set_status("当前进程已提升；P3.4 不允许在管理员进程中执行。", "warn")
            return
        manager = self._p324_manager
        result_queue: queue.Queue = queue.Queue()
        self._p324_queue = result_queue
        self.p324_run_btn.configure(state="disabled")
        self.p324_preview_btn.configure(state="disabled")
        self._set_status(f"正在执行 {manager} 官方缓存命令；不会重试。", "info")

        def worker() -> None:
            try:
                result = self.service.p324_clean(manager, apply=True, confirmed=True)
            except Exception as exc:  # noqa: BLE001 - report, never retry
                result = {
                    "status": "failed",
                    "code": "INTERNAL_ERROR",
                    "message": f"{type(exc).__name__}: {exc}",
                    "deleted_anything": False,
                }
            result_queue.put(result)

        self._p324_thread = threading.Thread(target=worker, name="p324-store", daemon=True)
        self._p324_thread.start()

    def _poll_p324(self) -> None:
        thread = self._p324_thread
        if thread is None or thread.is_alive():
            return
        self._p324_thread = None
        result: dict[str, Any] = {}
        if self._p324_queue is not None:
            try:
                result = self._p324_queue.get_nowait()
            except queue.Empty:
                result = {}
        self._p324_queue = None
        if not result:
            self._set_status("开发缓存命令结束，但没有返回结果；请刷新状态。", "error")
            self._refresh_p324()
            return
        self._p324_render(result)
        if result.get("status") == "completed":
            self._set_status("开发缓存命令已完成；不会重试。", "ok")
        else:
            self._set_status(
                f"开发缓存命令未成功：{result.get('code')} {result.get('message')}", "error"
            )
        self.p324_confirm_var.set(False)
        self._refresh_p324()

    def _refresh_p4(self, *, force: bool = False) -> None:
        try:
            data = self.service.p4_watermark()
        except Exception as exc:  # noqa: BLE001 - the tab must not crash the UI
            self.p4_status_label.configure(text=f"读取容量失败：{type(exc).__name__}: {exc}", fg="#B42318")
            return
        status = str(data.get("status") or "")
        text = str(data.get("status_text") or status or "未知")
        color = {"healthy": "#067647", "low": "#B54708", "critical": "#B42318"}.get(status, "#475467")
        self.p4_status_label.configure(text=f"C: 容量水位：{text}", fg=color)
        free = data.get("free_bytes")
        if not isinstance(free, int):
            self.p4_detail_label.configure(text=f"无法读取：{data.get('error') or '未知原因'}")
        else:
            self.p4_detail_label.configure(
                text=(
                    f"总量 {format_bytes(data.get('total_bytes'))}，可用 {format_bytes(free)}"
                    f"（{float(data.get('free_ratio') or 0.0) * 100:.1f}%）"
                )
            )
        limits = data.get("thresholds") or {}
        low_b = limits.get("low_bytes")
        critical_b = limits.get("critical_bytes")
        if isinstance(low_b, int) and isinstance(critical_b, int):
            self.p4_threshold_label.configure(
                text=f"阈值：偏低 < {format_bytes(low_b)}；危急 < {format_bytes(critical_b)}"
            )
        else:
            self.p4_threshold_label.configure(text="阈值：未知（读数不完整）")
        self.p4_advice_label.configure(text=f"建议：{data.get('advice')}")
        label = getattr(self, "watermark_label", None)
        if label is not None:
            try:
                label.configure(text=f"C: 水位 {text}", fg=color)
            except tk.TclError:
                pass
        mode = getattr(self, "p4_mode_var", None)
        if mode is not None:
            try:
                current = str(self.service.p4_mode().get("uninstall_mode") or "compare")
                if current != mode.get():
                    mode.set(current)
                label = getattr(self, "p4_mode_label", None)
                if label is not None:
                    label.configure(
                        text={
                            "baseline": "只记录基线，不再做对比",
                            "compare": "卸载后对比可用空间",
                            "report": "对比后自动写一份完整报告",
                        }.get(current, ""),
                        fg="#475467",
                    )
            except Exception:  # noqa: BLE001 - mode sync is best effort
                pass
        self._p4_refresh_list()

    def _p4_refresh_list(self) -> None:
        try:
            data = self.service.p4_snapshots(limit=8)
        except Exception:  # noqa: BLE001 - list refresh is best effort
            return
        lines = [f"最近快照（共 {data.get('total')} 条）：", ""]
        for item in data.get("entries") or []:
            lines.append(
                f"{item.get('taken_at')}  {str(item.get('kind')):<16}{str(item.get('status')):<9}"
                f"可用 {format_bytes(item.get('free_bytes'))}  {item.get('label', '')}"
            )
        if data.get("skipped_lines"):
            lines.extend(["", f"跳过损坏行：{data.get('skipped_lines')}"])
        self._set_text(self.p4_text, "\n".join(lines))

    def _p4_snapshot(self) -> None:
        try:
            result = self.service.p4_snapshot(label="GUI")
        except Exception as exc:  # noqa: BLE001
            self.p4_note_label.configure(text=f"记录失败：{type(exc).__name__}", fg="#B42318")
            return
        if result.get("status") == "recorded":
            entry = result.get("entry") or {}
            self.p4_note_label.configure(text=f"已记录快照 {entry.get('snapshot_id')}", fg="#067647")
            self._p4_refresh_list()
        else:
            self.p4_note_label.configure(
                text=f"未记录：{result.get('code') or result.get('status')}", fg="#B42318"
            )

    def _p4_mode_changed(self) -> None:
        mode = str(self.p4_mode_var.get() or "").strip()
        try:
            result = self.service.set_p4_mode(mode)
        except Exception as exc:  # noqa: BLE001
            self.p4_mode_label.configure(text=f"保存失败：{type(exc).__name__}", fg="#B42318")
            return
        text = {
            "baseline": "只记录基线，不再做对比",
            "compare": "卸载后对比可用空间",
            "report": "对比后自动写一份完整报告",
        }.get(str(result.get("uninstall_mode")), "")
        self.p4_mode_label.configure(text=text, fg="#067647")

    def _p4_uninstall_begin(self) -> None:
        app = (self.p4_app_var.get() or "").strip()
        if not app:
            self.p4_note_label.configure(text="先填写软件名称", fg="#B42318")
            return
        try:
            result = self.service.p4_uninstall_begin(app)
        except Exception as exc:  # noqa: BLE001
            self.p4_note_label.configure(text=f"记录失败：{type(exc).__name__}", fg="#B42318")
            return
        if result.get("status") == "recorded":
            base = result.get("baseline") or {}
            self.p4_note_label.configure(
                text=f"已记录卸载前基线：{app}（可用 {format_bytes(base.get('free_bytes'))}）", fg="#067647"
            )
            self._p4_refresh_list()
        else:
            self.p4_note_label.configure(
                text=f"未记录：{result.get('code') or result.get('status')}", fg="#B42318"
            )

    def _p4_uninstall_end(self) -> None:
        try:
            result = self.service.p4_uninstall_end()
        except Exception as exc:  # noqa: BLE001
            self.p4_note_label.configure(text=f"对比失败：{type(exc).__name__}", fg="#B42318")
            return
        if result.get("status") == "recorded":
            delta = result.get("free_delta")
            delta_text = f"{delta:+d} 字节" if isinstance(delta, int) else "未知"
            self.p4_note_label.configure(
                text=(
                    f"对比完成：{format_bytes(result.get('free_before'))} → "
                    f"{format_bytes(result.get('free_after'))}（{delta_text}）"
                ),
                fg="#067647",
            )
            self._p4_refresh_list()
            if result.get("uninstall_mode") == "report":
                self._p4_write_report(result)
        else:
            self.p4_note_label.configure(
                text=f"未记录：{result.get('code') or result.get('status')}", fg="#B42318"
            )

    def _p4_write_report(self, result: dict) -> None:
        try:
            from .full_report import build_report as _build, write_report as _write
            from .logs import default_data_dir

            stamp = str((result.get("after") or {}).get("snapshot_id") or "uninstall")
            target = default_data_dir() / "reports" / f"uninstall-{stamp}.md"
            written = _write(_build(self.service), target)
        except Exception as exc:  # noqa: BLE001
            self.p4_mode_label.configure(
                text=f"报告未写出：{type(exc).__name__}", fg="#B42318"
            )
            return
        self.p4_mode_label.configure(text=f"报告：{written}", fg="#067647")

    def _build_support_tab(self) -> None:
        tk.Label(
            self.tab_support,
            text="支持与诊断",
            anchor="w",
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(anchor="w")
        tk.Label(
            self.tab_support,
            text=(
                "诊断只在本机生成，默认脱敏，不联网、不上传、不包含文件内容。"
                "导出必须由你点击按钮并选择路径；日志最多保留 5 个文件、每个 2 MiB。"
            ),
            anchor="w",
            justify="left",
            fg="#475467",
            wraplength=1120,
        ).pack(anchor="w", pady=(2, 10))

        paths_box = ttk.LabelFrame(self.tab_support, text="数据与日志位置", padding=10)
        paths_box.pack(fill="x")
        self.support_paths = ttk.Label(
            paths_box, text="", anchor="w", justify="left", wraplength=1120
        )
        self.support_paths.pack(anchor="w")

        actions = ttk.Frame(self.tab_support)
        actions.pack(fill="x", pady=(10, 6))
        self.support_include_paths = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            actions,
            text="在诊断中包含完整路径（默认关闭；用户名仍会替换为 %USERNAME%）",
            variable=self.support_include_paths,
        ).pack(side="left", padx=(0, 12))
        self._button(actions, "刷新", self._refresh_support, width=8).pack(side="left", padx=(0, 6))
        self._button(actions, "预览诊断", self._preview_diagnostics, width=10).pack(
            side="left", padx=(0, 6)
        )
        self._button(actions, "导出 JSON", self._export_diagnostics, width=10).pack(
            side="left", padx=(0, 6)
        )
        self._button(actions, "导出完整报告", self._export_full_report, width=12).pack(
            side="left", padx=(0, 6)
        )
        self._button(
            actions,
            "打开数据目录",
            lambda: self._open_support_dir(default_data_dir()),
            bg="#475467",
            width=12,
        ).pack(side="left", padx=(0, 6))
        self._button(
            actions,
            "打开日志目录",
            lambda: self._open_support_dir(Path(log_status()["dir"])),
            bg="#475467",
            width=12,
        ).pack(side="left")

        frame, text = self._make_text(self.tab_support, height=24)
        frame.pack(fill="both", expand=True)
        self.support_text = text
        self._set_text(
            text,
            "诊断预览尚未生成。\n\n"
            "点击“预览诊断”查看 JSON；确认脱敏内容后再点击“导出 JSON”。\n"
            "退出程序不会删除隔离区；删除程序目录也不会删除数据目录。",
        )
        self._refresh_support()

    def _refresh_support(self) -> None:
        try:
            info = self.service.describe()
        except Exception as exc:  # noqa: BLE001 - support page must not crash
            self.support_paths.configure(text=f"读取数据目录失败：{type(exc).__name__}: {exc}")
            return
        logs = info.get("logs") or log_status()
        files = logs.get("files") or []
        total = int(logs.get("total_bytes", 0) or 0)
        self.support_paths.configure(
            text=(
                f"数据目录：{default_data_dir()}\n"
                f"日志目录：{logs.get('dir', '')}\n"
                f"日志文件：{len(files)} 个 · 合计 {format_bytes(total)} · "
                f"上限 {int(logs.get('max_files', 5))} 个 × {format_bytes(int(logs.get('max_bytes', 0)))}"
            )
        )

    def _preview_diagnostics(self) -> None:
        try:
            self._support_report = build_diagnostics(
                self.service, include_paths=bool(self.support_include_paths.get())
            )
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"生成诊断失败：{type(exc).__name__}: {exc}", "error")
            return
        self._set_text(self.support_text, render_preview(self._support_report))
        self._set_status("诊断预览已生成：未写盘、未联网；确认后再导出。", "ok")
        self._refresh_support()

    def _export_full_report(self) -> None:
        initial = f"CleanTool-report-{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
        target = filedialog.asksaveasfilename(
            parent=self,
            title="导出完整报告（含本机路径）",
            defaultextension=".md",
            initialfile=initial,
            filetypes=[("Markdown", "*.md"), ("JSON", "*.json"), ("所有文件", "*.*")],
        )
        if not target:
            return
        try:
            report = build_full_report(self.service)
            written = write_full_report(report, target)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"导出完整报告失败：{type(exc).__name__}: {exc}", "error")
            return
        self._set_status(f"完整报告已写入：{written}（含本机路径，外发请改用诊断 JSON）", "ok")

    def _export_diagnostics(self) -> None:
        # Always rebuild with the current include_paths toggle so stale previews
        # cannot leak or omit paths after the user changes the checkbox.
        self._preview_diagnostics()
        report = self._support_report
        if report is None:
            return
        initial = f"CleanTool-diagnostics-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        target = filedialog.asksaveasfilename(
            parent=self,
            title="导出脱敏诊断 JSON",
            defaultextension=".json",
            initialfile=initial,
            filetypes=[("JSON", "*.json"), ("所有文件", "*.*")],
        )
        if not target:
            return
        try:
            written = write_diagnostics(report, target)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"导出诊断失败：{type(exc).__name__}: {exc}", "error")
            return
        self._set_status(f"诊断已脱敏导出：{written}", "ok")

    def _open_support_dir(self, directory: Path) -> None:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            os.startfile(str(directory))  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"打开目录失败：{type(exc).__name__}: {exc}", "error")

    # ------------------------------------------------------------------
    # refresh / polling
    # ------------------------------------------------------------------
    def _refresh_header(self) -> None:
        try:
            info = self.service.describe()
        except Exception as exc:  # noqa: BLE001
            self.rules_badge.configure(text=f"规则信息读取失败：{exc}")
            return
        rules = info.get("rules", {})
        counts = rules.get("counts", {})
        version = rules.get("version", "")
        rules_hash = str(rules.get("hash", ""))
        self.rules_badge.configure(
            text=(
                f"规则 {version} · {rules_hash[:14]} · "
                f"红 {counts.get('red', 0)} / 黄 {counts.get('yellow', 0)} / "
                f"绿 {counts.get('green', 0)} · 工具 {info.get('tool_version', '')}"
            )
        )
        self.footer_label.configure(
            text="扫描只读 · 无任意路径删除入口 · 清理/回档/释放需显式确认 · 官方维护仅固定 DISM/DO · npm/pip 仅官方命令 · P3"
        )

    def _refresh_all(self) -> None:
        try:
            self._summary = self.service.summary()
        except Exception as exc:  # noqa: BLE001
            self._summary = {}
            self._set_status(f"读取摘要失败：{type(exc).__name__}: {exc}", "error")
        source = self._summary.get("source", "none")
        self._displayed_scan_id = str(self._summary.get("scan_id") or "") if source != "none" else ""
        self._refresh_overview()
        self._refresh_banner()
        self._refresh_progress(self.service.status())
        self._refresh_page()
        self._refresh_top()
        self._refresh_occupancy()
        self._refresh_header()
        if str(self.notebook.select()) == str(self.tab_dashboard):
            self._refresh_dashboard(force=True)

    def _refresh_overview(self) -> None:
        summary = self._summary or {}
        by_tier = summary.get("by_tier")
        totals = summary.get("totals") or {}
        if not by_tier:
            self.scope_label.configure(text="扫描范围：等待扫描。未扫描的区不会显示为 0。")
            for tier in TIER_ORDER:
                value, sub = self.card_labels[tier]
                value.configure(text="—")
                sub.configure(text="等待扫描")
            self.candidate_value.configure(text="—")
            self.candidate_sub.configure(text="等待扫描")
            state = summary.get("status", "no_result")
            if state == "running":
                text = (
                    "首次扫描中。\n"
                    "按设计不显示 0 B / 0 文件，等扫描完成后才发布第一份完整结果。\n"
                    "窗口预算为 2 秒；超过后会继续后台扫描。"
                )
            elif summary.get("last_error"):
                text = (
                    "扫描失败，未发布任何结果。\n\n"
                    f"{summary.get('last_error')}\n\n"
                    "上次完整结果不会被替换；可检查索引目录权限后点击“重新扫描”。"
                )
            elif state == "no_result":
                text = "还没有扫描结果。点击“重新扫描”开始一次只读扫描。"
            else:
                text = f"暂无数据（状态：{state}）。"
            self._set_text(self.overview_text, text)
            return

        partial = summary.get("coverage") == "partial"
        prefix = "≥ " if partial else ""
        scope = summary.get("scope_tiers")
        scope = scope if isinstance(scope, list) else []
        scope_known = bool(scope)
        scope_desc = _scan_scope_description(summary)
        self.scope_label.configure(
            text=(
                f"扫描范围：{scope_desc}。"
                "未扫描的区显示“未扫描”，不是 0；需要四区占用请看“全盘占用索引”。"
            )
        )
        for tier in TIER_ORDER:
            value, sub = self.card_labels[tier]
            value_text, sub_text, muted = tier_card_state(tier, summary)
            value.configure(text=value_text, fg="#667085" if muted else "#101828")
            sub.configure(text=sub_text)
        candidate_bytes = int(totals.get("candidate_bytes", 0))
        candidate_files = int(totals.get("candidate_files", 0))
        if not scope_known or "green" not in scope:
            self.candidate_value.configure(text="未扫描")
            self.candidate_sub.configure(text="本次扫描不覆盖绿色候选区")
        else:
            self.candidate_value.configure(text=prefix + format_bytes(candidate_bytes))
            self.candidate_sub.configure(text=f"{candidate_files:,} 个绿色候选文件")

        source_label = {
            "scan": "本次扫描",
            "cache": f"上次完整缓存（{_format_age(summary.get('cache_age_s'))}）",
            "index": "本机索引",
        }.get(summary.get("source"), summary.get("source", ""))
        coverage = summary.get("coverage", "")
        coverage_text = "完整" if coverage == "complete" else "不完整（已测得下限）"
        lines = [
            f"数据来源：{source_label}",
            f"扫描 ID：{summary.get('scan_id', '')}",
            f"完成时间：{_format_time(summary.get('scanned_at', ''))}    "
            f"用时：{format_duration(float(summary.get('duration_s', 0)))}",
            f"扫描范围：{scope_desc}",
            f"规则版本：{summary.get('rules', {}).get('version', '')}    "
            f"hash：{str(summary.get('rules', {}).get('hash', ''))[:20]}",
            f"覆盖：{coverage_text}    拒绝目录：{int(summary.get('denied_dirs', 0)):,}    "
            f"错误：{int(totals.get('errors', 0)):,}    跳过重解析：{int(totals.get('reparse_skipped', 0)):,}",
            f"逐文件索引：{summary.get('index_path') or '不可用（当前只有摘要）'}",
            "",
            "边界：扫描只读，deleted_anything=false；清理/回档/释放需显式确认；未知区永不计入候选。",
        ]
        warnings = summary.get("warnings") or []
        if warnings:
            lines.append("")
            lines.append("缓存提示：")
            for warning in warnings:
                lines.append(f"- {self._warning_text(warning)}")
        if summary.get("scan_state") == "running":
            lines.append("")
            lines.append("后台扫描进行中：当前显示的是上一次完整结果，不会被半份数据替换。")
        if summary.get("last_error"):
            lines.append("")
            lines.append(f"最近错误：{summary.get('last_error')}")
        self._set_text(self.overview_text, "\n".join(lines))

    def _warning_text(self, warning: str) -> str:
        mapping = {
            "rules_version_changed": "上次缓存使用旧规则版本，仅作参考；本次扫描会更新。",
            "rules_hash_changed": "规则内容与上次缓存不同，缓存仅作参考。",
            "scanned_roots_changed": "扫描范围与上次不同，缓存仅作参考。",
            "scanned_root_missing": "上次扫描中的某些目录已不存在。",
        }
        return mapping.get(warning, warning)

    def _refresh_banner(self) -> None:
        if not self._data_dir_ok:
            text = str(
                self._preflight.get("message")
                or "数据目录不可写，扫描已禁用；请检查 %LOCALAPPDATA%\\CleanTool 的写权限。"
            )
            self.cache_banner.configure(text=text, bg="#FEE2E2", fg="#991B1B")
            return
        summary = self._summary or {}
        status = self.service.status()
        busy = bool(status.get("busy"))
        has_data = bool(summary.get("by_tier"))
        warnings = summary.get("warnings") or []
        if not has_data:
            if busy:
                elapsed = max(0, int(time.monotonic() - self._startup_started))
                text = f"首次扫描中（已用 {elapsed} 秒） · 范围 绿色候选 · 不显示 0 B / 0 文件"
                bg, fg = "#E2E8F0", "#1F2937"
            elif summary.get("last_error"):
                text = f"扫描失败：{summary.get('last_error')}"
                bg, fg = "#FEE2E2", "#991B1B"
            else:
                text = "尚无扫描结果"
                bg, fg = "#E2E8F0", "#1F2937"
        elif busy:
            if self._budget_expired:
                text = "正在更新：后台扫描超过 2 秒，继续显示上次完整结果；可取消。"
            else:
                text = "正在更新：后台扫描中，当前显示上次完整结果。"
            bg, fg = "#FEF3C7", "#92400E"
        else:
            source = summary.get("source")
            if source == "cache":
                text = (
                    f"上次扫描于 {_format_age(summary.get('cache_age_s'))} · "
                    f"范围 {_scan_scope_short(summary)} · 覆盖 {summary.get('coverage', '')}"
                )
            elif source == "scan":
                text = (
                    f"本次扫描完成 · 范围 {_scan_scope_short(summary)} · "
                    f"覆盖 {summary.get('coverage', '')}"
                )
            else:
                text = f"数据来源：{source}"
            if summary.get("coverage") == "partial":
                bg, fg = "#FFEDD5", "#9A3412"
            else:
                bg, fg = "#DCFCE7", "#166534"
        if warnings:
            text += " · 缓存使用了旧规则/旧范围"
            if not busy:
                bg, fg = "#FEF3C7", "#92400E"
        self.cache_banner.configure(text=text, bg=bg, fg=fg)

    def _refresh_progress(self, status: dict[str, Any]) -> None:
        state = status.get("state", "idle")
        progress = status.get("progress") or {}
        if state in ("running", "cancelling"):
            roots_total = int(progress.get("roots_total", 0) or 0)
            roots_done = int(progress.get("roots_done", 0) or 0)
            files = int(progress.get("files", 0) or 0)
            elapsed = float(progress.get("elapsed_s", 0.0) or 0.0)
            if roots_total > 0:
                self.progress.configure(maximum=roots_total, value=min(roots_done, roots_total))
            else:
                self.progress.configure(maximum=100, value=0)
            if state == "cancelling":
                self.progress_label.configure(text="正在取消…")
            else:
                self.progress_label.configure(
                    text=f"扫描中 · 根 {roots_done}/{roots_total} · 文件 {files:,} · {elapsed:.0f}s"
                )
            self.btn_cancel.configure(state="normal")
            self.btn_rescan.configure(state="disabled")
            self.btn_occupancy.configure(state="disabled")
        else:
            self.progress_label.configure(text="空闲" if status.get("has_result") else "未开始")
            if status.get("last_status") == "complete":
                self.progress.configure(value=self.progress.cget("maximum"))
            self.btn_cancel.configure(state="disabled")
            scan_state = "normal" if self._data_dir_ok else "disabled"
            self.btn_rescan.configure(state=scan_state)
            self.btn_occupancy.configure(state=scan_state)

    def _start_startup_probes(self) -> None:
        if self._closing:
            return
        manager = self._p324_manager

        def probe_pip() -> None:
            try:
                data = self._p322_pip_service.status()
                self._startup_probe_queue.put(("p322_pip", data, None))
            except Exception as exc:  # noqa: BLE001
                self._startup_probe_queue.put(("p322_pip", None, exc))

        def probe_p323() -> None:
            try:
                preview = self.service.p323_preview()
                status = self.service.p323_status()
                self._startup_probe_queue.put(("p323", (preview, status), None))
            except Exception as exc:  # noqa: BLE001
                self._startup_probe_queue.put(("p323", None, exc))

        def probe_p324() -> None:
            try:
                data = self.service.p324_status(manager)
                self._startup_probe_queue.put(("p324", (manager, data), None))
            except Exception as exc:  # noqa: BLE001
                self._startup_probe_queue.put(("p324", None, exc))

        for name, target in (
            ("probe-pip", probe_pip),
            ("probe-p323", probe_p323),
            ("probe-p324", probe_p324),
        ):
            threading.Thread(target=target, name=name, daemon=True).start()

    def _drain_startup_probes(self) -> None:
        while True:
            try:
                kind, payload, exc = self._startup_probe_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "p322_pip":
                if exc is not None:
                    self.p322_pip_state_var.set(f"读取 pip 状态失败：{type(exc).__name__}: {exc}")
                    self.p322_pip_run_btn.configure(state="disabled")
                elif isinstance(payload, dict):
                    self._apply_p322_pip_status(payload)
            elif kind == "p323":
                if exc is not None:
                    self.p323_env_label.configure(
                        text=f"读取 DO 状态失败：{type(exc).__name__}: {exc}", fg="#B42318"
                    )
                elif isinstance(payload, tuple):
                    preview, status = payload
                    self._apply_p323_data(preview, status, force=True)
            elif kind == "p324":
                if exc is not None:
                    self.p324_state_var.set(f"读取失败：{type(exc).__name__}: {exc}")
                elif isinstance(payload, tuple):
                    mgr, data = payload
                    if mgr == self._p324_manager and isinstance(data, dict):
                        self._apply_p324_status(data)

    def _poll(self) -> None:
        if self._closing:
            return
        try:
            self._drain_startup_probes()
            self._poll_p2_action()
            self._poll_p322()
            self._poll_p322_pip()
            self._poll_p324()
            self._refresh_p3_runtime()
            self._refresh_p323_runtime()
            status = self.service.status()
            self._refresh_progress(status)
            self._refresh_banner()
            last_error = str(status.get("last_error") or "")
            if last_error and last_error != self._last_seen_error:
                self._last_seen_error = last_error
                self._refresh_all()
                self._set_status(f"扫描失败：{last_error}", "error")
            last = status.get("last_outcome") or {}
            last_id = str(last.get("scan_id") or "")
            if (
                status.get("state") == "idle"
                and last_id
                and last_id not in self._handled_outcomes
                and (last.get("mode") == P2_MODE or last_id != self._displayed_scan_id)
            ):
                self._handled_outcomes.add(last_id)
                if last.get("mode") == P2_MODE:
                    self._on_p2_scan_done(last)
                elif last.get("status") == "complete":
                    self._budget_expired = False
                    self._refresh_all()
                    self._set_status(
                        f"扫描完成（只读）：{last_id} · 覆盖 {last.get('coverage', '')}", "ok"
                    )
                else:
                    self._set_status(
                        f"扫描未完成：{last.get('status', 'error')}；上次结果未被替换。", "error"
                    )
                    self._refresh_banner()
            occ = status.get("last_occupancy_outcome") or {}
            occ_id = str(occ.get("scan_id") or "")
            if (
                status.get("state") == "idle"
                and occ_id
                and occ_id not in self._handled_occ_outcomes
            ):
                self._handled_occ_outcomes.add(occ_id)
                if occ.get("status") == "complete":
                    self._budget_expired = False
                    self._refresh_occupancy(force=True)
                    coverage = occ.get("coverage", "")
                    self._set_status(
                        f"全盘占用统计完成（只读）：{occ_id} · 覆盖 {coverage}；所有记录不可删除。",
                        "ok",
                    )
                else:
                    self._set_status(
                        f"全盘占用统计未完成：{occ.get('status', 'error')}；上次索引未被替换。",
                        "error",
                    )
        except Exception as exc:  # noqa: BLE001 - polling must not kill the UI
            self._set_status(f"状态轮询失败：{type(exc).__name__}: {exc}", "error")
        finally:
            if not self._closing:
                self._poll_after = self.after(200, self._poll)

    # -- data directory preflight ------------------------------------------
    def _apply_preflight(self) -> bool:
        runner = getattr(self.service, "data_dir_preflight", None)
        if runner is None:
            self._data_dir_ok = True
            return True
        try:
            result = runner(refresh=True)
        except Exception as exc:  # noqa: BLE001 - startup must not crash the UI
            result = {
                "ok": False,
                "message": f"数据目录预检失败：{type(exc).__name__}: {exc}",
                "checks": [],
            }
        was_ok = self._data_dir_ok
        self._preflight = result if isinstance(result, dict) else {}
        self._data_dir_ok = bool(self._preflight.get("ok"))
        if self._data_dir_ok and not was_ok:
            for name in ("btn_rescan", "btn_occupancy"):
                button = getattr(self, name, None)
                if button is not None:
                    try:
                        button.configure(state="normal")
                    except tk.TclError:
                        pass
            for refresh in ("_refresh_p2_policy", "_refresh_p321_policy"):
                method = getattr(self, refresh, None)
                if method is not None:
                    try:
                        method()
                    except Exception:  # noqa: BLE001 - recovery must not crash
                        pass
        if not self._data_dir_ok:
            for name in ("btn_rescan", "btn_occupancy", "p2_scan_btn", "p321_scan_btn"):
                button = getattr(self, name, None)
                if button is not None:
                    try:
                        button.configure(state="disabled")
                    except tk.TclError:
                        pass
            message = str(self._preflight.get("message") or "数据目录不可写，扫描已禁用。")
            self._set_status(message, "error")
        return self._data_dir_ok

    def _scan_allowed(self) -> bool:
        if self._apply_preflight():
            return True
        self._refresh_banner()
        return False

    def _startup_scan(self) -> None:
        if self._closing:
            return
        if not self._data_dir_ok:
            self._refresh_banner()
            return
        self._last_seen_error = ""
        result = self.service.start_candidate_scan()
        if result.get("status") == "started":
            self._startup_started = time.monotonic()
            self._budget_expired = False
            self._schedule_budget()
            self._set_status("首次只读扫描已开始；不会删除任何文件。", "info")
        else:
            self._set_status(f"自动扫描未开始：{result.get('message', '')}", "warn")
        self._refresh_banner()

    def _start_scan(self) -> None:
        if not self._scan_allowed():
            return
        self._last_seen_error = ""
        result = self.service.start_candidate_scan()
        if result.get("status") == "started":
            self._startup_started = time.monotonic()
            self._budget_expired = False
            self._schedule_budget()
            self._set_status("只读扫描已开始；不会删除任何文件。", "info")
        else:
            self._set_status(f"无法开始扫描：{result.get('message', '')}", "warn")
        self._refresh_banner()

    def _schedule_budget(self) -> None:
        if self._budget_after is not None:
            try:
                self.after_cancel(self._budget_after)
            except tk.TclError:
                pass
        self._budget_after = self.after(2000, self._on_budget)

    def _on_budget(self) -> None:
        self._budget_after = None
        if self._closing:
            return
        if self.service.status().get("busy"):
            self._budget_expired = True
            self._refresh_banner()

    def _cancel_scan(self) -> None:
        if self.service.cancel_scan():
            self._set_status("已请求取消；取消后不会发布半份结果。", "warn")
        else:
            self._set_status("当前没有可取消的扫描。", "info")
        self._refresh_banner()

    def _sync_rulepack_label(self) -> None:
        label = getattr(self, "rule_pack_label", None)
        if label is None:
            return
        try:
            data = self.service.rulepack_status()
        except Exception:  # noqa: BLE001 - label sync is best effort
            return
        if data.get("active"):
            label.configure(
                text=f"离线包：{data.get('name') or '未命名'}（{data.get('entries')} 条，重启后生效）",
                fg="#067647",
            )
        else:
            label.configure(text="离线包：未应用", fg="#475467")

    def _import_rulepack(self) -> None:
        from tkinter import filedialog

        from .rulepack import RulePackError

        path = filedialog.askopenfilename(
            title="选择离线规则包",
            filetypes=[("规则包 JSON", "*.json"), ("全部文件", "*.*")],
        )
        if not path:
            return
        try:
            result = self.service.apply_rulepack(path)
        except RulePackError as exc:
            self.rule_pack_label.configure(text=f"导入失败：{exc.code}", fg="#B42318")
            return
        except Exception as exc:  # noqa: BLE001
            self.rule_pack_label.configure(text=f"导入失败：{type(exc).__name__}", fg="#B42318")
            return
        self.rule_pack_label.configure(
            text=f"已导入 {result.get('entries')} 条，下次启动生效", fg="#067647"
        )

    def _clear_rulepack(self) -> None:
        try:
            self.service.clear_rulepack()
        except Exception as exc:  # noqa: BLE001
            self.rule_pack_label.configure(text=f"清除失败：{type(exc).__name__}", fg="#B42318")
            return
        self.rule_pack_label.configure(text="离线包：已清除（下次启动生效）", fg="#475467")

    def _reload_rules(self) -> None:
        result = self.service.reload_rules()
        if result.get("status") == "reloaded":
            self._set_status(f"规则已更新到 {result.get('active_version', '')}。", "ok")
            self._refresh_header()
            self._populate_rules()
            self._refresh_p2_policy()
            self._refresh_p321_policy()
            self._sync_rulepack_label()
            self._refresh_all()
        else:
            if result.get("code") == "SCAN_IN_PROGRESS":
                active = result.get("active_version", "")
                message = f"规则更新已拒绝：扫描进行中，仍在使用版本 {active}"
                self._set_status(message, "error")
                self.cache_banner.configure(text=message, bg="#FEE2E2", fg="#991B1B")
            else:
                self._set_status(
                    f"规则加载失败：{result.get('code', '')} {result.get('message', '')}", "error"
                )

    def _on_tab_changed(self, _event=None) -> None:
        try:
            current = self.notebook.select()
        except tk.TclError:
            return
        if current == str(self.tab_clean):
            if self._p2_scan_id:
                self._load_p2_candidates()
        elif current == str(self.tab_files):
            self._refresh_page()
        elif current == str(self.tab_top):
            self._refresh_top()
        elif current == str(self.tab_occupancy):
            self._refresh_occupancy(force=True)
        elif current == str(self.tab_p32):
            self._p32_load_last()
        elif current == str(self.tab_p321):
            self._refresh_p321_policy()
        elif current == str(self.tab_p322):
            self._refresh_p322()
        elif current == str(self.tab_p322_pip):
            if not self._p322_pip_status:
                self._refresh_p322_pip()
        elif current == str(self.tab_dashboard):
            self._refresh_dashboard(force=True)
        elif current == str(self.tab_official):
            self._refresh_p3(force=True)
        elif current == str(self.tab_p323):
            self._refresh_p323(force=True)
        elif current == str(self.tab_p4):
            self._refresh_p4()
        elif current == str(self.tab_p324):
            if not self._p324_status:
                self._refresh_p324()
        elif current == str(self.tab_rules):
            self._populate_rules()
            self._sync_rulepack_label()
        elif current == str(self.tab_overview):
            self._refresh_overview()
        elif current == str(self.tab_support):
            self._refresh_support()

    def _set_status(self, text: str, level: str = "info") -> None:
        colors = {
            "info": "#E5E7EB",
            "ok": "#6EE7B7",
            "warn": "#FCD34D",
            "error": "#FCA5A5",
        }
        self.status_label.configure(text=text, fg=colors.get(level, colors["info"]))

    # ------------------------------------------------------------------
    # shutdown
    # ------------------------------------------------------------------
    def _on_close(self) -> None:
        try:
            p3 = self.service.p3_status()
        except Exception:  # noqa: BLE001 - closing must not fail because of P3
            p3 = {}
        if p3.get("running"):
            self._set_status(
                "DISM 正在运行：关闭窗口不会停止已提升的 DISM。请等待它结束；完成后可再关闭。",
                "warn",
            )
            return
        try:
            p323 = self.service.p323_status()
        except Exception:  # noqa: BLE001 - closing must not fail because of P3.2.3
            p323 = {}
        if p323.get("running"):
            self._set_status(
                "DO 清理正在运行：关闭窗口不会停止已提升的 powershell.exe。请等待它结束；完成后可再关闭。",
                "warn",
            )
            return
        for attr, label in (
            ("_p322_thread", "npm 缓存命令"),
            ("_p322_pip_thread", "pip 缓存命令"),
            ("_p324_thread", "开发缓存命令"),
        ):
            worker = getattr(self, attr, None)
            if worker is not None and worker.is_alive():
                self._set_status(f"{label}正在运行，请等待其结束后再关闭窗口。", "warn")
                return
        self._closing = True
        for attr in ("_poll_after", "_budget_after"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)
        try:
            self.service.cancel_scan()
        except Exception:  # noqa: BLE001 - shutdown must not block
            pass
        self.destroy()


def main() -> None:
    setup_logging()
    if os.environ.get("CLEANTOOL_LEGACY_GUI") == "1":
        app = CleanToolApp()
    else:
        from .consumer_gui import ConsumerCleanToolApp

        app = ConsumerCleanToolApp()
    app.mainloop()


if __name__ == "__main__":
    main()

"""Beginner-friendly 4-section desktop GUI for CleanTool.

Layout:
  Left sidebar (4 clear sections):
    1. 空间总览   — C: disk free/used overview, one-click scan, large files & folders
    2. 清理文件   — selectable safe cache files with plain-Chinese explanations
                    (这是什么 / 删了会怎样 / 能不能删) + side-by-side
                    「放入暂存箱（可找回）」 and 「永久删除」 buttons
    3. 恢复区     — unified recycle/stash box with expired-item banner,
                    one-click restore, and risk-confirmed permanent delete
    4. 设置与说明 — 1/3/7-day retention (max 7 days), quota, optional EFS,
                    advanced tools (DISM / DO / dev caches / uninstall compare),
                    and beginner guide + privacy statement.

This module contains zero filesystem move or deletion primitives; every action
goes through ScanService.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Optional

from .full_report import build_report, write_report
from .indexer import TOOL_VERSION, ScanOptions
from .occupancy import OccupancyOptions
from .p3 import P3_OPERATION_ID
from .p322 import NpmCacheService
from .p322_pip import PipCacheService
from .p323 import P323_OPERATION_ID
from .service import ScanService, ServiceError
from .settings import GIB, MIB, QUOTA_CHOICES, RETENTION_CHOICES
from .shortcuts import (
    APP_USER_MODEL_ID,
    create_desktop_shortcut,
    create_start_menu_shortcut,
    resolve_icon_path,
)

# ---------------------------------------------------------------------------
# Theme palette (clean, light modern Windows desktop style)
# ---------------------------------------------------------------------------
BG_CANVAS = "#F4F6F9"
BG_SIDEBAR = "#FFFFFF"
BG_CARD = "#FFFFFF"
BG_SUBTLE = "#F8FAFC"
BG_HOVER = "#EFF6FF"
BG_BANNER_WARN = "#FEF3C7"
BG_BANNER_INFO = "#EFF6FF"
BG_BADGE_SAFE = "#ECFDF5"
BG_BADGE_WARN = "#FFFBEB"
BG_BADGE_PROT = "#F1F5F9"
BG_BADGE_DANGER = "#FEF2F2"

BORDER_SUBTLE = "#E2E8F0"
BORDER_WARN = "#F59E0B"

TEXT_PRIMARY = "#0F172A"
TEXT_SECONDARY = "#475569"
TEXT_MUTED = "#64748B"
TEXT_WARN = "#92400E"
TEXT_SAFE = "#047857"
TEXT_DANGER = "#B91C1C"

ACCENT_PRIMARY = "#2563EB"
ACCENT_PRIMARY_HOVER = "#1D4ED8"
ACCENT_STASH = "#0F766E"
ACCENT_STASH_HOVER = "#115E59"
ACCENT_DANGER = "#DC2626"
ACCENT_DANGER_HOVER = "#B91C1C"

FONT_FAMILY = "Microsoft YaHei UI"

DEV_CACHE_MANAGERS = ("npm", "pip", "scoop", "yarn", "pnpm")

DEV_CACHE_GUIDES: dict[str, dict[str, str]] = {
    "npm": {
        "title": "npm（Node.js / 前端开发包缓存）",
        "who": "写网页、前端或 Node.js 代码的开发者（普通办公/游戏用户一般没有，可忽略）。",
        "what": "保存 npm install 下载过的开源代码压缩包缓存，避免重复下载。",
        "impact": "清理后不影响电脑里已经写好的项目和已安装工具，只是下次装新依赖时需要重新联网下载。",
    },
    "pip": {
        "title": "pip（Python 安装包缓存）",
        "who": "使用 Python 写程序、跑脚本或 AI 工具的用户（普通用户一般没有，可忽略）。",
        "what": "保存 pip install 下载过的 Python 安装包（.whl / .tar.gz）缓存副本。",
        "impact": "清理后完全不影响已经安装好的 Python 和各类扩展库，仅下次重新安装库时会重新下载。",
    },
    "scoop": {
        "title": "scoop（Windows 命令行软件管理器缓存）",
        "who": "用 Scoop 命令行安装工具软件的进阶用户（普通用户一般没有，可忽略）。",
        "what": "保存 Scoop 以前下载软件时留下的历史安装包压缩文件。",
        "impact": "清理后不影响已经装好的软件运行，只是重装旧版本时需要重新下载安装包。",
    },
    "yarn": {
        "title": "yarn（前端 Yarn 包管理器缓存）",
        "who": "使用 Yarn 管理前端项目依赖的开发者（普通用户可忽略）。",
        "what": "保存 Yarn 下载过的项目依赖包全局离线副本。",
        "impact": "清理后不影响现有项目运行，仅下次新建项目或重新拉取依赖时会重新下载。",
    },
    "pnpm": {
        "title": "pnpm（前端 pnpm 全局存储裁剪）",
        "who": "使用 pnpm 的前端开发者（普通用户可忽略）。",
        "what": "清理 pnpm 全局存储中已经没有任何项目引用的“孤儿”旧版本依赖包。",
        "impact": "调用官方 pnpm store prune 安全裁剪，不影响正在使用的项目，可回收大量重复依赖空间。",
    },
}

UPDATE_CHANNEL_LABELS: dict[str, str] = {
    "stable": "正式版（推荐）",
    "beta": "测试版（抢先体验）",
    "canary": "尝鲜版（开发预览）",
}

CATEGORY_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("all", "全部分类", ()),
    ("temp", "系统与临时文件", ("temp", "windows_temp", "logs", "crash", "system", "update")),
    ("browser", "浏览器缓存", ("browser", "browser_cache", "web")),
    ("app", "聊天与软件缓存", ("app", "app_cache", "chat", "office", "media", "store")),
    ("graphics", "显卡与缩略图缓存", ("gpu", "shader", "thumbnail", "icon", "cache")),
)

QUOTA_LABELS: tuple[tuple[int, str], ...] = (
    (512 * MIB, "512 MB"),
    (1 * GIB, "1 GB"),
    (2 * GIB, "2 GB"),
    (5 * GIB, "5 GB（推荐）"),
    (10 * GIB, "10 GB"),
    (0, "不限制"),
)

UNINSTALL_MODE_LABELS: dict[str, str] = {
    "baseline": "仅记录卸载前基线",
    "compare": "卸载前后空间对比（推荐）",
    "report": "对比并自动生成完整报告",
}

PAGE_SIZE = 200


# ---------------------------------------------------------------------------
# Pure formatting & display helpers (no red/yellow/green jargon)
# ---------------------------------------------------------------------------
def format_bytes(size: int | float | None) -> str:
    value = max(0.0, float(size or 0))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}" if value < 100 else f"{value:.0f} {unit}"
        value /= 1024.0
    return "0 B"


def friendly_status_for_tier(tier: str, *, can_clean: bool = False) -> str:
    t = str(tier or "").lower()
    if t == "green":
        return "可安全清理" if can_clean else "已知缓存"
    if t == "yellow":
        return "建议核对"
    if t == "red":
        return "系统关键 · 已保护"
    return "个人或未知 · 已保护"


def friendly_category_label(category: str, rule_title: str = "") -> str:
    text = f"{category} {rule_title}".lower()
    if any(k in text for k in ("edge", "chrome", "firefox", "brave", "opera", "browser", "浏览器")):
        return "浏览器缓存"
    if any(k in text for k in ("shader", "gpu", "nvidia", "amd", "directx", "d3d", "thumb", "缩略图", "图标", "显卡")):
        return "显卡与缩略图缓存"
    if any(k in text for k in ("temp", "tmp", "log", "crash", "dump", "wer", "临时", "日志", "崩溃")):
        return "系统与临时文件"
    if any(k in text for k in ("wechat", "qq", "dingtalk", "teams", "slack", "discord", "vscode", "office", "微信", "聊天")):
        return "聊天与软件缓存"
    return "应用缓存"


def matches_category_group(group_key: str, category: str, rule_title: str) -> bool:
    if group_key == "all":
        return True
    label = friendly_category_label(category, rule_title)
    mapping = {
        "temp": "系统与临时文件",
        "browser": "浏览器缓存",
        "app": "聊天与软件缓存",
        "graphics": "显卡与缩略图缓存",
    }
    return label == mapping.get(group_key, "")


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _open_in_explorer(path: str) -> None:
    target = str(path or "").strip()
    if not target:
        return
    try:
        if sys.platform == "win32":
            if os.path.isfile(target):
                subprocess.Popen(["explorer", f"/select,{target}"])
            elif os.path.isdir(target):
                subprocess.Popen(["explorer", target])
            else:
                parent = str(Path(target).parent)
                if os.path.isdir(parent):
                    subprocess.Popen(["explorer", parent])
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Risk-confirmation modal dialog for permanent deletion
# ---------------------------------------------------------------------------
class PermanentDeleteDialog(tk.Toplevel):
    """Explicit risk modal requiring the user to tick consent before purging."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        count: int,
        total_bytes: int,
        retention_days: int,
        from_stash: bool = False,
        sample_names: Optional[list[str]] = None,
    ) -> None:
        super().__init__(parent)
        self.confirmed = False
        self.title("确认永久删除")
        self.configure(bg=BG_CARD)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        wrap = tk.Frame(self, bg=BG_CARD, padx=24, pady=20)
        wrap.pack(fill="both", expand=True)

        tk.Label(
            wrap,
            text="确定要永久删除这些文件吗？",
            font=(FONT_FAMILY, 13, "bold"),
            fg=TEXT_DANGER,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 8))

        summary = f"共 {count} 个文件，预计释放空间 {format_bytes(total_bytes)}。"
        tk.Label(
            wrap,
            text=summary,
            font=(FONT_FAMILY, 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 10))

        warn_box = tk.Frame(
            wrap,
            bg=BG_BADGE_DANGER,
            highlightbackground="#FECACA",
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        warn_box.pack(fill="x", pady=(0, 12))
        warn_text = (
            "风险提示：永久删除后，文件将从电脑彻底清除，无法通过本工具或回收站找回！"
            if from_stash
            else (
                "风险提示：永久删除后，文件将直接彻底清除，无法找回！\n"
                f"如果不确定是否还需要，建议关闭此窗口，点击「放入暂存箱」先保留 {retention_days} 天，随时可以还原。"
            )
        )
        tk.Label(
            warn_box,
            text=warn_text,
            font=(FONT_FAMILY, 9),
            fg=TEXT_DANGER,
            bg=BG_BADGE_DANGER,
            justify="left",
            wraplength=420,
            anchor="w",
        ).pack(fill="x")

        if sample_names:
            preview = "、".join(sample_names[:4])
            if len(sample_names) > 4:
                preview += f" 等 {count} 个文件"
            tk.Label(
                wrap,
                text=f"涉及文件：{preview}",
                font=(FONT_FAMILY, 9),
                fg=TEXT_SECONDARY,
                bg=BG_CARD,
                justify="left",
                wraplength=440,
                anchor="w",
            ).pack(fill="x", pady=(0, 12))

        self._consent_var = tk.BooleanVar(value=False)
        chk = tk.Checkbutton(
            wrap,
            text="我已了解永久删除无法找回，同意彻底删除这些文件",
            variable=self._consent_var,
            command=self._on_toggle,
            font=(FONT_FAMILY, 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            activebackground=BG_CARD,
            selectcolor=BG_CARD,
            anchor="w",
        )
        chk.pack(fill="x", pady=(0, 16))

        btn_row = tk.Frame(wrap, bg=BG_CARD)
        btn_row.pack(fill="x")
        tk.Button(
            btn_row,
            text="取消（不删除）",
            command=self._on_cancel,
            font=(FONT_FAMILY, 10),
            bg="#E2E8F0",
            fg=TEXT_PRIMARY,
            activebackground="#CBD5E1",
            relief="flat",
            padx=16,
            pady=7,
            cursor="hand2",
        ).pack(side="right", padx=(8, 0))

        self._confirm_btn = tk.Button(
            btn_row,
            text="确认永久删除",
            command=self._on_confirm,
            state="disabled",
            font=(FONT_FAMILY, 10, "bold"),
            bg="#FCA5A5",
            fg="#FFFFFF",
            disabledforeground="#FFFFFF",
            activebackground=ACCENT_DANGER_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=16,
            pady=7,
        )
        self._confirm_btn.pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._on_cancel)
        self.bind("<Escape>", lambda _e: self._on_cancel())
        self.update_idletasks()
        px = parent.winfo_rootx() + max(0, (parent.winfo_width() - self.winfo_width()) // 2)
        py = parent.winfo_rooty() + max(0, (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{px}+{py}")

    def _on_toggle(self) -> None:
        if self._consent_var.get():
            self._confirm_btn.configure(state="normal", bg=ACCENT_DANGER, cursor="hand2")
        else:
            self._confirm_btn.configure(state="disabled", bg="#FCA5A5", cursor="arrow")

    def _on_confirm(self) -> None:
        if not self._consent_var.get():
            return
        self.confirmed = True
        self.destroy()

    def _on_cancel(self) -> None:
        self.confirmed = False
        self.destroy()


# ---------------------------------------------------------------------------
# Main Consumer Application
# ---------------------------------------------------------------------------
class ConsumerCleanToolApp(tk.Tk):
    """Simple, transparent 4-section desktop UI backed by ScanService."""

    NAV_ITEMS: tuple[tuple[str, str, str], ...] = (
        ("overview", "空间透视", "查看谁占空间 · 自主勾选清理"),
        ("clean", "一键清缓存", "仅安全软件缓存 · 小白放心清"),
        ("stash", "恢复区", "查看暂存箱 · 随时一键还原"),
        ("settings", "设置与说明", "保留期限 · 快捷方式 · 版本更新"),
    )

    LENS_SCOPES: tuple[tuple[str, str], ...] = (
        ("home", "用户主目录"),
        ("local", "AppData\\Local"),
        ("roaming", "AppData\\Roaming"),
        ("croot", "C 盘根目录"),
        ("files", "大文件排行"),
    )

    LENS_MIN_SIZES: tuple[tuple[str, int], ...] = (
        ("全部大小", 0),
        ("> 10 MB", 10 * MIB),
        ("> 100 MB", 100 * MIB),
        ("> 500 MB", 500 * MIB),
    )

    def __init__(
        self,
        service: Optional[ScanService] = None,
        *,
        defer_probes: bool = False,
    ) -> None:
        _enable_dpi_awareness()
        super().__init__()
        self.service = service or ScanService()
        self._defer_probes = bool(defer_probes)

        self.title("C 盘清理助手")
        self.geometry("1160x760")
        self.minsize(980, 640)
        self.configure(bg=BG_CANVAS)
        ico = resolve_icon_path()
        if ico is not None:
            try:
                self.iconbitmap(default=str(ico))
            except tk.TclError:
                pass

        # Runtime state
        self._current_section = "overview"
        self._poll_job: Optional[str] = None
        self._busy_action = False
        self._chained_occupancy = False
        self._last_scan_phase = ""

        # Space Lens (Overview) state
        self._lens_scope = "home"
        self._lens_custom_path = ""
        self._lens_parent_path = ""
        self._lens_min_var = tk.StringVar(value="全部大小")
        self._lens_search_var = tk.StringVar(value="")
        self._lens_items_by_path: dict[str, dict] = {}
        self._lens_iid_to_path: dict[str, str] = {}
        self._lens_checked: set[str] = set()
        self._lens_focused_path = ""
        self._lens_scope_btns: dict[str, tk.Button] = {}

        # Clean page state
        self._clean_records: dict[int, dict] = {}
        self._clean_checked: set[int] = set()
        self._clean_iid_to_rid: dict[str, int] = {}
        self._clean_offset = 0
        self._clean_total = 0
        self._clean_all_bytes = 0
        self._clean_focused_path = ""

        # Stash page state
        self._stash_items: dict[str, dict] = {}
        self._stash_checked: set[str] = set()
        self._stash_iid_to_eid: dict[str, str] = {}
        self._stash_last_summary: dict[str, Any] = {}

        # Settings / advanced state
        self._dev_manager_var = tk.StringVar(value="npm")
        self._dev_confirm_var = tk.BooleanVar(value=False)
        self._dism_confirm_var = tk.BooleanVar(value=False)
        self._do_confirm_var = tk.BooleanVar(value=False)
        self._retention_var = tk.IntVar(value=int(self.service.quarantine_settings().get("retention_days", 3)))
        self._quota_label_var = tk.StringVar(value="5 GB（推荐）")
        self._encrypt_var = tk.BooleanVar(value=bool(self.service.quarantine_settings().get("encrypt_quarantine", False)))
        self._uninstall_mode_var = tk.StringVar(value=UNINSTALL_MODE_LABELS.get("compare", ""))
        upd_cfg = self.service.update_settings()
        self._update_url_var = tk.StringVar(value=str(upd_cfg.get("update_url", "") or ""))
        self._update_channel_var = tk.StringVar(
            value=UPDATE_CHANNEL_LABELS.get(
                str(upd_cfg.get("update_channel", "stable") or "stable"),
                UPDATE_CHANNEL_LABELS["stable"],
            )
        )
        self._last_update_manifest: Optional[dict[str, Any]] = None

        self._setup_styles()
        self._build_layout()
        self._select_section("overview")
        self._refresh_all_views()

        if not self._defer_probes:
            self.after(200, self._schedule_async_probes)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # -----------------------------------------------------------------------
    # Style & shell layout
    # -----------------------------------------------------------------------
    def _setup_styles(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Clean.Treeview",
            background=BG_CARD,
            fieldbackground=BG_CARD,
            foreground=TEXT_PRIMARY,
            rowheight=30,
            borderwidth=0,
            font=(FONT_FAMILY, 10),
        )
        style.configure(
            "Clean.Treeview.Heading",
            background=BG_SUBTLE,
            foreground=TEXT_SECONDARY,
            relief="flat",
            padding=(8, 6),
            font=(FONT_FAMILY, 9, "bold"),
        )
        style.map(
            "Clean.Treeview",
            background=[("selected", "#DBEAFE")],
            foreground=[("selected", TEXT_PRIMARY)],
        )
        style.configure(
            "Clean.TNotebook",
            background=BG_CANVAS,
            borderwidth=0,
        )
        style.configure(
            "Clean.TNotebook.Tab",
            padding=(16, 8),
            font=(FONT_FAMILY, 10),
            background="#E2E8F0",
            foreground=TEXT_SECONDARY,
        )
        style.map(
            "Clean.TNotebook.Tab",
            background=[("selected", BG_CARD)],
            foreground=[("selected", ACCENT_PRIMARY)],
        )
        style.configure(
            "Clean.Horizontal.TProgressbar",
            troughcolor="#E2E8F0",
            background=ACCENT_PRIMARY,
            bordercolor="#E2E8F0",
            lightcolor=ACCENT_PRIMARY,
            darkcolor=ACCENT_PRIMARY,
            thickness=8,
        )

    def _build_layout(self) -> None:
        shell = tk.Frame(self, bg=BG_CANVAS)
        shell.pack(fill="both", expand=True)

        # Left sidebar
        self._sidebar = tk.Frame(
            shell,
            bg=BG_SIDEBAR,
            width=210,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
        )
        self._sidebar.pack(side="left", fill="y")
        self._sidebar.pack_propagate(False)

        brand = tk.Frame(self._sidebar, bg=BG_SIDEBAR, padx=18, pady=20)
        brand.pack(fill="x")
        tk.Label(
            brand,
            text="C 盘清理助手",
            font=(FONT_FAMILY, 14, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SIDEBAR,
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            brand,
            text="简单 · 安全 · 可找回",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_SIDEBAR,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        tk.Frame(self._sidebar, bg=BORDER_SUBTLE, height=1).pack(fill="x", padx=14, pady=(0, 10))

        self._nav_buttons: dict[str, dict[str, Any]] = {}
        nav_holder = tk.Frame(self._sidebar, bg=BG_SIDEBAR, padx=10)
        nav_holder.pack(fill="x")
        for key, title, subtitle in self.NAV_ITEMS:
            row = tk.Frame(nav_holder, bg=BG_SIDEBAR, cursor="hand2")
            row.pack(fill="x", pady=3)
            bar = tk.Frame(row, bg=BG_SIDEBAR, width=4)
            bar.pack(side="left", fill="y")
            inner = tk.Frame(row, bg=BG_SIDEBAR, padx=12, pady=10)
            inner.pack(side="left", fill="both", expand=True)
            lbl = tk.Label(
                inner,
                text=title,
                font=(FONT_FAMILY, 11),
                fg=TEXT_PRIMARY,
                bg=BG_SIDEBAR,
                anchor="w",
            )
            lbl.pack(fill="x")
            sub = tk.Label(
                inner,
                text=subtitle,
                font=(FONT_FAMILY, 8),
                fg=TEXT_MUTED,
                bg=BG_SIDEBAR,
                anchor="w",
            )
            sub.pack(fill="x", pady=(2, 0))
            for widget in (row, bar, inner, lbl, sub):
                widget.bind("<Button-1>", lambda _e, k=key: self._select_section(k))
            self._nav_buttons[key] = {
                "row": row,
                "bar": bar,
                "inner": inner,
                "label": lbl,
                "sub": sub,
                "base_title": title,
            }

        # Sidebar bottom compact disk indicator
        spacer = tk.Frame(self._sidebar, bg=BG_SIDEBAR)
        spacer.pack(fill="both", expand=True)
        mini = tk.Frame(
            self._sidebar,
            bg=BG_SUBTLE,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        mini.pack(fill="x", padx=12, pady=14)
        self._mini_disk_title = tk.Label(
            mini,
            text="C 盘可用空间",
            font=(FONT_FAMILY, 9, "bold"),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            anchor="w",
        )
        self._mini_disk_title.pack(fill="x")
        self._mini_disk_bar = tk.Canvas(mini, height=8, bg="#E2E8F0", highlightthickness=0)
        self._mini_disk_bar.pack(fill="x", pady=(6, 4))
        self._mini_disk_text = tk.Label(
            mini,
            text="读取中...",
            font=(FONT_FAMILY, 8),
            fg=TEXT_MUTED,
            bg=BG_SUBTLE,
            anchor="w",
        )
        self._mini_disk_text.pack(fill="x")

        # Right content area + slim bottom status bar
        right = tk.Frame(shell, bg=BG_CANVAS)
        right.pack(side="left", fill="both", expand=True)

        self._pages_host = tk.Frame(right, bg=BG_CANVAS, padx=22, pady=18)
        self._pages_host.pack(fill="both", expand=True)

        self._status_bar = tk.Frame(
            right,
            bg=BG_SIDEBAR,
            height=30,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=16,
        )
        self._status_bar.pack(fill="x", side="bottom")
        self._status_bar.pack_propagate(False)
        self._status_var = tk.StringVar(value="就绪 · 纯本地离线运行，系统关键文件与个人文档已默认保护")
        tk.Label(
            self._status_bar,
            textvariable=self._status_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_SIDEBAR,
            anchor="w",
        ).pack(side="left", fill="y")

        # Build the 4 pages
        self._pages: dict[str, tk.Frame] = {
            "overview": self._build_overview_page(self._pages_host),
            "clean": self._build_clean_page(self._pages_host),
            "stash": self._build_stash_page(self._pages_host),
            "settings": self._build_settings_page(self._pages_host),
        }

    def _select_section(self, key: str) -> None:
        if key not in self._pages:
            return
        self._current_section = key
        for name, frame in self._pages.items():
            if name == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for name, refs in self._nav_buttons.items():
            active = name == key
            bg = BG_HOVER if active else BG_SIDEBAR
            refs["row"].configure(bg=bg)
            refs["inner"].configure(bg=bg)
            refs["bar"].configure(bg=ACCENT_PRIMARY if active else BG_SIDEBAR)
            refs["label"].configure(
                bg=bg,
                fg=ACCENT_PRIMARY if active else TEXT_PRIMARY,
                font=(FONT_FAMILY, 11, "bold" if active else "normal"),
            )
            refs["sub"].configure(bg=bg, fg=TEXT_SECONDARY if active else TEXT_MUTED)

        if key == "clean":
            self._refresh_clean_candidates()
        elif key == "stash":
            self._refresh_stash_view()
        elif key == "settings":
            self._refresh_settings_form()
        elif key == "overview":
            self._refresh_overview_header()

    def _make_card(self, parent: tk.Misc, *, padx: int = 18, pady: int = 14) -> tk.Frame:
        card = tk.Frame(
            parent,
            bg=BG_CARD,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=padx,
            pady=pady,
        )
        return card

    # -----------------------------------------------------------------------
    # Page 1: 空间总览 (Home)
    # -----------------------------------------------------------------------
    def _build_overview_page(self, parent: tk.Misc) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_CANVAS)

        # Page heading
        head = tk.Frame(page, bg=BG_CANVAS)
        head.pack(fill="x", pady=(0, 8))
        tk.Label(
            head,
            text="空间透视",
            font=(FONT_FAMILY, 16, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CANVAS,
        ).pack(side="left")
        tk.Label(
            head,
            text="按大小列出每个文件夹与大文件是谁的、干什么用的，由你自己决定暂存还是删除（系统核心已锁死保护）",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CANVAS,
        ).pack(side="left", padx=(12, 0), pady=(4, 0))

        # Top compact disk space card
        disk_card = self._make_card(page, padx=18, pady=12)
        disk_card.pack(fill="x", pady=(0, 10))

        top_row = tk.Frame(disk_card, bg=BG_CARD)
        top_row.pack(fill="x")

        left_info = tk.Frame(top_row, bg=BG_CARD)
        left_info.pack(side="left", fill="x", expand=True)

        headline = tk.Frame(left_info, bg=BG_CARD)
        headline.pack(fill="x")
        self._ov_free_label = tk.Label(
            headline,
            text="C 盘剩余空间：读取中...",
            font=(FONT_FAMILY, 13, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        )
        self._ov_free_label.pack(side="left")
        self._ov_health_badge = tk.Label(
            headline,
            text="读取中",
            font=(FONT_FAMILY, 9, "bold"),
            fg=TEXT_SAFE,
            bg=BG_BADGE_SAFE,
            padx=8,
            pady=2,
        )
        self._ov_health_badge.pack(side="left", padx=(10, 0))

        self._ov_disk_canvas = tk.Canvas(
            left_info, height=12, bg="#E2E8F0", highlightthickness=0
        )
        self._ov_disk_canvas.pack(fill="x", pady=(8, 4), padx=(0, 18))
        self._ov_disk_canvas.bind("<Configure>", lambda _e: self._draw_disk_bars())

        self._ov_detail_label = tk.Label(
            left_info,
            text="已用 -- / 总计 --  ·  暂存箱占用 --",
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            anchor="w",
        )
        self._ov_detail_label.pack(fill="x")

        right_actions = tk.Frame(top_row, bg=BG_CARD)
        right_actions.pack(side="right", anchor="center")

        self._ov_scan_btn = tk.Button(
            right_actions,
            text="一键扫描 C 盘空间",
            command=self._start_full_home_scan,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_PRIMARY,
            fg="#FFFFFF",
            activebackground=ACCENT_PRIMARY_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=18,
            pady=8,
            cursor="hand2",
        )
        self._ov_scan_btn.pack(fill="x")

        self._ov_cancel_btn = tk.Button(
            right_actions,
            text="取消扫描",
            command=self._cancel_active_scan,
            font=(FONT_FAMILY, 9),
            bg="#E2E8F0",
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=14,
            pady=4,
            cursor="hand2",
        )

        self._ov_goto_clean_btn = tk.Button(
            right_actions,
            text="前往一键清缓存 →",
            command=lambda: self._select_section("clean"),
            font=(FONT_FAMILY, 9, "bold"),
            bg=BG_BADGE_SAFE,
            fg=TEXT_SAFE,
            activebackground="#D1FAE5",
            relief="flat",
            padx=12,
            pady=5,
            cursor="hand2",
        )
        self._ov_goto_clean_btn.pack(fill="x", pady=(6, 0))

        # Progress strip inside card (hidden when idle)
        self._ov_progress_frame = tk.Frame(disk_card, bg=BG_CARD)
        self._ov_progress_text = tk.Label(
            self._ov_progress_frame,
            text="",
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            anchor="w",
        )
        self._ov_progress_text.pack(fill="x", pady=(6, 4))
        self._ov_progressbar = ttk.Progressbar(
            self._ov_progress_frame,
            mode="indeterminate",
            style="Clean.Horizontal.TProgressbar",
        )
        self._ov_progressbar.pack(fill="x")

        # Main Space Lens ownership table card
        explorer_card = self._make_card(page, padx=14, pady=12)
        explorer_card.pack(fill="both", expand=True, pady=(0, 8))

        # Scope pills + size filter + search + open folder
        scope_bar = tk.Frame(explorer_card, bg=BG_CARD)
        scope_bar.pack(fill="x", pady=(0, 8))

        self._lens_scope_btns.clear()
        for sc_key, sc_label in self.LENS_SCOPES:
            btn = tk.Button(
                scope_bar,
                text=sc_label,
                command=lambda k=sc_key: self._switch_lens_scope(k),
                font=(FONT_FAMILY, 9),
                relief="flat",
                padx=11,
                pady=5,
                cursor="hand2",
            )
            btn.pack(side="left", padx=(0, 4))
            self._lens_scope_btns[sc_key] = btn

        self._ov_open_btn = tk.Button(
            scope_bar,
            text="打开文件夹",
            command=self._open_overview_selected,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            activebackground="#E2E8F0",
            relief="flat",
            padx=10,
            pady=5,
            cursor="hand2",
        )
        self._ov_open_btn.pack(side="right")

        ttk.Entry(scope_bar, textvariable=self._lens_search_var, width=15).pack(
            side="right", padx=(4, 8)
        )
        tk.Label(scope_bar, text="搜索：", font=(FONT_FAMILY, 9), fg=TEXT_MUTED, bg=BG_CARD).pack(
            side="right"
        )
        self._lens_search_var.trace_add("write", lambda *_a: self._render_lens_rows())

        min_combo = ttk.Combobox(
            scope_bar,
            textvariable=self._lens_min_var,
            values=[lbl for lbl, _ in self.LENS_MIN_SIZES],
            state="readonly",
            width=10,
        )
        min_combo.pack(side="right", padx=(4, 8))
        min_combo.bind("<<ComboboxSelected>>", lambda _e: self._refresh_overview_tables())

        # Drill-down breadcrumb bar (shown when inside a subfolder)
        self._lens_crumb_bar = tk.Frame(explorer_card, bg=BG_BANNER_INFO, padx=10, pady=5)
        self._lens_back_btn = tk.Button(
            self._lens_crumb_bar,
            text="← 返回上一层",
            command=self._lens_go_up,
            font=(FONT_FAMILY, 9, "bold"),
            bg=BG_CARD,
            fg=ACCENT_PRIMARY,
            relief="flat",
            padx=10,
            pady=2,
            cursor="hand2",
        )
        self._lens_back_btn.pack(side="left")
        tk.Button(
            self._lens_crumb_bar,
            text="回到本区顶层",
            command=self._lens_reset_drill,
            font=(FONT_FAMILY, 9),
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            relief="flat",
            padx=8,
            pady=2,
            cursor="hand2",
        ).pack(side="left", padx=(6, 10))
        self._lens_crumb_label = tk.Label(
            self._lens_crumb_bar,
            text="",
            font=(FONT_FAMILY, 9),
            fg=ACCENT_PRIMARY,
            bg=BG_BANNER_INFO,
            anchor="w",
        )
        self._lens_crumb_label.pack(side="left", fill="x", expand=True)

        # Ownership & size table (screenshot-inspired clean columns)
        table_wrap = tk.Frame(explorer_card, bg=BG_CARD)
        table_wrap.pack(fill="both", expand=True)

        lens_cols = ("checked", "size", "owner", "name", "what", "advice")
        self._lens_tree = ttk.Treeview(
            table_wrap,
            columns=lens_cols,
            show="headings",
            style="Clean.Treeview",
            selectmode="browse",
        )
        self._lens_tree.heading("checked", text="选")
        self._lens_tree.heading("size", text="大小")
        self._lens_tree.heading("owner", text="归属（谁的）")
        self._lens_tree.heading("name", text="目录 / 文件")
        self._lens_tree.heading("what", text="是什么 / 里面有啥")
        self._lens_tree.heading("advice", text="建议")
        self._lens_tree.column("checked", width=40, anchor="center", stretch=False)
        self._lens_tree.column("size", width=88, anchor="e", stretch=False)
        self._lens_tree.column("owner", width=138, anchor="w", stretch=False)
        self._lens_tree.column("name", width=155, anchor="w", stretch=False)
        self._lens_tree.column("what", width=330, anchor="w")
        self._lens_tree.column("advice", width=116, anchor="center", stretch=False)
        lens_sb = ttk.Scrollbar(table_wrap, orient="vertical", command=self._lens_tree.yview)
        self._lens_tree.configure(yscrollcommand=lens_sb.set)
        self._lens_tree.pack(side="left", fill="both", expand=True)
        lens_sb.pack(side="right", fill="y")
        self._lens_tree.bind("<Button-1>", self._on_lens_tree_click)
        self._lens_tree.bind("<<TreeviewSelect>>", self._on_lens_tree_select)
        self._lens_tree.bind("<Double-1>", self._on_lens_tree_double_click)
        self._lens_tree.bind("<space>", self._on_lens_space_toggle)

        # Focused item plain-Chinese detail strip
        detail_strip = tk.Frame(explorer_card, bg=BG_SUBTLE, padx=12, pady=7)
        detail_strip.pack(fill="x", pady=(8, 0))
        self._ov_count_label = tk.Label(
            detail_strip,
            text="点击上方「一键扫描 C 盘空间」即可按大小查看每个目录和文件是谁的",
            font=(FONT_FAMILY, 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            anchor="w",
        )
        self._ov_count_label.pack(fill="x")
        self._ov_hint_var = tk.StringVar(
            value="提示：单击任意行查看「删了会怎样」；双击文件夹可进入查看下一层；勾选左侧 ☐ 后在下方决定放入暂存箱或永久删除。"
        )
        tk.Label(
            detail_strip,
            textvariable=self._ov_hint_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            anchor="w",
            justify="left",
            wraplength=860,
        ).pack(fill="x", pady=(2, 0))

        # Bottom user-decision action bar (Stash vs Permanent Delete)
        lens_action = self._make_card(page, padx=16, pady=10)
        lens_action.pack(fill="x")

        self._lens_selected_label = tk.Label(
            lens_action,
            text="已选 0 项（0 B） · 系统关键目录已 🔒 锁死不可删",
            font=(FONT_FAMILY, 9, "bold"),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
        )
        self._lens_selected_label.pack(side="left")

        tk.Button(
            lens_action,
            text="取消选择",
            command=self._lens_clear_selection,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=5,
            cursor="hand2",
        ).pack(side="left", padx=(12, 0))

        self._lens_perm_btn = tk.Button(
            lens_action,
            text="永久删除",
            command=self._on_lens_permanent_delete,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_DANGER,
            fg="#FFFFFF",
            activebackground=ACCENT_DANGER_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=16,
            pady=7,
            cursor="hand2",
        )
        self._lens_perm_btn.pack(side="right")

        self._lens_stash_btn = tk.Button(
            lens_action,
            text="放入暂存箱（可找回 · 保留 3 天）",
            command=self._on_lens_move_to_stash,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_STASH,
            fg="#FFFFFF",
            activebackground=ACCENT_STASH_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=16,
            pady=7,
            cursor="hand2",
        )
        self._lens_stash_btn.pack(side="right", padx=(0, 10))

        self._update_lens_scope_styles()
        return page

    def _update_lens_scope_styles(self) -> None:
        for key, btn in self._lens_scope_btns.items():
            active = key == self._lens_scope and not self._lens_custom_path
            btn.configure(
                bg=BG_HOVER if active else BG_SUBTLE,
                fg=ACCENT_PRIMARY if active else TEXT_SECONDARY,
                font=(FONT_FAMILY, 9, "bold" if active else "normal"),
            )

    def _switch_lens_scope(self, scope: str) -> None:
        self._lens_scope = scope
        self._lens_custom_path = ""
        self._lens_checked.clear()
        self._update_lens_scope_styles()
        self._refresh_overview_tables()

    # -----------------------------------------------------------------------
    # Page 2: 清理文件 (Clean)
    # -----------------------------------------------------------------------
    def _build_clean_page(self, parent: tk.Misc) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_CANVAS)

        # Heading
        head = tk.Frame(page, bg=BG_CANVAS)
        head.pack(fill="x", pady=(0, 10))
        tk.Label(
            head,
            text="清理文件",
            font=(FONT_FAMILY, 16, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CANVAS,
        ).pack(side="left")
        tk.Label(
            head,
            text="此处仅列出经核验可安全清理的缓存与临时文件；单击任意文件先看说明，再决定暂存还是永久删除",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CANVAS,
        ).pack(side="left", padx=(12, 0), pady=(4, 0))

        # Filter toolbar card
        toolbar = self._make_card(page, padx=14, pady=10)
        toolbar.pack(fill="x", pady=(0, 10))

        self._clean_scan_btn = tk.Button(
            toolbar,
            text="扫描可清理文件",
            command=self._start_clean_scan_only,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_PRIMARY,
            fg="#FFFFFF",
            activebackground=ACCENT_PRIMARY_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=6,
            cursor="hand2",
        )
        self._clean_scan_btn.pack(side="left")

        tk.Label(toolbar, text="分类：", font=(FONT_FAMILY, 9), fg=TEXT_SECONDARY, bg=BG_CARD).pack(
            side="left", padx=(14, 4)
        )
        self._clean_cat_var = tk.StringVar(value="全部分类")
        cat_combo = ttk.Combobox(
            toolbar,
            textvariable=self._clean_cat_var,
            values=[label for _, label, _ in CATEGORY_GROUPS],
            state="readonly",
            width=16,
        )
        cat_combo.pack(side="left")
        cat_combo.bind("<<ComboboxSelected>>", lambda _e: self._render_clean_table())

        tk.Label(toolbar, text="搜索：", font=(FONT_FAMILY, 9), fg=TEXT_SECONDARY, bg=BG_CARD).pack(
            side="left", padx=(12, 4)
        )
        self._clean_search_var = tk.StringVar()
        search_entry = ttk.Entry(toolbar, textvariable=self._clean_search_var, width=20)
        search_entry.pack(side="left")
        self._clean_search_var.trace_add("write", lambda *_a: self._render_clean_table())

        tk.Button(
            toolbar,
            text="全选当前页",
            command=self._clean_select_all_visible,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=5,
            cursor="hand2",
        ).pack(side="left", padx=(12, 4))
        tk.Button(
            toolbar,
            text="取消全选",
            command=self._clean_clear_selection,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=5,
            cursor="hand2",
        ).pack(side="left")

        self._clean_summary_label = tk.Label(
            toolbar,
            text="未扫描",
            font=(FONT_FAMILY, 9, "bold"),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
        )
        self._clean_summary_label.pack(side="right")

        # Main table card
        list_card = self._make_card(page, padx=14, pady=10)
        list_card.pack(fill="both", expand=True, pady=(0, 10))

        table_wrap = tk.Frame(list_card, bg=BG_CARD)
        table_wrap.pack(fill="both", expand=True)

        cols = ("checked", "name", "size", "category", "advice")
        self._clean_tree = ttk.Treeview(
            table_wrap,
            columns=cols,
            show="headings",
            style="Clean.Treeview",
            selectmode="browse",
        )
        self._clean_tree.heading("checked", text="选")
        self._clean_tree.heading("name", text="文件名")
        self._clean_tree.heading("size", text="大小")
        self._clean_tree.heading("category", text="所属类别")
        self._clean_tree.heading("advice", text="清理建议")
        self._clean_tree.column("checked", width=44, anchor="center", stretch=False)
        self._clean_tree.column("name", width=290, anchor="w")
        self._clean_tree.column("size", width=95, anchor="e")
        self._clean_tree.column("category", width=155, anchor="center")
        self._clean_tree.column("advice", width=230, anchor="w")
        clean_sb = ttk.Scrollbar(table_wrap, orient="vertical", command=self._clean_tree.yview)
        self._clean_tree.configure(yscrollcommand=clean_sb.set)
        self._clean_tree.pack(side="left", fill="both", expand=True)
        clean_sb.pack(side="right", fill="y")
        self._clean_tree.bind("<Button-1>", self._on_clean_tree_click)
        self._clean_tree.bind("<<TreeviewSelect>>", self._on_clean_tree_select)
        self._clean_tree.bind("<space>", self._on_clean_space_toggle)

        pager = tk.Frame(list_card, bg=BG_CARD)
        pager.pack(fill="x", pady=(6, 0))
        self._clean_prev_btn = tk.Button(
            pager,
            text="上一页",
            command=self._clean_prev_page,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=3,
        )
        self._clean_prev_btn.pack(side="left")
        self._clean_next_btn = tk.Button(
            pager,
            text="下一页",
            command=self._clean_next_page,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=3,
        )
        self._clean_next_btn.pack(side="left", padx=(6, 0))
        self._clean_page_label = tk.Label(
            pager,
            text="单击行查看说明 · 点击左侧 ☐ 勾选要清理的文件",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
        )
        self._clean_page_label.pack(side="right")

        # Plain-Chinese explanation card (always visible before deleting)
        explain_card = self._make_card(page, padx=16, pady=12)
        explain_card.pack(fill="x", pady=(0, 10))

        exp_head = tk.Frame(explain_card, bg=BG_CARD)
        exp_head.pack(fill="x", pady=(0, 8))
        self._exp_title_label = tk.Label(
            exp_head,
            text="文件用途说明（请点击上方任意文件查看）",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        )
        self._exp_title_label.pack(side="left")
        self._exp_safety_badge = tk.Label(
            exp_head,
            text="未选中文件",
            font=(FONT_FAMILY, 9, "bold"),
            fg=TEXT_SECONDARY,
            bg=BG_BADGE_PROT,
            padx=8,
            pady=2,
        )
        self._exp_safety_badge.pack(side="left", padx=(10, 0))

        tk.Button(
            exp_head,
            text="打开所在文件夹",
            command=lambda: _open_in_explorer(self._clean_focused_path),
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_SECONDARY,
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
        ).pack(side="right")

        grid = tk.Frame(explain_card, bg=BG_CARD)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)

        self._exp_what_var = tk.StringVar(value="选中列表中的任意文件后，这里会告诉你它是什么。")
        self._exp_impact_var = tk.StringVar(value="这里会说明删除后对软件或系统的影响。")
        self._exp_can_var = tk.StringVar(value="这里会明确告知能不能删，以及清理前是否需要关闭软件。")
        self._exp_path_var = tk.StringVar(value="位置：--")

        for idx, (tag, var, color) in enumerate(
            (
                ("这是什么：", self._exp_what_var, TEXT_PRIMARY),
                ("删了会怎样：", self._exp_impact_var, TEXT_SECONDARY),
                ("能不能删：", self._exp_can_var, TEXT_SAFE),
            )
        ):
            tk.Label(
                grid,
                text=tag,
                font=(FONT_FAMILY, 9, "bold"),
                fg=TEXT_SECONDARY,
                bg=BG_CARD,
                anchor="nw",
                width=11,
            ).grid(row=idx, column=0, sticky="nw", pady=2)
            tk.Label(
                grid,
                textvariable=var,
                font=(FONT_FAMILY, 9),
                fg=color,
                bg=BG_CARD,
                justify="left",
                wraplength=760,
                anchor="nw",
            ).grid(row=idx, column=1, sticky="ew", pady=2)

        tk.Label(
            explain_card,
            textvariable=self._exp_path_var,
            font=(FONT_FAMILY, 8),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(6, 0))

        # Bottom action bar: app-closed checkbox + side-by-side Stash & Permanent Delete
        action_bar = self._make_card(page, padx=16, pady=12)
        action_bar.pack(fill="x")

        left_act = tk.Frame(action_bar, bg=BG_CARD)
        left_act.pack(side="left", fill="x", expand=True)

        self._apps_closed_var = tk.BooleanVar(value=False)
        self._apps_closed_chk = tk.Checkbutton(
            left_act,
            text="我已关闭相关浏览器和软件（清理浏览器/软件缓存时需勾选）",
            variable=self._apps_closed_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            activebackground=BG_CARD,
            selectcolor=BG_CARD,
            anchor="w",
        )
        self._apps_closed_chk.pack(anchor="w")
        self._clean_selected_info = tk.Label(
            left_act,
            text="已选 0 个文件（0 B）",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
        )
        self._clean_selected_info.pack(anchor="w", pady=(2, 0))

        right_act = tk.Frame(action_bar, bg=BG_CARD)
        right_act.pack(side="right")

        self._btn_stash = tk.Button(
            right_act,
            text="放入暂存箱（可找回 · 保留 3 天）",
            command=self._on_clean_move_to_stash,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_STASH,
            fg="#FFFFFF",
            activebackground=ACCENT_STASH_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=16,
            pady=9,
            cursor="hand2",
        )
        self._btn_stash.pack(side="left", padx=(0, 10))

        self._btn_perm_delete = tk.Button(
            right_act,
            text="永久删除",
            command=self._on_clean_permanent_delete,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_DANGER,
            fg="#FFFFFF",
            activebackground=ACCENT_DANGER_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=16,
            pady=9,
            cursor="hand2",
        )
        self._btn_perm_delete.pack(side="left")

        return page

    # -----------------------------------------------------------------------
    # Page 3: 恢复区 (Unified Stash / Recycle Box)
    # -----------------------------------------------------------------------
    def _build_stash_page(self, parent: tk.Misc) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_CANVAS)

        head = tk.Frame(page, bg=BG_CANVAS)
        head.pack(fill="x", pady=(0, 10))
        tk.Label(
            head,
            text="恢复区（暂存箱）",
            font=(FONT_FAMILY, 16, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CANVAS,
        ).pack(side="left")
        tk.Label(
            head,
            text="放入暂存箱的文件会暂时保管在这里，随时可一键还原；确认不再需要后可永久删除释放空间",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CANVAS,
        ).pack(side="left", padx=(12, 0), pady=(4, 0))

        # Expired banner (auto-shown when expired_count > 0)
        self._expired_banner = tk.Frame(
            page,
            bg=BG_BANNER_WARN,
            highlightbackground=BORDER_WARN,
            highlightthickness=1,
            padx=14,
            pady=10,
        )
        self._expired_banner_label = tk.Label(
            self._expired_banner,
            text="",
            font=(FONT_FAMILY, 10, "bold"),
            fg=TEXT_WARN,
            bg=BG_BANNER_WARN,
            anchor="w",
        )
        self._expired_banner_label.pack(side="left", fill="x", expand=True)
        self._expired_purge_btn = tk.Button(
            self._expired_banner,
            text="一键清理已到期项",
            command=self._on_stash_purge_expired,
            font=(FONT_FAMILY, 9, "bold"),
            bg=ACCENT_DANGER,
            fg="#FFFFFF",
            activebackground=ACCENT_DANGER_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
        )
        self._expired_purge_btn.pack(side="right")

        # Stash summary card
        summary_card = self._make_card(page, padx=16, pady=12)
        summary_card.pack(fill="x", pady=(0, 10))

        self._stash_summary_label = tk.Label(
            summary_card,
            text="暂存箱当前为空",
            font=(FONT_FAMILY, 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        )
        self._stash_summary_label.pack(side="left")

        tk.Button(
            summary_card,
            text="刷新列表",
            command=self._refresh_stash_view,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=4,
            cursor="hand2",
        ).pack(side="right")

        tk.Label(
            summary_card,
            text="提示：暂存箱中的文件仍占用 C 盘空间，永久删除后才会释放",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
        ).pack(side="right", padx=(0, 14))

        # Stash list card
        list_card = self._make_card(page, padx=14, pady=10)
        list_card.pack(fill="both", expand=True, pady=(0, 10))

        table_wrap = tk.Frame(list_card, bg=BG_CARD)
        table_wrap.pack(fill="both", expand=True)

        cols = ("checked", "name", "size", "remaining", "origin", "status")
        self._stash_tree = ttk.Treeview(
            table_wrap,
            columns=cols,
            show="headings",
            style="Clean.Treeview",
            selectmode="browse",
        )
        self._stash_tree.heading("checked", text="选")
        self._stash_tree.heading("name", text="文件名")
        self._stash_tree.heading("size", text="大小")
        self._stash_tree.heading("remaining", text="剩余保留期")
        self._stash_tree.heading("origin", text="原位置")
        self._stash_tree.heading("status", text="状态")
        self._stash_tree.column("checked", width=44, anchor="center", stretch=False)
        self._stash_tree.column("name", width=190, anchor="w")
        self._stash_tree.column("size", width=90, anchor="e")
        self._stash_tree.column("remaining", width=140, anchor="center")
        self._stash_tree.column("origin", width=310, anchor="w")
        self._stash_tree.column("status", width=110, anchor="center")
        stash_sb = ttk.Scrollbar(table_wrap, orient="vertical", command=self._stash_tree.yview)
        self._stash_tree.configure(yscrollcommand=stash_sb.set)
        self._stash_tree.pack(side="left", fill="both", expand=True)
        stash_sb.pack(side="right", fill="y")
        self._stash_tree.bind("<Button-1>", self._on_stash_tree_click)
        self._stash_tree.bind("<<TreeviewSelect>>", self._on_stash_tree_select)

        self._stash_detail_var = tk.StringVar(
            value="提示：点击左侧 ☐ 勾选文件，可一键还原到原位置，或确认后永久删除。"
        )
        detail_strip = tk.Frame(list_card, bg=BG_SUBTLE, padx=10, pady=7)
        detail_strip.pack(fill="x", pady=(8, 0))
        tk.Label(
            detail_strip,
            textvariable=self._stash_detail_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            anchor="w",
        ).pack(fill="x")

        # Bottom action bar
        action_bar = self._make_card(page, padx=16, pady=12)
        action_bar.pack(fill="x")

        tk.Button(
            action_bar,
            text="全选",
            command=self._stash_select_all,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            action_bar,
            text="取消全选",
            command=self._stash_clear_selection,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
        ).pack(side="left", padx=(6, 12))

        self._stash_selected_label = tk.Label(
            action_bar,
            text="已选 0 个文件（0 B）",
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
        )
        self._stash_selected_label.pack(side="left")

        self._stash_purge_btn = tk.Button(
            action_bar,
            text="永久删除选中",
            command=self._on_stash_purge_selected,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_DANGER,
            fg="#FFFFFF",
            activebackground=ACCENT_DANGER_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=16,
            pady=8,
            cursor="hand2",
        )
        self._stash_purge_btn.pack(side="right")

        self._stash_restore_btn = tk.Button(
            action_bar,
            text="还原选中文件",
            command=self._on_stash_restore_selected,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_PRIMARY,
            fg="#FFFFFF",
            activebackground=ACCENT_PRIMARY_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=16,
            pady=8,
            cursor="hand2",
        )
        self._stash_restore_btn.pack(side="right", padx=(0, 10))

        return page

    # -----------------------------------------------------------------------
    # Page 4: 设置与说明 (Settings, Advanced Tools, Guide & Privacy)
    # -----------------------------------------------------------------------
    def _build_settings_page(self, parent: tk.Misc) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_CANVAS)

        head = tk.Frame(page, bg=BG_CANVAS)
        head.pack(fill="x", pady=(0, 10))
        tk.Label(
            head,
            text="设置与说明",
            font=(FONT_FAMILY, 16, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CANVAS,
        ).pack(side="left")
        tk.Label(
            head,
            text="自定义暂存箱保留期限，使用高级系统工具，或查看安全与隐私说明",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CANVAS,
        ).pack(side="left", padx=(12, 0), pady=(4, 0))

        nb = ttk.Notebook(page, style="Clean.TNotebook")
        nb.pack(fill="both", expand=True)
        self._settings_notebook = nb

        tab_general = self._build_settings_general_tab(nb)
        tab_advanced = self._build_settings_advanced_tab(nb)
        tab_updates = self._build_settings_updates_tab(nb)
        tab_help = self._build_settings_help_tab(nb)
        nb.add(tab_general, text="常规设置")
        nb.add(tab_advanced, text="高级工具")
        nb.add(tab_updates, text="版本与更新")
        nb.add(tab_help, text="使用说明与隐私")
        return page

    def _build_settings_general_tab(self, parent: tk.Misc) -> tk.Frame:
        tab = tk.Frame(parent, bg=BG_CANVAS, padx=4, pady=12)

        # Retention & quota card
        card = self._make_card(tab, padx=20, pady=16)
        card.pack(fill="x", pady=(0, 12))

        tk.Label(
            card,
            text="暂存箱策略",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 10))

        # Retention radio buttons (1 / 3 / 7 days, max 7 days)
        ret_row = tk.Frame(card, bg=BG_CARD)
        ret_row.pack(fill="x", pady=(0, 10))
        tk.Label(
            ret_row,
            text="最长保留期限（最多 7 天）：",
            font=(FONT_FAMILY, 10),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            width=24,
            anchor="w",
        ).pack(side="left")
        for days in RETENTION_CHOICES:
            label = f"{days} 天（推荐）" if days == 3 else (f"{days} 天（最长）" if days == 7 else f"{days} 天")
            tk.Radiobutton(
                ret_row,
                text=label,
                variable=self._retention_var,
                value=days,
                font=(FONT_FAMILY, 10),
                fg=TEXT_PRIMARY,
                bg=BG_CARD,
                activebackground=BG_CARD,
                selectcolor=BG_CARD,
            ).pack(side="left", padx=(0, 14))

        tk.Label(
            card,
            text="说明：超过保留期限的文件不会在后台静默消失；下次打开软件时会在「恢复区」顶部提醒你一键清理。",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 14))

        # Quota
        quota_row = tk.Frame(card, bg=BG_CARD)
        quota_row.pack(fill="x", pady=(0, 12))
        tk.Label(
            quota_row,
            text="暂存箱容量上限：",
            font=(FONT_FAMILY, 10),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            width=24,
            anchor="w",
        ).pack(side="left")
        quota_combo = ttk.Combobox(
            quota_row,
            textvariable=self._quota_label_var,
            values=[lbl for _, lbl in QUOTA_LABELS],
            state="readonly",
            width=18,
        )
        quota_combo.pack(side="left")
        self._settings_usage_label = tk.Label(
            quota_row,
            text="当前已用 --",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
        )
        self._settings_usage_label.pack(side="left", padx=(14, 0))

        # EFS optional encryption
        efs_row = tk.Frame(card, bg=BG_CARD)
        efs_row.pack(fill="x", pady=(0, 14))
        tk.Checkbutton(
            efs_row,
            text="使用 Windows EFS 加密暂存箱副本（可选；仅对后续新放入的文件生效）",
            variable=self._encrypt_var,
            font=(FONT_FAMILY, 10),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            activebackground=BG_CARD,
            selectcolor=BG_CARD,
            anchor="w",
        ).pack(side="left")
        self._efs_probe_label = tk.Label(
            efs_row,
            text="（检测中...）",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
        )
        self._efs_probe_label.pack(side="left", padx=(8, 0))

        save_row = tk.Frame(card, bg=BG_CARD)
        save_row.pack(fill="x")
        tk.Button(
            save_row,
            text="保存设置",
            command=self._save_general_settings,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_PRIMARY,
            fg="#FFFFFF",
            activebackground=ACCENT_PRIMARY_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=20,
            pady=7,
            cursor="hand2",
        ).pack(side="left")
        self._settings_saved_var = tk.StringVar(value="")
        tk.Label(
            save_row,
            textvariable=self._settings_saved_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_SAFE,
            bg=BG_CARD,
        ).pack(side="left", padx=(14, 0))

        # Data directory & preflight card
        dir_card = self._make_card(tab, padx=20, pady=14)
        dir_card.pack(fill="x")
        tk.Label(
            dir_card,
            text="本地数据目录与运行状态",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 8))
        self._preflight_label = tk.Label(
            dir_card,
            text="正在读取数据目录状态...",
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            anchor="w",
            justify="left",
        )
        self._preflight_label.pack(fill="x", pady=(0, 10))
        dir_btn_row = tk.Frame(dir_card, bg=BG_CARD)
        dir_btn_row.pack(fill="x")
        tk.Button(
            dir_btn_row,
            text="打开数据目录",
            command=self._open_data_dir,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            dir_btn_row,
            text="创建桌面快捷方式",
            command=self._on_create_desktop_shortcut,
            font=(FONT_FAMILY, 9),
            bg=BG_HOVER,
            fg=ACCENT_PRIMARY,
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
        ).pack(side="left", padx=(10, 0))
        tk.Button(
            dir_btn_row,
            text="添加到开始菜单",
            command=self._on_create_start_menu_shortcut,
            font=(FONT_FAMILY, 9),
            bg=BG_HOVER,
            fg=ACCENT_PRIMARY,
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
        ).pack(side="left", padx=(8, 0))
        tk.Button(
            dir_btn_row,
            text="清理本工具旧扫描索引",
            command=self._on_clear_old_indexes,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_SECONDARY,
            relief="flat",
            padx=12,
            pady=5,
            cursor="hand2",
        ).pack(side="right")
        self._shortcut_status_var = tk.StringVar(value="")
        tk.Label(
            dir_card,
            textvariable=self._shortcut_status_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_SAFE,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(6, 0))

        return tab

    def _build_settings_advanced_tab(self, parent: tk.Misc) -> tk.Frame:
        outer = tk.Frame(parent, bg=BG_CANVAS)
        canvas = tk.Canvas(outer, bg=BG_CANVAS, highlightthickness=0)
        sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=BG_CANVAS, padx=4, pady=12)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))

        # Beginner-friendly warning banner
        note = tk.Frame(
            inner,
            bg=BG_BANNER_WARN,
            highlightbackground=BORDER_WARN,
            highlightthickness=1,
            padx=14,
            pady=10,
        )
        note.pack(fill="x", pady=(0, 10))
        tk.Label(
            note,
            text=(
                "普通用户提示：如果你看不懂下面某一项是什么，直接跳过不要点！"
                "平时只用左侧的「空间总览」和「清理文件」就已经足够安全省心。\n"
                "本页所有清理都只调用 Windows 官方维护接口或开发工具官方命令，绝不会直接删你的个人文件。"
            ),
            font=(FONT_FAMILY, 9),
            fg=TEXT_WARN,
            bg=BG_BANNER_WARN,
            anchor="w",
            justify="left",
            wraplength=820,
        ).pack(fill="x")

        # Card 1: Official Windows Maintenance (DISM & DO) with plain-Chinese guides
        win_card = self._make_card(inner, padx=18, pady=14)
        win_card.pack(fill="x", pady=(0, 10))
        tk.Label(
            win_card,
            text="1. Windows 官方系统清理（仅在 C 盘很满或刚升级完 Windows 时使用）",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 10))

        # Sub-box 1A: DISM
        dism_box = tk.Frame(
            win_card,
            bg=BG_SUBTLE,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        dism_box.pack(fill="x", pady=(0, 8))
        dism_head = tk.Frame(dism_box, bg=BG_SUBTLE)
        dism_head.pack(fill="x", pady=(0, 4))
        tk.Label(
            dism_head,
            text="① DISM 系统旧更新备份清理",
            font=(FONT_FAMILY, 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
        ).pack(side="left")
        tk.Label(
            dism_head,
            text="进阶操作 · 平时不用点",
            font=(FONT_FAMILY, 8, "bold"),
            fg=TEXT_WARN,
            bg=BG_BANNER_WARN,
            padx=6,
            pady=1,
        ).pack(side="left", padx=(8, 0))
        tk.Label(
            dism_box,
            text=(
                "· 这是什么：清理 Windows 多次系统更新后留在 WinSxS 里的旧版系统补丁备份。\n"
                "· 清理后会怎样：通常可腾出几百 MB 到数 GB 空间，需管理员权限且耗时 2～10 分钟；"
                "清理后无法卸载旧的系统更新补丁（不影响正常使用和今后新更新）。\n"
                "· 小白建议：日常无需点击；只有 C 盘很紧张且最近系统运行非常稳定时再考虑。"
            ),
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            justify="left",
            wraplength=800,
            anchor="w",
        ).pack(fill="x", pady=(0, 6))
        dism_row = tk.Frame(dism_box, bg=BG_SUBTLE)
        dism_row.pack(fill="x")
        tk.Checkbutton(
            dism_row,
            text="我已看懂上述说明，确认执行 DISM 系统组件清理（不可回滚）",
            variable=self._dism_confirm_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            activebackground=BG_SUBTLE,
            selectcolor=BG_CARD,
        ).pack(side="left")
        tk.Button(
            dism_row,
            text="执行 DISM 官方清理",
            command=self._run_dism_maintenance,
            font=(FONT_FAMILY, 9, "bold"),
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=4,
            cursor="hand2",
        ).pack(side="right")

        # Sub-box 1B: Delivery Optimization (DO)
        do_box = tk.Frame(
            win_card,
            bg=BG_SUBTLE,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        do_box.pack(fill="x", pady=(0, 6))
        do_head = tk.Frame(do_box, bg=BG_SUBTLE)
        do_head.pack(fill="x", pady=(0, 4))
        tk.Label(
            do_head,
            text="② Windows 更新下载缓存（传递优化 DO）",
            font=(FONT_FAMILY, 10, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
        ).pack(side="left")
        tk.Label(
            do_head,
            text="较安全 · 随时可重建",
            font=(FONT_FAMILY, 8, "bold"),
            fg=TEXT_SAFE,
            bg=BG_BADGE_SAFE,
            padx=6,
            pady=1,
        ).pack(side="left", padx=(8, 0))
        tk.Label(
            do_box,
            text=(
                "· 这是什么：Windows 更新在下载系统补丁、微软商店应用时留下的本地共享缓存包。\n"
                "· 清理后会怎样：立即释放更新缓存空间，不影响已经安装好的系统和软件；下次更新会自动重新下载。\n"
                "· 小白建议：如果刚完成 Windows 更新、想多腾点空间，可以放心清理。"
            ),
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            justify="left",
            wraplength=800,
            anchor="w",
        ).pack(fill="x", pady=(0, 6))
        do_row = tk.Frame(do_box, bg=BG_SUBTLE)
        do_row.pack(fill="x")
        tk.Checkbutton(
            do_row,
            text="我已看懂上述说明，确认清理 Windows 更新缓存（不进入暂存箱）",
            variable=self._do_confirm_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            activebackground=BG_SUBTLE,
            selectcolor=BG_CARD,
        ).pack(side="left")
        tk.Button(
            do_row,
            text="执行更新缓存清理",
            command=self._run_do_maintenance,
            font=(FONT_FAMILY, 9, "bold"),
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=4,
            cursor="hand2",
        ).pack(side="right")

        self._win_maint_status_var = tk.StringVar(value="状态：就绪")
        tk.Label(
            win_card,
            textvariable=self._win_maint_status_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

        # Card 2: Developer tool caches (npm / pip / scoop / yarn / pnpm)
        dev_card = self._make_card(inner, padx=18, pady=14)
        dev_card.pack(fill="x", pady=(0, 10))
        dev_head = tk.Frame(dev_card, bg=BG_CARD)
        dev_head.pack(fill="x", pady=(0, 6))
        tk.Label(
            dev_head,
            text="2. 开发工具缓存清理（npm / pip / scoop / yarn / pnpm）",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
        ).pack(side="left")
        tk.Label(
            dev_head,
            text="程序员专用 · 普通用户可忽略",
            font=(FONT_FAMILY, 8, "bold"),
            fg=TEXT_SECONDARY,
            bg=BG_BADGE_PROT,
            padx=6,
            pady=1,
        ).pack(side="left", padx=(8, 0))

        tk.Label(
            dev_card,
            text="这是写代码、跑程序时安装开源依赖库留下的缓存。如果你平时不写代码，电脑里通常没有这些工具，直接跳过即可。",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
            justify="left",
            wraplength=820,
        ).pack(fill="x", pady=(0, 8))

        dev_top = tk.Frame(dev_card, bg=BG_CARD)
        dev_top.pack(fill="x", pady=(0, 8))
        tk.Label(dev_top, text="选择工具：", font=(FONT_FAMILY, 9), fg=TEXT_SECONDARY, bg=BG_CARD).pack(side="left")
        dev_combo = ttk.Combobox(
            dev_top,
            textvariable=self._dev_manager_var,
            values=list(DEV_CACHE_MANAGERS),
            state="readonly",
            width=12,
        )
        dev_combo.pack(side="left", padx=(4, 10))
        dev_combo.bind("<<ComboboxSelected>>", self._on_dev_manager_changed)
        tk.Button(
            dev_top,
            text="检测是否已安装",
            command=self._probe_dev_cache_async,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left")
        tk.Checkbutton(
            dev_top,
            text="我已看懂下方说明，确认调用官方命令清理",
            variable=self._dev_confirm_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            activebackground=BG_CARD,
            selectcolor=BG_CARD,
        ).pack(side="left", padx=(12, 0))
        tk.Button(
            dev_top,
            text="执行清理",
            command=self._run_dev_cache_clean,
            font=(FONT_FAMILY, 9, "bold"),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=4,
            cursor="hand2",
        ).pack(side="right")

        # Dynamic beginner explanation box for selected dev cache manager
        dev_guide_box = tk.Frame(
            dev_card,
            bg=BG_SUBTLE,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=12,
            pady=9,
        )
        dev_guide_box.pack(fill="x", pady=(0, 6))
        self._dev_guide_title_var = tk.StringVar(value="")
        self._dev_guide_body_var = tk.StringVar(value="")
        tk.Label(
            dev_guide_box,
            textvariable=self._dev_guide_title_var,
            font=(FONT_FAMILY, 9, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_SUBTLE,
            anchor="w",
        ).pack(fill="x", pady=(0, 3))
        tk.Label(
            dev_guide_box,
            textvariable=self._dev_guide_body_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            anchor="w",
            justify="left",
            wraplength=800,
        ).pack(fill="x")
        self._update_dev_guide_text()

        self._dev_status_var = tk.StringVar(value="点击「检测是否已安装」查看本机是否装有该工具")
        tk.Label(
            dev_card,
            textvariable=self._dev_status_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
            wraplength=820,
            justify="left",
        ).pack(fill="x")

        # Card 3: Uninstall space comparison (P4)
        p4_card = self._make_card(inner, padx=18, pady=14)
        p4_card.pack(fill="x", pady=(0, 10))
        tk.Label(
            p4_card,
            text="3. 卸载软件前后空间对比（只读记录，不会替你卸载软件）",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        tk.Label(
            p4_card,
            text="说明：帮你记录“卸载某个大软件之前和之后，C 盘到底多出了多少可用空间”。只做记录对比，不会自动卸载或删除任何文件。",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
            wraplength=820,
            justify="left",
        ).pack(fill="x", pady=(0, 8))

        p4_row = tk.Frame(p4_card, bg=BG_CARD)
        p4_row.pack(fill="x", pady=(0, 6))
        tk.Label(p4_row, text="记录模式：", font=(FONT_FAMILY, 9), fg=TEXT_SECONDARY, bg=BG_CARD).pack(side="left")
        mode_combo = ttk.Combobox(
            p4_row,
            textvariable=self._uninstall_mode_var,
            values=list(UNINSTALL_MODE_LABELS.values()),
            state="readonly",
            width=24,
        )
        mode_combo.pack(side="left", padx=(4, 10))
        mode_combo.bind("<<ComboboxSelected>>", lambda _e: self._save_uninstall_mode())

        tk.Label(p4_row, text="软件名：", font=(FONT_FAMILY, 9), fg=TEXT_SECONDARY, bg=BG_CARD).pack(side="left")
        self._p4_app_var = tk.StringVar()
        ttk.Entry(p4_row, textvariable=self._p4_app_var, width=18).pack(side="left", padx=(4, 8))
        tk.Button(
            p4_row,
            text="卸载前记录",
            command=self._p4_begin,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            p4_row,
            text="卸载后对比",
            command=self._p4_end,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left")

        self._p4_status_var = tk.StringVar(value="使用步骤：先点「卸载前记录」→ 去 Windows 设置里卸载软件 → 回来点「卸载后对比」。")
        tk.Label(
            p4_card,
            textvariable=self._p4_status_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x")

        # Card 4: Path explanation lookup, offline rulepack, report export
        diag_card = self._make_card(inner, padx=18, pady=14)
        diag_card.pack(fill="x", pady=(0, 10))
        tk.Label(
            diag_card,
            text="4. 任意文件用途查询、离线说明包与报告导出（完全只读）",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        tk.Label(
            diag_card,
            text="说明：不确定电脑里某个文件能不能删时，可在这里查它的用途；离线规则说明包仅用于更新中文解释文字，不能扩大删除范围。",
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
            wraplength=820,
            justify="left",
        ).pack(fill="x", pady=(0, 8))

        lookup_row = tk.Frame(diag_card, bg=BG_CARD)
        lookup_row.pack(fill="x", pady=(0, 6))
        self._lookup_path_var = tk.StringVar()
        ttk.Entry(lookup_row, textvariable=self._lookup_path_var).pack(side="left", fill="x", expand=True, padx=(0, 8))
        tk.Button(
            lookup_row,
            text="选择文件",
            command=self._browse_lookup_file,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            lookup_row,
            text="查询用途",
            command=self._run_lookup_path,
            font=(FONT_FAMILY, 9, "bold"),
            bg=ACCENT_PRIMARY,
            fg="#FFFFFF",
            relief="flat",
            padx=12,
            pady=4,
            cursor="hand2",
        ).pack(side="left")

        self._lookup_result_var = tk.StringVar(value="输入或选择一个文件路径，即可查看它是什么、删了会怎样、能不能删。")
        tk.Label(
            diag_card,
            textvariable=self._lookup_result_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            anchor="w",
            justify="left",
            wraplength=800,
            padx=10,
            pady=8,
        ).pack(fill="x", pady=(0, 10))

        exp_row = tk.Frame(diag_card, bg=BG_CARD)
        exp_row.pack(fill="x")
        tk.Button(
            exp_row,
            text="导入离线规则说明包",
            command=self._import_rulepack,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=5,
            cursor="hand2",
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            exp_row,
            text="导出完整报告 (.md)",
            command=self._export_full_report,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=5,
            cursor="hand2",
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            exp_row,
            text="导出脱敏诊断 (.json)",
            command=self._export_diagnostics,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=5,
            cursor="hand2",
        ).pack(side="left")

        return outer

    def _build_settings_updates_tab(self, parent: tk.Misc) -> tk.Frame:
        tab = tk.Frame(parent, bg=BG_CANVAS, padx=4, pady=12)

        # Card 1: Current version & installation integrity / signature verification
        trust_card = self._make_card(tab, padx=20, pady=16)
        trust_card.pack(fill="x", pady=(0, 12))

        tk.Label(
            trust_card,
            text="当前版本与安装包安全校验（免费开源 · 完整性自检）",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        ver_row = tk.Frame(trust_card, bg=BG_CARD)
        ver_row.pack(fill="x", pady=(0, 8))
        self._ver_info_label = tk.Label(
            ver_row,
            text=f"当前版本：CleanTool {TOOL_VERSION}  ·  开源免费便携版",
            font=(FONT_FAMILY, 10, "bold"),
            fg=ACCENT_PRIMARY,
            bg=BG_CARD,
        )
        self._ver_info_label.pack(side="left")
        self._verify_install_btn = tk.Button(
            ver_row,
            text="校验安装包完整性与签名",
            command=self._run_verify_installation,
            font=(FONT_FAMILY, 9, "bold"),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=14,
            pady=5,
            cursor="hand2",
        )
        self._verify_install_btn.pack(side="right")

        self._integrity_result_var = tk.StringVar(
            value="点击右侧按钮可对程序全部文件进行 SHA-256 完整性核验并检测 Windows 数字签名状态，确认未被第三方篡改。"
        )
        tk.Label(
            trust_card,
            textvariable=self._integrity_result_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            anchor="w",
            justify="left",
            wraplength=800,
            padx=12,
            pady=8,
        ).pack(fill="x")

        # Card 2: Manual version & update checker (HTTPS latest.json or local file)
        upd_card = self._make_card(tab, padx=20, pady=16)
        upd_card.pack(fill="x")

        tk.Label(
            upd_card,
            text="检查更新（仅手动点击时触发，默认绝不后台联网）",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        tk.Label(
            upd_card,
            text=(
                "隐私承诺：本软件不设后台更新服务。只有当你主动点击「立即检查更新」时，才会向你填写的 https:// 更新清单"
                "（如 GitHub Releases / 官网 latest.json）发起一次只读请求，不上传任何文件路径或设备隐私。"
            ),
            font=(FONT_FAMILY, 9),
            fg=TEXT_MUTED,
            bg=BG_CARD,
            anchor="w",
            justify="left",
            wraplength=820,
        ).pack(fill="x", pady=(0, 10))

        ch_row = tk.Frame(upd_card, bg=BG_CARD)
        ch_row.pack(fill="x", pady=(0, 8))
        tk.Label(ch_row, text="更新通道：", font=(FONT_FAMILY, 9), fg=TEXT_PRIMARY, bg=BG_CARD, width=14, anchor="w").pack(side="left")
        ch_combo = ttk.Combobox(
            ch_row,
            textvariable=self._update_channel_var,
            values=list(UPDATE_CHANNEL_LABELS.values()),
            state="readonly",
            width=20,
        )
        ch_combo.pack(side="left")

        url_row = tk.Frame(upd_card, bg=BG_CARD)
        url_row.pack(fill="x", pady=(0, 10))
        tk.Label(url_row, text="更新清单地址：", font=(FONT_FAMILY, 9), fg=TEXT_PRIMARY, bg=BG_CARD, width=14, anchor="w").pack(side="left")
        ttk.Entry(url_row, textvariable=self._update_url_var).pack(side="left", fill="x", expand=True, padx=(0, 8))
        tk.Button(
            url_row,
            text="选择本地清单",
            command=self._browse_local_update_manifest,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            url_row,
            text="保存更新源",
            command=self._save_update_settings,
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="left")

        btn_row = tk.Frame(upd_card, bg=BG_CARD)
        btn_row.pack(fill="x", pady=(0, 10))
        self._check_update_btn = tk.Button(
            btn_row,
            text="立即检查更新",
            command=self._run_check_update,
            font=(FONT_FAMILY, 10, "bold"),
            bg=ACCENT_PRIMARY,
            fg="#FFFFFF",
            activebackground=ACCENT_PRIMARY_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=18,
            pady=7,
            cursor="hand2",
        )
        self._check_update_btn.pack(side="left")

        self._download_update_btn = tk.Button(
            btn_row,
            text="校验并下载新版本",
            command=self._run_download_update,
            state="disabled",
            font=(FONT_FAMILY, 9, "bold"),
            bg="#CBD5E1",
            fg="#FFFFFF",
            disabledforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=7,
        )
        self._download_update_btn.pack(side="left", padx=(10, 0))

        self._open_release_page_btn = tk.Button(
            btn_row,
            text="打开官方发布页",
            command=self._open_release_page,
            state="disabled",
            font=(FONT_FAMILY, 9),
            bg=BG_SUBTLE,
            fg=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=7,
        )
        self._open_release_page_btn.pack(side="left", padx=(8, 0))

        self._update_result_var = tk.StringVar(
            value="提示：填入开源发布页的 https://.../latest.json 地址（或选择本地 latest.json 文件）后点击「立即检查更新」。"
        )
        tk.Label(
            upd_card,
            textvariable=self._update_result_var,
            font=(FONT_FAMILY, 9),
            fg=TEXT_SECONDARY,
            bg=BG_SUBTLE,
            anchor="w",
            justify="left",
            wraplength=800,
            padx=12,
            pady=10,
        ).pack(fill="x")

        return tab

    def _build_settings_help_tab(self, parent: tk.Misc) -> tk.Frame:
        tab = tk.Frame(parent, bg=BG_CANVAS, padx=4, pady=12)

        guide_card = self._make_card(tab, padx=20, pady=16)
        guide_card.pack(fill="x", pady=(0, 12))
        tk.Label(
            guide_card,
            text="三步上手指南",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 8))
        guide_text = (
            "1. 看空间：在「空间总览」点击「扫描磁盘空间」，一眼看清 C 盘剩余空间、最大文件和文件夹占用。\n"
            "2. 安心清：进入「清理文件」，单击任意文件先看“这是什么 / 删了会怎样 / 能不能删”。\n"
            "   · 不确定时，点击「放入暂存箱（可找回）」，文件会保留 1～7 天，随时可恢复。\n"
            "   · 确认不再需要时，点击「永久删除」，阅读风险提示并勾选同意后立即彻底释放空间。\n"
            "3. 随时找回：在「恢复区」可随时把暂存的文件一键还原，或对已到期/不再需要的文件执行永久删除。"
        )
        tk.Label(
            guide_card,
            text=guide_text,
            font=(FONT_FAMILY, 10),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            justify="left",
            anchor="w",
        ).pack(fill="x")

        privacy_card = self._make_card(tab, padx=20, pady=16)
        privacy_card.pack(fill="x")
        tk.Label(
            privacy_card,
            text="安全边界与隐私承诺",
            font=(FONT_FAMILY, 11, "bold"),
            fg=TEXT_PRIMARY,
            bg=BG_CARD,
            anchor="w",
        ).pack(fill="x", pady=(0, 8))
        privacy_text = (
            "· 纯本地离线运行：不联网、无账号、无广告、不上传你的任何文件或路径信息。\n"
            "· 无后台常驻服务：关闭窗口即完全退出，不安装计划任务，不偷偷在后台删文件。\n"
            "· 关键文件强制保护：Windows 系统核心、个人文档、照片、桌面文件与未知文件均受保护，不会出现在可清理列表中。\n"
            f"· 软件版本：CleanTool {TOOL_VERSION}"
        )
        tk.Label(
            privacy_card,
            text=privacy_text,
            font=(FONT_FAMILY, 10),
            fg=TEXT_SECONDARY,
            bg=BG_CARD,
            justify="left",
            anchor="w",
        ).pack(fill="x")

        return tab

    # -----------------------------------------------------------------------
    # Async probes & background worker helper
    # -----------------------------------------------------------------------
    def _schedule_async_probes(self) -> None:
        self._probe_efs_async()
        self._probe_dev_cache_async()

    def _probe_efs_async(self) -> None:
        def _work() -> None:
            try:
                settings = self.service.quarantine_settings()
                probe = settings.get("encryption_probe") or {}
                ok = bool(probe.get("supported"))
                reason = str(probe.get("reason") or "")
                text = "（当前 NTFS 卷支持 EFS 加密）" if ok else f"（当前环境不支持：{reason or '非 NTFS 或 EFS 未启用'}）"
            except Exception:
                text = "（暂无法检测 EFS 支持）"
            self.after(0, lambda: self._safe_set_label(self._efs_probe_label, text))

        threading.Thread(target=_work, daemon=True).start()

    def _probe_dev_cache_async(self) -> None:
        manager = self._dev_manager_var.get() or "npm"
        self._dev_status_var.set(f"正在检测 {manager} 缓存状态...")

        def _work() -> None:
            try:
                if manager == "npm":
                    st = NpmCacheService().status()
                elif manager == "pip":
                    st = PipCacheService().status()
                else:
                    st = self.service.p324_status(manager)
                ready = bool(st.get("available") or st.get("can_clean") or st.get("status") == "ready")
                cmd = " ".join(st.get("command") or [])
                detail = str(st.get("message") or st.get("cache_dir") or "")
                if ready:
                    msg = f"{manager} 已就绪 · {cmd or detail or '可通过官方命令清理缓存'}"
                else:
                    msg = f"{manager} 未安装或暂不可用：{detail or '未检测到对应工具'}"
            except Exception as exc:
                msg = f"检测 {manager} 失败：{exc}"
            self.after(0, lambda: self._dev_status_var.set(msg))

        threading.Thread(target=_work, daemon=True).start()

    def _safe_set_label(self, widget: tk.Label, text: str) -> None:
        try:
            if widget.winfo_exists():
                widget.configure(text=text)
        except tk.TclError:
            pass

    def _run_in_bg(
        self,
        fn: Callable[[], Any],
        on_done: Callable[[Any, Optional[Exception]], None],
        *,
        busy_msg: str = "正在处理...",
    ) -> None:
        if self._busy_action:
            return
        self._busy_action = True
        self._status_var.set(busy_msg)

        def _worker() -> None:
            try:
                result = fn()
                err = None
            except Exception as exc:  # noqa: BLE001
                result = None
                err = exc

            def _finish() -> None:
                self._busy_action = False
                on_done(result, err)

            try:
                self.after(0, _finish)
            except tk.TclError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    # -----------------------------------------------------------------------
    # Overview logic & scan polling
    # -----------------------------------------------------------------------
    def _refresh_all_views(self) -> None:
        self._refresh_overview_header()
        self._refresh_overview_tables()
        self._refresh_clean_candidates()
        self._refresh_stash_view()
        self._refresh_settings_form()

    def _refresh_overview_header(self) -> None:
        try:
            wm = self.service.p4_watermark()
        except Exception:
            wm = {}
        total = int(wm.get("total_bytes", 0) or 0)
        free = int(wm.get("free_bytes", 0) or 0)
        used = max(0, total - free)
        used_ratio = (used / total) if total > 0 else 0.0
        free_pct = (free / total * 100.0) if total > 0 else 0.0
        self._disk_ratio = used_ratio

        if total > 0:
            self._ov_free_label.configure(text=f"C 盘剩余空间：{format_bytes(free)}（占比 {free_pct:.1f}%）")
            if free_pct >= 20.0:
                badge_txt, badge_fg, badge_bg = "空间充足", TEXT_SAFE, BG_BADGE_SAFE
            elif free_pct >= 10.0:
                badge_txt, badge_fg, badge_bg = "空间偏紧", TEXT_WARN, BG_BADGE_WARN
            else:
                badge_txt, badge_fg, badge_bg = "空间告急", TEXT_DANGER, BG_BADGE_DANGER
            self._ov_health_badge.configure(text=badge_txt, fg=badge_fg, bg=badge_bg)
            self._mini_disk_text.configure(text=f"剩 {format_bytes(free)} / 共 {format_bytes(total)}")
        else:
            self._ov_free_label.configure(text="C 盘剩余空间：读取中")
            self._mini_disk_text.configure(text="暂无磁盘信息")

        stash_info = self.service.stash_list()
        stash_bytes = int(stash_info.get("total_bytes", 0) or 0)
        stash_count = int(stash_info.get("total_count", 0) or 0)
        self._ov_detail_label.configure(
            text=(
                f"已用 {format_bytes(used)} / 总计 {format_bytes(total)}"
                f"  ·  暂存箱 {stash_count} 个文件（{format_bytes(stash_bytes)}）"
            )
        )
        self._draw_disk_bars()

        if self._clean_total > 0:
            self._ov_goto_clean_btn.configure(
                text=f"发现可清理 {format_bytes(self._clean_all_bytes)} → 去清理"
            )
        else:
            self._ov_goto_clean_btn.configure(text="前往清理文件 →")

    def _draw_disk_bars(self) -> None:
        ratio = max(0.0, min(1.0, float(getattr(self, "_disk_ratio", 0.0))))
        fill_color = ACCENT_PRIMARY if ratio < 0.80 else ("#D97706" if ratio < 0.90 else ACCENT_DANGER)
        for canvas in (self._ov_disk_canvas, self._mini_disk_bar):
            try:
                w = max(canvas.winfo_width(), 120)
                h = max(canvas.winfo_height(), 8)
                canvas.delete("all")
                canvas.create_rectangle(0, 0, w, h, fill="#E2E8F0", outline="")
                if ratio > 0:
                    canvas.create_rectangle(0, 0, int(w * ratio), h, fill=fill_color, outline="")
            except tk.TclError:
                pass

    def _start_full_home_scan(self) -> None:
        """Scan safe cleanable files first, then run full-disk occupancy scan."""
        res = self.service.p2_scan(ScanOptions())
        if res.get("status") != "started":
            messagebox.showinfo("提示", str(res.get("message", "当前无法启动扫描。")), parent=self)
            return
        self._chained_occupancy = True
        self._last_scan_phase = "clean"
        self._set_scanning_ui(True, "第 1/2 步：正在扫描可安全清理的缓存文件...")
        self._schedule_scan_poll()

    def _start_clean_scan_only(self) -> None:
        res = self.service.p2_scan(ScanOptions())
        if res.get("status") != "started":
            messagebox.showinfo("提示", str(res.get("message", "当前无法启动扫描。")), parent=self)
            return
        self._chained_occupancy = False
        self._last_scan_phase = "clean"
        self._set_scanning_ui(True, "正在扫描可安全清理的缓存文件...")
        self._schedule_scan_poll()

    def _cancel_active_scan(self) -> None:
        self._chained_occupancy = False
        self.service.cancel_scan()
        self._status_var.set("正在取消扫描...")

    def _set_scanning_ui(self, scanning: bool, message: str = "") -> None:
        if scanning:
            self._ov_scan_btn.configure(state="disabled", bg="#93C5FD")
            self._clean_scan_btn.configure(state="disabled", bg="#93C5FD")
            self._ov_cancel_btn.pack(fill="x", pady=(6, 0))
            self._ov_progress_frame.pack(fill="x")
            self._ov_progress_text.configure(text=message)
            self._ov_progressbar.start(14)
            self._status_var.set(message)
        else:
            self._ov_scan_btn.configure(state="normal", bg=ACCENT_PRIMARY)
            self._clean_scan_btn.configure(state="normal", bg=ACCENT_PRIMARY)
            self._ov_cancel_btn.pack_forget()
            self._ov_progressbar.stop()
            self._ov_progress_frame.pack_forget()

    def _schedule_scan_poll(self) -> None:
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
        self._poll_job = self.after(300, self._poll_scan_progress)

    def _poll_scan_progress(self) -> None:
        self._poll_job = None
        st = self.service.status()
        if st.get("busy"):
            files = int(st.get("files_seen", 0) or 0)
            size = int(st.get("bytes_seen", 0) or 0)
            phase = (
                "第 1/2 步：正在查找可安全清理文件"
                if self._last_scan_phase == "clean" and self._chained_occupancy
                else (
                    "第 2/2 步：正在统计 C 盘大文件与文件夹占用"
                    if self._last_scan_phase == "occupancy"
                    else "正在查找可安全清理文件"
                )
            )
            msg = f"{phase}... 已扫描 {files:,} 个文件（{format_bytes(size)}）"
            self._ov_progress_text.configure(text=msg)
            self._status_var.set(msg)
            self._schedule_scan_poll()
            return

        # Scan finished
        if self._last_scan_phase == "clean":
            self._clean_offset = 0
            self._clean_checked.clear()
            self._refresh_clean_candidates()
            self._refresh_overview_header()
            if self._chained_occupancy:
                self._chained_occupancy = False
                occ = self.service.start_occupancy_scan(OccupancyOptions())
                if occ.get("status") == "started":
                    self._last_scan_phase = "occupancy"
                    self._set_scanning_ui(True, "第 2/2 步：正在统计 C 盘大文件与文件夹占用...")
                    self._schedule_scan_poll()
                    return

        self._set_scanning_ui(False)
        self._refresh_overview_header()
        self._refresh_overview_tables()
        self._refresh_clean_candidates()
        self._status_var.set("扫描完成 · 点击「大文件排行」或进入「清理文件」查看结果")

    def _lens_min_bytes(self) -> int:
        chosen = self._lens_min_var.get()
        for label, val in self.LENS_MIN_SIZES:
            if label == chosen:
                return val
        return 0

    def _refresh_overview_tables(self) -> None:
        data = self.service.space_lens_view(
            scope=self._lens_scope,
            path=self._lens_custom_path,
            min_bytes=self._lens_min_bytes(),
            limit=300,
        )
        self._lens_parent_path = str(data.get("parent_path", "") or "")
        items = data.get("items", []) or []
        self._lens_items_by_path = {str(it["path"]): it for it in items if it.get("path")}
        self._lens_checked = {p for p in self._lens_checked if p in self._lens_items_by_path}

        # Show or hide drill-down breadcrumb bar
        if self._lens_custom_path:
            self._lens_crumb_label.configure(text=f"当前目录：{self._lens_custom_path}")
            self._lens_crumb_bar.pack(fill="x", pady=(0, 6), before=self._lens_tree.master)
        else:
            self._lens_crumb_bar.pack_forget()

        self._render_lens_rows(has_index=bool(data.get("has_index")), scope_label=str(data.get("scope_label", "")))
        self._update_lens_action_bar()

    def _render_lens_rows(self, *, has_index: Optional[bool] = None, scope_label: str = "") -> None:
        self._lens_tree.delete(*self._lens_tree.get_children())
        self._lens_iid_to_path.clear()
        keyword = self._lens_search_var.get().strip().lower()
        shown = 0
        shown_bytes = 0
        for path, item in self._lens_items_by_path.items():
            owner = str(item.get("owner", "") or "")
            name = str(item.get("name", "") or "")
            what = str(item.get("what", "") or "")
            if keyword and (
                keyword not in owner.lower()
                and keyword not in name.lower()
                and keyword not in what.lower()
                and keyword not in path.lower()
            ):
                continue
            locked = bool(item.get("locked"))
            mark = "🔒" if locked else ("☑" if path in self._lens_checked else "☐")
            display_name = f"📁 {name}" if item.get("is_dir") else name
            size = int(item.get("size", 0) or 0)
            iid = self._lens_tree.insert(
                "",
                "end",
                values=(
                    mark,
                    format_bytes(size),
                    owner,
                    display_name,
                    what,
                    str(item.get("action_label", "按需自选")),
                ),
            )
            self._lens_iid_to_path[iid] = path
            shown += 1
            shown_bytes += size

        if shown > 0:
            header_lbl = scope_label or self._lens_custom_path or "当前视图"
            self._ov_count_label.configure(
                text=f"{header_lbl} · 显示 {shown} 项，合计 {format_bytes(shown_bytes)}（按大小从高到低）"
            )
        elif has_index is False:
            self._ov_count_label.configure(
                text="请点击右上角「一键扫描 C 盘空间」，扫描后会列出每个文件夹和文件是谁的、占了多大"
            )
        else:
            self._ov_count_label.configure(text="当前筛选条件下没有匹配项目（可调低大小门槛或清空搜索词）")

    def _on_lens_tree_click(self, event: tk.Event) -> None:
        if self._lens_tree.identify_region(event.x, event.y) != "cell":
            return
        if self._lens_tree.identify_column(event.x) != "#1":
            return
        iid = self._lens_tree.identify_row(event.y)
        if iid:
            self._toggle_lens_iid(iid)

    def _on_lens_space_toggle(self, _event: tk.Event) -> None:
        sel = self._lens_tree.selection()
        if sel:
            self._toggle_lens_iid(sel[0])

    def _toggle_lens_iid(self, iid: str) -> None:
        path = self._lens_iid_to_path.get(iid)
        if not path:
            return
        item = self._lens_items_by_path.get(path) or {}
        if item.get("locked"):
            self._ov_hint_var.set(f"已保护：{item.get('name', '')} 属于系统关键或本工具核心目录，禁止勾选和删除。")
            return
        if path in self._lens_checked:
            self._lens_checked.remove(path)
            mark = "☐"
        else:
            self._lens_checked.add(path)
            mark = "☑"
        vals = list(self._lens_tree.item(iid, "values"))
        if vals:
            vals[0] = mark
            self._lens_tree.item(iid, values=vals)
        self._update_lens_action_bar()

    def _on_lens_tree_select(self, _event: tk.Event) -> None:
        sel = self._lens_tree.selection()
        if not sel:
            return
        path = self._lens_iid_to_path.get(sel[0], "")
        item = self._lens_items_by_path.get(path)
        if not item:
            return
        self._lens_focused_path = path
        self._ov_hint_var.set(
            f"【{item['owner']} · {item['name']}】删了会怎样：{item['impact']}  |  位置：{path}"
        )

    def _on_lens_tree_double_click(self, event: tk.Event) -> None:
        # Avoid drilling down if user double-clicked the checkbox column
        if self._lens_tree.identify_column(event.x) == "#1":
            return
        sel = self._lens_tree.selection()
        if not sel:
            return
        path = self._lens_iid_to_path.get(sel[0], "")
        item = self._lens_items_by_path.get(path)
        if not item:
            return
        if item.get("is_dir"):
            self._lens_custom_path = path
            self._lens_checked.clear()
            self._update_lens_scope_styles()
            self._refresh_overview_tables()
        else:
            _open_in_explorer(path)

    def _lens_go_up(self) -> None:
        if not self._lens_parent_path:
            self._lens_reset_drill()
            return
        self._lens_custom_path = self._lens_parent_path
        self._lens_checked.clear()
        self._refresh_overview_tables()

    def _lens_reset_drill(self) -> None:
        self._lens_custom_path = ""
        self._lens_checked.clear()
        self._update_lens_scope_styles()
        self._refresh_overview_tables()

    def _lens_clear_selection(self) -> None:
        self._lens_checked.clear()
        for iid, path in self._lens_iid_to_path.items():
            item = self._lens_items_by_path.get(path) or {}
            if item.get("locked"):
                continue
            vals = list(self._lens_tree.item(iid, "values"))
            if vals:
                vals[0] = "☐"
                self._lens_tree.item(iid, values=vals)
        self._update_lens_action_bar()

    def _lens_selected_items(self) -> tuple[list[dict], int]:
        chosen: list[dict] = []
        total = 0
        for path in sorted(self._lens_checked):
            item = self._lens_items_by_path.get(path)
            if item and not item.get("locked"):
                chosen.append(item)
                total += int(item.get("size", 0) or 0)
        return chosen, total

    def _update_lens_action_bar(self) -> None:
        chosen, total = self._lens_selected_items()
        days = int(self.service.quarantine_settings().get("retention_days", 3))
        self._lens_stash_btn.configure(text=f"放入暂存箱（可找回 · 保留 {days} 天）")
        if chosen:
            self._lens_selected_label.configure(
                text=f"已选 {len(chosen)} 项（共 {format_bytes(total)}）",
                fg=ACCENT_PRIMARY,
            )
        else:
            self._lens_selected_label.configure(
                text="已选 0 项（0 B） · 双击文件夹可下钻看内部 · 🔒 为系统关键保护",
                fg=TEXT_SECONDARY,
            )

    def _on_lens_move_to_stash(self) -> None:
        chosen, total = self._lens_selected_items()
        if not chosen:
            messagebox.showinfo("提示", "请先勾选左侧 ☐ 选择要处理的目录或文件。", parent=self)
            return
        personal = [it for it in chosen if it.get("action_level") == "personal_caution"]
        if personal:
            names = "、".join(f"{it['owner']}({it['name']})" for it in personal[:4])
            ok = messagebox.askyesno(
                "确认移入暂存箱",
                f"你勾选了包含重要软件/个人数据的项目：{names}。\n\n"
                "移入暂存箱后，对应软件可能暂时无法读取这些数据，但随时可在「恢复区」一键完整还原。\n"
                "确定要移入暂存箱吗？",
                parent=self,
            )
            if not ok:
                return
        payload = [{"path": it["path"], "size": it["size"]} for it in chosen]

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                messagebox.showerror("移入失败", str(err), parent=self)
                return
            res = result or {}
            msg = str(res.get("message", ""))
            if int(res.get("stashed", 0) or 0) > 0:
                messagebox.showinfo("已放入暂存箱", msg, parent=self)
            else:
                messagebox.showwarning("未能移入", msg or "所选项目被占用或受保护。", parent=self)
            self._lens_checked.clear()
            self._refresh_overview_tables()
            self._refresh_stash_view()
            self._refresh_overview_header()
            self._status_var.set(msg)

        self._run_in_bg(
            lambda: self.service.user_stash_items(payload),
            _done,
            busy_msg=f"正在将 {len(chosen)} 项（{format_bytes(total)}）移入暂存箱...",
        )

    def _on_lens_permanent_delete(self) -> None:
        chosen, total = self._lens_selected_items()
        if not chosen:
            messagebox.showinfo("提示", "请先勾选左侧 ☐ 选择要永久删除的目录或文件。", parent=self)
            return
        days = int(self.service.quarantine_settings().get("retention_days", 3))
        sample_names = [f"{it['owner']} / {it['name']} ({format_bytes(it['size'])})" for it in chosen]
        dlg = PermanentDeleteDialog(
            self,
            count=len(chosen),
            total_bytes=total,
            retention_days=days,
            from_stash=False,
            sample_names=sample_names,
        )
        self.wait_window(dlg)
        if not dlg.confirmed:
            return
        payload = [{"path": it["path"], "size": it["size"]} for it in chosen]

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                messagebox.showerror("删除失败", str(err), parent=self)
                return
            res = result or {}
            purged = int(res.get("purged", 0) or 0)
            released = int(res.get("bytes_released", 0) or 0)
            msg = str(res.get("message", ""))
            if purged > 0:
                messagebox.showinfo(
                    "永久删除完成",
                    f"已永久删除 {purged} 项，释放空间 {format_bytes(released)}。\n{msg}",
                    parent=self,
                )
            else:
                messagebox.showwarning("未能删除", msg or "目标可能被程序占用或受保护。", parent=self)
            self._lens_checked.clear()
            self._refresh_overview_tables()
            self._refresh_stash_view()
            self._refresh_overview_header()
            self._status_var.set(msg)

        self._run_in_bg(
            lambda: self.service.user_permanent_delete_items(payload, confirm_permanent=True),
            _done,
            busy_msg=f"正在永久删除 {len(chosen)} 项（{format_bytes(total)}）...",
        )

    def _open_overview_selected(self) -> None:
        sel = self._lens_tree.selection()
        if sel:
            path = self._lens_iid_to_path.get(sel[0], "")
            if path:
                _open_in_explorer(path)
                return
        if self._lens_custom_path:
            _open_in_explorer(self._lens_custom_path)

    # -----------------------------------------------------------------------
    # Clean page logic
    # -----------------------------------------------------------------------
    def _refresh_clean_candidates(self) -> None:
        try:
            data = self.service.p2_candidates(offset=self._clean_offset, limit=PAGE_SIZE)
            items = data.get("items", []) or []
            totals = data.get("totals") if isinstance(data.get("totals"), dict) else {}
            self._clean_total = int(data.get("total", totals.get("files", len(items))) or 0)
            self._clean_all_bytes = int(
                totals.get("bytes")
                or data.get("total_bytes")
                or sum(int(x.get("size", 0) or 0) for x in items)
            )
        except ServiceError:
            items = []
            self._clean_total = 0
            self._clean_all_bytes = 0

        self._clean_records = {int(item["record_id"]): item for item in items if "record_id" in item}
        # Drop stale checked ids that are no longer on this page
        self._clean_checked = {rid for rid in self._clean_checked if rid in self._clean_records}
        self._render_clean_table()
        self._update_clean_action_bar()

    def _current_category_key(self) -> str:
        chosen = self._clean_cat_var.get()
        for key, label, _ in CATEGORY_GROUPS:
            if label == chosen:
                return key
        return "all"

    def _render_clean_table(self) -> None:
        self._clean_tree.delete(*self._clean_tree.get_children())
        self._clean_iid_to_rid.clear()
        cat_key = self._current_category_key()
        keyword = self._clean_search_var.get().strip().lower()

        shown = 0
        for rid, rec in self._clean_records.items():
            path = str(rec.get("path", "") or "")
            name = Path(path).name or path
            rule_title = str(rec.get("rule_title", "") or rec.get("rule_id", "") or "")
            category = str(rec.get("category", "") or "")
            if not matches_category_group(cat_key, category, rule_title):
                continue
            if keyword and keyword not in name.lower() and keyword not in path.lower() and keyword not in rule_title.lower():
                continue
            mark = "☑" if rid in self._clean_checked else "☐"
            size = int(rec.get("size", 0) or 0)
            cat_label = friendly_category_label(category, rule_title)
            action_class = str(rec.get("action_class", "A") or "A")
            advice = "可安全清理（建议先关软件）" if action_class == "B" else "可安全清理"
            iid = self._clean_tree.insert(
                "",
                "end",
                values=(mark, name, format_bytes(size), cat_label, advice),
            )
            self._clean_iid_to_rid[iid] = rid
            shown += 1

        if self._clean_total > 0:
            page_no = self._clean_offset // PAGE_SIZE + 1
            pages = max(1, (self._clean_total + PAGE_SIZE - 1) // PAGE_SIZE)
            self._clean_summary_label.configure(
                text=f"共找到 {self._clean_total:,} 个可清理文件（本页显示 {shown} 个）"
            )
            self._clean_page_label.configure(
                text=f"第 {page_no} / {pages} 页 · 单击行查看用途说明，点击左侧 ☐ 勾选"
            )
            self._clean_prev_btn.configure(state="normal" if self._clean_offset > 0 else "disabled")
            self._clean_next_btn.configure(
                state="normal" if self._clean_offset + PAGE_SIZE < self._clean_total else "disabled"
            )
        else:
            self._clean_summary_label.configure(text="暂无可清理文件（点击「扫描可清理文件」开始）")
            self._clean_page_label.configure(text="点击「扫描可清理文件」查找可安全清理的缓存")
            self._clean_prev_btn.configure(state="disabled")
            self._clean_next_btn.configure(state="disabled")

        self._update_clean_action_bar()

    def _on_clean_tree_click(self, event: tk.Event) -> None:
        region = self._clean_tree.identify_region(event.x, event.y)
        if region != "cell":
            return
        col = self._clean_tree.identify_column(event.x)
        iid = self._clean_tree.identify_row(event.y)
        if not iid:
            return
        if col == "#1":
            self._toggle_clean_iid(iid)

    def _on_clean_space_toggle(self, _event: tk.Event) -> None:
        sel = self._clean_tree.selection()
        if sel:
            self._toggle_clean_iid(sel[0])

    def _toggle_clean_iid(self, iid: str) -> None:
        rid = self._clean_iid_to_rid.get(iid)
        if rid is None:
            return
        if rid in self._clean_checked:
            self._clean_checked.remove(rid)
            mark = "☐"
        else:
            self._clean_checked.add(rid)
            mark = "☑"
        values = list(self._clean_tree.item(iid, "values"))
        if values:
            values[0] = mark
            self._clean_tree.item(iid, values=values)
        self._update_clean_action_bar()

    def _on_clean_tree_select(self, _event: tk.Event) -> None:
        sel = self._clean_tree.selection()
        if not sel:
            return
        rid = self._clean_iid_to_rid.get(sel[0])
        if rid is None:
            return
        rec = self._clean_records.get(rid) or {}
        path = str(rec.get("path", "") or "")
        rule_id = str(rec.get("rule_id", "") or "")
        size = int(rec.get("size", 0) or 0)
        self._clean_focused_path = path
        exp = self.service.explain_file(path, rule_id=rule_id or None)

        self._exp_title_label.configure(text=f"当前查看：{exp['name']}（{format_bytes(size)}）")
        if exp["can_delete"]:
            self._exp_safety_badge.configure(
                text=exp["safety_label"],
                fg=TEXT_WARN if exp["requires_closed"] else TEXT_SAFE,
                bg=BG_BADGE_WARN if exp["requires_closed"] else BG_BADGE_SAFE,
            )
        else:
            self._exp_safety_badge.configure(
                text=exp["safety_label"], fg=TEXT_SECONDARY, bg=BG_BADGE_PROT
            )
        self._exp_what_var.set(exp["what"])
        self._exp_impact_var.set(exp["impact"])
        can_text = (
            f"可以安全清理。{('清理前请先关闭对应的浏览器或软件。' if exp['requires_closed'] else '可直接放入暂存箱或永久删除。')}"
            if exp["can_delete"]
            else f"不可清理：{exp['safety_label']}"
        )
        self._exp_can_var.set(can_text)
        self._exp_path_var.set(f"位置：{exp['path']}")

    def _clean_select_all_visible(self) -> None:
        for iid, rid in self._clean_iid_to_rid.items():
            self._clean_checked.add(rid)
            values = list(self._clean_tree.item(iid, "values"))
            if values:
                values[0] = "☑"
                self._clean_tree.item(iid, values=values)
        self._update_clean_action_bar()

    def _clean_clear_selection(self) -> None:
        self._clean_checked.clear()
        for iid in self._clean_iid_to_rid:
            values = list(self._clean_tree.item(iid, "values"))
            if values:
                values[0] = "☐"
                self._clean_tree.item(iid, values=values)
        self._update_clean_action_bar()

    def _clean_prev_page(self) -> None:
        if self._clean_offset >= PAGE_SIZE:
            self._clean_offset -= PAGE_SIZE
            self._clean_checked.clear()
            self._refresh_clean_candidates()

    def _clean_next_page(self) -> None:
        if self._clean_offset + PAGE_SIZE < self._clean_total:
            self._clean_offset += PAGE_SIZE
            self._clean_checked.clear()
            self._refresh_clean_candidates()

    def _selected_clean_stats(self) -> tuple[list[int], int, bool, list[str]]:
        rids = sorted(self._clean_checked)
        total_bytes = 0
        needs_closed = False
        names: list[str] = []
        for rid in rids:
            rec = self._clean_records.get(rid) or {}
            total_bytes += int(rec.get("size", 0) or 0)
            if str(rec.get("action_class", "") or "") == "B":
                needs_closed = True
            names.append(Path(str(rec.get("path", "") or "")).name or str(rid))
        return rids, total_bytes, needs_closed, names

    def _update_clean_action_bar(self) -> None:
        rids, total_bytes, needs_closed, _ = self._selected_clean_stats()
        days = int(self.service.quarantine_settings().get("retention_days", 3))
        self._btn_stash.configure(text=f"放入暂存箱（可找回 · 保留 {days} 天）")
        hint = " · 包含需先关闭软件的缓存，请勾选上方确认框" if needs_closed else ""
        self._clean_selected_info.configure(
            text=f"已选 {len(rids)} 个文件（共 {format_bytes(total_bytes)}）{hint}",
            fg=TEXT_WARN if needs_closed and not self._apps_closed_var.get() else TEXT_MUTED,
        )

    def _on_clean_move_to_stash(self) -> None:
        rids, total_bytes, needs_closed, _ = self._selected_clean_stats()
        if not rids:
            messagebox.showinfo("提示", "请先勾选左侧 ☐ 选择要清理的文件。", parent=self)
            return
        if needs_closed and not self._apps_closed_var.get():
            messagebox.showwarning(
                "请先确认关闭软件",
                "你勾选的文件包含浏览器或软件缓存。\n请先关闭相关软件并勾选「我已关闭相关浏览器和软件」，再放入暂存箱。",
                parent=self,
            )
            return
        apps_closed = bool(self._apps_closed_var.get())

        def _work() -> dict:
            plan = self.service.p2_plan(rids, apps_closed=apps_closed)
            if plan.get("status") not in ("planned", "ready"):
                return {"status": "rejected", "message": plan.get("message", "未能生成清理计划。")}
            return self.service.p2_apply(str(plan.get("plan_id", "")), apply=True)

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                messagebox.showerror("操作失败", f"放入暂存箱时出错：{err}", parent=self)
                return
            summary = (result or {}).get("summary") or {}
            moved = int(summary.get("succeeded", 0) or 0)
            failed = int(summary.get("failed", 0) or 0) + int(summary.get("rejected", 0) or 0)
            msg = str((result or {}).get("message") or f"已将 {moved} 个文件放入暂存箱。")
            if moved > 0:
                days = int(self.service.quarantine_settings().get("retention_days", 3))
                messagebox.showinfo(
                    "已放入暂存箱",
                    f"已成功将 {moved} 个文件放入暂存箱（保留 {days} 天，随时可在「恢复区」还原）。"
                    + (f"\n另有 {failed} 个文件跳过或被占用。" if failed else ""),
                    parent=self,
                )
            else:
                messagebox.showwarning("未移入文件", msg, parent=self)
            self._clean_checked.clear()
            self._refresh_clean_candidates()
            self._refresh_stash_view()
            self._refresh_overview_header()
            self._status_var.set(msg)

        self._run_in_bg(_work, _done, busy_msg=f"正在将 {len(rids)} 个文件（{format_bytes(total_bytes)}）移入暂存箱...")

    def _on_clean_permanent_delete(self) -> None:
        rids, total_bytes, needs_closed, names = self._selected_clean_stats()
        if not rids:
            messagebox.showinfo("提示", "请先勾选左侧 ☐ 选择要删除的文件。", parent=self)
            return
        if needs_closed and not self._apps_closed_var.get():
            messagebox.showwarning(
                "请先确认关闭软件",
                "你勾选的文件包含浏览器或软件缓存。\n请先关闭相关软件并勾选「我已关闭相关浏览器和软件」，再执行删除。",
                parent=self,
            )
            return
        days = int(self.service.quarantine_settings().get("retention_days", 3))
        dlg = PermanentDeleteDialog(
            self,
            count=len(rids),
            total_bytes=total_bytes,
            retention_days=days,
            from_stash=False,
            sample_names=names,
        )
        self.wait_window(dlg)
        if not dlg.confirmed:
            return
        apps_closed = bool(self._apps_closed_var.get())

        def _work() -> dict:
            return self.service.direct_permanent_delete(
                rids, apps_closed=apps_closed, confirm_permanent=True
            )

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                messagebox.showerror("删除失败", f"永久删除时出错：{err}", parent=self)
                return
            res = result or {}
            purged = int(res.get("purged", 0) or 0)
            released = int(res.get("bytes_released", 0) or 0)
            msg = str(res.get("message", ""))
            if purged > 0:
                messagebox.showinfo(
                    "永久删除完成",
                    f"已永久删除 {purged} 个文件，释放空间 {format_bytes(released)}。\n{msg}",
                    parent=self,
                )
            else:
                messagebox.showwarning("未删除文件", msg or "未能删除所选文件。", parent=self)
            self._clean_checked.clear()
            self._refresh_clean_candidates()
            self._refresh_stash_view()
            self._refresh_overview_header()
            self._status_var.set(msg or "永久删除操作已完成")

        self._run_in_bg(_work, _done, busy_msg=f"正在永久删除 {len(rids)} 个文件...")

    # -----------------------------------------------------------------------
    # Stash (恢复区) logic
    # -----------------------------------------------------------------------
    def _refresh_stash_view(self) -> None:
        data = self.service.stash_list()
        self._stash_last_summary = data
        items = data.get("items", []) or []
        self._stash_items = {str(item["entry_id"]): item for item in items}
        self._stash_checked = {eid for eid in self._stash_checked if eid in self._stash_items}

        # Update sidebar badge
        total_count = int(data.get("total_count", 0) or 0)
        expired_count = int(data.get("expired_count", 0) or 0)
        expired_bytes = int(data.get("expired_bytes", 0) or 0)
        retention_days = int(data.get("retention_days", 3) or 3)

        nav_stash = self._nav_buttons.get("stash")
        if nav_stash:
            badge = f"恢复区 ({total_count})" if total_count > 0 else "恢复区"
            nav_stash["label"].configure(text=badge)

        # Expired banner visibility
        if expired_count > 0:
            self._expired_banner_label.configure(
                text=(
                    f"提醒：暂存箱中有 {expired_count} 个文件（共 {format_bytes(expired_bytes)}）"
                    f"已超过 {retention_days} 天保留期，可一键彻底清理释放空间。"
                )
            )
            self._expired_banner.pack(fill="x", pady=(0, 10), before=self._stash_summary_label.master)
        else:
            self._expired_banner.pack_forget()

        quota_bytes = int(data.get("quota_bytes", 0) or 0)
        quota_text = "不限制" if data.get("unlimited") or quota_bytes <= 0 else format_bytes(quota_bytes)
        if total_count > 0:
            self._stash_summary_label.configure(
                text=(
                    f"暂存箱共有 {total_count} 个文件（共 {format_bytes(data.get('total_bytes', 0))}）"
                    f" · 上限 {quota_text} · 保留期限 {retention_days} 天"
                )
            )
        else:
            self._stash_summary_label.configure(
                text=f"暂存箱当前为空 · 容量上限 {quota_text} · 保留期限 {retention_days} 天"
            )

        self._stash_tree.delete(*self._stash_tree.get_children())
        self._stash_iid_to_eid.clear()
        for item in items:
            eid = str(item["entry_id"])
            mark = "☑" if eid in self._stash_checked else "☐"
            iid = self._stash_tree.insert(
                "",
                "end",
                values=(
                    mark,
                    item.get("file_name", ""),
                    format_bytes(item.get("size", 0)),
                    item.get("remaining_text", ""),
                    item.get("original_path", ""),
                    item.get("status_label", ""),
                ),
            )
            self._stash_iid_to_eid[iid] = eid

        self._update_stash_selected_label()

    def _on_stash_tree_click(self, event: tk.Event) -> None:
        if self._stash_tree.identify_region(event.x, event.y) != "cell":
            return
        if self._stash_tree.identify_column(event.x) != "#1":
            return
        iid = self._stash_tree.identify_row(event.y)
        if not iid:
            return
        eid = self._stash_iid_to_eid.get(iid)
        if not eid:
            return
        if eid in self._stash_checked:
            self._stash_checked.remove(eid)
            mark = "☐"
        else:
            self._stash_checked.add(eid)
            mark = "☑"
        vals = list(self._stash_tree.item(iid, "values"))
        if vals:
            vals[0] = mark
            self._stash_tree.item(iid, values=vals)
        self._update_stash_selected_label()

    def _on_stash_tree_select(self, _event: tk.Event) -> None:
        sel = self._stash_tree.selection()
        if not sel:
            return
        eid = self._stash_iid_to_eid.get(sel[0], "")
        item = self._stash_items.get(eid)
        if not item:
            return
        self._stash_detail_var.set(
            f"{item['file_name']}（{item['rule_title']}）：{item['what']}  |  原位置：{item['original_path']}"
        )

    def _stash_select_all(self) -> None:
        for iid, eid in self._stash_iid_to_eid.items():
            self._stash_checked.add(eid)
            vals = list(self._stash_tree.item(iid, "values"))
            if vals:
                vals[0] = "☑"
                self._stash_tree.item(iid, values=vals)
        self._update_stash_selected_label()

    def _stash_clear_selection(self) -> None:
        self._stash_checked.clear()
        for iid in self._stash_iid_to_eid:
            vals = list(self._stash_tree.item(iid, "values"))
            if vals:
                vals[0] = "☐"
                self._stash_tree.item(iid, values=vals)
        self._update_stash_selected_label()

    def _update_stash_selected_label(self) -> None:
        eids = list(self._stash_checked)
        total = sum(int((self._stash_items.get(eid) or {}).get("size", 0) or 0) for eid in eids)
        self._stash_selected_label.configure(text=f"已选 {len(eids)} 个文件（{format_bytes(total)}）")

    def _on_stash_restore_selected(self) -> None:
        eids = sorted(self._stash_checked)
        if not eids:
            messagebox.showinfo("提示", "请先勾选左侧 ☐ 选择要还原的文件。", parent=self)
            return
        selected_rows = [self._stash_items.get(eid) or {} for eid in eids]
        unrestorable = [r for r in selected_rows if not r.get("can_restore", True)]
        if unrestorable:
            sample = str(unrestorable[0].get("stash_path") or unrestorable[0].get("original_path") or "")
            messagebox.showwarning(
                "需人工核对",
                (
                    f"所选条目中有 {len(unrestorable)} 项处于「需人工核对」状态（如缺少清单或曾异常中断）。\n"
                    "软件已为您原样保留这些数据，未做自动删除或覆盖。\n"
                    + (f"保留位置：{sample}\n" if sample else "")
                    + "请先取消勾选这些条目，或直接打开保留目录人工确认取回。"
                ),
                parent=self,
            )
            return
        legacy_rows = [r for r in selected_rows if r.get("integrity_status") == "legacy_unverified"]
        allow_legacy = False
        if legacy_rows:
            allow_legacy = bool(
                messagebox.askyesno(
                    "旧版暂存数据核对确认",
                    (
                        f"所选条目中有 {len(legacy_rows)} 项来自旧版暂存箱（缺少 SHA-256 完整性记录，"
                        "无法自动校验暂存期间是否曾被外部修改）。\n\n"
                        "是否已完成人工核对并继续原样还原？\n"
                        "（选择「否」将保持现有暂存数据不变）"
                    ),
                    parent=self,
                )
            )
            if not allow_legacy:
                return

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                messagebox.showerror("还原失败", f"还原文件时出错：{err}", parent=self)
                return
            res = result or {}
            msg = str(res.get("message", "还原操作已完成。"))
            messagebox.showinfo("还原结果", msg, parent=self)
            self._stash_checked.clear()
            self._refresh_stash_view()
            self._refresh_overview_header()
            self._status_var.set(msg)

        self._run_in_bg(
            lambda: self.service.stash_restore(eids, allow_unverified_legacy=allow_legacy),
            _done,
            busy_msg=f"正在还原 {len(eids)} 个文件...",
        )

    def _on_stash_purge_selected(self) -> None:
        eids = sorted(self._stash_checked)
        if not eids:
            messagebox.showinfo("提示", "请先勾选左侧 ☐ 选择要永久删除的文件。", parent=self)
            return
        total = sum(int((self._stash_items.get(eid) or {}).get("size", 0) or 0) for eid in eids)
        names = [str((self._stash_items.get(eid) or {}).get("file_name", eid)) for eid in eids]
        days = int(self.service.quarantine_settings().get("retention_days", 3))
        dlg = PermanentDeleteDialog(
            self,
            count=len(eids),
            total_bytes=total,
            retention_days=days,
            from_stash=True,
            sample_names=names,
        )
        self.wait_window(dlg)
        if not dlg.confirmed:
            return

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                messagebox.showerror("删除失败", f"永久删除时出错：{err}", parent=self)
                return
            res = result or {}
            released = int(res.get("bytes_released", 0) or 0)
            msg = str(res.get("message", ""))
            messagebox.showinfo(
                "永久删除结果",
                f"{msg}\n本次释放空间：{format_bytes(released)}",
                parent=self,
            )
            self._stash_checked.clear()
            self._refresh_stash_view()
            self._refresh_overview_header()
            self._status_var.set(msg or "已永久删除所选暂存文件")

        selected_rows = [self._stash_items.get(eid) or {} for eid in eids]
        has_legacy = any(r.get("integrity_status") == "legacy_unverified" for r in selected_rows)
        self._run_in_bg(
            lambda: self.service.stash_purge_permanent(
                eids,
                confirm_permanent=True,
                allow_unverified_legacy=has_legacy,
            ),
            _done,
            busy_msg=f"正在永久删除 {len(eids)} 个暂存文件...",
        )

    def _on_stash_purge_expired(self) -> None:
        data = self.service.stash_list()
        expired = [row for row in data.get("items", []) if row.get("is_expired") and row.get("can_purge")]
        if not expired:
            messagebox.showinfo("提示", "当前没有已到期的暂存文件。", parent=self)
            self._refresh_stash_view()
            return
        total = sum(int(row.get("size", 0) or 0) for row in expired)
        names = [str(row.get("file_name", "")) for row in expired]
        days = int(data.get("retention_days", 3) or 3)
        dlg = PermanentDeleteDialog(
            self,
            count=len(expired),
            total_bytes=total,
            retention_days=days,
            from_stash=True,
            sample_names=names,
        )
        self.wait_window(dlg)
        if not dlg.confirmed:
            return

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                messagebox.showerror("清理失败", f"清理到期文件时出错：{err}", parent=self)
                return
            res = result or {}
            released = int(res.get("bytes_released", 0) or 0)
            msg = str(res.get("message", ""))
            messagebox.showinfo(
                "到期文件已清理",
                f"{msg}\n本次释放空间：{format_bytes(released)}",
                parent=self,
            )
            self._refresh_stash_view()
            self._refresh_overview_header()
            self._status_var.set(msg or "已清理全部到期暂存文件")

        self._run_in_bg(
            lambda: self.service.stash_purge_expired(confirm_permanent=True),
            _done,
            busy_msg=f"正在清理 {len(expired)} 个已到期文件...",
        )

    # -----------------------------------------------------------------------
    # Settings & Advanced Tools logic
    # -----------------------------------------------------------------------
    def _refresh_settings_form(self) -> None:
        st = self.service.quarantine_settings()
        days = int(st.get("retention_days", 3) or 3)
        if days not in RETENTION_CHOICES:
            days = 3
        self._retention_var.set(days)

        quota = int(st.get("quota_bytes", 0) or 0)
        matched_label = "5 GB（推荐）"
        for val, label in QUOTA_LABELS:
            if val == quota:
                matched_label = label
                break
        self._quota_label_var.set(matched_label)
        self._encrypt_var.set(bool(st.get("encrypt_quarantine", False)))
        used = int(st.get("used_bytes", 0) or 0)
        self._settings_usage_label.configure(text=f"当前暂存箱已占用 {format_bytes(used)}")

        p4_mode = str(self.service.p4_mode().get("uninstall_mode", "compare") or "compare")
        self._uninstall_mode_var.set(UNINSTALL_MODE_LABELS.get(p4_mode, UNINSTALL_MODE_LABELS["compare"]))

        upd_cfg = self.service.update_settings()
        self._update_url_var.set(str(upd_cfg.get("update_url", "") or ""))
        self._update_channel_var.set(
            UPDATE_CHANNEL_LABELS.get(
                str(upd_cfg.get("update_channel", "stable") or "stable"),
                UPDATE_CHANNEL_LABELS["stable"],
            )
        )

        try:
            pf = self.service.data_dir_preflight()
            ok = bool(pf.get("ok"))
            checks = pf.get("checks") or []
            data_dir = (
                str(Path(str(checks[0]["path"])).parent)
                if checks and checks[0].get("path")
                else ""
            )
            self._preflight_label.configure(
                text=(
                    f"数据目录：{data_dir}\n"
                    f"目录检查：{'正常可写' if ok else '存在异常（' + str(pf.get('message', '')) + '）'}"
                )
            )
        except Exception:
            self._preflight_label.configure(text="数据目录状态读取失败")

    def _save_general_settings(self) -> None:
        days = int(self._retention_var.get())
        quota_label = self._quota_label_var.get()
        quota_bytes = 5 * GIB
        for val, lbl in QUOTA_LABELS:
            if lbl == quota_label:
                quota_bytes = val
                break
        encrypt = bool(self._encrypt_var.get())
        try:
            self.service.update_quarantine_settings(
                retention_days=days,
                quota_bytes=quota_bytes,
                encrypt_quarantine=encrypt,
            )
        except ValueError as exc:
            messagebox.showwarning("参数无效", str(exc), parent=self)
            return
        self._settings_saved_var.set(f"已保存（保留 {days} 天 · 上限 {quota_label}）")
        self._refresh_stash_view()
        self._update_clean_action_bar()
        self._update_lens_action_bar()
        self._status_var.set(f"设置已保存：暂存箱最长保留 {days} 天")

    def _open_data_dir(self) -> None:
        try:
            pf = self.service.data_dir_preflight()
            checks = pf.get("checks") or []
            if checks and checks[0].get("path"):
                _open_in_explorer(str(Path(str(checks[0]["path"])).parent))
        except Exception:
            pass

    def _on_create_desktop_shortcut(self) -> None:
        res = create_desktop_shortcut()
        msg = str(res.get("message", ""))
        self._shortcut_status_var.set(msg)
        if res.get("ok"):
            self._status_var.set(msg)
            messagebox.showinfo("桌面快捷方式已创建", f"{msg}\n\n以后直接双击桌面上的「C盘清理助手」图标即可打开。", parent=self)
        else:
            messagebox.showwarning("创建失败", msg, parent=self)

    def _on_create_start_menu_shortcut(self) -> None:
        res = create_start_menu_shortcut()
        msg = str(res.get("message", ""))
        self._shortcut_status_var.set(msg)
        if res.get("ok"):
            self._status_var.set(msg)
            messagebox.showinfo("已添加到开始菜单", f"{msg}\n\n以后可在 Windows 开始菜单直接搜索「C盘清理助手」启动。", parent=self)
        else:
            messagebox.showwarning("创建失败", msg, parent=self)

    def _on_clear_old_indexes(self) -> None:
        res = self.service.clear_old_indexes()
        msg = str(res.get("message", "清理完成"))
        self._shortcut_status_var.set(msg)
        self._status_var.set(msg)
        messagebox.showinfo("清理旧扫描索引", msg, parent=self)

    def _run_dism_maintenance(self) -> None:
        if not self._dism_confirm_var.get():
            messagebox.showwarning("请先勾选确认", "请先勾选 DISM 清理确认框后再执行。", parent=self)
            return
        res = self.service.p3_start(P3_OPERATION_ID, confirmed=True)
        msg = str(res.get("message", "已提交 DISM 官方维护请求。"))
        self._win_maint_status_var.set(f"DISM：{msg}")
        messagebox.showinfo("DISM 官方清理", msg, parent=self)

    def _run_do_maintenance(self) -> None:
        if not self._do_confirm_var.get():
            messagebox.showwarning("请先勾选确认", "请先勾选 Windows 更新缓存清理确认框后再执行。", parent=self)
            return
        res = self.service.p323_start(P323_OPERATION_ID, confirmed=True)
        msg = str(res.get("message", "已提交 Windows 更新缓存清理请求。"))
        self._win_maint_status_var.set(f"更新缓存：{msg}")
        messagebox.showinfo("Windows 更新缓存清理", msg, parent=self)

    def _update_dev_guide_text(self) -> None:
        manager = self._dev_manager_var.get() or "npm"
        guide = DEV_CACHE_GUIDES.get(manager)
        if not guide:
            self._dev_guide_title_var.set(f"{manager} 开发工具缓存")
            self._dev_guide_body_var.set("调用该开发工具官方命令清理本地缓存。")
            return
        self._dev_guide_title_var.set(guide["title"])
        self._dev_guide_body_var.set(
            f"· 谁会用到：{guide['who']}\n"
            f"· 这是什么：{guide['what']}\n"
            f"· 清理后会怎样：{guide['impact']}"
        )

    def _on_dev_manager_changed(self, _event: Optional[tk.Event] = None) -> None:
        self._dev_confirm_var.set(False)
        self._update_dev_guide_text()
        self._probe_dev_cache_async()

    def _selected_update_channel(self) -> str:
        chosen = self._update_channel_var.get()
        for key, label in UPDATE_CHANNEL_LABELS.items():
            if label == chosen:
                return key
        return "stable"

    def _browse_local_update_manifest(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="选择本地更新清单 (latest.json)",
            filetypes=[("JSON 更新清单", "*.json"), ("所有文件", "*.*")],
        )
        if path:
            self._update_url_var.set(path)

    def _save_update_settings(self) -> None:
        url = self._update_url_var.get().strip()
        channel = self._selected_update_channel()
        try:
            self.service.set_update_settings(update_url=url, update_channel=channel)
        except ValueError as exc:
            messagebox.showwarning("更新源无效", str(exc), parent=self)
            return
        self._status_var.set(f"已保存更新源设置（通道：{channel}）")
        self._update_result_var.set(
            f"已保存更新源设置（通道：{UPDATE_CHANNEL_LABELS.get(channel, channel)}）。点击「立即检查更新」即可手动查询。"
        )

    def _run_verify_installation(self) -> None:
        self._integrity_result_var.set("正在校验安装目录内全部文件的 SHA-256 与数字签名状态，请稍候...")

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                self._integrity_result_var.set(f"校验出错：{err}")
                return
            res = result or {}
            lines = [str(res.get("summary", "校验完成"))]
            if res.get("sums_present"):
                lines.append(
                    f"文件哈希核验：共校验 {res.get('checked_files', 0)} 个文件，"
                    f"不一致 {res.get('mismatch_count', 0)} 个。"
                )
                if res.get("mismatches"):
                    lines.append("异常文件：" + "、".join(res["mismatches"][:5]))
            sig_status = str(res.get("signature_status", "Unknown") or "Unknown")
            signer = str(res.get("signer", "") or "")
            sig_text = (
                f"数字签名：已验证有效（{signer}）"
                if res.get("signed_valid")
                else f"数字签名：{sig_status}（开源免费便携版不强制商业证书，请以 SHA-256 完整性校验为准）"
            )
            lines.append(sig_text)
            self._integrity_result_var.set("\n".join(lines))
            self._status_var.set("安装包完整性与签名校验完成")

        self._run_in_bg(
            lambda: self.service.verify_installation_integrity(),
            _done,
            busy_msg="正在校验安装包完整性与签名...",
        )

    def _run_check_update(self) -> None:
        source = self._update_url_var.get().strip()
        channel = self._selected_update_channel()
        if not source:
            messagebox.showinfo(
                "未填写更新源",
                "请先在上方填写开源项目的更新清单地址（https://.../latest.json），或点击「选择本地清单」进行离线检查。",
                parent=self,
            )
            return
        self._update_result_var.set("正在向更新源发起单次只读查询，请稍候...")
        self._last_update_manifest = None
        self._download_update_btn.configure(state="disabled", bg="#CBD5E1", cursor="arrow")
        self._open_release_page_btn.configure(state="disabled", cursor="arrow")

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                self._update_result_var.set(f"检查更新失败：{err}")
                return
            res = result or {}
            lines = [str(res.get("message", "检查完成"))]
            manifest = res.get("manifest") if isinstance(res.get("manifest"), dict) else None
            if manifest:
                lines.append(
                    f"清单版本：{manifest.get('latest_version', '')}  ·  "
                    f"发布时间：{manifest.get('published_at', '') or '未知'}  ·  "
                    f"SHA-256：{str(manifest.get('package_sha256', ''))[:24]}..."
                )
                if manifest.get("notes"):
                    lines.append(f"更新说明：{manifest['notes']}")
            self._update_result_var.set("\n".join(lines))

            if res.get("update_available") and manifest:
                self._last_update_manifest = manifest
                if manifest.get("download_url"):
                    self._download_update_btn.configure(
                        state="normal", bg=ACCENT_STASH, cursor="hand2"
                    )
                if manifest.get("release_page_url"):
                    self._open_release_page_btn.configure(state="normal", cursor="hand2")
            self._status_var.set(str(res.get("message", "检查更新完成")))

        self._run_in_bg(
            lambda: self.service.check_for_update(source=source, channel=channel),
            _done,
            busy_msg="正在手动检查更新...",
        )

    def _run_download_update(self) -> None:
        manifest = self._last_update_manifest
        if not manifest:
            return
        dest_dir = filedialog.askdirectory(parent=self, title="选择新版本安装包保存目录")
        if not dest_dir:
            return

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                messagebox.showerror("下载失败", str(err), parent=self)
                return
            res = result or {}
            msg = str(res.get("message", ""))
            if res.get("ok"):
                messagebox.showinfo("下载并校验通过", msg, parent=self)
                if res.get("saved_path"):
                    _open_in_explorer(str(res["saved_path"]))
            else:
                messagebox.showerror("下载或校验失败", msg or "下载失败", parent=self)
            self._update_result_var.set(msg)
            self._status_var.set(msg)

        self._run_in_bg(
            lambda: self.service.download_verified_update(manifest, dest_dir),
            _done,
            busy_msg="正在下载新版本并执行 SHA-256 完整性校验...",
        )

    def _open_release_page(self) -> None:
        manifest = self._last_update_manifest or {}
        url = str(manifest.get("release_page_url") or "").strip()
        if url.startswith("https://"):
            try:
                webbrowser.open(url)
            except Exception:
                pass

    def _run_dev_cache_clean(self) -> None:
        manager = self._dev_manager_var.get() or "npm"
        if not self._dev_confirm_var.get():
            messagebox.showwarning("请先勾选确认", f"请先勾选确认框后再清理 {manager} 缓存。", parent=self)
            return

        def _done(result: Any, err: Optional[Exception]) -> None:
            if err is not None:
                messagebox.showerror("执行失败", str(err), parent=self)
                return
            msg = str((result or {}).get("message", "执行完成"))
            self._dev_status_var.set(f"{manager}：{msg}")
            messagebox.showinfo(f"{manager} 缓存清理", msg, parent=self)

        def _run_dev() -> dict:
            if manager == "npm":
                return NpmCacheService().clean(apply=True, confirmed=True)
            if manager == "pip":
                return PipCacheService().clean(apply=True, confirmed=True)
            return self.service.p324_clean(manager, apply=True, confirmed=True)

        self._run_in_bg(
            _run_dev,
            _done,
            busy_msg=f"正在执行 {manager} 官方清理命令...",
        )

    def _save_uninstall_mode(self) -> None:
        label = self._uninstall_mode_var.get()
        for key, text in UNINSTALL_MODE_LABELS.items():
            if text == label:
                self.service.set_p4_mode(key)
                self._p4_status_var.set(f"已切换卸载记录模式：{text}")
                break

    def _p4_begin(self) -> None:
        app = self._p4_app_var.get().strip() or "未命名软件"
        res = self.service.p4_uninstall_begin(app)
        msg = str(res.get("message", f"已记录卸载前空间基线（{app}）。"))
        self._p4_status_var.set(msg)

    def _p4_end(self) -> None:
        res = self.service.p4_uninstall_end()
        msg = str(res.get("message", "已生成卸载前后空间对比。"))
        self._p4_status_var.set(msg)

    def _browse_lookup_file(self) -> None:
        path = filedialog.askopenfilename(parent=self, title="选择要查询用途的文件")
        if path:
            self._lookup_path_var.set(path)
            self._run_lookup_path()

    def _run_lookup_path(self) -> None:
        raw = self._lookup_path_var.get().strip()
        if not raw:
            return
        exp = self.service.explain_file(raw)
        self._lookup_result_var.set(
            f"状态：{exp['safety_label']}\n"
            f"这是什么：{exp['what']}\n"
            f"删了会怎样：{exp['impact']}"
        )

    def _import_rulepack(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="选择离线解释包 (.json)",
            filetypes=[("JSON 解释包", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        res = self.service.apply_rulepack(path)
        messagebox.showinfo("离线解释包", str(res.get("message", "处理完成")), parent=self)

    def _export_full_report(self) -> None:
        default_name = f"CleanTool-报告-{datetime.now().strftime('%Y%m%d-%H%M%S')}.md"
        target = filedialog.asksaveasfilename(
            parent=self,
            title="导出完整报告",
            initialfile=default_name,
            defaultextension=".md",
            filetypes=[("Markdown 报告", "*.md")],
        )
        if not target:
            return
        try:
            write_report(build_report(self.service), target)
            messagebox.showinfo("导出成功", f"报告已保存至：\n{target}", parent=self)
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc), parent=self)

    def _export_diagnostics(self) -> None:
        default_name = f"CleanTool-诊断-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        target = filedialog.asksaveasfilename(
            parent=self,
            title="导出脱敏诊断信息",
            initialfile=default_name,
            defaultextension=".json",
            filetypes=[("JSON 文件", "*.json")],
        )
        if not target:
            return
        try:
            payload = self.service.describe()
            Path(target).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            messagebox.showinfo("导出成功", f"诊断信息已保存至：\n{target}", parent=self)
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc), parent=self)

    def _on_close(self) -> None:
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
            self._poll_job = None
        try:
            self.service.cancel_scan()
        except Exception:
            pass
        self.destroy()


def main(service: Optional[ScanService] = None) -> int:
    app = ConsumerCleanToolApp(service=service)
    app.mainloop()
    return 0


__all__ = [
    "ConsumerCleanToolApp",
    "PermanentDeleteDialog",
    "format_bytes",
    "friendly_category_label",
    "friendly_status_for_tier",
    "main",
]

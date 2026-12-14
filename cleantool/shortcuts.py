"""Create Windows Desktop & Start Menu shortcuts for CleanTool (no admin needed).

Uses Windows built-in PowerShell WScript.Shell COM automation so no third-party
packages or registry edits are required. Never deletes any user files.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from .resources import app_root

SHORTCUT_DISPLAY_NAME = "C盘清理助手"
APP_USER_MODEL_ID = "CleanTool.DesktopApp"


def resolve_icon_path() -> Optional[Path]:
    """Locate ``assets/cleantool.ico`` across packaged (_internal) and source layouts."""
    root = app_root()
    candidates = [
        root / "assets" / "cleantool.ico",
        root / "_internal" / "assets" / "cleantool.ico",
        Path(__file__).resolve().parents[1] / "assets" / "cleantool.ico",
    ]
    for path in candidates:
        try:
            if path.is_file():
                return path.resolve()
        except OSError:
            continue
    return None


def resolve_launch_target() -> dict[str, str]:
    """Return ``target_path``, ``arguments``, ``working_dir``, and ``icon_path``."""
    env_exe = os.environ.get("CLEANTOOL_APP_EXE", "").strip()
    if env_exe and Path(env_exe).is_file():
        exe = Path(env_exe).resolve()
        icon = resolve_icon_path()
        return {
            "target_path": str(exe),
            "arguments": "",
            "working_dir": str(exe.parent),
            "icon_path": str(icon) if icon else str(exe),
        }

    root = app_root()
    for candidate in (root / "CleanTool.exe", root.parent / "CleanTool.exe"):
        try:
            if candidate.is_file():
                exe = candidate.resolve()
                icon = resolve_icon_path()
                return {
                    "target_path": str(exe),
                    "arguments": "",
                    "working_dir": str(exe.parent),
                    "icon_path": str(icon) if icon else str(exe),
                }
        except OSError:
            continue

    # Source checkout fallback: launch GUI silently via pythonw.exe
    py_exe = Path(sys.executable).resolve()
    pyw = py_exe.with_name("pythonw.exe")
    launcher = pyw if pyw.is_file() else py_exe
    main_py = (Path(__file__).resolve().parents[1] / "main.py").resolve()
    icon = resolve_icon_path()
    return {
        "target_path": str(launcher),
        "arguments": f'"{main_py}" gui',
        "working_dir": str(main_py.parent),
        "icon_path": str(icon) if icon else str(launcher),
    }


def _create_shortcut_in_special_folder(
    special_folder: str,
    *,
    shortcut_name: str = SHORTCUT_DISPLAY_NAME,
    override_dir: Optional[str | os.PathLike[str]] = None,
) -> dict[str, Any]:
    if os.name != "nt":
        return {
            "ok": False,
            "code": "NOT_WINDOWS",
            "message": "快捷方式创建仅支持 Windows 系统。",
            "path": "",
        }
    ps = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if not ps.is_file():
        return {
            "ok": False,
            "code": "POWERSHELL_NOT_FOUND",
            "message": "未找到系统 PowerShell，无法创建快捷方式。",
            "path": "",
        }

    launch = resolve_launch_target()
    payload = {
        "special_folder": special_folder,
        "override_dir": str(Path(override_dir).resolve()) if override_dir else "",
        "shortcut_name": shortcut_name,
        "target_path": launch["target_path"],
        "arguments": launch["arguments"],
        "working_dir": launch["working_dir"],
        "icon_path": launch["icon_path"],
        "description": "C 盘清理助手 — 简单、安全、可找回",
    }

    script = (
        "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$ErrorActionPreference = 'Stop'; "
        "$cfg = [Console]::In.ReadToEnd() | ConvertFrom-Json; "
        "$dir = if ($cfg.override_dir) { $cfg.override_dir } "
        "else { [Environment]::GetFolderPath($cfg.special_folder) }; "
        "if (-not $dir) { throw 'Cannot locate target folder'; } "
        "if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null; } "
        "$lnk = Join-Path $dir ($cfg.shortcut_name + '.lnk'); "
        "$tmpLnk = Join-Path $dir ('cleantool-sc-' + [Guid]::NewGuid().ToString('N') + '.lnk'); "
        "try { "
        "  $wsh = New-Object -ComObject WScript.Shell; "
        "  $sc = $wsh.CreateShortcut($tmpLnk); "
        "  $sc.TargetPath = $cfg.target_path; "
        "  if ($cfg.arguments) { $sc.Arguments = $cfg.arguments; } "
        "  $sc.WorkingDirectory = $cfg.working_dir; "
        "  if ($cfg.icon_path) { $sc.IconLocation = $cfg.icon_path + ',0'; } "
        "  $sc.Description = $cfg.description; "
        "  $sc.Save(); "
        "  Move-Item -LiteralPath $tmpLnk -Destination $lnk -Force; "
        "} finally { "
        "  if (Test-Path -LiteralPath $tmpLnk) { Remove-Item -LiteralPath $tmpLnk -Force -ErrorAction SilentlyContinue; } "
        "} "
        "[pscustomobject]@{ ok=$true; path=$lnk; target=$cfg.target_path } | ConvertTo-Json -Compress"
    )
    try:
        completed = subprocess.run(
            [str(ps), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
            input=json.dumps(payload, ensure_ascii=True),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "code": "SHORTCUT_FAILED",
            "message": f"创建快捷方式失败：{exc}",
            "path": "",
        }
    if completed.returncode != 0:
        err = (completed.stderr or completed.stdout or "").strip()
        return {
            "ok": False,
            "code": "SHORTCUT_FAILED",
            "message": f"创建快捷方式失败：{err}",
            "path": "",
        }
    try:
        data = json.loads((completed.stdout or "").strip())
    except json.JSONDecodeError:
        return {
            "ok": False,
            "code": "SHORTCUT_PARSE_ERROR",
            "message": "快捷方式创建返回结果异常。",
            "path": "",
        }
    out_path = str(data.get("path") or "")
    return {
        "ok": bool(data.get("ok")) and bool(out_path),
        "code": "OK",
        "message": f"已创建快捷方式：{out_path}",
        "path": out_path,
        "target": str(data.get("target") or ""),
    }


def create_desktop_shortcut(*, override_dir: Optional[str | os.PathLike[str]] = None) -> dict[str, Any]:
    return _create_shortcut_in_special_folder("Desktop", override_dir=override_dir)


def create_start_menu_shortcut(*, override_dir: Optional[str | os.PathLike[str]] = None) -> dict[str, Any]:
    return _create_shortcut_in_special_folder("Programs", override_dir=override_dir)

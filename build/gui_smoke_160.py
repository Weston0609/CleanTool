"""包内 GUI 烟雾构造：18 页签（含 P4 容量水位 + P3.4 开发缓存）+ 确认按钮（1.6.0 增量）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile

base = os.path.join(r"D:\清理工具\build", "gui-smoke-run-160")
if os.path.isdir(base):
    import shutil
    shutil.rmtree(base, ignore_errors=True)
os.makedirs(base, exist_ok=True)
os.environ["LOCALAPPDATA"] = os.path.join(base, "local")
os.environ["APPDATA"] = os.path.join(base, "roaming")
os.environ["TEMP"] = os.path.join(base, "temp")
os.environ["TMP"] = os.path.join(base, "temp")
for d in ("local", "roaming", "temp"):
    os.makedirs(os.path.join(base, d), exist_ok=True)

from cleantool.gui import CleanToolApp
from cleantool.service import ScanService

service = ScanService(
    index_dir=os.path.join(base, "index"),
    cache_path=os.path.join(base, "cache.json"),
    quarantine_root=os.path.join(base, "quarantine"),
    quarantine_yellow_root=os.path.join(base, "quarantine-yellow"),
    p3_state_dir=os.path.join(base, "p3"),
    p323_state_dir=os.path.join(base, "p323"),
    p4_state_dir=os.path.join(base, "p4"),
    logs_dir=os.path.join(base, "logs"),
    preflight_runner=lambda *a, **k: {"status": "ok", "problems": []},
)

app = CleanToolApp(service=service)
try:
    import time

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        app.update()
        app._drain_startup_probes()
        if app._p322_pip_status and app._p324_status:
            break
        time.sleep(0.05)
    app.update()
    tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
    print(json.dumps({"tab_count": len(tabs), "tabs": tabs}, ensure_ascii=False))
    assert len(tabs) == 18, tabs
    assert "容量水位（P4）" in tabs, tabs
    assert "开发缓存（P3.4）" in tabs, tabs
    p321 = [app.p321_notebook.tab(t, "text") for t in app.p321_notebook.tabs()]
    print(json.dumps({"p321_tabs": p321}, ensure_ascii=False))

    npm0 = str(app.p322_run_btn.cget("state"))
    pip0 = str(app.p322_pip_run_btn.cget("state"))
    npm_avail = bool((app._p322_status or {}).get("available"))
    pip_avail = bool((app._p322_pip_status or {}).get("available"))
    app.p322_confirm_var.set(True)
    app._p322_sync_run_state()
    npm1 = str(app.p322_run_btn.cget("state"))
    app.p322_confirm_var.set(False)
    app._p322_sync_run_state()
    npm2 = str(app.p322_run_btn.cget("state"))
    app.p322_pip_confirm_var.set(True)
    app._p322_pip_sync_run_state()
    pip1 = str(app.p322_pip_run_btn.cget("state"))
    app.p322_pip_confirm_var.set(False)
    app._p322_pip_sync_run_state()
    pip2 = str(app.p322_pip_run_btn.cget("state"))
    print(json.dumps({
        "npm": {"available": npm_avail, "unchecked": npm0, "checked": npm1, "unchecked_again": npm2},
        "pip": {"available": pip_avail, "unchecked": pip0, "checked": pip1, "unchecked_again": pip2},
    }, ensure_ascii=False))
    p4_status = str(app.p4_status_label.cget("text"))
    p4_bar = str(app.watermark_label.cget("text"))
    app.p4_app_var.set("示例软件")
    app._p4_snapshot()
    p4_note = str(app.p4_note_label.cget("text"))
    print(json.dumps({"p4_status": p4_status, "p4_statusbar": p4_bar, "p4_note": p4_note}, ensure_ascii=False))
    assert "容量水位" in p4_status, p4_status
    assert "已记录快照" in p4_note, p4_note

    p324_state = str(app.p324_state_var.get())
    p324_run0 = str(app.p324_run_btn.cget("state"))
    p324_avail = bool((app._p324_status or {}).get("available"))
    app.p324_confirm_var.set(True)
    app._p324_sync_run_state()
    p324_run1 = str(app.p324_run_btn.cget("state"))
    app.p324_confirm_var.set(False)
    app._p324_sync_run_state()
    p324_run2 = str(app.p324_run_btn.cget("state"))
    route_text = str(app.p324_route_text.get("1.0", "end")).strip()
    print(json.dumps({
        "p324": {"state": p324_state, "available": p324_avail,
                 "unchecked": p324_run0, "checked": p324_run1, "unchecked_again": p324_run2,
                 "route_lines": len(route_text.splitlines())},
    }, ensure_ascii=False))
    assert "操作 ID" in p324_state, p324_state
    assert len(route_text.splitlines()) > 5, route_text[:200]
    if p324_run0 == "normal":
        assert p324_run1 == "normal" or p324_run1 == "disabled"
    assert p324_run2 == "disabled" or not p324_avail, p324_run2

    def _button_texts(widget):
        texts = []
        for child in widget.winfo_children():
            try:
                if child.winfo_class() in ("TButton", "Button"):
                    texts.append(str(child.cget("text")))
            except Exception:
                pass
            texts.extend(_button_texts(child))
        return texts
    button_texts = _button_texts(app)
    assert "导出完整报告" in button_texts, button_texts
    assert "导出 JSON" in button_texts, button_texts
    print(json.dumps({"support_buttons": ["导出 JSON", "导出完整报告"]}, ensure_ascii=False))
    print("GUI_SMOKE=OK")
finally:
    try:
        app.destroy()
    except Exception:
        pass
    print("base=" + base)

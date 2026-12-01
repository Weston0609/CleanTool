"""开发/测试期辅助：定位受控演练文件并生成 P2 计划。

这个模块只用于测试包，不进入正式发行说明。它不提供任意路径输入，
只认 `%LOCALAPPDATA%\\Temp\\CleanTool-beta-drill-<COMPUTERNAME>.txt`，
并且仍然调用 P2CleanupService.plan() 逐条复核；默认只生成计划，不移动。
加 `--apply` 时还会要求输入 APPLY 才真正移入同盘隔离区（可回档）。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Optional

DRILL_RULE_ID = "GREEN-USER-TEMP"
PAGE_SIZE = 1000


def drill_path(localappdata: Optional[str] = None, computername: Optional[str] = None) -> Optional[Path]:
    local = localappdata if localappdata is not None else os.environ.get("LOCALAPPDATA", "")
    computer = computername if computername is not None else os.environ.get("COMPUTERNAME", "")
    if not local or not computer:
        return None
    return Path(local) / "Temp" / f"CleanTool-beta-drill-{computer}.txt"


def _norm(path: str) -> str:
    return os.path.normcase(str(path).replace("/", "\\"))


def find_record(service: Any, target: Path, *, page_size: int = PAGE_SIZE) -> tuple[int, dict]:
    """Return (global index, candidate row) for the exact drill path."""
    wanted = _norm(str(target))
    offset = 0
    scanned = 0
    while offset < 20000:
        page = service.p2_candidates(
            offset=offset,
            limit=page_size,
            rule_id=DRILL_RULE_ID,
            order="size_desc",
        )
        items = list(page.get("items") or [])
        for index, item in enumerate(items):
            scanned += 1
            if _norm(str(item.get("path", "") or "")) == wanted:
                return offset + index, item
        if len(items) < page_size:
            break
        offset += page_size
    raise LookupError(f"在 P2 候选中未找到演练文件（已检查 {scanned} 条）：{target}")


def plan_summary(plan: dict) -> str:
    status = str(plan.get("status", "") or "")
    if status != "planned":
        return f"计划未生成：{status} {plan.get('code', '')} {plan.get('message', '')}".strip()
    summary = plan.get("summary") or {}
    lines = [
        f"计划已生成：{int(summary.get('count', 0) or 0)} 个文件 · "
        f"{int(summary.get('bytes', 0) or 0)} 字节",
        f"plan_id={plan.get('plan_id', '')}",
        "尚未移动任何文件；执行前仍需确认。",
    ]
    for item in plan.get("items") or []:
        lines.append(f"  record_id={item.get('record_id')} {item.get('path', '')}")
    return "\n".join(lines)


def _scan(service: Any) -> dict:
    started = service.p2_scan()
    if started.get("status") not in {"running", "started"}:
        return started
    report = service.wait_scan(timeout=180)
    if report is None:
        return {"status": "failed", "message": "扫描超时"}
    return {
        "status": report.status,
        "scan_id": report.scan_id,
        "mode": report.mode,
        "coverage": report.coverage,
        "files": int(report.totals.get("files", 0)),
        "bytes": int(report.totals.get("bytes", 0)),
    }


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="测试期：定位演练文件并生成 P2 计划")
    parser.add_argument("--apply", action="store_true", help="生成计划后，输入 APPLY 才移入隔离区")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(list(argv) if argv is not None else None)

    from .service import ScanService

    service = ScanService()
    print("正在执行 P2 只读扫描（不会移动任何文件）…")
    scan = _scan(service)
    if scan.get("status") != "complete":
        print(f"扫描未完成：{scan.get('status')} {scan.get('message', '')}".strip())
        return 1
    print(
        f"扫描完成：{scan.get('scan_id')} · {scan.get('files', 0):,} 个文件 · "
        f"{scan.get('bytes', 0):,} 字节 · coverage={scan.get('coverage')}"
    )

    target = drill_path()
    if target is None:
        print("无法确定演练文件：LOCALAPPDATA 或 COMPUTERNAME 为空。")
        return 1
    print(f"目标文件：{target}")
    if not target.is_file():
        print("目标文件不存在；请先双击“生成测试文件.bat”。")
        return 1

    try:
        index, item = find_record(service, target)
    except Exception as exc:  # noqa: BLE001 - test helper reports, never crashes
        print(f"定位失败：{type(exc).__name__}: {exc}")
        return 1
    record_id = int(item.get("record_id", 0) or 0)
    print(
        f"已定位：候选第 {index + 1} 条 · record_id={record_id} · "
        f"{item.get('size', 0)} 字节 · {item.get('rule_id', '')} · {item.get('path', '')}"
    )

    if str(item.get("action_class", "")) == "B":
        print("该文件属于 B 类，需要先关闭对应应用并显式确认；测试助手不自动处理 B 类。")
        return 1

    plan = service.p2_plan([record_id], apps_closed=False)
    print(plan_summary(plan))
    if args.json:
        import json

        print(json.dumps({"scan": scan, "record_id": record_id, "plan": plan}, ensure_ascii=False, indent=2))
    if plan.get("status") != "planned":
        return 1
    if not args.apply:
        print("默认只生成计划，不移动。需要演练隔离时加 --apply，并在提示处输入 APPLY。")
        return 0

    answer = input("确认把该测试文件移入同盘隔离区？输入 APPLY 继续，其他任何输入取消：")
    if answer.strip() != "APPLY":
        print("已取消；没有移动任何文件。")
        return 0
    plan_id = str(plan.get("plan_id", "") or "")
    result = service.p2_apply(plan_id, apply=True)
    print(f"执行结果：{result.get('status')} · {result.get('code', '')} {result.get('message', '')}".strip())
    print(f"deleted_anything={result.get('deleted_anything')}（隔离不等于删除）")
    return 0 if result.get("status") in {"completed", "partial"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""P2.5 收尾：一次性完整报告（只读汇总 + 显式写一个文件）。

设计边界：
- 只读取已有状态（水位、隔离、策略、审计日志尾巴），不扫描、不执行命令、不删除。
- 只有调用方显式给出路径时才写文件；写入失败只报错，不回退到别处。
- 报告里的路径是用户本机路径，属于本地文件，默认不外发；需要外发时用 diagnostics。
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .catalog import GREEN_RULES, RED_RULES, RULES, YELLOW_RULES
from .logs import default_data_dir
from .p4 import format_gib
from .p324_store import coverage as p324_coverage
from .service import RuleService
from .version import TOOL_VERSION

REPORT_SCHEMA = "cleantool.report.v1"
AUDIT_LOGS = (
    ("p322", "p322.log", "npm 审计"),
    ("p322-pip", "p322-pip.log", "pip 审计"),
    ("p324", "p324.log", "scoop/yarn/pnpm 审计"),
    ("p3", "p3.log", "DISM 审计"),
    ("p323", "p323.log", "DO 审计"),
)
AUDIT_TAIL_LINES = 20


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _tail(path: Path, lines: int = AUDIT_TAIL_LINES) -> dict[str, Any]:
    try:
        if not path.is_file():
            return {"path": str(path), "exists": False, "lines": []}
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            rows = handle.readlines()
    except OSError as exc:
        return {"path": str(path), "exists": False, "lines": [], "error": f"{type(exc).__name__}: {exc}"}
    return {"path": str(path), "exists": True, "lines": [row.rstrip("\r\n") for row in rows[-lines:]]}


def _audits() -> list[dict[str, Any]]:
    base = default_data_dir()
    result: list[dict[str, Any]] = []
    for folder, filename, title in AUDIT_LOGS:
        result.append({"title": title, "log": _tail(base / folder / filename)})
    return result


def _safe(call, fallback: dict[str, Any]) -> dict[str, Any]:
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 - 报告必须可用
        data = dict(fallback)
        data["error"] = f"{type(exc).__name__}: {exc}"
        return data


def build_report(service) -> dict[str, Any]:
    """汇总当前状态；任何一节失败都带 error，不中断整份报告。"""
    red_count, yellow_count, green_count, total_count = (
        len(RED_RULES),
        len(YELLOW_RULES),
        len(GREEN_RULES),
        len(RULES),
    )
    try:
        rule_svc = getattr(service, "_rules", None)
        snapshot = rule_svc.snapshot() if rule_svc is not None else RuleService().snapshot()
        rules_meta = {"version": getattr(snapshot, "version", ""), "hash": getattr(snapshot, "hash", "")}
        snap_rules = getattr(snapshot, "rules", None)
        if snap_rules:
            red_count = sum(1 for r in snap_rules if getattr(r.tier, "value", "") == "red")
            yellow_count = sum(1 for r in snap_rules if getattr(r.tier, "value", "") == "yellow")
            green_count = sum(1 for r in snap_rules if getattr(r.tier, "value", "") == "green")
            total_count = len(snap_rules)
    except Exception as exc:  # noqa: BLE001
        rules_meta = {"version": "", "hash": "", "error": f"{type(exc).__name__}: {exc}"}
    watermark = _safe(service.p4_watermark, {"schema": "cleantool.p4.watermark.v1", "status": "unknown"})
    quarantine = _safe(service.quarantine_summary, {"schema": "cleantool.quarantine.summary.v1"})
    p2_due = _safe(service.p2_due, {"entries": []})
    p321_raw = _safe(service.p321_status, {"schema": "cleantool.p3.yellow_status.v1"})
    p321 = {"policy": p321_raw.get("policy", {}), "summary": p321_raw.get("summary", {})}
    snapshots = _safe(lambda: service.p4_snapshots(limit=5), {"entries": []})
    route = {"coverage": _safe(p324_coverage, {"total": 0, "counts": {}})}
    due_entries = p2_due.get("entries") if isinstance(p2_due, dict) else None
    return {
        "schema": REPORT_SCHEMA,
        "tool_version": TOOL_VERSION,
        "generated_at": _utc_now(),
        "rules": {
            "version": rules_meta.get("version", ""),
            "hash": rules_meta.get("hash", ""),
            "error": rules_meta.get("error", ""),
            "red": red_count,
            "yellow": yellow_count,
            "green": green_count,
            "total": total_count,
        },
        "watermark": watermark,
        "quarantine": quarantine,
        "p2_due": {"count": len(due_entries or []), "entries": (due_entries or [])[:10]},
        "p321_policy": p321,
        "p324_coverage": route.get("coverage", {}),
        "snapshots": snapshots.get("entries", []) if isinstance(snapshots, dict) else [],
        "audits": _audits(),
        "deleted_anything": False,
    }


def _fmt_bytes(value: Any) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "未知"
    return format_gib(number)


def render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# C 盘清理助手 · 完整报告")
    lines.append("")
    lines.append(f"- 版本：{report.get('tool_version', '')}")
    lines.append(f"- 生成时间：{report.get('generated_at', '')}")
    rules = report.get("rules", {})
    lines.append(
        f"- 规则：{rules.get('version', '')}（{rules.get('hash', '')}），"
        f"红 {rules.get('red', 0)} / 黄 {rules.get('yellow', 0)} / 绿 {rules.get('green', 0)}，共 {rules.get('total', 0)}"
    )
    lines.append("- 本报告只读汇总，不删除任何文件（deleted_anything=false）。")
    lines.append("")

    water = report.get("watermark", {})
    lines.append("## 1. 容量水位")
    lines.append("")
    if water.get("status"):
        lines.append(f"- 状态：{water.get('status')}")
        lines.append(f"- 盘符：{water.get('drive', '')}")
        lines.append(f"- 总量：{_fmt_bytes(water.get('total_bytes'))}，可用：{_fmt_bytes(water.get('free_bytes'))}")
        thresholds = water.get("thresholds") or {}
        lines.append(
            f"- 阈值：偏低 < {_fmt_bytes(thresholds.get('low_bytes'))}；危急 < {_fmt_bytes(thresholds.get('critical_bytes'))}"
        )
        if water.get("error"):
            lines.append(f"- 读数错误：{water.get('error')}")
    else:
        lines.append("- 未取到水位读数。")
    lines.append("")

    quarantine = report.get("quarantine", {})
    lines.append("## 2. 隔离区")
    lines.append("")
    counts = quarantine.get("counts", {}) if isinstance(quarantine, dict) else {}
    lines.append(f"- 条目：{quarantine.get('entries', 0)}，批次：{quarantine.get('batches', 0)}")
    for state in ("quarantined", "restored", "purged", "aborted"):
        if state in counts:
            lines.append(f"- {state}：{counts.get(state, 0)}")
    lines.append(f"- 保障期届满可释放：{report.get('p2_due', {}).get('count', 0)}")
    lines.append("")

    policy = (report.get("p321_policy", {}) or {}).get("policy", {})
    summary = (report.get("p321_policy", {}) or {}).get("summary", {})
    lines.append("## 3. 谨慎区策略（P3.2.1）")
    lines.append("")
    lines.append(f"- enabled={policy.get('enabled')} code={policy.get('code')} entries={policy.get('entries')}")
    if policy.get("message"):
        lines.append(f"- {policy.get('message')}")
    if summary:
        lines.append(
            f"- 隔离区：{summary.get('entries', 0)} 条，"
            f"quarantined={summary.get('counts', {}).get('quarantined', 0)}，"
            f"restored={summary.get('counts', {}).get('restored', 0)}，"
            f"bytes={summary.get('bytes_quarantined', 0)}"
        )
    coverage = report.get("p324_coverage", {})
    lines.append(f"- 黄色规则覆盖：共 {coverage.get('total', 0)} 条，{coverage.get('counts', {})}")
    lines.append("")

    lines.append("## 4. 最近快照")
    lines.append("")
    snapshots = report.get("snapshots", [])
    if not snapshots:
        lines.append("- 无。")
    for item in snapshots:
        stamp = item.get("taken_at") or item.get("generated_at", "")
        lines.append(
            f"- {item.get('snapshot_id', '')} {item.get('kind', '')} "
            f"{stamp} free={_fmt_bytes(item.get('free_bytes'))} "
            f"label={item.get('label', '')}"
        )
    lines.append("")

    lines.append("## 5. 审计日志尾巴")
    lines.append("")
    for audit in report.get("audits", []):
        log = audit.get("log", {})
        lines.append(f"### {audit.get('title', '')}")
        lines.append("")
        lines.append(f"- 路径：{log.get('path', '')}")
        if not log.get("exists"):
            lines.append("- 尚无日志。")
        for row in log.get("lines", [])[-AUDIT_TAIL_LINES:]:
            lines.append(f"  - {row}")
        lines.append("")

    lines.append("## 6. 边界")
    lines.append("")
    lines.append("- 报告只读汇总，不触发扫描、不执行外部命令。")
    lines.append("- 需要发送给支持人员时，请用“支持与诊断”里的脱敏 JSON，而不是这份完整报告。")
    lines.append("")
    return "\n".join(lines)


def write_report(report: dict[str, Any], out: str | Path, *, fmt: Optional[str] = None) -> Path:
    target = Path(out)
    chosen = (fmt or ("json" if target.suffix.lower() == ".json" else "markdown")).lower()
    if chosen not in {"json", "markdown", "md"}:
        raise ValueError(f"不支持的格式：{chosen}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if chosen == "json":
        text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    else:
        text = render_markdown(report)
    tmp = target.with_name(f"{target.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return target

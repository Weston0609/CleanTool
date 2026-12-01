from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from .models import IndexCategory, Rule, ScanReport, ScanReportV2, Tier, Verdict


def format_bytes(value: int | float) -> str:
    size = float(max(0, value))
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    index = 0
    while size >= 1024.0 and index < len(units) - 1:
        size /= 1024.0
        index += 1
    if index == 0:
        return f"{int(size)} {units[index]}"
    if size >= 100:
        return f"{size:.0f} {units[index]}"
    if size >= 10:
        return f"{size:.1f} {units[index]}"
    return f"{size:.2f} {units[index]}"


def format_duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{seconds:.1f} 秒"
    minutes, sec = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes} 分 {sec} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分"


def report_to_json(report: ScanReport) -> str:
    return json.dumps(report.to_dict(), ensure_ascii=False, indent=2)


def write_json(report: ScanReport, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(report_to_json(report), encoding="utf-8")
    return target


def write_json_data(data: dict, path: str | Path) -> Path:
    """Write an already-serialized result (P2 scan returns a dict, not a report)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _sort_categories(categories):
    return sorted(categories, key=lambda c: (c.tier.order, -c.bytes, c.rule_id))


def render_scan_text(report: ScanReport, top_n: int = 12) -> str:
    lines: list[str] = []
    lines.append("C 盘清理工具 · P0 只读扫描报告")
    lines.append("=" * 72)
    lines.append(f"模式：{report.mode}（未删除任何文件）")
    lines.append(f"开始：{report.started_at}")
    lines.append(f"结束：{report.finished_at}    用时：{format_duration(report.duration_s)}")
    lines.append(
        f"磁盘 {report.drive_path}：总 {format_bytes(report.drive_total)} / "
        f"已用 {format_bytes(report.drive_used)} / 可用 {format_bytes(report.drive_free)}"
    )
    lines.append(
        f"规则：红 {report.red_rule_count} · 黄 {report.yellow_rule_count} · 绿 {report.green_rule_count}"
    )
    lines.append("")
    lines.append(
        f"放心区（绿色，P1 才软删除）：{format_bytes(report.green_bytes)} / {report.green_files} 个文件"
    )
    lines.append(
        f"谨慎区（黄色，P0 只展示）：{format_bytes(report.yellow_bytes)} / {report.yellow_files} 个文件"
    )
    lines.append(
        f"拒绝访问：{report.denied} 处 · 错误：{report.error_count} 处 · 截断：{'是' if report.truncated else '否'}"
    )
    lines.append("")
    lines.append("按类别（红 / 黄 / 绿排序；0 字节也会列出，表示“已扫描但为空”）：")
    header = f"{'等级':<4} {'类别':<28} {'文件':>8} {'大小':>10}  {'状态'}"
    lines.append(header)
    lines.append("-" * 72)
    for category in _sort_categories(report.categories):
        status = "可清理" if category.actionable else "只读/不执行"
        if category.denied:
            status += f"；拒绝 {category.denied}"
        if category.truncated:
            status += "；已截断"
        title = category.title
        if len(title) > 28:
            title = title[:27] + "…"
        lines.append(
            f"{category.tier.label:<4} {title:<28} {category.files:>8} "
            f"{format_bytes(category.bytes):>10}  {status}"
        )
    lines.append("")
    if report.top_files:
        lines.append(f"最大的 {min(top_n, len(report.top_files))} 个文件：")
        for entry in report.top_files[:top_n]:
            lines.append(f"  {format_bytes(entry.size):>10}  [{entry.tier}] {entry.path}")
    else:
        lines.append("未发现可统计的文件。")
    lines.append("")
    lines.append("边界：")
    lines.append("  - 绿色 = P0 只读统计，P1 才可能软删除；P0 没有删除入口。")
    lines.append("  - 黄色 = 只定义、不执行；DISM/Windows Update/包管理器优先走官方命令。")
    lines.append("  - 红色 = 禁碰区，不提供直接删除入口。")
    lines.append("  - 未知 = 未命中任何规则，永远 deletable=false，不勾选、不删除。")
    return "\n".join(lines)


def render_rules_text(rules: Iterable[Rule]) -> str:
    lines = [f"{'等级':<4} {'规则 ID':<34} {'匹配':<12} 路径"]
    lines.append("-" * 120)
    for rule in sorted(rules, key=lambda r: (r.tier.order, r.id)):
        lines.append(f"{rule.tier.label:<4} {rule.id:<34} {rule.match:<12} {rule.pattern}")
    return "\n".join(lines)


def render_verdict_text(verdict: Verdict) -> str:
    lines = [
        f"输入：{verdict.input_path}",
        f"规范化：{verdict.normalized_path}",
        f"判定：{verdict.tier.label}（{verdict.tier.value}）",
        f"规则：{verdict.rule_id or '无'}  {verdict.rule_title}",
        f"可删除：{'是' if verdict.deletable else '否'}    自动勾选：{'是' if verdict.auto_select else '否'}",
        f"原因：{verdict.reason}",
    ]
    if verdict.reparse_hit:
        lines.append(f"重解析点：{verdict.reparse_hit}")
    if verdict.error:
        lines.append(f"错误：{verdict.error}")
    return "\n".join(lines)


def render_scan_v2_text(report: ScanReportV2, top_n: int = 12) -> str:
    lines: list[str] = []
    lines.append("C 盘清理助手 · P1 只读索引扫描")
    lines.append("=" * 72)
    lines.append(f"状态：{report.status} / 覆盖：{report.coverage}（未删除任何文件）")
    lines.append(f"开始：{report.started_at}")
    lines.append(f"结束：{report.finished_at}    用时：{format_duration(report.duration_s)}")
    lines.append(
        f"磁盘 {report.drive_path}：总 {format_bytes(report.drive_total)} / "
        f"已用 {format_bytes(report.drive_used)} / 可用 {format_bytes(report.drive_free)}"
    )
    totals = report.totals or {}
    lines.append(
        f"候选文件：{totals.get('candidate_files', 0)} 个 / "
        f"{format_bytes(totals.get('candidate_bytes', 0))}"
    )
    lines.append(
        f"索引行：文件 {report.index_file_rows} / 目录 {report.index_dir_rows}"
    )
    if report.index_path:
        lines.append(f"索引：{report.index_path}")
    if report.truncated:
        lines.append("注意：本次扫描被时间/文件数上限截断，结果不完整。")
    if report.errors:
        lines.append(f"错误：{len(report.errors)} 条（索引不承诺完整）")
    lines.append("")
    lines.append("四区（本扫描只从绿色白名单出发，红/黄/未知仅作保护标记）：")
    for tier in ("red", "yellow", "green", "unknown"):
        row = (report.by_tier or {}).get(tier, {})
        lines.append(
            f"  {tier:7s} 文件 {row.get('files', 0):>7d} / {format_bytes(row.get('bytes', 0)):>10s}"
        )
    lines.append("")
    categories = [c for c in report.categories if c.files or c.dirs or c.denied_dirs or c.errors]
    categories.sort(key=lambda c: (-c.bytes, c.rule_id))
    if categories:
        lines.append("类别明细（按可清理大小）：")
        for category in categories[:top_n]:
            flags = []
            if category.missing:
                flags.append("路径不存在")
            if category.denied_dirs or category.denied_files:
                flags.append(f"拒绝 {category.denied_dirs + category.denied_files}")
            if category.reparse_skipped:
                flags.append(f"reparse {category.reparse_skipped}")
            if not category.complete:
                flags.append("不完整")
            suffix = ("  [" + ", ".join(flags) + "]") if flags else ""
            lines.append(
                f"  {format_bytes(category.bytes):>10s}  {category.files:>6d} 文件  "
                f"{category.title}{suffix}"
            )
    else:
        lines.append("没有发现可清理候选。")
    if report.top_candidates:
        lines.append("")
        lines.append("最大候选文件（仅观察，不删除）：")
        for record in report.top_candidates[:top_n]:
            lines.append(f"  {format_bytes(record.size):>10s}  {record.path}")
    if report.errors:
        lines.append("")
        lines.append("错误样本：")
        for text in report.errors[:5]:
            lines.append(f"  - {text}")
    lines.append("")
    lines.append("提示：candidate 只表示“未来可进入独立确认的软删除”，P1 不执行删除。")
    return "\n".join(lines)


def render_file_page(page: dict, *, show_reason: bool = False) -> str:
    lines: list[str] = []
    lines.append(
        f"索引文件列表  scan_id={page.get('scan_id', '')}  "
        f"total={page.get('total', 0)}  offset={page.get('offset', 0)}  "
        f"limit={page.get('limit', 0)}  order={page.get('order', '')}"
    )
    for item in page.get("items", []):
        kind = "D" if item.get("is_dir") else "F"
        line = (
            f"{kind} {item.get('tier', ''):7s} {item.get('status', ''):18s} "
            f"{format_bytes(item.get('size', 0)):>10s}  {item.get('path', '')}"
        )
        if show_reason:
            line += f"  [{item.get('reason_code', '')}] {item.get('reason_text', '')}"
        lines.append(line)
    if not page.get("items"):
        lines.append("（没有匹配的行）")
    return "\n".join(lines)

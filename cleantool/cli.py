from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .batch import BatchService
from .catalog import GREEN_RULES, OPERATIONS, RED_RULES, RULES, YELLOW_RULES, assert_catalog
from .diagnostics import build_diagnostics, redact_for_export, render_preview, write_diagnostics
from .engine import ENGINE, self_check
from .index import ScanIndex, default_index_dir, prune_index_dir
from .indexer import ScanOptions, scan_candidates
from .models import FILE_STATUSES, QUARANTINE_STATUSES, Tier
from .occupancy import OccupancyIndex, OccupancyOptions, scan_occupancy
from .paths import classify
from .p3 import P3_OPERATION_ID, P3Service
from .p323 import P323_OPERATION_ID, P323Service
from .p4 import P4Service, format_gib
from .full_report import build_report, render_markdown, write_report
from .p322 import NpmCacheService, P322_OPERATION_ID
from .p322_pip import PIP_OPERATION_ID, PipCacheService
from .p324_store import MANAGERS as P324_MANAGERS, StoreCacheService, route_map as p324_route_map
from .purge import PurgeService
from .quarantine import QuarantineService
from .report import (
    format_bytes,
    format_duration,
    render_file_page,
    render_rules_text,
    render_scan_text,
    render_scan_v2_text,
    render_verdict_text,
    report_to_json,
    write_json,
    write_json_data,
)
from .scanner import scan
from .service import RuleService, ScanService, ServiceError
from .version import TOOL_VERSION
from .yellowmap import YELLOW_INVENTORY_SCHEMA, scan_yellow


def _progress(index: int, total: int, category) -> None:
    # Keep stderr sparse: a scan can contain 80+ categories.
    if index == 1 or index == total or index % 10 == 0:
        print(
            f"[scan] {index}/{total} {category.tier.label} {category.title} "
            f"({category.files} files, {category.bytes} bytes)",
            file=sys.stderr,
        )


def _cmd_scan(args: argparse.Namespace) -> int:
    if getattr(args, "v2", False):
        return _cmd_scan_v2(args)
    assert_catalog()
    report = scan(
        include_yellow=args.include_yellow,
        max_seconds=args.max_seconds,
        max_files_per_category=args.max_files,
        sample_limit=args.samples,
        progress=None if args.quiet else _progress,
    )
    if args.out:
        path = write_json(report, args.out)
        if not args.quiet:
            print(f"[scan] JSON 已写入：{path}", file=sys.stderr)
    if args.json:
        print(report_to_json(report))
    else:
        if not args.quiet:
            print(render_scan_text(report, top_n=args.top))
        else:
            print(
                f"green={report.green_bytes} files={report.green_files} "
                f"yellow={report.yellow_bytes} denied={report.denied} "
                f"truncated={report.truncated} deleted={report.deleted_anything}"
            )
    return 0


def _v2_progress_factory(quiet: bool):
    last = {"at": 0.0, "phase": ""}

    def progress(snapshot) -> None:
        if quiet:
            return
        now = time.monotonic()
        if snapshot.phase == last["phase"] and now - last["at"] < 2.0:
            return
        last["phase"] = snapshot.phase
        last["at"] = now
        print(
            f"[scan-v2] {snapshot.phase} {snapshot.files} files / "
            f"{snapshot.dirs} dirs / {snapshot.bytes} bytes / "
            f"denied={snapshot.denied} errors={snapshot.errors} "
            f"({snapshot.elapsed_s:.1f}s)",
            file=sys.stderr,
        )

    return progress


def _cmd_scan_v2(args: argparse.Namespace) -> int:
    assert_catalog()
    snapshot = RuleService().snapshot()
    options = ScanOptions(
        max_seconds=args.max_seconds,
        max_files=args.max_files,
        index_dir=args.index_dir,
        index_path=args.index_path,
        publish=not args.no_publish,
    )
    report = scan_candidates(
        rules=snapshot.rules,
        green_rules=snapshot.green_rules,
        rules_version=snapshot.version,
        rules_hash=snapshot.hash,
        options=options,
        progress=_v2_progress_factory(args.quiet),
    )
    if args.out:
        path = write_json(report, args.out)
        if not args.quiet:
            print(f"[scan-v2] JSON 已写入：{path}", file=sys.stderr)
    if args.json:
        print(report_to_json(report))
    elif args.quiet:
        totals = report.totals or {}
        print(
            f"status={report.status} files={report.index_file_rows} "
            f"candidate_files={totals.get('candidate_files', 0)} "
            f"candidate_bytes={totals.get('candidate_bytes', 0)} "
            f"denied={totals.get('denied_dirs', 0) + totals.get('denied_files', 0)} "
            f"truncated={report.truncated} deleted={report.deleted_anything}"
        )
    else:
        print(render_scan_v2_text(report, top_n=args.top))
    return 0 if report.status in ("complete", "partial") else 1


def _cmd_files(args: argparse.Namespace) -> int:
    with ScanIndex(Path(args.index)) as index:
        page = index.page(
            tier=args.tier,
            status=args.status,
            rule_id=args.rule,
            root_id=args.root,
            offset=args.offset,
            limit=args.limit,
            order=args.order,
            files_only=not args.include_dirs,
        )
    if args.json:
        print(json.dumps(page, ensure_ascii=False, indent=2))
    else:
        print(render_file_page(page, show_reason=args.reason))
    return 0


def _occupancy_progress_factory(quiet: bool):
    last = {"at": 0.0, "phase": ""}

    def progress(snapshot) -> None:
        if quiet:
            return
        now = time.monotonic()
        if snapshot.phase == last["phase"] and now - last["at"] < 2.0:
            return
        last["phase"] = snapshot.phase
        last["at"] = now
        print(
            f"[occupancy] {snapshot.phase} {snapshot.files} files / "
            f"{snapshot.dirs} dirs / {format_bytes(snapshot.bytes)} / "
            f"denied={snapshot.denied} errors={snapshot.errors} "
            f"({snapshot.elapsed_s:.1f}s)",
            file=sys.stderr,
        )

    return progress


def _cmd_occupancy(args: argparse.Namespace) -> int:
    assert_catalog()
    snapshot = RuleService().snapshot()
    options = OccupancyOptions(
        root=args.root,
        max_seconds=args.max_seconds,
        max_files=args.max_files,
        index_dir=str(args.index_dir) if args.index_dir else None,
        index_path=str(args.index_path) if args.index_path else None,
        publish=not args.no_publish,
        top_limit=args.top_limit,
    )
    report = scan_occupancy(
        scan_id=args.scan_id,
        rules=snapshot.rules,
        rules_version=snapshot.version,
        rules_hash=snapshot.hash,
        options=options,
        progress=_occupancy_progress_factory(args.quiet),
    )
    if args.out:
        path = write_json(report, args.out)
        if not args.quiet:
            print(f"[occupancy] JSON 已写入：{path}", file=sys.stderr)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    elif args.quiet:
        totals = report.totals or {}
        print(
            f"status={report.status} coverage={report.coverage} "
            f"bytes={totals.get('bytes', 0)} files={totals.get('files', 0)} "
            f"dirs={totals.get('dirs', 0)} "
            f"denied_dirs={totals.get('denied_dirs', 0)} "
            f"top={len(report.top_files)} deleted={report.deleted_anything}"
        )
    else:
        totals = report.totals or {}
        print(f"全盘只读占用索引  root={report.root}")
        print(
            f"status={report.status} coverage={report.coverage} "
            f"duration={format_duration(report.duration_s)}"
        )
        print(
            f"total={format_bytes(totals.get('bytes', 0))} "
            f"files={totals.get('files', 0)} dirs={totals.get('dirs', 0)} "
            f"denied_dirs={totals.get('denied_dirs', 0)} "
            f"errors={totals.get('errors', 0)}"
        )
        print("提示：这是只读占用观察，不是清理候选；所有记录 deletable=false。")
        if report.index_path:
            print(f"index={report.index_path}")
        if report.top_files:
            print()
            print(f"Top {min(len(report.top_files), args.top)} 个文件：")
            for item in report.top_files[: args.top]:
                label = "禁碰区/不可删除" if item.tier == "red" else "不可删除"
                print(f"  {format_bytes(item.size):>9}  [{item.tier}] {item.path}  ({label})")
    return 0 if report.status in ("complete", "partial") else 1


def _cmd_tree(args: argparse.Namespace) -> int:
    with OccupancyIndex(Path(args.index)) as index:
        payload = index.tree(args.parent or "", args.limit)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(
        f"目录树 {payload['parent'] or '(根)'}  "
        f"items={payload['total']} limit={payload['limit']} "
        f"truncated={payload['truncated']}"
    )
    for item in payload["items"]:
        mark = "≥" if not item.get("complete", False) else " "
        risk = "禁碰区/不可删除" if item.get("tier") == "red" else "不可删除"
        print(
            f"  {mark} {format_bytes(item.get('size', 0)):>9}  "
            f"[{item.get('tier')}] {item.get('path')}  "
            f"files={item.get('files', 0)} dirs={item.get('dirs', 0)}  ({risk})"
        )
    return 0


def _cmd_index_prune(args: argparse.Namespace) -> int:
    result = prune_index_dir(
        Path(args.dir) if args.dir else default_index_dir(),
        keep=args.keep,
        dry_run=args.dry_run,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"索引清理 dir={result.get('index_dir')} keep={result.get('keep')} "
            f"dry_run={result.get('dry_run')} scanned={result.get('scanned')} "
            f"removed={len(result.get('removed', []))} "
            f"protected={len(result.get('protected', []))} "
            f"errors={len(result.get('errors', []))}"
        )
        for item in result.get("removed", []):
            print(f"  removed: {item}")
        for item in result.get("errors", []):
            print(f"  error: {item}", file=sys.stderr)
    return 1 if result.get("errors") else 0

def _quarantine_service(args: argparse.Namespace) -> QuarantineService:
    # QuarantineService needs the RuleService itself: it calls snapshot() once
    # and uses that same snapshot for classification and rule lookup.
    rules = RuleService()
    from .settings import load_settings

    policy = load_settings(None)
    retention = getattr(args, "retention_days", None)
    if retention is None:
        retention = int(policy["retention_days"])
    from .qcrypt import decrypt_file, encrypt_file

    encryptor = encrypt_file if bool(policy.get("encrypt_quarantine")) else None
    decryptor = decrypt_file
    return QuarantineService(
        rules,
        root=getattr(args, "root", None),
        retention_days=int(retention),
        quota_bytes=int(policy["quota_bytes"]),
        encryptor=encryptor,
        decryptor=decryptor,
    )


def _purge_service(args: argparse.Namespace) -> PurgeService:
    return PurgeService(_quarantine_service(args))



def _batch_service(args: argparse.Namespace) -> BatchService:
    quarantine = _quarantine_service(args)
    return BatchService(quarantine, PurgeService(quarantine))


def _batch_inputs(args: argparse.Namespace, attr: str) -> list[str]:
    values = [str(item) for item in (getattr(args, attr, None) or [])]
    source = getattr(args, "from_file", None)
    if source is not None:
        path = Path(source)
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ValueError(f"无法读取批量清单文件：{exc}") from exc
        if size > 1024 * 1024:
            raise ValueError("批量清单文件超过 1 MiB 上限，请拆分后重试")
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise ValueError(f"无法读取批量清单文件：{exc}") from exc
        for line in text.splitlines():
            line = line.strip()
            if line:
                values.append(line)
    return values


def _batch_exit_code(result: dict) -> int:
    return 0 if result.get("status") in ("planned", "completed") else 1


def _render_batch_text(result: dict) -> None:
    kind = str(result.get("kind", ""))
    labels = {"quarantine": "批量隔离", "restore": "批量恢复", "purge": "批量永久释放"}
    print(f"{labels.get(kind, kind)}  root={result.get('root', '')}")
    print(
        f"状态 {result.get('status')}  code={result.get('code', '')}  "
        f"dry_run={result.get('dry_run')}  请求 {result.get('requested', 0)}  "
        f"去重后 {result.get('unique', 0)}  重复 {result.get('duplicates_removed', 0)}"
    )
    if result.get("message"):
        print(result["message"])
    for item in result.get("items", []):
        entry = item.get("entry") or {}
        target = item.get("target_path") or entry.get("quarantine_path") or ""
        if kind == "quarantine":
            detail = f"源 {entry.get('original_path', '')}  →  {target}"
        elif kind == "restore":
            detail = f"{entry.get('quarantine_path', '')}  →  {item.get('target_path', '')}"
        else:
            detail = f"{entry.get('original_path', '')}  ({format_bytes(int(entry.get('size', 0) or 0))})"
        print(
            f"  [{item.get('item_index', 0)}] {item.get('status')} "
            f"code={item.get('code', '')}  {detail}"
        )
        if item.get("message") and item.get("status") not in (
            "planned", "quarantined", "restored", "purged", "purge_planned", "restore_planned"
        ):
            print(f"      {item.get('message')}")
    summary = result.get("summary") or {}
    print(
        f"合计 total={summary.get('total', 0)} planned={summary.get('planned', 0)} "
        f"succeeded={summary.get('succeeded', 0)} rejected={summary.get('rejected', 0)} "
        f"failed={summary.get('failed', 0)} needs_review={summary.get('needs_review', 0)} "
        f"errors={summary.get('errors', 0)}"
    )
    print(
        f"字节 requested={summary.get('requested_bytes', 0)} planned={summary.get('bytes_planned', 0)} "
        f"moved={summary.get('bytes_moved', 0)} restored={summary.get('bytes_restored', 0)} "
        f"released={summary.get('bytes_released', 0)}  rules_unknown={summary.get('rules_unknown', 0)}"
    )
    print(f"deleted_anything={str(bool(result.get('deleted_anything'))).lower()}")
    if result.get("dry_run"):
        print("本次只演练，没有移动或删除任何文件；确认后加 --apply。")


def _cmd_batch(args: argparse.Namespace, kind: str) -> int:
    attr = "path" if kind == "quarantine" else "entry"
    inputs = _batch_inputs(args, attr)
    service = _batch_service(args)
    if kind == "quarantine":
        result = service.quarantine_paths(inputs, apply=args.apply)
    elif kind == "restore":
        result = service.restore_entries(inputs, apply=args.apply)
    else:
        result = service.purge_entries(inputs, apply=args.apply)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _render_batch_text(result)
    return _batch_exit_code(result)


def _cmd_quarantine_batch(args: argparse.Namespace) -> int:
    return _cmd_batch(args, "quarantine")


def _cmd_quarantine_restore_batch(args: argparse.Namespace) -> int:
    return _cmd_batch(args, "restore")


def _cmd_quarantine_purge_batch(args: argparse.Namespace) -> int:
    return _cmd_batch(args, "purge")


def _cmd_quarantine(args: argparse.Namespace) -> int:
    result = _quarantine_service(args).quarantine_file(args.path, apply=args.apply)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        entry = result.get("entry") or {}
        print(f"隔离区 {result.get('root', '')}")
        print(f"状态 {result.get('status')}  code={result.get('code', '')}  dry_run={result.get('dry_run')}")
        if result.get("message"):
            print(result["message"])
        if entry:
            print(f"源文件 {entry.get('original_path', '')}  ({format_bytes(int(entry.get('size', 0)))})")
            print(f"目标   {entry.get('quarantine_path', '')}")
        print("deleted_anything=false")
        if result.get("status") == "planned":
            print("未移动任何文件；确认后加 --apply 执行同盘移动。")
    return 0 if result.get("status") in ("planned", "quarantined") else 1


def _cmd_quarantine_settings(args: argparse.Namespace) -> int:
    service = ScanService(
        quarantine_root=getattr(args, "root", None),
        settings_path=getattr(args, "settings_path", None),
    )
    encrypt = getattr(args, "encrypt", None)
    if args.retention_days is None and args.quota_gb is None and encrypt is None:
        data = service.quarantine_settings()
    else:
        try:
            data = service.update_quarantine_settings(
                retention_days=args.retention_days,
                quota_bytes=None if args.quota_gb is None else int(args.quota_gb * 1024 ** 3),
                encrypt_quarantine=None if encrypt is None else (encrypt == "on"),
            )
        except ValueError as exc:
            print(f"拒绝：{exc}")
            return 2
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print(f"隔离设置文件 {data['settings_path']}")
    print(f"保留天数   {data['retention_days']} 天（可释放时间 = 隔离时间 + 保留天数；不会自动删除）")
    quota = data["quota_bytes"]
    if data.get("unlimited"):
        print("暂存上限   不限制")
    else:
        print(f"暂存上限   {quota / (1024 ** 3):.2f} GB")
    probe = data.get("encryption_probe") or {}
    if data.get("encrypt_quarantine"):
        print("加密       EFS 开启（隔离副本加密，回档时自动解密）")
        if not probe.get("available"):
            print(f"           注意：当前卷/账户 EFS 不可用：{probe.get('reason', '未知原因')}")
    else:
        print("加密       关闭（默认）")
        if not probe.get("available"):
            print(f"           EFS 探测不可用：{probe.get('reason', '未知原因')}")
    print(f"当前占用   {data['used_bytes'] / (1024 ** 3):.2f} GB")
    if data.get("remaining_bytes") is not None:
        print(f"剩余额度   {data['remaining_bytes'] / (1024 ** 3):.2f} GB")
    print("deleted_anything=false")
    return 0


def _cmd_quarantine_list(args: argparse.Namespace) -> int:
    payload = _quarantine_service(args).list_entries(status=args.status)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if not payload.get("errors") else 1
    summary = payload.get("summary") or {}
    print(f"隔离区 {payload.get('root', '')}")
    print(
        f"entries={summary.get('entries', 0)} batches={summary.get('batches', 0)} "
        f"quarantined={summary.get('counts', {}).get('quarantined', 0)} "
        f"needs_review={summary.get('needs_review', 0)} "
        f"can_purge={summary.get('can_purge', 0)} "
        f"rules_unknown={summary.get('rules_unknown', 0)} "
        f"bytes_quarantined={format_bytes(int(summary.get('bytes_quarantined', 0) or 0))} "
        f"bytes_released={format_bytes(int(summary.get('bytes_released', 0) or 0))}"
    )
    for entry in payload.get("entries", []):
        marks = []
        if entry.get("can_restore"):
            marks.append("可恢复")
        if entry.get("can_purge"):
            marks.append("可释放")
        if entry.get("aborted_pending_confirmation"):
            marks.append("待确认未移动")
        mark = "、".join(marks) if marks else "不可操作"
        print(
            f"  {entry.get('entry_id', '')}  [{entry.get('status')}]  "
            f"{format_bytes(int(entry.get('size', 0)))}  {entry.get('original_path', '')}  ({mark})"
        )
    for error in payload.get("errors", []):
        print(f"  error: {error}", file=sys.stderr)
    print("deleted_anything=false；永久释放仅由 quarantine-purge 显式执行。")
    return 0 if not payload.get("errors") else 1


def _cmd_quarantine_restore(args: argparse.Namespace) -> int:
    result = _quarantine_service(args).restore(args.entry, apply=args.apply)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"状态 {result.get('status')}  code={result.get('code', '')}  dry_run={result.get('dry_run')}")
        if result.get("message"):
            print(result["message"])
        if result.get("target_path"):
            print(f"恢复目标 {result['target_path']}")
        print(
            f"rules_version={result.get('rules_version', '')} "
            f"rules_hash={result.get('rules_hash', '')} "
            f"rules_known={str(bool(result.get('rules_known'))).lower()}"
        )
        print("deleted_anything=false")
        if result.get("status") == "restore_planned":
            print("未移动任何文件；确认后加 --apply 执行恢复。")
    return 0 if result.get("status") in ("restore_planned", "restored") else 1


def _cmd_quarantine_reconcile(args: argparse.Namespace) -> int:
    result = _quarantine_service(args).reconcile()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if not result.get("errors") else 1
    print(f"隔离区 {result.get('root', '')}")
    print(
        f"scanned_entries={result.get('scanned_entries', 0)} "
        f"changed_entries={result.get('changed_entries', 0)} "
        f"orphans={result.get('orphan_count', 0)} "
        f"errors={len(result.get('errors', []))}"
    )
    for entry in result.get("changed", []):
        print(f"  {entry.get('entry_id')}  {entry.get('from')} -> {entry.get('to')}  {entry.get('reason', '')}")
    for orphan in result.get("orphans", []):
        print(f"  orphan: {orphan}", file=sys.stderr)
    for error in result.get("errors", []):
        print(f"  error: {error}", file=sys.stderr)
    print("只做对账，不删除、不永久释放。")
    return 0 if not result.get("errors") else 1


def _cmd_quarantine_purge(args: argparse.Namespace) -> int:
    result = _purge_service(args).purge_entry(args.entry, apply=args.apply)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"状态 {result.get('status')}  code={result.get('code', '')}  "
            f"dry_run={result.get('dry_run')}"
        )
        if result.get("message"):
            print(result["message"])
        if result.get("target_path"):
            print(f"目标 {result['target_path']}")
        print(
            f"rules_version={result.get('rules_version', '')} "
            f"rules_hash={result.get('rules_hash', '')} "
            f"rules_known={str(bool(result.get('rules_known'))).lower()}"
        )
        print(
            f"bytes_released={int(result.get('bytes_released', 0) or 0)} "
            f"deleted_anything={str(bool(result.get('deleted_anything'))).lower()}"
        )
        if result.get("status") == "purge_planned":
            print("未删除任何文件；确认后加 --apply 执行永久删除，不可恢复。")
    return 0 if result.get("status") in ("purge_planned", "purged") else 1


def _cmd_quarantine_abort(args: argparse.Namespace) -> int:
    result = _quarantine_service(args).confirm_aborted(args.entry, apply=args.apply)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"状态 {result.get('status')}  code={result.get('code', '')}  "
            f"dry_run={result.get('dry_run')}"
        )
        if result.get("message"):
            print(result["message"])
        print("deleted_anything=false")
        if result.get("status") == "abort_planned":
            print("未写入确认时间；确认后加 --apply。")
    return 0 if result.get("status") in ("abort_planned", "aborted_confirmed") else 1


def _cmd_classify(args: argparse.Namespace) -> int:
    rules = RuleService().snapshot().rules
    verdicts = [classify(path, rules) for path in args.paths]
    if args.json:
        print(json.dumps([v.to_dict() for v in verdicts], ensure_ascii=False, indent=2))
    else:
        for index, verdict in enumerate(verdicts):
            if index:
                print()
            print(render_verdict_text(verdict))
    return 0


def _cmd_rules(args: argparse.Namespace) -> int:
    snapshot = RuleService().snapshot()
    operations = snapshot.operations
    groups = {
        tier: tuple(rule for rule in snapshot.rules if rule.tier.value == tier)
        for tier in ("red", "yellow", "green")
    }
    rules = snapshot.rules if args.tier == "all" else groups[args.tier]
    if args.json:
        if args.tier == "all":
            payload = {
                "version": snapshot.version,
                "rules_hash": snapshot.hash,
                "source": snapshot.source,
                "red": [r.to_dict() for r in groups["red"]],
                "yellow": [r.to_dict() for r in groups["yellow"]],
                "green": [r.to_dict() for r in groups["green"]],
                "operations": [o.to_dict() for o in operations],
            }
        else:
            payload = {
                "version": snapshot.version,
                "rules_hash": snapshot.hash,
                "source": snapshot.source,
                args.tier: [r.to_dict() for r in rules],
                "operations": [o.to_dict() for o in operations],
            }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"规则版本 {snapshot.version}  来源 {snapshot.source}")
        print(render_rules_text(rules))
        print()
        print("官方操作（P0 只说明，不执行）：")
        for op in operations:
            print(f"  {op.id}: {op.command}  [{op.estimated} / {op.duration}]")
    return 0


def _p3_service(args: argparse.Namespace) -> P3Service:
    state_dir = getattr(args, "state_dir", None)
    return P3Service(state_dir=str(state_dir) if state_dir else None)


def _cmd_p3_status(args: argparse.Namespace) -> int:
    data = _p3_service(args).status()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    last = data.get("last") or {}
    print(f"P3 官方维护状态：{data.get('state')}  运行中={bool(data.get('running'))}")
    print(f"固定操作：{P3_OPERATION_ID}")
    print(f"状态文件：{data.get('log_path')}")
    if last:
        print(f"最近一次：status={last.get('status')} exit={last.get('exit_code')} "
              f"reboot={bool(last.get('reboot_required'))}")
        if last.get("message"):
            print(f"说明：{last['message']}")
        if last.get("free_delta") is not None:
            print(f"C: 可用空间变化：{int(last['free_delta']):+d} 字节（观测值，不是清理量）")
    print("deleted_anything=False；此模块不移动或删除普通文件。")
    return 0


def _p322_service(args: argparse.Namespace) -> NpmCacheService:
    return NpmCacheService(
        node_exe=getattr(args, "node_exe", None),
        npm_cli=getattr(args, "npm_cli", None),
        state_dir=str(args.state_dir) if getattr(args, "state_dir", None) else None,
    )


def _cmd_p322_status(args: argparse.Namespace) -> int:
    data = _p322_service(args).status()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print("P3.2.2 npm 缓存（官方命令，只读状态）")
        print(f"可用：{data.get('available')}  已提升：{data.get('elevated')}")
        print(f"node.exe：{data.get('node_path') or '未找到'}")
        print(f"npm-cli.js：{data.get('npm_cli_path') or '未找到'}")
        print(f"缓存目录（推断）：{data.get('cache_path') or '未知'}  存在={data.get('cache_exists')}")
        for reason in data.get("reasons") or []:
            print(f"  - {reason.get('code')}: {reason.get('message')}")
        print("deleted_anything=False；此命令不执行 npm，也不删除文件。")
    return 0


def _cmd_p322_clean(args: argparse.Namespace) -> int:
    service = _p322_service(args)
    if not args.apply:
        result = service.plan()
    else:
        result = service.clean(
            apply=True,
            confirmed=(getattr(args, "confirm", "") or "") == P322_OPERATION_ID,
        )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("P3.2.2 npm 缓存清理（官方命令）")
        print(f"状态：{result.get('status')}  代码：{result.get('code')}")
        print(f"说明：{result.get('message')}")
        argv = result.get("argv") or []
        print("命令：" + (" ".join(str(part) for part in argv) if argv else "（未解析到命令）"))
        print(f"缓存目录（推断）：{result.get('cache_path') or '未知'}")
        print("提示：清理 npm 缓存后，后续安装可能重新下载依赖，需要联网。")
        if result.get("exit_code") is not None:
            print(f"退出码：{result.get('exit_code')}  用时：{result.get('duration_ms')} ms")
        if result.get("stdout_tail"):
            print("stdout（末尾）：")
            print(result["stdout_tail"])
        if result.get("stderr_tail"):
            print("stderr（末尾）：")
            print(result["stderr_tail"])
        if not args.apply:
            print(f"执行需要：--apply --confirm {P322_OPERATION_ID}")
        print("deleted_anything=False；npm 内部可能删除它自己的缓存，不计入本工具文件删除。")
    return 0 if result.get("status") in ("planned", "completed") else 1


def _p322_pip_service(args: argparse.Namespace) -> PipCacheService:
    return PipCacheService(
        python_exe=getattr(args, "python", None),
        state_dir=str(args.state_dir) if getattr(args, "state_dir", None) else None,
    )


def _cmd_p322_pip_status(args: argparse.Namespace) -> int:
    data = _p322_pip_service(args).status()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print("P3.2.2 pip 缓存（官方命令，只读状态）")
        print(f"可用：{data.get('available')}  已提升：{data.get('elevated')}")
        print(f"解释器：{data.get('interpreter_path') or '未找到'}  ({data.get('launcher_kind') or '—'})")
        print(f"pip 版本：{data.get('pip_version') or '未知'}")
        print(f"缓存目录（pip 自报）：{data.get('cache_path') or '未知'}  存在={data.get('cache_exists')}")
        for reason in data.get("reasons") or []:
            print(f"  - {reason.get('code')}: {reason.get('message')}")
        print("deleted_anything=False；此命令只探测，不执行 cache purge。")
    return 0


def _cmd_p322_pip_clean(args: argparse.Namespace) -> int:
    service = _p322_pip_service(args)
    if not args.apply:
        result = service.plan()
    else:
        result = service.clean(
            apply=True,
            confirmed=(getattr(args, "confirm", "") or "") == PIP_OPERATION_ID,
        )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("P3.2.2 pip 缓存清理（官方命令）")
        print(f"状态：{result.get('status')}  代码：{result.get('code')}")
        print(f"说明：{result.get('message')}")
        argv = result.get("argv") or []
        print("命令：" + (" ".join(str(part) for part in argv) if argv else "（未解析到命令）"))
        print(f"缓存目录（pip 自报）：{result.get('cache_path') or '未知'}")
        print("提示：清理 pip 缓存后，后续安装可能重新下载依赖，需要联网。")
        if result.get("exit_code") is not None:
            print(f"退出码：{result.get('exit_code')}  用时：{result.get('duration_ms')} ms")
        if result.get("stdout_tail"):
            print("stdout（末尾）：")
            print(result["stdout_tail"])
        if result.get("stderr_tail"):
            print("stderr（末尾）：")
            print(result["stderr_tail"])
        if not args.apply:
            print(f"执行需要：--apply --confirm {PIP_OPERATION_ID}")
        print("deleted_anything=False；pip 内部可能删除它自己的缓存，不计入本工具文件删除。")
    return 0 if result.get("status") in ("planned", "completed") else 1


def _cmd_p3_preview(args: argparse.Namespace) -> int:
    data = _p3_service(args).preview()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    op = data["operation"]
    env = data["environment"]
    print("P3 官方维护预览（不执行）")
    print(f"操作：{op['title']}")
    print(f"命令：{env['dism_path']} {op['arguments']}")
    print(f"预计：{op['estimated_minutes']} 分钟；需要管理员权限；不可回档；不可取消。")
    print(f"当前进程已提升：{env['elevated']}")
    if env["can_run"]:
        print("环境检查：通过")
    else:
        print("环境检查：不通过")
        for reason in env["reasons"]:
            print(f"  - {reason['code']}: {reason['message']}")
    free = data.get("free_bytes")
    print(f"C: 可用空间：{format_bytes(free) if isinstance(free, int) else '未知'}")
    print("deleted_anything=False；此操作只调用 Microsoft 签名的 dism.exe。")
    return 0


def _cmd_p3_dism(args: argparse.Namespace) -> int:
    service = _p3_service(args)
    if not args.apply:
        preview = service.preview()
        if args.json:
            print(json.dumps({**preview, "status": "preview", "deleted_anything": False},
                             ensure_ascii=False, indent=2))
        else:
            env = preview["environment"]
            op = preview["operation"]
            print("P3 官方维护预览（未执行）")
            print(f"命令：{env['dism_path']} {op['arguments']}")
            print(f"环境检查：{'通过' if env['can_run'] else '不通过'}")
            for reason in env["reasons"]:
                print(f"  - {reason['code']}: {reason['message']}")
            print(f"执行需要：--apply --confirm {P3_OPERATION_ID}")
            print("不可回档；可能需要重启；不会进入四个隔离数字。")
        return 0
    confirm = getattr(args, "confirm", "") or ""
    result = service.start(args.operation, confirmed=confirm == P3_OPERATION_ID)
    if result.get("status") == "started" and args.wait:
        deadline = time.monotonic() + max(0.0, float(args.timeout))
        while time.monotonic() < deadline:
            state = service.status()
            if not state.get("running"):
                break
            time.sleep(1.0)
        result = {
            "schema": result.get("schema"),
            "started": result,
            "final": service.status(),
            "deleted_anything": False,
        }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result.get("status") == "started":
            print(f"已启动 DISM（run_id={result.get('run_id')}）。请在 UAC 提示中确认。")
            print("运行中不要关闭窗口或关机；完成后再运行 p3-status 查看结果。")
        elif "final" in result:
            final = result["final"]
            last = final.get("last") or {}
            print(f"DISM 最终状态：{final.get('state')} exit={last.get('exit_code')}")
            print(f"说明：{last.get('message', '')}")
            if last.get("free_delta") is not None:
                print(f"C: 可用空间变化：{int(last['free_delta']):+d} 字节（观测值，不是清理量）")
        else:
            print(f"未启动：{result.get('status')} {result.get('code', '')} {result.get('message', '')}")
    status = result.get("status")
    if "final" in result:
        status = result["final"].get("state")
    return 0 if status in ("started", "completed") else 1


def _p323_service(args: argparse.Namespace) -> P323Service:
    state_dir = getattr(args, "state_dir", None)
    return P323Service(state_dir=str(state_dir) if state_dir else None)


def _cmd_p323_status(args: argparse.Namespace) -> int:
    data = _p323_service(args).status()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    last = data.get("last") or {}
    print(f"P3.2.3 DO 缓存清理状态：{data.get('state')}  运行中={bool(data.get('running'))}")
    print(f"固定操作：{P323_OPERATION_ID}")
    print(f"状态/日志：{data.get('log_path')}")
    if last:
        print(f"最近一次：status={last.get('status')} exit={last.get('exit_code')}")
        if last.get("message"):
            print(f"说明：{last['message']}")
        if last.get("free_delta") is not None:
            print(f"C: 可用空间变化：{int(last['free_delta']):+d} 字节（观测值，不是清理量）")
    print("deleted_anything=False；结果不进入四个隔离数字。")
    return 0


def _cmd_p323_preview(args: argparse.Namespace) -> int:
    data = _p323_service(args).preview()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    op = data["operation"]
    env = data["environment"]
    print("P3.2.3 Delivery Optimization 缓存清理预览（不执行）")
    print(f"操作：{op['title']}")
    print(f"命令：{env['powershell_path']} {op['arguments']}")
    print(f"预计：{op['estimated_minutes']} 分钟；需要管理员权限；不可回档；不可取消。")
    print(f"当前进程已提升：{env['elevated']}")
    if env["can_run"]:
        print("环境检查：通过")
    else:
        print("环境检查：不通过")
        for reason in env["reasons"]:
            print(f"  - {reason['code']}: {reason['message']}")
    free = data.get("free_bytes")
    print(f"C: 可用空间：{format_bytes(free) if isinstance(free, int) else '未知'}")
    print("只删除未固定的 DO 缓存；pinned 文件保留；deleted_anything=False。")
    return 0


def _cmd_p323_clean(args: argparse.Namespace) -> int:
    service = _p323_service(args)
    if not args.apply:
        preview = service.preview()
        if args.json:
            print(json.dumps({**preview, "status": "preview", "deleted_anything": False},
                             ensure_ascii=False, indent=2))
        else:
            env = preview["environment"]
            op = preview["operation"]
            print("P3.2.3 DO 清理预览（未执行）")
            print(f"命令：{env['powershell_path']} {op['arguments']}")
            print(f"环境检查：{'通过' if env['can_run'] else '不通过'}")
            for reason in env["reasons"]:
                print(f"  - {reason['code']}: {reason['message']}")
            print(f"执行需要：--apply --confirm {P323_OPERATION_ID}")
            print("不可回档；pinned 文件保留；不会进入四个隔离数字。")
        return 0
    confirm = getattr(args, "confirm", "") or ""
    result = service.start(args.operation, confirmed=confirm == P323_OPERATION_ID)
    if result.get("status") == "started" and args.wait:
        deadline = time.monotonic() + max(0.0, float(args.timeout))
        while time.monotonic() < deadline:
            state = service.status()
            if not state.get("running"):
                break
            time.sleep(1.0)
        result = {
            "schema": result.get("schema"),
            "started": result,
            "final": service.status(),
            "deleted_anything": False,
        }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if result.get("status") == "started":
            print(f"已启动 DO 清理（run_id={result.get('run_id')}）。请在 UAC 提示中确认。")
            print("完成后再运行 p323-status 查看结果。")
        elif "final" in result:
            final = result["final"]
            last = final.get("last") or {}
            print(f"DO 清理最终状态：{final.get('state')} exit={last.get('exit_code')}")
            print(f"说明：{last.get('message', '')}")
            if last.get("free_delta") is not None:
                print(f"C: 可用空间变化：{int(last['free_delta']):+d} 字节（观测值，不是清理量）")
        else:
            print(f"未启动：{result.get('status')} {result.get('code', '')} {result.get('message', '')}")
    status = result.get("status")
    if "final" in result:
        status = result["final"].get("state")
    return 0 if status in ("started", "completed") else 1


def _p4_service(args: argparse.Namespace) -> P4Service:
    from .settings import load_settings

    state_dir = getattr(args, "state_dir", None)
    settings = load_settings(getattr(args, "settings_path", None))
    return P4Service(
        state_dir=str(state_dir) if state_dir else None,
        uninstall_mode=str(settings.get("uninstall_mode") or ""),
    )


def _print_watermark(data: dict) -> None:
    print(f"C: 容量水位：{data.get('status_text')}（{data.get('status')}）")
    if data.get("free_bytes") is None:
        print(f"无法读取：{data.get('error', '未知原因')}")
        print("deleted_anything=False；本页只读提示，不会清理，也不进入四个隔离数字。")
        return
    print(
        f"总量 {format_gib(data.get('total_bytes'))}，可用 {format_gib(data.get('free_bytes'))}"
        f"（{float(data.get('free_ratio') or 0.0) * 100:.1f}%）"
    )
    limits = data.get("thresholds") or {}
    print(
        f"阈值：偏低 < {format_gib(limits.get('low_bytes'))}；"
        f"危急 < {format_gib(limits.get('critical_bytes'))}"
    )
    print(f"建议：{data.get('advice')}")
    print("deleted_anything=False；只读提示，不会自动清理，也不进入四个隔离数字。")


def _cmd_p4_watermark(args: argparse.Namespace) -> int:
    data = _p4_service(args).watermark()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        _print_watermark(data)
    return 0


def _cmd_p4_snapshot(args: argparse.Namespace) -> int:
    result = _p4_service(args).snapshot(label=args.label or "")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result.get("status") == "recorded":
        entry = result["entry"]
        print(f"已记录快照 {entry.get('snapshot_id')}（{entry.get('kind')}）")
        print(f"可用 {format_gib(entry.get('free_bytes'))}，水位 {entry.get('status')}")
        print("deleted_anything=False；快照只记录读数，不改动任何文件。")
    else:
        print(f"未记录：{result.get('status')} {result.get('code', '')} {result.get('message', '')}")
    return 0 if result.get("status") == "recorded" else 1


def _cmd_p4_snapshots(args: argparse.Namespace) -> int:
    data = _p4_service(args).snapshots(limit=args.limit)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"快照：{data.get('total')} 条（显示最近 {len(data.get('entries') or [])} 条）  {data.get('path')}")
        for item in data.get("entries") or []:
            print(
                f"  {item.get('taken_at')}  {item.get('kind'):<15} {item.get('status'):<8} "
                f"可用 {format_gib(item.get('free_bytes'))}  {item.get('label', '')}"
            )
        if data.get("skipped_lines"):
            print(f"跳过损坏行：{data.get('skipped_lines')}")
    return 0


def _cmd_p4_uninstall_begin(args: argparse.Namespace) -> int:
    result = _p4_service(args).uninstall_begin(args.app)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result.get("status") == "recorded":
        base = result["baseline"]
        print(f"已记录卸载前基线：{args.app}（{base.get('snapshot_id')}）")
        print(f"当前可用 {format_gib(base.get('free_bytes'))}，水位 {base.get('status')}")
        print("现在去卸载；完成后运行：p4-uninstall-end")
    else:
        print(f"未记录：{result.get('status')} {result.get('code', '')} {result.get('message', '')}")
    return 0 if result.get("status") == "recorded" else 1


def _cmd_p4_uninstall_mode(args: argparse.Namespace) -> int:
    from .settings import UNINSTALL_MODES, load_settings, save_settings

    settings = load_settings(getattr(args, "settings_path", None))
    if args.set:
        mode = str(args.set).strip().lower()
        if mode not in UNINSTALL_MODES:
            print(f"未知模式：{mode}；可选 {', '.join(UNINSTALL_MODES)}")
            return 2
        settings["uninstall_mode"] = mode
        save_settings(dict(settings), getattr(args, "settings_path", None))
    mode = str(settings.get("uninstall_mode") or "compare")
    if args.json:
        print(json.dumps({"uninstall_mode": mode, "choices": list(UNINSTALL_MODES), "deleted_anything": False}, ensure_ascii=False, indent=2))
    else:
        text = {"baseline": "只记基线（不对比）", "compare": "记基线并对比", "report": "对比并自动写完整报告"}[mode]
        print(f"卸载跟踪模式：{mode}（{text}）")
        print("修改：p4-mode --set baseline|compare|report")
    return 0


def _cmd_p4_uninstall_end(args: argparse.Namespace) -> int:
    result = _p4_service(args).uninstall_end()
    if result.get("status") != "recorded":
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"未记录：{result.get('status')} {result.get('code', '')} {result.get('message', '')}")
        return 1
    out = getattr(args, "report_out", None)
    written: Optional[Path] = None
    if out or result.get("uninstall_mode") == "report":
        from .full_report import build_report, write_report
        from .logs import default_data_dir

        if out:
            target = Path(out)
        else:
            stamp = str(result.get("after", {}).get("snapshot_id") or "uninstall")
            target = default_data_dir() / "reports" / f"uninstall-{stamp}.md"
        report = build_report(ScanService(load_cache=False))
        written = write_report(report, target)
        result["report_path"] = str(written)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"已生成 {result.get('app') or '本次卸载'} 的前后对比")
        print(f"可用空间：{format_gib(result.get('free_before'))} → {format_gib(result.get('free_after'))}")
        delta = result.get("free_delta")
        if isinstance(delta, int):
            print(f"变化：{delta:+d} 字节（观测差，不是本工具删除量）")
        print(f"水位：{result.get('waterline_before')} → {result.get('waterline_after')}")
        if result.get("elapsed_seconds") is not None:
            print(f"间隔：{result.get('elapsed_seconds')} 秒")
        print(f"说明：{result.get('note')}")
        if result.get("report_suggested"):
            print("当前卸载跟踪模式为 report：对比后会写一份完整报告。")
        if written is not None:
            print(f"完整报告：{written}")
    return 0


def _p324_service(args: argparse.Namespace, manager: str) -> StoreCacheService:
    return StoreCacheService(
        manager,
        state_dir=str(args.state_dir) if getattr(args, "state_dir", None) else None,
    )


def _print_p324_status(manager: str, data: dict) -> None:
    print(f"== {manager}：{data.get('operation_id')}")
    print(f"可用：{'是' if data.get('available') else '否'}")
    if data.get("script_path"):
        print(f"脚本：{data.get('script_path')}")
    if data.get("node_path"):
        print(f"node：{data.get('node_path')}")
    if data.get("cache_path"):
        print(f"缓存目录：{data.get('cache_path')}（存在：{data.get('cache_exists')}）")
        print(f"估算大小：{data.get('cache_bytes')} 字节 / {data.get('cache_files')} 个文件")
    if data.get("cache_note"):
        print(f"说明：{data.get('cache_note')}")
    for reason in data.get("reasons") or []:
        print(f"  - {reason.get('code')}: {reason.get('message')}")
    if data.get("elevated"):
        print("当前是管理员进程：P3.4 不会在提升进程中执行。")


def _cmd_p324_status(args: argparse.Namespace) -> int:
    managers = [args.manager] if getattr(args, "manager", None) else list(P324_MANAGERS)
    results = {manager: _p324_service(args, manager).status() for manager in managers}
    if args.json:
        payload = results[managers[0]] if len(managers) == 1 else {
            "schema": "cleantool.p324.status_all.v1",
            "managers": results,
            "deleted_anything": False,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    for manager in managers:
        _print_p324_status(manager, results[manager])
    return 0


def _cmd_p324_clean(args: argparse.Namespace) -> int:
    service = _p324_service(args, args.manager)
    if not args.apply:
        result = service.plan()
    else:
        result = service.clean(
            apply=True,
            confirmed=(getattr(args, "confirm", "") or "") == service.operation_id,
        )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"P3.4 {service.title}（官方命令）")
        print(f"状态：{result.get('status')}  代码：{result.get('code')}")
        print(f"说明：{result.get('message')}")
        argv = result.get("argv") or []
        print("命令：" + (" ".join(str(part) for part in argv) if argv else "（未解析到命令）"))
        if result.get("cache_path"):
            print(f"缓存目录（推断）：{result.get('cache_path')}")
        if result.get("exit_code") is not None:
            print(f"退出码：{result.get('exit_code')}  用时：{result.get('duration_ms')} ms")
        if result.get("stdout_tail"):
            print("stdout（末尾）：")
            print(result["stdout_tail"])
        if result.get("stderr_tail"):
            print("stderr（末尾）：")
            print(result["stderr_tail"])
        if not args.apply:
            print(f"执行需要：--apply --confirm {service.operation_id}")
        print("deleted_anything=False；包管理器内部删除它自己的缓存，不计入本工具文件删除。")
    return 0 if result.get("status") in ("planned", "completed") else 1


def _cmd_p324_map(args: argparse.Namespace) -> int:
    data = p324_route_map()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print("P3.4 剩余黄色规则只读路线（不删除、不隔离）")
    for route in data["routes"]:
        rules = "、".join(route["rules"])
        print(f"\n== {route['title']}（{rules}）")
        for item in route["paths"]:
            state = "存在" if item["exists"] else "不存在"
            size = f"{item['bytes']} 字节 / {item['files']} 个文件" if item["exists"] else "-"
            print(f"  路径：{item['path']}（{state}；{size}）")
        print(f"  为什么不自动做：{route['why']}")
        print(f"  建议：{route['advice']}")
    print("\n本页不提供任何删除/隔离按钮；deleted_anything=False。")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    service = ScanService(load_cache=False)
    report = build_report(service)
    if args.out:
        target = write_report(report, args.out)
        if args.json:
            print(json.dumps({"out": str(target), "deleted_anything": False}, ensure_ascii=False))
        else:
            print(f"完整报告已写入：{target}")
            print("报告含本机路径；要发给支持人员时请改用 diagnostics 的脱敏 JSON。")
        return 0
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(report))
    return 0


def _rulepack_ids() -> set[str]:
    return {rule.id for rule in RuleService().snapshot().rules}


def _cmd_rulepack_inspect(args: argparse.Namespace) -> int:
    from .rulepack import RulePackError, load_pack

    try:
        pack = load_pack(args.path, _rulepack_ids())
    except RulePackError as exc:
        payload = {"status": "rejected", **exc.to_dict(), "deleted_anything": False}
        print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else f"规则包无效：{exc.code} {exc.message}")
        return 1
    if args.json:
        print(json.dumps({**pack, "deleted_anything": False}, ensure_ascii=False, indent=2))
        return 0
    print(f"规则包：{pack['name']}（版本 {pack['version'] or '未标注'}）")
    print(f"来源：{pack['source']}")
    print(f"条目：{len(pack['entries'])} 条；payload {pack['payload_sha256']}")
    for entry in pack["entries"]:
        fields = ", ".join(f for f in ("title", "explain", "why") if f in entry)
        print(f"  - {entry['rule_id']}：更新 {fields}")
    print("说明：离线包只能改文字（标题/解释/为什么），不能加规则或改匹配。deleted_anything=false")
    return 0


def _cmd_rulepack_apply(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from .rulepack import RulePackError, load_pack, save_overlay

    try:
        pack = load_pack(args.path, _rulepack_ids())
    except RulePackError as exc:
        payload = {"status": "rejected", **exc.to_dict(), "deleted_anything": False}
        print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else f"规则包无效：{exc.code} {exc.message}")
        return 1
    pack["applied_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    target = save_overlay(pack, args.overlay_path)
    result = {
        "status": "applied",
        "entries": len(pack["entries"]),
        "overlay": str(target),
        "name": pack["name"],
        "version": pack["version"],
        "deleted_anything": False,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"已应用离线规则包：{result['name']}（{result['entries']} 条）")
        print(f"覆盖文件：{result['overlay']}")
        print("下次启动工具后生效；随时可用 rulepack-clear 撤销。")
    return 0


def _cmd_rulepack_clear(args: argparse.Namespace) -> int:
    from .rulepack import clear_overlay

    removed = clear_overlay(args.overlay_path)
    payload = {"status": "cleared" if removed else "absent", "deleted_anything": False}
    print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else ("已清除离线规则包覆盖。" if removed else "没有可清除的覆盖。"))
    return 0


def _cmd_rulepack_status(args: argparse.Namespace) -> int:
    from .rulepack import load_overlay, overlay_path

    path = args.overlay_path or str(overlay_path())
    overlay = load_overlay(path) or {}
    payload = {
        "schema": "cleantool.rulepack.status.v1",
        "active": bool(overlay),
        "name": overlay.get("name", ""),
        "version": overlay.get("version", ""),
        "applied_at": overlay.get("applied_at", ""),
        "entries": len(overlay.get("entries") or []),
        "overlay_path": path,
        "deleted_anything": False,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif payload["active"]:
        print(f"离线包：{payload['name'] or '未命名'} v{payload['version']}（{payload['entries']} 条），下次启动生效。")
        print(f"覆盖文件：{payload['overlay_path']}")
    else:
        print("离线包：未应用。")
    return 0


def _cmd_rollout_check(args: argparse.Namespace) -> int:
    from .rollout import RolloutError, evaluate_rollout, load_manifest

    try:
        manifest = load_manifest(args.manifest)
        result = evaluate_rollout(
            manifest,
            channel=args.channel,
            seed=args.seed,
            data_dir=args.data_dir,
        )
    except RolloutError as exc:
        err = {"status": "rejected", **exc.to_dict(), "deleted_anything": False}
        if args.json:
            print(json.dumps(err, ensure_ascii=False, indent=2))
        else:
            print(f"灰度配置校验失败：{exc.code} {exc.message}")
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"灰度评估：{result['code']} eligible={result['eligible']} "
            f"channel={result['channel']} bucket={result['bucket']}/{result['rollout_percent']}"
        )
        print(f"  {result['reason']}")
    return 0


def _cmd_diagnostics(args: argparse.Namespace) -> int:
    service = ScanService(load_cache=False)
    report = build_diagnostics(
        service,
        include_paths=bool(args.include_paths),
        log_lines=int(args.log_lines),
    )
    if args.out:
        target = write_diagnostics(report, args.out)
        if args.json:
            print(json.dumps({"out": str(target), "deleted_anything": False}, ensure_ascii=False))
        else:
            print(f"诊断已写入：{target}")
            print("已脱敏：默认不含完整路径、不含文件内容、不联网；请确认后再发送给支持人员。")
        return 0
    print(render_preview(report))
    return 0


def _cmd_selfcheck(_args: argparse.Namespace) -> int:
    assert_catalog()
    self_check()
    snapshot = RuleService().snapshot()
    print("selfcheck: OK")
    print(f"red={len(RED_RULES)} yellow={len(YELLOW_RULES)} green={len(GREEN_RULES)} total={len(RULES)}")
    print(f"operations={len(OPERATIONS)}")
    print(f"rules_source={snapshot.source}")
    print(f"rules_version={snapshot.version} rules_hash={snapshot.hash}")
    return 0


def _p2_service(args: argparse.Namespace) -> ScanService:
    return ScanService(
        index_dir=str(args.index_dir) if getattr(args, "index_dir", None) else None,
        quarantine_root=getattr(args, "root", None),
        quarantine_retention_days=getattr(args, "retention_days", None),
        load_cache=False,
        p2_allowlist_path=(
            str(args.allowlist) if getattr(args, "allowlist", None) else None
        ),
    )


def _p2_record_ids(args: argparse.Namespace) -> list[int]:
    values: list[str] = list(getattr(args, "record_id", []) or [])
    from_file = getattr(args, "from_file", None)
    if from_file:
        text = Path(from_file).read_text(encoding="utf-8-sig")
        if len(text.encode("utf-8")) > 1024 * 1024:
            raise ValueError("清单文件超过 1 MiB")
        values.extend(line.strip() for line in text.splitlines() if line.strip())
    ids: list[int] = []
    for value in values:
        try:
            ids.append(int(value))
        except ValueError as exc:
            raise ValueError(f"record_id 必须是整数：{value!r}") from exc
    return ids


def _p2_attach(service: ScanService, scan_id: str) -> None:
    service.p2_attach(scan_id)


def _render_p2_run(result: dict) -> None:
    summary = result.get("summary") or {}
    print(
        f"P2 {result.get('kind', 'run')}: status={result.get('status')} "
        f"code={result.get('code')} deleted_anything={result.get('deleted_anything')}"
    )
    print(f"  {result.get('message', '')}")
    print(
        f"  requested={summary.get('requested', 0)} unique={summary.get('unique', 0)} "
        f"succeeded={summary.get('succeeded', 0)} rejected={summary.get('rejected', 0)} "
        f"failed={summary.get('failed', 0)} needs_review={summary.get('needs_review', 0)} "
        f"skipped={summary.get('skipped', 0)} bytes={summary.get('bytes', 0)} "
        f"bytes_released={result.get('bytes_released', 0)}"
    )
    for item in (result.get("items") or [])[:20]:
        print(
            f"  - {item.get('record_id', '')} {item.get('status')} "
            f"{item.get('code', '')} {item.get('path', '')}"
        )


def _cmd_p2_scan(args: argparse.Namespace) -> int:
    service = _p2_service(args)
    options = ScanOptions(
        max_seconds=args.max_seconds,
        max_files=args.max_files,
        index_dir=str(args.index_dir) if args.index_dir else None,
        publish=not args.no_publish,
    )
    start = service.p2_scan(options)
    if start.get("status") != "started":
        if args.json:
            print(json.dumps(start, ensure_ascii=False, indent=2))
        else:
            print(f"P2 扫描未启动：{start.get('code', '')} {start.get('message', '')}")
        return 1
    report = service.wait_scan(args.max_seconds + 60.0)
    if report is None:
        service.cancel_scan()
        print("P2 扫描未在等待时间内完成；已请求取消，不会发布半份索引。", file=sys.stderr)
        return 1
    data = report.to_dict()
    data["p2_policy"] = service.p2_policy()
    if args.out:
        write_json_data(data, args.out)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif args.quiet:
        totals = data.get("totals") or {}
        print(
            f"status={data.get('status')} mode={data.get('mode')} "
            f"files={totals.get('candidate_files', 0)} "
            f"bytes={totals.get('candidate_bytes', 0)} "
            f"denied={totals.get('denied_dirs', 0) + totals.get('denied_files', 0)} "
            f"deleted={data.get('deleted_anything')}"
        )
    else:
        totals = data.get("totals") or {}
        print(f"P2 清理范围只读扫描：{data.get('status')} / {data.get('coverage')}")
        print(f"  scan_id={data.get('scan_id')} index={((data.get('index') or {}).get('path', ''))}")
        print(
            f"  可清理候选 {totals.get('candidate_files', 0)} 个文件 / "
            f"{format_bytes(int(totals.get('candidate_bytes', 0)))}"
        )
        print(f"  可清理集版本={data['p2_policy'].get('version')} 条目={data['p2_policy'].get('entries')}")
        print("  未移动、未删除任何文件。")
    return 0 if data.get("status") in ("complete", "partial") else 1


def _cmd_p2_candidates(args: argparse.Namespace) -> int:
    service = _p2_service(args)
    _p2_attach(service, args.scan_id)
    page = service.p2_candidates(
        offset=args.offset, limit=args.limit, rule_id=args.rule, order=args.order
    )
    if args.json:
        print(json.dumps(page, ensure_ascii=False, indent=2))
    else:
        print(
            f"P2 候选：total={page.get('total')} scan_id={page.get('scan_id')} "
            f"policy={page.get('policy', {}).get('version', '')}"
        )
        for item in page.get("items") or []:
            print(
                f"  {item.get('record_id')} [{item.get('action_class') or '?'}] "
                f"{format_bytes(int(item.get('size', 0)))} {item.get('rule_id')} "
                f"{item.get('path')}"
            )
    return 0


def _cmd_p2_plan(args: argparse.Namespace) -> int:
    service = _p2_service(args)
    _p2_attach(service, args.scan_id)
    plan = service.p2_plan(_p2_record_ids(args), apps_closed=args.apps_closed)
    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        summary = plan.get("summary") or {}
        print(f"P2 计划：status={plan.get('status')} code={plan.get('code')}")
        print(f"  {plan.get('message', '')}")
        print(
            f"  文件={summary.get('count', 0)} 字节={summary.get('bytes', 0)} "
            f"A={summary.get('a_count', 0)} B={summary.get('b_count', 0)} "
            f"批次={summary.get('batches', 0)}"
        )
        for item in (plan.get("items") or [])[:30]:
            print(
                f"  - {item.get('record_id')} [{item.get('action_class')}] "
                f"{format_bytes(int(item.get('size', 0)))} {item.get('path')}"
            )
        for error in plan.get("item_errors") or []:
            print(f"  ! {error.get('record_id')} {error.get('code')} {error.get('message')}")
        print("  尚未移动任何文件。")
    return 0 if plan.get("status") == "planned" else 1


def _cmd_p2_clean(args: argparse.Namespace) -> int:
    service = _p2_service(args)
    _p2_attach(service, args.scan_id)
    plan = service.p2_plan(_p2_record_ids(args), apps_closed=args.apps_closed)
    if plan.get("status") != "planned":
        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            print(f"P2 计划被拒绝：{plan.get('code')} {plan.get('message')}")
            for error in plan.get("item_errors") or []:
                print(f"  ! {error.get('record_id')} {error.get('code')} {error.get('message')}")
        return 1
    run = service.p2_apply(plan["plan_id"], apply=args.apply)
    if args.json:
        print(json.dumps(run, ensure_ascii=False, indent=2))
    else:
        _render_p2_run(run)
        if not args.apply:
            print("  这是演练；加 --apply 才会把文件移入同盘隔离区。")
    if not args.apply:
        return 0 if run.get("status") == "planned" else 1
    return 0 if run.get("status") == "completed" else 1


def _cmd_p2_restore(args: argparse.Namespace) -> int:
    service = _p2_service(args)
    result = service.p2_restore_entries(_batch_inputs(args, "entry"), apply=args.apply)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _render_p2_run(result)
    return 0 if result.get("status") in ("planned", "completed") else 1


def _cmd_p2_due(args: argparse.Namespace) -> int:
    service = _p2_service(args)
    due = service.p2_due()
    if args.json:
        print(json.dumps(due, ensure_ascii=False, indent=2))
    else:
        print(f"保障期届满、可显式释放的条目：{due.get('count', 0)} 个 / {format_bytes(int(due.get('bytes', 0)))}")
        for entry in (due.get("entries") or [])[:50]:
            print(
                f"  - {entry.get('entry_id')} {format_bytes(int(entry.get('size', 0)))} "
                f"moved_at={entry.get('moved_at')} {entry.get('original_path')}"
            )
        print("  到期不会自动删除；只有显式释放才会永久删除。")
    return 0


def _cmd_p2_release(args: argparse.Namespace) -> int:
    service = _p2_service(args)
    result = service.p2_release(
        _batch_inputs(args, "entry"), confirm=args.confirm, apply=args.apply
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _render_p2_run(result)
        if not args.apply:
            print("  这是演练；加 --apply 才会永久删除隔离文件。")
    return 0 if result.get("status") in ("planned", "completed") else 1



def _render_yellow_inventory(data: dict, *, limit: int = 100) -> None:
    print("P3.2 谨慎区只读地图（不移动、不删除、不进入四数字）")
    print(f"规则：{data.get('yellow_rules', 0)} 条  coverage={data.get('coverage', '')}  status={data.get('status', '')}")
    totals = data.get("totals") or {}
    prefix = "≥ " if data.get("coverage") == "partial" else ""
    print(
        f"合计：{prefix}{format_bytes(int(totals.get('bytes', 0)))} / "
        f"{int(totals.get('files', 0))} 文件 / {int(totals.get('dirs', 0))} 目录"
    )
    routes = data.get("routes") or {}
    print(
        "路线："
        f"应用缓存 {routes.get('app_cache', 0)} / "
        f"官方维护 {routes.get('official_system', 0)} / "
        f"包管理器 {routes.get('package_manager', 0)} / "
        f"只观察 {routes.get('observe', 0)} / "
        f"未分类 {routes.get('unclassified', 0)}"
    )
    if int(totals.get("denied", 0)) or int(totals.get("reparse_skipped", 0)) or int(totals.get("errors", 0)):
        print(
            "覆盖不完整："
            f"拒绝 {int(totals.get('denied', 0))} / "
            f"重解析 {int(totals.get('reparse_skipped', 0))} / "
            f"错误 {int(totals.get('errors', 0))}；上面的合计是已测得下限。"
        )
    print()
    items = list(data.get("items") or [])
    for item in items[: max(0, int(limit))]:
        print(
            f"- [{item.get('route_label', '')}] {item.get('rule_id', '')}  "
            f"{format_bytes(int(item.get('size_bytes', 0)))}  "
            f"{int(item.get('file_count', 0))} 文件  coverage={item.get('coverage', '')}"
        )
        print(f"  {item.get('path', '')}")
        blockers = item.get("blockers") or []
        if blockers:
            print(f"  说明：{blockers[-1] if blockers else ''}")
    if len(items) > limit:
        print(f"... 其余 {len(items) - limit} 项未显示；用 --json 查看完整结果。")
    print()
    print("此页只读：没有清理、隔离或释放入口；未知仍受保护，红区仍不可碰。")
    print("deleted_anything=False")


def _cmd_p32_scan(args: argparse.Namespace) -> int:
    snapshot = RuleService().snapshot()
    data = scan_yellow(
        rules=snapshot.rules,
        rules_version=snapshot.version,
        rules_hash=snapshot.hash,
        max_seconds=args.max_seconds,
        max_files=args.max_files,
    )
    export = redact_for_export(data, include_paths=bool(args.include_paths))
    if args.out:
        write_json_data(export, args.out)
        print(f"[p32] JSON 已写入：{args.out}", file=sys.stderr)
    if args.json:
        print(json.dumps(export, ensure_ascii=False, indent=2))
    else:
        _render_yellow_inventory(data, limit=args.limit)
        if args.out:
            print(f"报告已写入：{args.out}（默认已脱敏；--include-paths 才保留完整路径）")
    if data.get("status") == "error":
        return 1
    return 0


def _load_yellow_report(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema") != YELLOW_INVENTORY_SCHEMA:
        raise ValueError(f"不是 {YELLOW_INVENTORY_SCHEMA} 报告：{path}")
    if not isinstance(data.get("items"), list):
        raise ValueError(f"报告缺少 items：{path}")
    return data


def _cmd_p32_list(args: argparse.Namespace) -> int:
    if args.input is None:
        payload = {
            "schema": "cleantool.p3.yellow_list.v1",
            "status": "empty",
            "code": "NO_INVENTORY",
            "message": "p32-list 不扫描、不读缓存；请先用 --in <p32-scan --out 的报告> 指定已导出的地图。",
            "items": [],
            "total": 0,
            "deleted_anything": False,
        }
    else:
        try:
            data = _load_yellow_report(args.input)
        except Exception as exc:  # noqa: BLE001 - report a readable error
            print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        items = list(data.get("items") or [])
        if args.route:
            items = [item for item in items if item.get("route") == args.route]
        total = len(items)
        items = items[: max(0, int(args.limit))]
        payload = {
            "schema": "cleantool.p3.yellow_list.v1",
            "status": "ok",
            "scan_id": data.get("scan_id", ""),
            "rules_version": data.get("rules_version", ""),
            "rules_hash": data.get("rules_hash", ""),
            "coverage": data.get("coverage", ""),
            "route": args.route or "",
            "total": total,
            "items": items,
            "deleted_anything": False,
        }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"谨慎区列表：status={payload.get('status')} total={payload.get('total', 0)}")
        if payload.get("message"):
            print(payload["message"])
        for item in payload.get("items") or []:
            print(
                f"- [{item.get('route_label', '')}] {item.get('rule_id', '')} "
                f"{format_bytes(int(item.get('size_bytes', 0)))} coverage={item.get('coverage', '')}"
            )
            print(f"  {item.get('path', '')}")
    return 0


def _p321_service(args: argparse.Namespace) -> ScanService:
    return ScanService(
        index_dir=str(args.index_dir) if getattr(args, "index_dir", None) else None,
        quarantine_yellow_root=(
            str(args.yellow_root) if getattr(args, "yellow_root", None) else None
        ),
        quarantine_retention_days=getattr(args, "retention_days", None),
        load_cache=False,
        p3_yellow_allowlist_path=(
            str(args.allowlist) if getattr(args, "allowlist", None) else None
        ),
    )


def _render_p321_result(result: dict) -> None:
    summary = result.get("summary") or {}
    print(
        f"P3.2.1 {result.get('kind', 'run')}: status={result.get('status')} "
        f"code={result.get('code', '')} deleted_anything={result.get('deleted_anything')}"
    )
    print(f"  {result.get('message', '')}")
    print(
        f"  requested={summary.get('requested', 0)} unique={summary.get('unique', 0)} "
        f"succeeded={summary.get('succeeded', 0)} rejected={summary.get('rejected', 0)} "
        f"failed={summary.get('failed', 0)} skipped={summary.get('skipped', 0)} "
        f"bytes={summary.get('bytes', 0)} bytes_released={result.get('bytes_released', 0)}"
    )
    for item in (result.get("items") or [])[:20]:
        print(
            f"  - {item.get('record_id', '')} {item.get('status')} "
            f"{item.get('code', '')} {item.get('path', '')}"
        )


def _cmd_p321_scan(args: argparse.Namespace) -> int:
    service = _p321_service(args)
    data = service.p321_scan(
        max_seconds=args.max_seconds, max_files=args.max_files
    )
    export = redact_for_export(data, include_paths=bool(args.include_paths))
    if args.out:
        write_json_data(export, args.out)
        print(f"[p321] JSON 已写入：{args.out}", file=sys.stderr)
    if args.json:
        print(json.dumps(export, ensure_ascii=False, indent=2))
    else:
        totals = data.get("totals") or {}
        print(
            f"P3.2.1 黄色缓存扫描：status={data.get('status')} "
            f"coverage={data.get('coverage')} policy={data.get('policy_id', '')}"
        )
        print(f"  {data.get('message', '')}")
        print(
            f"  文件 {int(totals.get('files', 0))} / 字节 {int(totals.get('bytes', 0))} / "
            f"拒绝目录 {int(totals.get('denied_dirs', 0))} / 重解析 {int(totals.get('reparse_skipped', 0))}"
        )
        print(f"  scan_id={data.get('scan_id', '')} index={data.get('index_path', '')}")
    return 0 if data.get("status") in ("complete", "partial") else 1


def _cmd_p321_candidates(args: argparse.Namespace) -> int:
    service = _p321_service(args)
    try:
        data = service.p321_candidates(
            scan_id=args.scan_id,
            offset=args.offset,
            limit=args.limit,
            rule_id=args.rule,
            order=args.order,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(
            f"P3.2.1 候选：scan_id={data.get('scan_id', '')} "
            f"total={data.get('total', 0)} status={data.get('status', '')}"
        )
        for item in data.get("items") or []:
            print(
                f"- {item.get('record_id')} {item.get('rule_id')} "
                f"{format_bytes(int(item.get('size', 0)))} {item.get('path')}"
            )
    return 0


def _cmd_p321_plan(args: argparse.Namespace) -> int:
    service = _p321_service(args)
    try:
        record_ids = _p2_record_ids(args)
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    result = service.p321_plan(record_ids, scan_id=args.scan_id)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"P3.2.1 计划：status={result.get('status')} code={result.get('code', '')}"
        )
        print(f"  {result.get('message', '')}")
        for item in (result.get("items") or [])[:20]:
            print(
                f"  - {item.get('record_id', '')} {item.get('status')} "
                f"{format_bytes(int(item.get('size', 0)))} {item.get('path', '')}"
            )
    return 0 if result.get("status") in ("planned", "rejected") and result.get("plan_id") else 1


def _cmd_p321_clean(args: argparse.Namespace) -> int:
    service = _p321_service(args)
    plan_id = str(getattr(args, "plan", "") or "")
    if not plan_id:
        if not getattr(args, "scan_id", ""):
            print("错误：需要 --plan，或 --scan-id 加 --record-id 在同一进程内生成并执行计划。", file=sys.stderr)
            return 2
        try:
            record_ids = _p2_record_ids(args)
        except Exception as exc:  # noqa: BLE001
            print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        plan = service.p321_plan(record_ids, scan_id=args.scan_id)
        if plan.get("status") != "planned":
            if args.json:
                print(json.dumps(plan, ensure_ascii=False, indent=2))
            else:
                _render_p321_result(plan)
            return 1
        plan_id = str(plan.get("plan_id", "") or "")
    result = service.p321_apply(plan_id, apply=args.apply)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _render_p321_result(result)
    return 0 if result.get("status") in ("planned", "completed") else 1


def _p321_ids(args: argparse.Namespace) -> list[str]:
    values = list(getattr(args, "entry", []) or [])
    from_file = getattr(args, "from_file", None)
    if from_file:
        text = Path(from_file).read_text(encoding="utf-8-sig")
        if len(text.encode("utf-8")) > 1024 * 1024:
            raise ValueError("清单文件超过 1 MiB")
        values.extend(line.strip() for line in text.splitlines() if line.strip())
    return values


def _cmd_p321_restore(args: argparse.Namespace) -> int:
    service = _p321_service(args)
    try:
        entry_ids = _p321_ids(args)
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    result = service.p321_restore(entry_ids, apply=args.apply)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _render_p321_result(result)
    return 0 if result.get("status") in ("planned", "completed") else 1


def _cmd_p321_release(args: argparse.Namespace) -> int:
    service = _p321_service(args)
    try:
        entry_ids = _p321_ids(args)
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    result = service.p321_release(entry_ids, confirm=args.confirm, apply=args.apply)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _render_p321_result(result)
    return 0 if result.get("status") in ("planned", "completed") else 1


def _cmd_p321_list(args: argparse.Namespace) -> int:
    service = _p321_service(args)
    try:
        data = service.p321_entries(status=args.status, limit=args.limit)
    except Exception as exc:  # noqa: BLE001
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(
            f"P3.2.1 黄色隔离区：root={data.get('root', '')} "
            f"total={data.get('total', 0)} shown={len(data.get('entries') or [])}"
        )
        for item in data.get("entries") or []:
            print(
                f"- {item.get('entry_id')} {item.get('status')} "
                f"{format_bytes(int(item.get('size', 0)))} "
                f"can_restore={item.get('can_restore')} can_purge={item.get('can_purge')} "
                f"{item.get('original_path', '')}"
            )
    return 0


def _cmd_p321_status(args: argparse.Namespace) -> int:
    service = _p321_service(args)
    data = service.p321_status()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        policy = data.get("policy") or {}
        print(
            f"P3.2.1 状态：enabled={policy.get('enabled')} "
            f"code={policy.get('code', '')} entries={policy.get('entries', 0)}"
        )
        print(f"  {policy.get('message', '')}")
        print(f"  scan_id={data.get('current_scan_id', '')} busy={data.get('busy')}")
        summary = data.get("summary") or {}
        counts = summary.get("counts") or {}
        print(
            f"  隔离：quarantined={counts.get('quarantined', summary.get('quarantined', 0))} "
            f"bytes_on_disk={summary.get('bytes_on_disk', 0)} "
            f"bytes_released={summary.get('bytes_released', 0)}"
        )
    return 0


def _cmd_check_update(args: argparse.Namespace) -> int:
    from .updater import check_update

    result = check_update(args.source, channel=args.channel)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result.get("message", ""))
        manifest = result.get("manifest") or {}
        if manifest:
            print(f"  最新版本：{manifest.get('latest_version', '')}（通道：{manifest.get('channel', '')}）")
            if manifest.get("download_url"):
                print(f"  下载地址：{manifest['download_url']}")
            if manifest.get("package_sha256"):
                print(f"  SHA-256：{manifest['package_sha256']}")
            if manifest.get("notes"):
                print(f"  更新说明：{manifest['notes']}")
    return 0 if result.get("ok") else 1


def _cmd_verify_install(args: argparse.Namespace) -> int:
    from .updater import verify_installation_integrity

    result = verify_installation_integrity(args.install_dir)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(result.get("summary", ""))
        print(f"  目录：{result.get('install_dir', '')}")
        print(
            f"  SHA256SUMS：{'有' if result.get('sums_present') else '无'}"
            f"（已校验 {result.get('checked_files', 0)} 个，不一致 {result.get('mismatch_count', 0)} 个）"
        )
        print(
            f"  数字签名：{result.get('signature_status', 'Unknown')}"
            + (f"（{result['signer']}）" if result.get("signer") else "")
        )
    return 0 if result.get("integrity_ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cleantool",
        description="C 盘清理助手 P2：放心区只读扫描 + 计划 + 同盘隔离 + 显式回档/永久释放。",
    )
    parser.add_argument("--version", action="version", version=f"cleantool {TOOL_VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    scan_parser = sub.add_parser("scan", help="只读扫描白名单缓存目录")
    scan_parser.add_argument("--include-yellow", action="store_true", help="同时只读扫描谨慎区（默认关闭）")
    scan_parser.add_argument("--max-seconds", type=float, default=180.0, help="本次扫描时间上限（秒）")
    scan_parser.add_argument("--max-files", type=int, default=200000, help="文件数上限（P0 每类 / P1 全局）")
    scan_parser.add_argument("--samples", type=int, default=200, help="每个类别保留的样本数（P0）")
    scan_parser.add_argument("--top", type=int, default=12, help="文本报告展示的最大文件数")
    scan_parser.add_argument("--json", action="store_true", help="输出 JSON 而不是文本报告")
    scan_parser.add_argument("--out", type=Path, help="把完整 JSON 写入文件")
    scan_parser.add_argument("--quiet", action="store_true", help="只输出一行摘要（与 --json 一起使用时只输出 JSON）")
    scan_parser.add_argument("--v2", action="store_true", help="使用 P1 只读逐文件索引扫描")
    scan_parser.add_argument("--index-dir", type=Path, help="P1 索引目录（默认 %%LOCALAPPDATA%%\\\\CleanTool\\\\index）")
    scan_parser.add_argument("--index-path", type=Path, help="P1 指定索引文件路径（测试/调试）")
    scan_parser.add_argument("--no-publish", action="store_true", help="P1 不发布索引，保留 staging 供检查")
    scan_parser.set_defaults(func=_cmd_scan)

    files_parser = sub.add_parser("files", help="分页读取 P1 索引中的文件记录")
    files_parser.add_argument("--index", required=True, type=Path, help="scan --v2 生成的 SQLite 索引")
    files_parser.add_argument("--tier", choices=["red", "yellow", "green", "unknown"])
    files_parser.add_argument("--status", choices=list(FILE_STATUSES))
    files_parser.add_argument("--rule", help="按 rule_id 过滤")
    files_parser.add_argument("--root", help="按 root_id 过滤")
    files_parser.add_argument("--offset", type=int, default=0)
    files_parser.add_argument("--limit", type=int, default=100, help="1..1000，默认 100")
    files_parser.add_argument("--order", choices=["size_desc", "size_asc", "path_asc"], default="size_desc")
    files_parser.add_argument("--include-dirs", action="store_true", help="包含目录行（默认只列文件）")
    files_parser.add_argument("--reason", action="store_true", help="显示 reason_code/reason_text")
    files_parser.add_argument("--json", action="store_true")
    files_parser.set_defaults(func=_cmd_files)

    occupancy_parser = sub.add_parser(
        "occupancy", help="全盘只读占用索引（只写目录聚合与 Top，不删除任何文件）"
    )
    occupancy_parser.add_argument("--root", default="C:\\", help="扫描根（默认 C:\\）")
    occupancy_parser.add_argument("--max-seconds", type=float, default=600.0)
    occupancy_parser.add_argument("--max-files", type=int, default=2000000)
    occupancy_parser.add_argument("--top-limit", type=int, default=1000, help="Top 堆上限 1..5000")
    occupancy_parser.add_argument("--index-dir", type=Path, help="索引目录（默认 %%LOCALAPPDATA%%\\CleanTool\\index）")
    occupancy_parser.add_argument("--index-path", type=Path, help="指定占用索引文件路径（测试/调试）")
    occupancy_parser.add_argument("--no-publish", action="store_true", help="不发布索引，保留 staging 供检查")
    occupancy_parser.add_argument("--scan-id", help="显式 scan_id（测试/调试）")
    occupancy_parser.add_argument("--top", type=int, default=20, help="文本模式展示的 Top 文件数")
    occupancy_parser.add_argument("--json", action="store_true")
    occupancy_parser.add_argument("--out", type=Path, help="把完整 JSON 写入文件")
    occupancy_parser.add_argument("--quiet", action="store_true", help="只输出一行摘要")
    occupancy_parser.set_defaults(func=_cmd_occupancy)

    tree_parser = sub.add_parser("tree", help="读取全盘占用索引的单层目录聚合")
    tree_parser.add_argument("--index", required=True, type=Path, help="occupancy 生成的 SQLite 索引")
    tree_parser.add_argument("--parent", default="", help="父目录路径；空表示根行")
    tree_parser.add_argument("--limit", type=int, default=500, help="1..1000，默认 500")
    tree_parser.add_argument("--json", action="store_true")
    tree_parser.set_defaults(func=_cmd_tree)

    prune_parser = sub.add_parser(
        "index-prune", help="只清理工具自有索引文件（固定保留最近 N 份）"
    )
    prune_parser.add_argument("--dir", type=Path, help="索引目录（默认 %%LOCALAPPDATA%%\\CleanTool\\index）")
    prune_parser.add_argument("--keep", type=int, default=3, help="每类索引保留份数，默认 3")
    prune_parser.add_argument("--dry-run", action="store_true", help="只列出将删除的文件，不实际删除")
    prune_parser.add_argument("--json", action="store_true")
    prune_parser.set_defaults(func=_cmd_index_prune)

    quarantine_parser = sub.add_parser(
        "quarantine", help="把显式指定的绿色文件移动到同盘隔离区（默认只演练）"
    )
    quarantine_parser.add_argument("--path", required=True, help="要隔离的单个文件路径")
    quarantine_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    quarantine_parser.add_argument("--retention-days", type=int, default=None, help="保留天数；不写则用设置里的值（初始 3）")
    quarantine_parser.add_argument("--apply", action="store_true", help="执行同盘移动；不加只输出计划")
    quarantine_parser.add_argument("--json", action="store_true")
    quarantine_parser.set_defaults(func=_cmd_quarantine)

    qlist_parser = sub.add_parser("quarantine-list", help="列出隔离清单（不移动、不删除）")
    qlist_parser.add_argument(
        "--status",
        choices=["pending", "quarantined", "aborted", "purged", "restored", "failed", "needs_review"],
    )
    qlist_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    qlist_parser.add_argument("--retention-days", type=int, default=None, help="保留天数；不写则用设置里的值（初始 3）")
    qlist_parser.add_argument("--json", action="store_true")
    qlist_parser.set_defaults(func=_cmd_quarantine_list)

    qrestore_parser = sub.add_parser("quarantine-restore", help="把隔离文件恢复到原路径（默认只演练）")
    qrestore_parser.add_argument("--entry", required=True, help="隔离条目 entry_id")
    qrestore_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    qrestore_parser.add_argument("--retention-days", type=int, default=None, help="保留天数；不写则用设置里的值（初始 3）")
    qrestore_parser.add_argument("--apply", action="store_true", help="执行同盘恢复；不加只输出计划")
    qrestore_parser.add_argument("--json", action="store_true")
    qrestore_parser.set_defaults(func=_cmd_quarantine_restore)

    qreconcile_parser = sub.add_parser("quarantine-reconcile", help="对账隔离清单与磁盘文件（不删除）")
    qreconcile_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    qreconcile_parser.add_argument("--retention-days", type=int, default=None, help="保留天数；不写则用设置里的值（初始 3）")
    qreconcile_parser.add_argument("--json", action="store_true")
    qreconcile_parser.set_defaults(func=_cmd_quarantine_reconcile)

    qpurge_parser = sub.add_parser(
        "quarantine-purge", help="显式永久释放一个 quarantined 条目（默认只演练）"
    )
    qpurge_parser.add_argument("--entry", required=True, help="隔离条目 entry_id（不接受路径）")
    qpurge_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    qpurge_parser.add_argument("--retention-days", type=int, default=None, help="保留天数；不写则用设置里的值（初始 3）")
    qpurge_parser.add_argument("--apply", action="store_true", help="执行永久删除；不加只输出清单")
    qpurge_parser.add_argument("--json", action="store_true")
    qpurge_parser.set_defaults(func=_cmd_quarantine_purge)

    qsettings_parser = sub.add_parser(
        "quarantine-settings", help="查看或修改隔离保留天数与暂存上限"
    )
    qsettings_parser.add_argument(
        "--retention-days", type=int, default=None, help="保留天数 0–7（最长 7 天）；不写则保持当前值"
    )
    qsettings_parser.add_argument(
        "--quota-gb", type=float, default=None, help="暂存上限（GB），0 表示不限制；不写则保持当前值"
    )
    qsettings_parser.add_argument(
        "--encrypt",
        choices=("on", "off"),
        default=None,
        help="隔离副本是否用 EFS 加密（默认关）；不写则保持当前值",
    )
    qsettings_parser.add_argument(
        "--settings-path", help="设置文件路径（默认 %%LOCALAPPDATA%%\\CleanTool\\settings.json）"
    )
    qsettings_parser.add_argument("--json", action="store_true")
    qsettings_parser.set_defaults(func=_cmd_quarantine_settings)

    qbatch_parser = sub.add_parser(
        "quarantine-batch", help="批量隔离显式路径列表（默认只演练，单条失败不影响其他）"
    )
    qbatch_parser.add_argument("--path", action="append", default=[], help="要隔离的文件路径，可重复")
    qbatch_parser.add_argument("--from-file", type=Path, help="UTF-8 清单文件，一行一个路径")
    qbatch_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    qbatch_parser.add_argument("--retention-days", type=int, default=None, help="保留天数；不写则用设置里的值（初始 3）")
    qbatch_parser.add_argument("--apply", action="store_true", help="执行批量同盘移动；不加只输出计划")
    qbatch_parser.add_argument("--json", action="store_true")
    qbatch_parser.set_defaults(func=_cmd_quarantine_batch)

    qrestore_batch_parser = sub.add_parser(
        "quarantine-restore-batch", help="批量恢复显式 entry_id 列表（默认只演练）"
    )
    qrestore_batch_parser.add_argument("--entry", action="append", default=[], help="隔离条目 entry_id，可重复")
    qrestore_batch_parser.add_argument("--from-file", type=Path, help="UTF-8 清单文件，一行一个 entry_id")
    qrestore_batch_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    qrestore_batch_parser.add_argument("--retention-days", type=int, default=None, help="保留天数；不写则用设置里的值（初始 3）")
    qrestore_batch_parser.add_argument("--apply", action="store_true", help="执行批量同盘恢复；不加只输出计划")
    qrestore_batch_parser.add_argument("--json", action="store_true")
    qrestore_batch_parser.set_defaults(func=_cmd_quarantine_restore_batch)

    qpurge_batch_parser = sub.add_parser(
        "quarantine-purge-batch", help="批量永久释放显式 entry_id 列表（默认只演练）"
    )
    qpurge_batch_parser.add_argument("--entry", action="append", default=[], help="隔离条目 entry_id（不接受路径），可重复")
    qpurge_batch_parser.add_argument("--from-file", type=Path, help="UTF-8 清单文件，一行一个 entry_id")
    qpurge_batch_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    qpurge_batch_parser.add_argument("--retention-days", type=int, default=None, help="保留天数；不写则用设置里的值（初始 3）")
    qpurge_batch_parser.add_argument("--apply", action="store_true", help="执行批量永久删除；不加只输出清单")
    qpurge_batch_parser.add_argument("--json", action="store_true")
    qpurge_batch_parser.set_defaults(func=_cmd_quarantine_purge_batch)

    qabort_parser = sub.add_parser("quarantine-abort", help="确认一次 aborted 移动确实未发生")
    qabort_parser.add_argument("--entry", required=True, help="隔离条目 entry_id")
    qabort_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    qabort_parser.add_argument("--retention-days", type=int, default=None, help="保留天数；不写则用设置里的值（初始 3）")
    qabort_parser.add_argument("--apply", action="store_true", help="写入确认时间；不加只演练")
    qabort_parser.add_argument("--json", action="store_true")
    qabort_parser.set_defaults(func=_cmd_quarantine_abort)

    p2scan_parser = sub.add_parser(
        "p2-scan", help="P2 放心区只读扫描（仅 82 条发行白名单根，不移动任何文件）"
    )
    p2scan_parser.add_argument("--index-dir", type=Path, help="索引目录（默认 %%LOCALAPPDATA%%\\CleanTool\\index）")
    p2scan_parser.add_argument("--allowlist", type=Path, help="P2 可清理集 JSON（默认 release/p2_allowlist.json）")
    p2scan_parser.add_argument("--max-seconds", type=float, default=180.0)
    p2scan_parser.add_argument("--max-files", type=int, default=500000)
    p2scan_parser.add_argument("--no-publish", action="store_true", help="不发布索引，保留 staging 供检查")
    p2scan_parser.add_argument("--json", action="store_true")
    p2scan_parser.add_argument("--out", type=Path, help="把完整 JSON 写入文件")
    p2scan_parser.add_argument("--quiet", action="store_true", help="只输出一行摘要")
    p2scan_parser.set_defaults(func=_cmd_p2_scan)

    p2cand_parser = sub.add_parser("p2-candidates", help="分页列出 P2 扫描的候选文件（只读）")
    p2cand_parser.add_argument("--scan-id", required=True)
    p2cand_parser.add_argument("--index-dir", type=Path)
    p2cand_parser.add_argument("--allowlist", type=Path)
    p2cand_parser.add_argument("--root", help="隔离区根（仅用于环境初始化）")
    p2cand_parser.add_argument("--retention-days", type=int, default=None)
    p2cand_parser.add_argument("--rule", help="按 rule_id 过滤")
    p2cand_parser.add_argument("--offset", type=int, default=0)
    p2cand_parser.add_argument("--limit", type=int, default=100, help="1..1000，默认 100")
    p2cand_parser.add_argument("--order", choices=["size_desc", "size_asc", "path_asc"], default="size_desc")
    p2cand_parser.add_argument("--json", action="store_true")
    p2cand_parser.set_defaults(func=_cmd_p2_candidates)

    p2plan_parser = sub.add_parser("p2-plan", help="对 P2 候选生成清理计划（默认只预览，不移动）")
    p2plan_parser.add_argument("--scan-id", required=True)
    p2plan_parser.add_argument("--record-id", action="append", default=[], help="候选 record_id，可重复")
    p2plan_parser.add_argument("--from-file", type=Path, help="UTF-8 清单文件，一行一个 record_id")
    p2plan_parser.add_argument("--apps-closed", action="store_true", help="确认 B 类应用已关闭")
    p2plan_parser.add_argument("--index-dir", type=Path)
    p2plan_parser.add_argument("--allowlist", type=Path)
    p2plan_parser.add_argument("--root", help="隔离区根（仅用于环境初始化）")
    p2plan_parser.add_argument("--retention-days", type=int, default=None)
    p2plan_parser.add_argument("--json", action="store_true")
    p2plan_parser.set_defaults(func=_cmd_p2_plan)

    p2clean_parser = sub.add_parser("p2-clean", help="P2 计划 + 分批移入同盘隔离区（默认只演练）")
    p2clean_parser.add_argument("--scan-id", required=True)
    p2clean_parser.add_argument("--record-id", action="append", default=[], help="候选 record_id，可重复")
    p2clean_parser.add_argument("--from-file", type=Path, help="UTF-8 清单文件，一行一个 record_id")
    p2clean_parser.add_argument("--apps-closed", action="store_true", help="确认 B 类应用已关闭")
    p2clean_parser.add_argument("--index-dir", type=Path)
    p2clean_parser.add_argument("--allowlist", type=Path)
    p2clean_parser.add_argument("--root", help="隔离区根（默认 %%LOCALAPPDATA%%\\CleanTool\\quarantine）")
    p2clean_parser.add_argument("--retention-days", type=int, default=None)
    p2clean_parser.add_argument("--apply", action="store_true", help="执行分批同盘隔离；不加只演练")
    p2clean_parser.add_argument("--json", action="store_true")
    p2clean_parser.set_defaults(func=_cmd_p2_clean)

    p2restore_parser = sub.add_parser("p2-restore", help="恢复 P2 隔离条目（默认只演练）")
    p2restore_parser.add_argument("--entry", action="append", default=[], help="隔离条目 entry_id，可重复")
    p2restore_parser.add_argument("--from-file", type=Path, help="UTF-8 清单文件，一行一个 entry_id")
    p2restore_parser.add_argument("--index-dir", type=Path)
    p2restore_parser.add_argument("--allowlist", type=Path)
    p2restore_parser.add_argument("--root", help="隔离区根")
    p2restore_parser.add_argument("--retention-days", type=int, default=None)
    p2restore_parser.add_argument("--apply", action="store_true", help="执行恢复；不加只演练")
    p2restore_parser.add_argument("--json", action="store_true")
    p2restore_parser.set_defaults(func=_cmd_p2_restore)

    p2due_parser = sub.add_parser("p2-due", help="列出保障期届满、可显式释放的条目（不删除）")
    p2due_parser.add_argument("--index-dir", type=Path)
    p2due_parser.add_argument("--allowlist", type=Path)
    p2due_parser.add_argument("--root", help="隔离区根")
    p2due_parser.add_argument("--retention-days", type=int, default=None)
    p2due_parser.add_argument("--json", action="store_true")
    p2due_parser.set_defaults(func=_cmd_p2_due)

    p2release_parser = sub.add_parser("p2-release", help="显式永久释放已满保障期的条目（默认只演练）")
    p2release_parser.add_argument("--entry", action="append", default=[], help="隔离条目 entry_id，可重复")
    p2release_parser.add_argument("--from-file", type=Path, help="UTF-8 清单文件，一行一个 entry_id")
    p2release_parser.add_argument("--confirm", required=True, help="必须精确输入：释放")
    p2release_parser.add_argument("--index-dir", type=Path)
    p2release_parser.add_argument("--allowlist", type=Path)
    p2release_parser.add_argument("--root", help="隔离区根")
    p2release_parser.add_argument("--retention-days", type=int, default=None)
    p2release_parser.add_argument("--apply", action="store_true", help="执行永久删除；不加只列清单")
    p2release_parser.add_argument("--json", action="store_true")
    p2release_parser.set_defaults(func=_cmd_p2_release)

    p3status_parser = sub.add_parser("p3-status", help="读取 P3 官方维护状态（不启动 DISM）")
    p3status_parser.add_argument("--state-dir", type=Path, help="P3 状态目录（测试/调试）")
    p3status_parser.add_argument("--json", action="store_true")
    p3status_parser.set_defaults(func=_cmd_p3_status)

    p322status_parser = sub.add_parser(
        "p322-status", help="P3.2.2 npm 官方缓存命令状态（不执行命令）"
    )
    p322status_parser.add_argument("--node-exe", help="测试/诊断：显式 node.exe 路径")
    p322status_parser.add_argument("--npm-cli", help="测试/诊断：显式 npm-cli.js 路径")
    p322status_parser.add_argument("--state-dir", type=Path, help="P3.2.2 审计日志目录")
    p322status_parser.add_argument("--json", action="store_true")
    p322status_parser.set_defaults(func=_cmd_p322_status)

    p322clean_parser = sub.add_parser(
        "p322-clean", help="调用 npm 官方 cache clean --force（默认只预览）"
    )
    p322clean_parser.add_argument(
        "--operation", default=P322_OPERATION_ID, choices=[P322_OPERATION_ID],
        help="只接受固定操作 ID",
    )
    p322clean_parser.add_argument("--confirm", help="执行时必须精确输入 NPM_CACHE_CLEAN")
    p322clean_parser.add_argument("--apply", action="store_true", help="执行 npm 命令；不加只预览")
    p322clean_parser.add_argument("--node-exe", help="测试/诊断：显式 node.exe 路径")
    p322clean_parser.add_argument("--npm-cli", help="测试/诊断：显式 npm-cli.js 路径")
    p322clean_parser.add_argument("--state-dir", type=Path, help="P3.2.2 审计日志目录")
    p322clean_parser.add_argument("--json", action="store_true")
    p322clean_parser.set_defaults(func=_cmd_p322_clean)

    p322pipstatus_parser = sub.add_parser(
        "p322-pip-status", help="P3.2.2 pip 官方缓存命令状态（只探测，不执行 purge）"
    )
    p322pipstatus_parser.add_argument("--python", help="测试/诊断：显式 py.exe 或 python.exe 路径")
    p322pipstatus_parser.add_argument("--state-dir", type=Path, help="P3.2.2 pip 审计日志目录")
    p322pipstatus_parser.add_argument("--json", action="store_true")
    p322pipstatus_parser.set_defaults(func=_cmd_p322_pip_status)

    p322pipclean_parser = sub.add_parser(
        "p322-pip-clean", help="调用 pip 官方 cache purge（默认只预览）"
    )
    p322pipclean_parser.add_argument(
        "--operation", default=PIP_OPERATION_ID, choices=[PIP_OPERATION_ID],
        help="只接受固定操作 ID",
    )
    p322pipclean_parser.add_argument("--confirm", help="执行时必须精确输入 PIP_CACHE_PURGE")
    p322pipclean_parser.add_argument("--apply", action="store_true", help="执行 pip 命令；不加只预览")
    p322pipclean_parser.add_argument("--python", help="测试/诊断：显式 py.exe 或 python.exe 路径")
    p322pipclean_parser.add_argument("--state-dir", type=Path, help="P3.2.2 pip 审计日志目录")
    p322pipclean_parser.add_argument("--json", action="store_true")
    p322pipclean_parser.set_defaults(func=_cmd_p322_pip_clean)


    p3preview_parser = sub.add_parser("p3-preview", help="预览 P3 固定 DISM 操作与环境条件（不执行）")
    p3preview_parser.add_argument("--state-dir", type=Path, help="P3 状态目录（测试/调试）")
    p3preview_parser.add_argument("--json", action="store_true")
    p3preview_parser.set_defaults(func=_cmd_p3_preview)

    p3dism_parser = sub.add_parser(
        "p3-dism", help="通过 UAC 运行固定 DISM StartComponentCleanup（默认只预览）"
    )
    p3dism_parser.add_argument(
        "--operation", default=P3_OPERATION_ID, choices=[P3_OPERATION_ID],
        help="只接受固定操作 ID",
    )
    p3dism_parser.add_argument("--confirm", help="执行时必须精确输入操作 ID")
    p3dism_parser.add_argument("--apply", action="store_true", help="请求 UAC 并运行；不加只预览")
    p3dism_parser.add_argument("--wait", action="store_true", help="等待 DISM 结束（默认只启动）")
    p3dism_parser.add_argument("--timeout", type=float, default=3600.0, help="--wait 的等待上限（秒）")
    p3dism_parser.add_argument("--state-dir", type=Path, help="P3 状态目录（测试/调试）")
    p3dism_parser.add_argument("--json", action="store_true")
    p3dism_parser.set_defaults(func=_cmd_p3_dism)

    p323status_parser = sub.add_parser(
        "p323-status", help="读取 P3.2.3 DO 缓存清理状态（不执行 cmdlet）"
    )
    p323status_parser.add_argument("--state-dir", type=Path, help="P3.2.3 状态目录（测试/调试）")
    p323status_parser.add_argument("--json", action="store_true")
    p323status_parser.set_defaults(func=_cmd_p323_status)

    p323preview_parser = sub.add_parser(
        "p323-preview", help="预览 P3.2.3 固定 DO 清理与环境条件（不执行）"
    )
    p323preview_parser.add_argument("--state-dir", type=Path, help="P3.2.3 状态目录（测试/调试）")
    p323preview_parser.add_argument("--json", action="store_true")
    p323preview_parser.set_defaults(func=_cmd_p323_preview)

    p323clean_parser = sub.add_parser(
        "p323-clean", help="通过 UAC 运行固定 Delete-DeliveryOptimizationCache（默认只预览）"
    )
    p323clean_parser.add_argument(
        "--operation", default=P323_OPERATION_ID, choices=[P323_OPERATION_ID],
        help="只接受固定操作 ID",
    )
    p323clean_parser.add_argument("--confirm", help="执行时必须精确输入 DELIVERY_OPTIMIZATION_CACHE")
    p323clean_parser.add_argument("--apply", action="store_true", help="请求 UAC 并运行；不加只预览")
    p323clean_parser.add_argument("--wait", action="store_true", help="等待命令结束（默认只启动）")
    p323clean_parser.add_argument("--timeout", type=float, default=1800.0, help="--wait 的等待上限（秒）")
    p323clean_parser.add_argument("--state-dir", type=Path, help="P3.2.3 状态目录（测试/调试）")
    p323clean_parser.add_argument("--json", action="store_true")
    p323clean_parser.set_defaults(func=_cmd_p323_clean)

    rpinspect_parser = sub.add_parser("rulepack-inspect", help="检查离线规则包（只读）")
    rpinspect_parser.add_argument("path", help="规则包 JSON 路径")
    rpinspect_parser.add_argument("--json", action="store_true")
    rpinspect_parser.set_defaults(func=_cmd_rulepack_inspect)

    rpapply_parser = sub.add_parser("rulepack-apply", help="应用离线规则包（只改解释文字）")
    rpapply_parser.add_argument("path", help="规则包 JSON 路径")
    rpapply_parser.add_argument("--overlay-path", help="覆盖文件路径（测试/调试）")
    rpapply_parser.add_argument("--json", action="store_true")
    rpapply_parser.set_defaults(func=_cmd_rulepack_apply)

    rpclear_parser = sub.add_parser("rulepack-clear", help="清除离线规则包覆盖")
    rpclear_parser.add_argument("--overlay-path", help="覆盖文件路径（测试/调试）")
    rpclear_parser.add_argument("--json", action="store_true")
    rpclear_parser.set_defaults(func=_cmd_rulepack_clear)

    rpstatus_parser = sub.add_parser("rulepack-status", help="查看离线规则包覆盖状态")
    rpstatus_parser.add_argument("--overlay-path", help="覆盖文件路径（测试/调试）")
    rpstatus_parser.add_argument("--json", action="store_true")
    rpstatus_parser.set_defaults(func=_cmd_rulepack_status)

    rollout_parser = sub.add_parser("rollout-check", help="P5 离线灰度发布配置校验与分桶评估（不联网）")
    rollout_parser.add_argument("--manifest", required=True, help="离线灰度清单 JSON 路径")
    rollout_parser.add_argument("--channel", choices=["canary", "beta", "stable"], default="stable")
    rollout_parser.add_argument("--seed", help="可选分桶种子（测试/复现用）")
    rollout_parser.add_argument("--data-dir", help="本地状态目录（测试用）")
    rollout_parser.add_argument("--json", action="store_true")
    rollout_parser.set_defaults(func=_cmd_rollout_check)

    p4wm_parser = sub.add_parser("p4-watermark", help="P4 容量水位只读报告（不清理、不提权）")
    p4wm_parser.add_argument("--state-dir", type=Path, help="P4 状态目录（测试/调试）")
    p4wm_parser.add_argument("--settings-path", help="设置文件路径（测试/调试）")
    p4wm_parser.add_argument("--json", action="store_true")
    p4wm_parser.set_defaults(func=_cmd_p4_watermark)

    p4snap_parser = sub.add_parser("p4-snapshot", help="追加一条容量快照（只记录读数）")
    p4snap_parser.add_argument("--label", default="", help="可选标签")
    p4snap_parser.add_argument("--state-dir", type=Path, help="P4 状态目录（测试/调试）")
    p4snap_parser.add_argument("--settings-path", help="设置文件路径（测试/调试）")
    p4snap_parser.add_argument("--json", action="store_true")
    p4snap_parser.set_defaults(func=_cmd_p4_snapshot)

    p4list_parser = sub.add_parser("p4-snapshots", help="列出最近的容量快照")
    p4list_parser.add_argument("--limit", type=int, default=20)
    p4list_parser.add_argument("--state-dir", type=Path, help="P4 状态目录（测试/调试）")
    p4list_parser.add_argument("--settings-path", help="设置文件路径（测试/调试）")
    p4list_parser.add_argument("--json", action="store_true")
    p4list_parser.set_defaults(func=_cmd_p4_snapshots)

    p4ub_parser = sub.add_parser("p4-uninstall-begin", help="记录卸载前容量基线（不卸载任何东西）")
    p4ub_parser.add_argument("--app", required=True, help="要卸载的软件名称")
    p4ub_parser.add_argument("--state-dir", type=Path, help="P4 状态目录（测试/调试）")
    p4ub_parser.add_argument("--settings-path", help="设置文件路径（测试/调试）")
    p4ub_parser.add_argument("--json", action="store_true")
    p4ub_parser.set_defaults(func=_cmd_p4_uninstall_begin)

    p4ue_parser = sub.add_parser("p4-uninstall-end", help="与最近一次卸载基线对比可用空间")
    p4ue_parser.add_argument("--state-dir", type=Path, help="P4 状态目录（测试/调试）")
    p4ue_parser.add_argument("--settings-path", help="设置文件路径（测试/调试）")
    p4ue_parser.add_argument("--report-out", type=Path, help="写完整报告的路径（.md 或 .json）")
    p4ue_parser.add_argument("--json", action="store_true")
    p4ue_parser.set_defaults(func=_cmd_p4_uninstall_end)

    p4mode_parser = sub.add_parser("p4-mode", help="查看/修改卸载跟踪模式（baseline/compare/report）")
    p4mode_parser.add_argument("--set", choices=["baseline", "compare", "report"])
    p4mode_parser.add_argument("--settings-path", help="设置文件路径（测试/调试）")
    p4mode_parser.add_argument("--json", action="store_true")
    p4mode_parser.set_defaults(func=_cmd_p4_uninstall_mode)

    p324status_parser = sub.add_parser("p324-status", help="P3.4 scoop/yarn/pnpm 缓存状态（只探测）")
    p324status_parser.add_argument("--manager", choices=["scoop", "yarn", "pnpm"])
    p324status_parser.add_argument("--state-dir", type=Path, help="P3.4 审计日志目录")
    p324status_parser.add_argument("--json", action="store_true")
    p324status_parser.set_defaults(func=_cmd_p324_status)

    p324clean_parser = sub.add_parser("p324-clean", help="调用 scoop/yarn/pnpm 官方缓存命令（默认只预览）")
    p324clean_parser.add_argument("--manager", required=True, choices=["scoop", "yarn", "pnpm"])
    p324clean_parser.add_argument("--apply", action="store_true")
    p324clean_parser.add_argument("--confirm", help="执行时必须精确输入对应 token")
    p324clean_parser.add_argument("--state-dir", type=Path, help="P3.4 审计日志目录")
    p324clean_parser.add_argument("--json", action="store_true")
    p324clean_parser.set_defaults(func=_cmd_p324_clean)

    p324map_parser = sub.add_parser("p324-map", help="P3.4 剩余黄色规则只读路线页")
    p324map_parser.add_argument("--json", action="store_true")
    p324map_parser.set_defaults(func=_cmd_p324_map)

    report_parser = sub.add_parser(
        "report", help="导出完整报告（只读汇总；--out 才写文件）"
    )
    report_parser.add_argument("--out", help="写入路径，.md 或 .json")
    report_parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    report_parser.set_defaults(func=_cmd_report)

    p32scan_parser = sub.add_parser(
        "p32-scan", help="P3.2.0 谨慎区只读地图（不移动、不删除、不执行命令）"
    )
    p32scan_parser.add_argument("--max-seconds", type=float, default=120.0)
    p32scan_parser.add_argument("--max-files", type=int, default=200000)
    p32scan_parser.add_argument("--limit", type=int, default=100, help="文本模式每页显示条数")
    p32scan_parser.add_argument("--out", type=Path, help="导出报告；默认脱敏，--include-paths 才保留完整路径")
    p32scan_parser.add_argument("--include-paths", action="store_true", help="导出时保留完整路径")
    p32scan_parser.add_argument("--json", action="store_true")
    p32scan_parser.set_defaults(func=_cmd_p32_scan)

    p32list_parser = sub.add_parser("p32-list", help="读取已导出的谨慎区地图（不扫描、不写文件）")
    p32list_parser.add_argument("--in", dest="input", type=Path, help="p32-scan --out 导出的 JSON 报告")
    p32list_parser.add_argument(
        "--route", choices=["app_cache", "official_system", "package_manager", "observe"]
    )
    p32list_parser.add_argument("--limit", type=int, default=500)
    p32list_parser.add_argument("--json", action="store_true")
    p32list_parser.set_defaults(func=_cmd_p32_list)

    p321scan_parser = sub.add_parser(
        "p321-scan", help="P3.2.1 黄色应用缓存只读扫描（6 条 allowlist，不移动）"
    )
    p321scan_parser.add_argument("--index-dir", type=Path)
    p321scan_parser.add_argument("--allowlist", type=Path, help="默认 release/p3_yellow_allowlist.json")
    p321scan_parser.add_argument("--yellow-root", type=Path, help="黄色隔离区根（测试/调试）")
    p321scan_parser.add_argument("--retention-days", type=int, default=None)
    p321scan_parser.add_argument("--max-seconds", type=float, default=120.0)
    p321scan_parser.add_argument("--max-files", type=int, default=200000)
    p321scan_parser.add_argument("--out", type=Path, help="导出报告；默认脱敏")
    p321scan_parser.add_argument("--include-paths", action="store_true")
    p321scan_parser.add_argument("--json", action="store_true")
    p321scan_parser.set_defaults(func=_cmd_p321_scan)

    p321cand_parser = sub.add_parser("p321-candidates", help="分页列出黄色缓存候选（只读）")
    p321cand_parser.add_argument("--scan-id", required=True)
    p321cand_parser.add_argument("--index-dir", type=Path)
    p321cand_parser.add_argument("--allowlist", type=Path)
    p321cand_parser.add_argument("--yellow-root", type=Path)
    p321cand_parser.add_argument("--retention-days", type=int, default=None)
    p321cand_parser.add_argument("--rule", help="按 rule_id 过滤")
    p321cand_parser.add_argument("--offset", type=int, default=0)
    p321cand_parser.add_argument("--limit", type=int, default=100)
    p321cand_parser.add_argument(
        "--order", choices=["size_desc", "size_asc", "path_asc"], default="size_desc"
    )
    p321cand_parser.add_argument("--json", action="store_true")
    p321cand_parser.set_defaults(func=_cmd_p321_candidates)

    p321plan_parser = sub.add_parser("p321-plan", help="生成黄色缓存清理计划（默认只预览）")
    p321plan_parser.add_argument("--scan-id", required=True)
    p321plan_parser.add_argument("--record-id", action="append", default=[], help="候选 record_id，可重复")
    p321plan_parser.add_argument("--from-file", type=Path, help="UTF-8 清单文件，一行一个 record_id")
    p321plan_parser.add_argument("--index-dir", type=Path)
    p321plan_parser.add_argument("--allowlist", type=Path)
    p321plan_parser.add_argument("--yellow-root", type=Path)
    p321plan_parser.add_argument("--retention-days", type=int, default=None)
    p321plan_parser.add_argument("--json", action="store_true")
    p321plan_parser.set_defaults(func=_cmd_p321_plan)

    p321clean_parser = sub.add_parser("p321-clean", help="执行黄色计划（默认只演练）")
    p321clean_parser.add_argument("--plan", "--plan-id", dest="plan")
    p321clean_parser.add_argument("--scan-id", help="没有 --plan 时：在同一进程内先按此扫描生成计划")
    p321clean_parser.add_argument("--record-id", action="append", default=[], help="候选 record_id，可重复")
    p321clean_parser.add_argument("--from-file", type=Path, help="UTF-8 清单文件，一行一个 record_id")
    p321clean_parser.add_argument("--index-dir", type=Path)
    p321clean_parser.add_argument("--allowlist", type=Path)
    p321clean_parser.add_argument("--yellow-root", type=Path)
    p321clean_parser.add_argument("--retention-days", type=int, default=None)
    p321clean_parser.add_argument("--apply", action="store_true", help="执行隔离；不加只演练")
    p321clean_parser.add_argument("--json", action="store_true")
    p321clean_parser.set_defaults(func=_cmd_p321_clean)

    p321restore_parser = sub.add_parser("p321-restore", help="恢复黄色隔离条目（默认只演练）")
    p321restore_parser.add_argument("--entry", action="append", default=[], help="entry_id，可重复")
    p321restore_parser.add_argument("--from-file", type=Path)
    p321restore_parser.add_argument("--index-dir", type=Path)
    p321restore_parser.add_argument("--allowlist", type=Path)
    p321restore_parser.add_argument("--yellow-root", type=Path)
    p321restore_parser.add_argument("--retention-days", type=int, default=None)
    p321restore_parser.add_argument("--apply", action="store_true")
    p321restore_parser.add_argument("--json", action="store_true")
    p321restore_parser.set_defaults(func=_cmd_p321_restore)

    p321release_parser = sub.add_parser("p321-release", help="显式永久释放黄色隔离条目（默认只演练）")
    p321release_parser.add_argument("--entry", action="append", default=[], help="entry_id，可重复")
    p321release_parser.add_argument("--from-file", type=Path)
    p321release_parser.add_argument("--confirm", required=True, help="必须精确输入：释放")
    p321release_parser.add_argument("--index-dir", type=Path)
    p321release_parser.add_argument("--allowlist", type=Path)
    p321release_parser.add_argument("--yellow-root", type=Path)
    p321release_parser.add_argument("--retention-days", type=int, default=None)
    p321release_parser.add_argument("--apply", action="store_true")
    p321release_parser.add_argument("--json", action="store_true")
    p321release_parser.set_defaults(func=_cmd_p321_release)

    p321list_parser = sub.add_parser("p321-list", help="列出黄色隔离条目（只读，默认全部状态）")
    p321list_parser.add_argument("--status", choices=list(QUARANTINE_STATUSES))
    p321list_parser.add_argument("--limit", type=int, default=500)
    p321list_parser.add_argument("--index-dir", type=Path)
    p321list_parser.add_argument("--allowlist", type=Path)
    p321list_parser.add_argument("--yellow-root", type=Path)
    p321list_parser.add_argument("--retention-days", type=int, default=None)
    p321list_parser.add_argument("--json", action="store_true")
    p321list_parser.set_defaults(func=_cmd_p321_list)

    p321status_parser = sub.add_parser("p321-status", help="读取 P3.2.1 黄色策略与隔离摘要（只读）")
    p321status_parser.add_argument("--index-dir", type=Path)
    p321status_parser.add_argument("--allowlist", type=Path)
    p321status_parser.add_argument("--yellow-root", type=Path)
    p321status_parser.add_argument("--retention-days", type=int, default=None)
    p321status_parser.add_argument("--json", action="store_true")
    p321status_parser.set_defaults(func=_cmd_p321_status)

    diagnostics_parser = sub.add_parser(
        "diagnostics", help="生成脱敏诊断预览或导出（本地、只读、不上传）"
    )
    diagnostics_parser.add_argument("--out", type=Path, help="导出路径；省略时只打印预览")
    diagnostics_parser.add_argument(
        "--include-paths", action="store_true", help="包含完整路径（默认替换为 <path>）"
    )
    diagnostics_parser.add_argument("--log-lines", type=int, default=200, help="日志尾部行数 1..200")
    diagnostics_parser.add_argument("--json", action="store_true", help="导出时输出简短 JSON 结果")
    diagnostics_parser.set_defaults(func=_cmd_diagnostics)

    classify_parser = sub.add_parser("classify", help="检查任意路径的四区判定")
    classify_parser.add_argument("paths", nargs="+", help="要检查的路径")
    classify_parser.add_argument("--json", action="store_true")
    classify_parser.set_defaults(func=_cmd_classify)

    rules_parser = sub.add_parser("rules", help="列出规则库")
    rules_parser.add_argument("--tier", choices=["all", "red", "yellow", "green"], default="all")
    rules_parser.add_argument("--json", action="store_true")
    rules_parser.set_defaults(func=_cmd_rules)

    selfcheck_parser = sub.add_parser("selfcheck", help="校验规则库与关键路径")
    selfcheck_parser.set_defaults(func=_cmd_selfcheck)

    upd_parser = sub.add_parser(
        "check-update",
        help="手动检查版本更新（支持 https://.../latest.json 或本地清单文件，默认不自动联网）",
    )
    upd_parser.add_argument("--source", required=True, help="更新清单 https:// URL 或本地 JSON 路径")
    upd_parser.add_argument("--channel", choices=["stable", "beta", "canary"], default="stable")
    upd_parser.add_argument("--json", action="store_true")
    upd_parser.set_defaults(func=_cmd_check_update)

    ver_parser = sub.add_parser(
        "verify-install",
        help="校验安装目录的 SHA256SUMS.txt 完整性与数字签名状态（只读）",
    )
    ver_parser.add_argument("--dir", dest="install_dir", help="要校验的安装目录；默认当前运行目录")
    ver_parser.add_argument("--json", action="store_true")
    ver_parser.set_defaults(func=_cmd_verify_install)

    gui_parser = sub.add_parser("gui", help="启动图形界面")
    gui_parser.set_defaults(func=lambda _args: __import__("cleantool.gui", fromlist=["main"]).main())
    return parser


def _configure_stdio() -> None:
    # DSH/管道捕获按 UTF-8 解码；交互式 Windows 控制台保留本机编码。
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - never fail because of console quirks
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI should report, not traceback by default
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

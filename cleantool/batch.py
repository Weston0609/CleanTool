"""P1.5 显式批量操作：逐条预检、逐条执行、逐条结果。

设计边界：
- 不接受 --all、状态筛选、目录遍历或通配；只接受调用方给出的显式路径/entry_id。
- 不复制、不删除、不移动文件；隔离/恢复/释放全部委托给现有 QuarantineService 与
  PurgeService，删除原语仍然只存在于 cleantool/purge.py。
- 单条失败不影响其他条目；每条结果都保留底层 result，便于审计。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional

from .paths import normcase, try_normalize


BATCH_SCHEMA = "cleantool.batch.result.v1"
MAX_BATCH_ITEMS = 100
BATCH_KINDS = ("quarantine", "restore", "purge")

_PLANNED = {
    "quarantine": "planned",
    "restore": "restore_planned",
    "purge": "purge_planned",
}
_SUCCEEDED = {
    "quarantine": "quarantined",
    "restore": "restored",
    "purge": "purged",
}
_ITEM_SCHEMAS = {
    "quarantine": "cleantool.quarantine.result.v1",
    "restore": "cleantool.quarantine.result.v1",
    "purge": "cleantool.purge.result.v1",
}


class BatchService:
    """Run explicit lists through the single-item quarantine/purge services."""

    def __init__(self, quarantine, purge) -> None:
        self._quarantine = quarantine
        self._purge = purge

    @property
    def root(self) -> str:
        return str(getattr(self._quarantine, "root", "") or "")

    # ------------------------------------------------------------------
    # public entry points
    # ------------------------------------------------------------------
    def quarantine_paths(self, paths: Iterable[str], *, apply: bool = False) -> dict:
        return self._run(
            "quarantine",
            paths,
            apply=apply,
            call=lambda path: self._quarantine.quarantine_file(path, apply=apply),
        )

    def restore_entries(self, entry_ids: Iterable[str], *, apply: bool = False) -> dict:
        return self._run(
            "restore",
            entry_ids,
            apply=apply,
            call=lambda entry_id: self._quarantine.restore(entry_id, apply=apply),
        )

    def purge_entries(self, entry_ids: Iterable[str], *, apply: bool = False) -> dict:
        return self._run(
            "purge",
            entry_ids,
            apply=apply,
            call=lambda entry_id: self._purge.purge_entry(entry_id, apply=apply),
        )

    # ------------------------------------------------------------------
    # rejection / busy results
    # ------------------------------------------------------------------
    def busy_result(self, kind: str, inputs: Iterable[str]) -> dict:
        requested = self._input_count(inputs)
        return self._result(
            kind,
            apply=False,
            status="busy",
            code="SCAN_IN_PROGRESS",
            message="扫描进行中，批量操作已拒绝；没有执行任何条目。",
            requested=requested,
            summary=self._empty_summary(),
        )

    def error_result(self, kind: str, inputs: Iterable[str], exc: Exception) -> dict:
        requested = self._input_count(inputs)
        return self._result(
            kind,
            apply=False,
            status="error",
            code="BATCH_INTERNAL",
            message=f"{type(exc).__name__}: {exc}",
            requested=requested,
            summary=self._empty_summary(),
        )

    # ------------------------------------------------------------------
    # core
    # ------------------------------------------------------------------
    def _run(
        self,
        kind: str,
        inputs: Iterable[str],
        *,
        apply: bool,
        call: Callable[[str], dict],
    ) -> dict:
        if kind not in BATCH_KINDS:
            raise ValueError(f"unknown batch kind: {kind!r}")
        if isinstance(inputs, str):
            raise TypeError("batch inputs must be a list of strings, not a single string")
        raw_inputs = [str(item) for item in inputs]
        requested = len(raw_inputs)
        if requested == 0:
            return self._result(
                kind,
                apply=apply,
                status="rejected",
                code="EMPTY_BATCH",
                message="批量输入为空；没有执行任何条目。",
                requested=0,
                summary=self._empty_summary(),
            )
        if requested > MAX_BATCH_ITEMS:
            return self._result(
                kind,
                apply=apply,
                status="rejected",
                code="BATCH_TOO_LARGE",
                message=(
                    f"单批最多 {MAX_BATCH_ITEMS} 项，本次请求 {requested} 项；"
                    "没有执行任何条目，请拆分后重试。"
                ),
                requested=requested,
                summary=self._empty_summary(),
            )

        unique_inputs, duplicates_removed = self._dedupe(kind, raw_inputs)
        items: list[dict[str, Any]] = []
        for index, value in enumerate(unique_inputs, start=1):
            try:
                result = call(value)
            except Exception as exc:  # noqa: BLE001 - one bad item must not stop the batch
                result = self._item_error(kind, apply, value, exc)
            item = dict(result)
            item["item_index"] = index
            item["input"] = value
            items.append(item)

        summary = self._summarize(kind, items)
        status = self._batch_status(kind, apply, summary, len(items))
        deleted = bool(
            kind == "purge" and any(bool(item.get("deleted_anything")) for item in items)
        )
        bytes_released = int(summary.get("bytes_released", 0))
        return self._result(
            kind,
            apply=apply,
            status=status,
            code="OK" if status in ("planned", "completed") else "BATCH_PARTIAL",
            message=self._message(kind, apply, requested, len(unique_inputs), summary),
            requested=requested,
            unique=len(unique_inputs),
            duplicates_removed=duplicates_removed,
            items=items,
            summary=summary,
            deleted_anything=deleted,
            bytes_released=bytes_released,
        )

    def _dedupe(self, kind: str, inputs: list[str]) -> tuple[list[str], int]:
        seen: set[str] = set()
        unique: list[str] = []
        for raw in inputs:
            if kind == "quarantine":
                # Preserve trailing ASCII spaces on paths so normalize_path fails closed.
                value = raw.strip("\r\n\t")
                normalized, _error = try_normalize(value)
                key = normcase(normalized) if normalized else value
            else:
                value = raw.strip()
                key = value
            if key in seen:
                continue
            seen.add(key)
            unique.append(value)
        return unique, len(inputs) - len(unique)

    def _summarize(self, kind: str, items: list[dict[str, Any]]) -> dict[str, int]:
        summary = self._empty_summary()
        summary["total"] = len(items)
        for item in items:
            family = self._status_family(kind, str(item.get("status", "")))
            if family in summary:
                summary[family] += 1
            size = self._item_size(item)
            if size:
                summary["requested_bytes"] += size
            if family in ("planned", "succeeded"):
                summary["bytes_planned"] += size
            if kind == "quarantine" and item.get("status") == _SUCCEEDED["quarantine"]:
                summary["bytes_moved"] += size
            if kind == "restore" and item.get("status") == _SUCCEEDED["restore"]:
                summary["bytes_restored"] += size
            if kind == "purge":
                summary["bytes_released"] += int(item.get("bytes_released", 0) or 0)
            if item.get("entry") and item.get("rules_known") is False:
                summary["rules_unknown"] += 1
        return summary

    @staticmethod
    def _status_family(kind: str, status: str) -> str:
        if status == _PLANNED[kind]:
            return "planned"
        if status == _SUCCEEDED[kind]:
            return "succeeded"
        if status == "rejected":
            return "rejected"
        if status == "failed":
            return "failed"
        if status == "needs_review":
            return "needs_review"
        if status in ("error", "busy"):
            return "errors"
        return "errors"

    def _batch_status(
        self, kind: str, apply: bool, summary: dict[str, int], total: int
    ) -> str:
        planned = int(summary.get("planned", 0))
        succeeded = int(summary.get("succeeded", 0))
        rejected = int(summary.get("rejected", 0))
        failed = int(summary.get("failed", 0))
        errors = int(summary.get("errors", 0))
        if apply:
            if succeeded == total:
                return "completed"
            if succeeded == 0 and rejected == total:
                return "rejected"
            if succeeded == 0 and (failed + errors) == total:
                return "failed"
            return "partial"
        if planned == total:
            return "planned"
        if planned == 0 and rejected == total:
            return "rejected"
        if planned == 0 and (failed + errors) == total:
            return "failed"
        return "partial"

    @staticmethod
    def _item_size(item: dict[str, Any]) -> int:
        entry = item.get("entry")
        if isinstance(entry, dict):
            try:
                return max(0, int(entry.get("size", 0) or 0))
            except (TypeError, ValueError):
                return 0
        try:
            return max(0, int(item.get("bytes_to_release", 0) or 0))
        except (TypeError, ValueError):
            return 0

    def _item_error(
        self, kind: str, apply: bool, value: str, exc: Exception
    ) -> dict[str, Any]:
        return {
            "schema": _ITEM_SCHEMAS[kind],
            "status": "error",
            "code": "BATCH_ITEM_INTERNAL",
            "message": f"{type(exc).__name__}: {exc}",
            "root": self.root,
            "dry_run": not apply,
            "batch_id": "",
            "entry": None,
            "target_path": "",
            "bytes_to_release": 0,
            "bytes_released": 0,
            "quarantined_anything": False,
            "restored_anything": False,
            "deleted_anything": False,
            "rules_version": "",
            "rules_hash": "",
            "rules_known": False,
            "input": value,
        }

    # ------------------------------------------------------------------
    # result shape
    # ------------------------------------------------------------------
    @staticmethod
    def _empty_summary() -> dict[str, int]:
        return {
            "total": 0,
            "planned": 0,
            "succeeded": 0,
            "rejected": 0,
            "failed": 0,
            "needs_review": 0,
            "errors": 0,
            "requested_bytes": 0,
            "bytes_planned": 0,
            "bytes_moved": 0,
            "bytes_restored": 0,
            "bytes_released": 0,
            "rules_unknown": 0,
        }

    @staticmethod
    def _input_count(inputs: Iterable[str]) -> int:
        if isinstance(inputs, str):
            return 1
        try:
            return sum(1 for _ in inputs)
        except TypeError:
            return 0

    def _result(
        self,
        kind: str,
        *,
        apply: bool,
        status: str,
        code: str,
        message: str,
        requested: int,
        unique: int = 0,
        duplicates_removed: int = 0,
        items: Optional[list[dict[str, Any]]] = None,
        summary: Optional[dict[str, int]] = None,
        deleted_anything: bool = False,
        bytes_released: int = 0,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema": BATCH_SCHEMA,
            "kind": kind,
            "status": status,
            "code": code,
            "message": message,
            "apply": bool(apply),
            "dry_run": not apply,
            "root": self.root,
            "requested": int(requested),
            "unique": int(unique),
            "duplicates_removed": int(duplicates_removed),
            "items": list(items or []),
            "summary": dict(summary or self._empty_summary()),
            "deleted_anything": bool(deleted_anything),
            "bytes_released": int(bytes_released),
        }
        return payload

    @staticmethod
    def _message(
        kind: str,
        apply: bool,
        requested: int,
        unique: int,
        summary: dict[str, int],
    ) -> str:
        label = {"quarantine": "批量隔离", "restore": "批量恢复", "purge": "批量永久释放"}[kind]
        action = "执行" if apply else "演练"
        return (
            f"{label}{action}：请求 {requested} 项，去重后 {unique} 项；"
            f"计划 {summary.get('planned', 0)}，成功 {summary.get('succeeded', 0)}，"
            f"拒绝 {summary.get('rejected', 0)}，失败 {summary.get('failed', 0)}，"
            f"待复核 {summary.get('needs_review', 0)}。"
        )

"""Offline rule explanation packs (P5).

An offline pack is a local JSON file that can update the *text* of existing
rules (title/explain/why).  It deliberately cannot add rules, change patterns,
change tiers, or touch anything that decides what gets selected or deleted: a
downloaded text file must never widen the deletion surface.  New patterns and
tiers only ship inside a signed release package.

Packs are validated fail-closed: unknown rule ids, duplicate ids, empty text,
wrong schema or a payload hash mismatch are all rejected with a code, and the
previous overlay (if any) stays untouched.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Optional

from .logs import default_data_dir

RULEPACK_SCHEMA = "cleantool.rulepack.v1"
OVERLAY_SCHEMA = "cleantool.rulepack.overlay.v1"
OVERLAY_FILE_NAME = "overlay.json"
MAX_TEXT_LENGTH = 4000
MAX_PACK_BYTES = 4 * 1024 * 1024
ALLOWED_FIELDS = ("title", "explain", "why")


class RulePackError(Exception):
    """A pack or overlay failed validation; ``code`` is stable for callers."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


def overlay_dir(data_dir: Optional[str] = None) -> Path:
    base = Path(data_dir) if data_dir else default_data_dir()
    return base / "rulepack"


def overlay_path(data_dir: Optional[str] = None) -> Path:
    return overlay_dir(data_dir) / OVERLAY_FILE_NAME


def _canonical(entries: list[dict[str, Any]]) -> bytes:
    ordered = sorted(entries, key=lambda entry: str(entry.get("rule_id", "")))
    return json.dumps(ordered, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def payload_sha256(entries: list[dict[str, Any]]) -> str:
    return "sha256:" + hashlib.sha256(_canonical(entries)).hexdigest()


def _clean_text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise RulePackError("PACK_BAD_FIELD", f"{field} 必须是字符串。")
    text = value.strip()
    if not text:
        raise RulePackError("PACK_BAD_FIELD", f"{field} 不能为空。")
    if len(text) > MAX_TEXT_LENGTH:
        raise RulePackError("PACK_BAD_FIELD", f"{field} 超过 {MAX_TEXT_LENGTH} 字符上限。")
    return text


def validate_pack(payload: Any, known_ids: Iterable[str]) -> list[dict[str, Any]]:
    """Validate a pack object and return its normalized entries."""
    known = set(known_ids)
    if not isinstance(payload, dict):
        raise RulePackError("PACK_SCHEMA", "规则包必须是 JSON 对象。")
    if payload.get("schema") != RULEPACK_SCHEMA:
        raise RulePackError("PACK_SCHEMA", f"schema 必须是 {RULEPACK_SCHEMA}。")
    entries = payload.get("entries")
    if not isinstance(entries, list) or not entries:
        raise RulePackError("PACK_EMPTY", "规则包没有任何条目。")
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            raise RulePackError("PACK_BAD_FIELD", "每个条目必须是 JSON 对象。")
        rule_id = item.get("rule_id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise RulePackError("PACK_BAD_FIELD", "条目缺少 rule_id。")
        rule_id = rule_id.strip()
        if rule_id not in known:
            raise RulePackError("UNKNOWN_RULE", f"规则 {rule_id} 不在当前规则库里。")
        if rule_id in seen:
            raise RulePackError("DUPLICATE_RULE", f"规则 {rule_id} 在同一个包里出现了两次。")
        seen.add(rule_id)
        entry: dict[str, Any] = {"rule_id": rule_id}
        for field in ALLOWED_FIELDS:
            if field in item:
                entry[field] = _clean_text(item[field], f"{rule_id}.{field}")
        if len(entry) == 1:
            raise RulePackError("PACK_BAD_FIELD", f"{rule_id} 没有提供任何可更新字段。")
        normalized.append(entry)
    normalized.sort(key=lambda entry: entry["rule_id"])
    declared = payload.get("payload_sha256")
    if not isinstance(declared, str) or not declared.strip():
        raise RulePackError("HASH_MISMATCH", "规则包缺少必需的 payload_sha256 校验值。")
    if declared != payload_sha256(normalized):
        raise RulePackError("HASH_MISMATCH", "payload_sha256 与条目内容不一致。")
    return normalized


def load_pack(path: str | os.PathLike[str], known_ids: Iterable[str]) -> dict[str, Any]:
    target = Path(path)
    try:
        st = target.stat()
    except FileNotFoundError as exc:
        raise RulePackError("PACK_NOT_FOUND", f"找不到规则包：{target}") from exc
    except OSError as exc:
        raise RulePackError("PACK_NOT_FOUND", f"无法读取规则包：{exc}") from exc
    if st.st_size > MAX_PACK_BYTES:
        raise RulePackError("PACK_BAD_FIELD", f"规则包超过 {MAX_PACK_BYTES} 字节上限。")
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise RulePackError("PACK_NOT_FOUND", f"找不到规则包：{target}") from exc
    except OSError as exc:
        raise RulePackError("PACK_NOT_FOUND", f"无法读取规则包：{exc}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RulePackError("PACK_INVALID_JSON", f"规则包不是合法 JSON：{exc}") from exc
    entries = validate_pack(payload, known_ids)
    return {
        "schema": RULEPACK_SCHEMA,
        "name": str(payload.get("name") or target.name),
        "version": str(payload.get("version") or ""),
        "source": str(target),
        "payload_sha256": payload_sha256(entries),
        "entries": entries,
    }


def apply_overlay(rules: Iterable[Any], overlay: Optional[dict[str, Any]]) -> tuple[list[Any], int]:
    """Return rules with overlay text applied and the number of changed rules."""
    items = list(rules)
    if not overlay:
        return items, 0
    entries = overlay.get("entries") or []
    by_id = {str(entry.get("rule_id")): entry for entry in entries if isinstance(entry, dict)}
    if not by_id:
        return items, 0
    changed = 0
    result: list[Any] = []
    for rule in items:
        entry = by_id.get(getattr(rule, "id", ""))
        if not entry:
            result.append(rule)
            continue
        updates = {field: entry[field] for field in ALLOWED_FIELDS if field in entry}
        result.append(replace(rule, **updates))
        changed += 1
    return result, changed


def load_overlay(path: Optional[str | os.PathLike[str]] = None) -> Optional[dict[str, Any]]:
    target = Path(path) if path else overlay_path()
    try:
        if target.stat().st_size > MAX_PACK_BYTES:
            return None
        raw = target.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or payload.get("schema") != OVERLAY_SCHEMA:
        return None
    entries = payload.get("entries")
    if not isinstance(entries, list):
        return None
    clean_entries: list[dict[str, Any]] = []
    for item in entries:
        if not isinstance(item, dict):
            return None
        rule_id = item.get("rule_id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            return None
        entry: dict[str, Any] = {"rule_id": rule_id.strip()}
        for field in ALLOWED_FIELDS:
            if field in item:
                value = item[field]
                if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_TEXT_LENGTH:
                    return None
                entry[field] = value.strip()
        if len(entry) == 1:
            return None
        clean_entries.append(entry)
    payload = dict(payload)
    payload["entries"] = clean_entries
    return payload


def save_overlay(pack: dict[str, Any], path: Optional[str | os.PathLike[str]] = None) -> Path:
    target = Path(path) if path else overlay_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema": OVERLAY_SCHEMA,
        "name": pack.get("name", ""),
        "version": pack.get("version", ""),
        "source": pack.get("source", ""),
        "payload_sha256": pack.get("payload_sha256", ""),
        "applied_at": str(pack.get("applied_at") or ""),
        "entries": pack.get("entries") or [],
    }
    tmp = target.with_name(f"{target.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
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


def clear_overlay(path: Optional[str | os.PathLike[str]] = None) -> bool:
    target = Path(path) if path else overlay_path()
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    return True

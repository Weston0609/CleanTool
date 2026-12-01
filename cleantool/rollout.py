"""P5: offline staged/gray rollout manifest validation & deterministic bucketing.

Hard boundaries:
- Zero network calls, zero telemetry, zero background updater, zero deletion
  primitives (`deleted_anything` is always False).
- Reads a local rollout manifest JSON file (schema ``cleantool.rollout.v1``)
  and deterministically evaluates whether the current installation falls inside
  the rollout percentage for its chosen channel (``canary`` / ``beta`` /
  ``stable``).
- The machine bucket (0..99) is derived from a local anonymous seed (never
  uploaded) or an explicit caller-supplied seed for reproducible testing.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from .logs import default_data_dir
from .version import TOOL_VERSION

ROLLOUT_SCHEMA = "cleantool.rollout.v1"
ROLLOUT_EVAL_SCHEMA = "cleantool.rollout.evaluation.v1"
ROLLOUT_CHANNELS = ("canary", "beta", "stable")
MAX_MANIFEST_BYTES = 1024 * 1024
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_VERSION_NUM_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


class RolloutError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


def parse_semver(version: str) -> tuple[int, int, int]:
    match = _VERSION_NUM_RE.search(str(version or ""))
    if not match:
        raise RolloutError("INVALID_VERSION", f"无法解析版本号：{version!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def machine_bucket(seed: str, *, salt: str = "") -> int:
    """Deterministic bucket in [0, 99] derived from SHA-256(salt + ':' + seed)."""
    digest = hashlib.sha256(f"{salt}:{seed}".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % 100


def local_seed(data_dir: Optional[str | os.PathLike[str]] = None) -> str:
    """Return or create a local anonymous seed file; never transmitted."""
    base = Path(data_dir) if data_dir else default_data_dir()
    target = base / "rollout-seed.txt"
    try:
        existing = target.read_text(encoding="utf-8").strip()
        if len(existing) >= 16:
            return existing
    except OSError:
        pass
    value = uuid.uuid4().hex
    try:
        base.mkdir(parents=True, exist_ok=True)
        target.write_text(value + "\n", encoding="utf-8")
    except OSError:
        pass
    return value


def validate_manifest(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise RolloutError("ROLLOUT_SCHEMA", "灰度配置必须是 JSON 对象。")
    if payload.get("schema") != ROLLOUT_SCHEMA:
        raise RolloutError("ROLLOUT_SCHEMA", f"schema 必须是 {ROLLOUT_SCHEMA}。")
    channel = str(payload.get("channel") or "").strip().lower()
    if channel not in ROLLOUT_CHANNELS:
        raise RolloutError("ROLLOUT_CHANNEL", f"channel 必须是 {', '.join(ROLLOUT_CHANNELS)} 之一。")
    target_version = str(payload.get("target_version") or "").strip()
    parse_semver(target_version)
    min_version = str(payload.get("min_version") or "0.0.0").strip()
    parse_semver(min_version)
    raw_pct = payload.get("rollout_percent")
    if isinstance(raw_pct, bool) or not isinstance(raw_pct, int) or not (0 <= raw_pct <= 100):
        raise RolloutError("ROLLOUT_PERCENT", "rollout_percent 必须是 0..100 的整数。")
    pkg_sha = str(payload.get("package_sha256") or "").strip()
    if not _SHA256_RE.match(pkg_sha):
        raise RolloutError("ROLLOUT_HASH", "package_sha256 必须是合法的 sha256:<64位小写hex>。")
    rulepack_sha = str(payload.get("rulepack_sha256") or "").strip()
    if rulepack_sha and not _SHA256_RE.match(rulepack_sha):
        raise RolloutError("ROLLOUT_HASH", "rulepack_sha256 格式不合法。")
    return {
        "schema": ROLLOUT_SCHEMA,
        "channel": channel,
        "target_version": target_version,
        "min_version": min_version,
        "rollout_percent": raw_pct,
        "package_sha256": pkg_sha,
        "rulepack_sha256": rulepack_sha,
        "signed_required": bool(payload.get("signed_required", True)),
        "notes": str(payload.get("notes") or ""),
    }


def load_manifest(path: str | os.PathLike[str]) -> dict[str, Any]:
    target = Path(path)
    try:
        st = target.stat()
    except OSError as exc:
        raise RolloutError("MANIFEST_NOT_FOUND", f"无法读取灰度配置：{exc}") from exc
    if st.st_size > MAX_MANIFEST_BYTES:
        raise RolloutError("ROLLOUT_SCHEMA", "灰度配置文件超过 1 MiB 上限。")
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RolloutError("MANIFEST_INVALID_JSON", f"灰度配置不是合法 JSON：{exc}") from exc
    return validate_manifest(payload)


def evaluate_rollout(
    manifest: dict[str, Any],
    *,
    current_version: str = TOOL_VERSION,
    channel: str = "stable",
    seed: Optional[str] = None,
    data_dir: Optional[str | os.PathLike[str]] = None,
) -> dict[str, Any]:
    clean = validate_manifest(manifest)
    chosen_channel = str(channel or "stable").strip().lower()
    if chosen_channel not in ROLLOUT_CHANNELS:
        raise RolloutError("ROLLOUT_CHANNEL", f"未知通道：{chosen_channel}")
    used_seed = seed if seed is not None else local_seed(data_dir)
    bucket = machine_bucket(used_seed, salt=f"{clean['channel']}:{clean['target_version']}")
    cur_ver = parse_semver(current_version)
    min_ver = parse_semver(clean["min_version"])
    tgt_ver = parse_semver(clean["target_version"])

    eligible = False
    code = "NOT_ELIGIBLE"
    reason = ""
    if chosen_channel != clean["channel"]:
        code = "CHANNEL_MISMATCH"
        reason = f"当前通道为 {chosen_channel}，不匹配清单通道 {clean['channel']}。"
    elif cur_ver >= tgt_ver:
        code = "UP_TO_DATE"
        reason = f"当前版本 {current_version} 已等于或高于目标版本 {clean['target_version']}。"
    elif cur_ver < min_ver:
        code = "BELOW_MIN_VERSION"
        reason = f"当前版本 {current_version} 低于最低升级基线 {clean['min_version']}。"
    elif clean["rollout_percent"] == 0:
        code = "ROLLOUT_PAUSED"
        reason = "该版本灰度比例为 0%，当前已暂停推送。"
    elif bucket >= clean["rollout_percent"]:
        code = "OUTSIDE_ROLLOUT_BUCKET"
        reason = f"本机分桶 {bucket} 不在当前灰度比例 {clean['rollout_percent']}% 内。"
    else:
        eligible = True
        code = "ELIGIBLE"
        reason = (
            f"命中 {clean['channel']} 通道灰度（分桶 {bucket} < {clean['rollout_percent']}%），"
            f"可离线校验并升级到 {clean['target_version']}。"
        )
    return {
        "schema": ROLLOUT_EVAL_SCHEMA,
        "tool_version": TOOL_VERSION,
        "current_version": current_version,
        "channel": chosen_channel,
        "manifest_channel": clean["channel"],
        "target_version": clean["target_version"],
        "min_version": clean["min_version"],
        "rollout_percent": clean["rollout_percent"],
        "bucket": bucket,
        "eligible": eligible,
        "code": code,
        "reason": reason,
        "package_sha256": clean["package_sha256"],
        "signed_required": clean["signed_required"],
        "deleted_anything": False,
    }

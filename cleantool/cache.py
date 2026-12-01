from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from .indexer import TOOL_VERSION
from .models import ScanReportV2

CACHE_SCHEMA_VERSION = 1
CACHE_MODE = "candidate"
_TIERS = ("red", "yellow", "green", "unknown")
_TOTAL_KEYS = (
    "files",
    "dirs",
    "bytes",
    "candidate_files",
    "candidate_bytes",
    "denied_files",
    "denied_dirs",
    "errors",
    "reparse_skipped",
)
_ENTRY_KEYS = {
    "scan_id",
    "scanned_at",
    "duration_ms",
    "mode",
    "coverage",
    "complete",
    "by_tier",
    "totals",
    "denied_dirs",
    "rules_version",
    "rules_hash",
    "schema_version",
    "tool_version",
    "scanned_roots",
}
_COVERAGES = ("complete", "partial")


def default_cache_path(mode: str = CACHE_MODE) -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "."
    return Path(base) / "CleanTool" / "cache" / f"{mode}-last-good.json"


@dataclass(frozen=True)
class CacheEntry:
    scan_id: str
    scanned_at: str
    duration_ms: int
    mode: str
    coverage: str
    complete: bool
    by_tier: dict[str, dict[str, int]]
    totals: dict[str, int]
    denied_dirs: int
    rules_version: str
    rules_hash: str
    schema_version: int
    tool_version: str
    scanned_roots: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "scan_id": self.scan_id,
            "scanned_at": self.scanned_at,
            "duration_ms": self.duration_ms,
            "mode": self.mode,
            "coverage": self.coverage,
            "complete": self.complete,
            "by_tier": {tier: dict(values) for tier, values in self.by_tier.items()},
            "totals": dict(self.totals),
            "denied_dirs": self.denied_dirs,
            "rules_version": self.rules_version,
            "rules_hash": self.rules_hash,
            "schema_version": self.schema_version,
            "tool_version": self.tool_version,
            "scanned_roots": list(self.scanned_roots),
        }


@dataclass(frozen=True)
class CacheLoad:
    status: str  # ok | missing | invalid | disabled
    path: str
    entry: Optional[CacheEntry] = None
    reason: str = ""
    warnings: tuple[str, ...] = ()
    age_s: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "path": self.path,
            "reason": self.reason,
            "warnings": list(self.warnings),
            "age_s": self.age_s,
            "entry": self.entry.to_dict() if self.entry is not None else None,
        }


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_non_negative_int(value: Any) -> bool:
    return _is_int(value) and value >= 0


def _invalid(path: Path, reason: str) -> CacheLoad:
    return CacheLoad(status="invalid", path=str(path), reason=reason)


def _parse_by_tier(raw: Any) -> Optional[dict[str, dict[str, int]]]:
    if not isinstance(raw, dict) or set(raw) != set(_TIERS):
        return None
    out: dict[str, dict[str, int]] = {}
    for tier in _TIERS:
        values = raw.get(tier)
        if not isinstance(values, dict) or set(values) != {"files", "dirs", "bytes"}:
            return None
        if not all(_is_non_negative_int(values[key]) for key in ("files", "dirs", "bytes")):
            return None
        out[tier] = {key: int(values[key]) for key in ("files", "dirs", "bytes")}
    return out


def _parse_totals(raw: Any) -> Optional[dict[str, int]]:
    if not isinstance(raw, dict) or not set(_TOTAL_KEYS).issubset(raw):
        return None
    if not all(_is_non_negative_int(raw[key]) for key in _TOTAL_KEYS):
        return None
    return {key: int(raw[key]) for key in _TOTAL_KEYS}


def _parse_scanned_at(raw: Any) -> Optional[datetime]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _normalized_roots(roots: Iterable[str]) -> set[str]:
    return {os.path.normcase(os.path.normpath(str(root))) for root in roots}


def read_cache(
    path: str | Path,
    *,
    mode: str = CACHE_MODE,
    tool_version: str = TOOL_VERSION,
    rules_version: Optional[str] = None,
    rules_hash: Optional[str] = None,
    expected_roots: Optional[Iterable[str]] = None,
) -> CacheLoad:
    """Read a last-good summary cache.

    A cache is a convenience only.  Anything that cannot be proven compatible
    is rejected rather than guessed: unknown schema, wrong tool version,
    incomplete entry, wrong mode, or malformed values.  Rules/roots drift is
    retained but visibly marked, because the numbers are still a truthful
    record of the older scan.
    """
    target = Path(path)
    try:
        raw_text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return CacheLoad(status="missing", path=str(target), reason="no cache yet")
    except OSError as exc:
        return CacheLoad(status="invalid", path=str(target), reason=f"{type(exc).__name__}: {exc}")
    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        return _invalid(target, f"invalid json: {exc}")
    if not isinstance(data, dict):
        return _invalid(target, "cache root is not an object")

    missing = _ENTRY_KEYS - set(data)
    if missing:
        return _invalid(target, f"missing keys: {sorted(missing)}")
    extra = set(data) - _ENTRY_KEYS
    if extra:
        return _invalid(target, f"unknown keys: {sorted(extra)}")

    if not _is_int(data["schema_version"]) or data["schema_version"] != CACHE_SCHEMA_VERSION:
        return _invalid(target, f"unsupported cache schema: {data['schema_version']!r}")
    if not isinstance(data["tool_version"], str) or data["tool_version"] != tool_version:
        return _invalid(target, f"tool version changed: {data['tool_version']!r}")
    if not isinstance(data["mode"], str) or data["mode"] != mode:
        return _invalid(target, f"mode mismatch: {data['mode']!r}")
    if data["complete"] is not True:
        return _invalid(target, "cache is not a complete scan")
    if not isinstance(data["coverage"], str) or data["coverage"] not in _COVERAGES:
        return _invalid(target, f"bad coverage: {data['coverage']!r}")
    if not isinstance(data["scan_id"], str) or not data["scan_id"].strip():
        return _invalid(target, "bad scan_id")
    if not _is_non_negative_int(data["duration_ms"]):
        return _invalid(target, "bad duration_ms")
    if not _is_non_negative_int(data["denied_dirs"]):
        return _invalid(target, "bad denied_dirs")
    if not isinstance(data["rules_version"], str) or not data["rules_version"].strip():
        return _invalid(target, "bad rules_version")
    if not isinstance(data["rules_hash"], str):
        return _invalid(target, "bad rules_hash")
    scanned_at = _parse_scanned_at(data["scanned_at"])
    if scanned_at is None:
        return _invalid(target, "bad scanned_at")
    by_tier = _parse_by_tier(data["by_tier"])
    if by_tier is None:
        return _invalid(target, "bad by_tier")
    totals = _parse_totals(data["totals"])
    if totals is None:
        return _invalid(target, "bad totals")
    roots_raw = data["scanned_roots"]
    if not isinstance(roots_raw, list) or not all(isinstance(root, str) and root for root in roots_raw):
        return _invalid(target, "bad scanned_roots")

    warnings: list[str] = []
    if rules_version is not None and data["rules_version"] != rules_version:
        warnings.append("rules_version_changed")
    if rules_hash is not None and data["rules_hash"] != rules_hash:
        warnings.append("rules_hash_changed")
    roots = tuple(roots_raw)
    if expected_roots is not None and _normalized_roots(roots) != _normalized_roots(expected_roots):
        warnings.append("scanned_roots_changed")
    if any(not Path(root).is_dir() for root in roots):
        warnings.append("scanned_root_missing")
    age_s: Optional[float] = None
    try:
        age_s = max(0.0, (datetime.now().astimezone() - scanned_at).total_seconds())
    except (OverflowError, ValueError):
        age_s = None

    entry = CacheEntry(
        scan_id=data["scan_id"],
        scanned_at=data["scanned_at"],
        duration_ms=int(data["duration_ms"]),
        mode=data["mode"],
        coverage=data["coverage"],
        complete=True,
        by_tier=by_tier,
        totals=totals,
        denied_dirs=int(data["denied_dirs"]),
        rules_version=data["rules_version"],
        rules_hash=data["rules_hash"],
        schema_version=int(data["schema_version"]),
        tool_version=data["tool_version"],
        scanned_roots=roots,
    )
    return CacheLoad(
        status="ok",
        path=str(target),
        entry=entry,
        warnings=tuple(warnings),
        age_s=age_s,
    )


def build_cache_entry(report: ScanReportV2) -> Optional[CacheEntry]:
    """Build a cache entry only for a completed, read-only scan.

    CacheEntry.complete means "this is a complete record of a finished scan",
    not "coverage is 100%". Real machines have denied directories, so coverage
    is usually partial; the separate coverage field carries that truth and the
    UI must show it. Cancelled/error/timeout scans are never cached.
    """
    if report.status != "complete":
        return None
    if report.mode != CACHE_MODE:
        return None
    roots = tuple(sorted({category.root for category in report.categories if category.scanned}, key=str.casefold))
    by_tier = {
        tier: {
            "files": int(report.by_tier.get(tier, {}).get("files", 0)),
            "dirs": int(report.by_tier.get(tier, {}).get("dirs", 0)),
            "bytes": int(report.by_tier.get(tier, {}).get("bytes", 0)),
        }
        for tier in _TIERS
    }
    return CacheEntry(
        scan_id=report.scan_id,
        scanned_at=report.finished_at or report.started_at,
        duration_ms=max(0, int(round(report.duration_s * 1000))),
        mode=report.mode,
        coverage=report.coverage,
        complete=True,
        by_tier=by_tier,
        totals={key: int(report.totals.get(key, 0)) for key in _TOTAL_KEYS},
        denied_dirs=int(report.totals.get("denied_dirs", 0)),
        rules_version=report.rules_version,
        rules_hash=report.rules_hash,
        schema_version=CACHE_SCHEMA_VERSION,
        tool_version=TOOL_VERSION,
        scanned_roots=roots,
    )


def write_cache(path: str | Path, entry: CacheEntry) -> Path:
    """Atomically replace a cache file in its own directory.

    A partially written cache must never be read as a complete scan.  The
    temporary file stays in the same directory so os.replace is atomic.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp-" + os.urandom(6).hex())
    payload = json.dumps(entry.to_dict(), ensure_ascii=False, indent=2, sort_keys=True)
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(payload)
        handle.write("\n")
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass
    os.replace(temp, target)
    return target

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

from .catalog import (
    ENV_DERIVED_RULE_IDS,
    GREEN_RULES,
    OPERATIONS as BUILTIN_OPERATIONS,
    RED_RULES,
    RULES,
    YELLOW_RULES,
    validate_catalog,
)
from .indexer import rules_fingerprint
from .models import Operation, Rule, Tier
from .paths import is_under, prepare_pattern
from .resources import ResourceError, is_packaged, resource_path

try:  # jsonschema is optional at runtime; manual checks below are authoritative.
    import jsonschema
except ImportError:  # pragma: no cover - exercised on minimal installs
    jsonschema = None

PACKAGE_NAME = "cleantool-rules"
PACKAGE_SCHEMA_VERSION = 1
RULE_FILE_KEYS = ("schema_version", "tier", "rules")
OPERATIONS_FILE_KEYS = ("schema_version", "operations")
MANIFEST_KEYS = (
    "schema_version",
    "package",
    "version",
    "generated_at",
    "source",
    "rules_hash",
    "files",
    "counts",
)
FILE_KEYS = ("red", "yellow", "green", "operations")
COUNT_KEYS = ("red", "yellow", "green", "operations")
RULE_KEYS = (
    "id",
    "tier",
    "pattern",
    "match",
    "category",
    "title",
    "explain",
    "why",
    "auto_select",
    "deletable",
    "requires_admin",
    "requires_closed",
    "source",
    "confidence",
    "official_only",
    "official_route",
    "p0_actionable",
    "excludes",
)
OPERATION_KEYS = (
    "id",
    "category",
    "title",
    "command",
    "explain",
    "estimated",
    "duration",
    "requires_admin",
    "official_route",
    "p0_actionable",
)
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_TIERS = {Tier.RED, Tier.YELLOW, Tier.GREEN}
_MATCHES = {"exact", "subtree", "glob", "glob_subtree"}
_CONFIDENCES = {"high", "medium"}


class RuleLoadError(ValueError):
    """A rule package failed validation; the caller must keep the LKG."""


@dataclass(frozen=True)
class RedAnchor:
    id: str
    pattern: str
    match: str
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True)
class RulePackage:
    version: str
    rules_hash: str
    generated_at: str
    source: str
    manifest_path: str
    rules: tuple[Rule, ...]
    red_rules: tuple[Rule, ...]
    yellow_rules: tuple[Rule, ...]
    green_rules: tuple[Rule, ...]
    operations: tuple[Operation, ...]
    counts: dict[str, int]


# Every built-in red rule is an immutable anchor.  A hot update may add red
# rules, but it may never delete, rename, downgrade, or re-scope one of these.
CORE_RED_ANCHORS: tuple[RedAnchor, ...] = tuple(
    RedAnchor(id=rule.id, pattern=rule.pattern, match=rule.match, excludes=tuple(rule.excludes))
    for rule in RED_RULES
)

# Yellow is not auto-deletable, but a removed or re-scoped yellow anchor could
# still let a path fall through to a broader green rule.  Keep the built-in
# yellow definitions immutable for the same fail-closed reason.
CORE_YELLOW_ANCHORS: tuple[RedAnchor, ...] = tuple(
    RedAnchor(id=rule.id, pattern=rule.pattern, match=rule.match, excludes=tuple(rule.excludes))
    for rule in YELLOW_RULES
)

# Environment-derived rules are not anchors: they are appended by catalog.py
# only when the current process has a custom TEMP.  Requiring a static package
# to contain them makes package loading depend on the machine.  Every other
# built-in green rule remains a mandatory, immutable anchor.
CORE_GREEN_ANCHORS: tuple[Rule, ...] = tuple(
    rule for rule in GREEN_RULES if rule.id not in ENV_DERIVED_RULE_IDS
)

# New green rules must stay inside an existing built-in green *subtree* root.
# This prevents a JSON edit from turning C:\ or a user profile into "green".
# Derive the roots from the stable anchors, not from environment-derived rules.
_SAFE_GREEN_ROOTS: tuple[str, ...] = tuple(
    sorted({prepare_pattern(rule.pattern) for rule in CORE_GREEN_ANCHORS if rule.match == "subtree"})
)


def default_rules_dir() -> Path:
    return resource_path("rules")


def default_manifest_path() -> Path:
    return default_rules_dir() / "manifest.json"


def schema_dir() -> Path:
    return resource_path("schemas")


def resolve_manifest_path(value: Optional[Path | str] = None) -> Path:
    path = Path(value) if value is not None else default_manifest_path()
    if path.is_dir():
        path = path / "manifest.json"
    return path


def load_default_package(*, required: bool = False) -> Optional[RulePackage]:
    """Load rules/manifest.json when present.

    A missing manifest means "use the built-in catalog" (P0 compatibility).  A
    manifest that exists but is invalid is never silently ignored: it raises so
    RuleService can fail closed instead of guessing.
    """
    path = default_manifest_path()
    try:
        path.stat()
    except FileNotFoundError:
        # A packaged tree is not allowed to lose the rules file and keep going
        # on the built-in catalog: that would silently change the shipped
        # policy.  The source checkout keeps the P0 fallback for development.
        if required or is_packaged():
            raise RuleLoadError(
                f"rule manifest not found: {path}; "
                "packaged builds must ship rules/manifest.json and must not fall back"
            )
        return None
    except OSError as exc:
        # A manifest that exists but cannot be inspected is not "missing": fail
        # closed instead of silently falling back to the built-in catalog.
        raise RuleLoadError(f"cannot stat rule manifest {path}: {exc}") from exc
    if not path.is_file():
        raise RuleLoadError(f"rule manifest is not a regular file: {path}")
    return RuleLoader(path).load()


def validate_rule_set(
    rules: Iterable[Rule],
    green_rules: Optional[Iterable[Rule]] = None,
    operations: Iterable[Operation] = (),
) -> list[str]:
    """Return every semantic problem in a full rule set.

    This is the shared fail-closed gate for the loader and for a managed
    RuleService reload.  It never mutates the input.
    """
    rules = tuple(rules)
    errors: list[str] = []
    if not rules:
        return ["rule set must not be empty"]

    for rule in rules:
        if not isinstance(rule, Rule):
            errors.append(f"not a Rule instance: {rule!r}")
    if errors:
        return errors

    ids = [rule.id for rule in rules]
    if len(ids) != len(set(ids)):
        errors.append("duplicate rule id")
    for rule in rules:
        if not _ID_RE.match(rule.id):
            errors.append(f"{rule.id}: invalid rule id")
        if rule.tier not in _TIERS:
            errors.append(f"{rule.id}: rules may not use tier {rule.tier.value}")
        if rule.match not in _MATCHES:
            errors.append(f"{rule.id}: invalid match kind {rule.match!r}")
        if rule.confidence not in _CONFIDENCES:
            errors.append(f"{rule.id}: invalid confidence {rule.confidence!r}")

    greens = tuple(rule for rule in rules if rule.tier == Tier.GREEN)
    if green_rules is None:
        green_rules = greens
    else:
        green_rules = tuple(green_rules)
        green_ids = {rule.id for rule in green_rules}
        all_green_ids = {rule.id for rule in greens}
        if green_ids != all_green_ids:
            errors.append("green_rules does not contain exactly the green rules")
        for rule in green_rules:
            if rule.tier != Tier.GREEN:
                errors.append(f"{rule.id}: green_rules contains a non-green rule")

    if not (50 <= len(greens) <= 300):
        errors.append(f"green rule count out of range: {len(greens)} (expected 50..300)")

    for rule in rules:
        if rule.tier == Tier.RED:
            if rule.deletable or rule.auto_select or rule.p0_actionable:
                errors.append(f"{rule.id}: red rule must never be deletable/auto-select/P0-actionable")
        elif rule.tier == Tier.YELLOW:
            if rule.deletable or rule.auto_select or rule.p0_actionable:
                errors.append(f"{rule.id}: yellow rule must never be deletable/auto-select/P0-actionable")
        elif rule.tier == Tier.GREEN:
            if not (rule.deletable and rule.p0_actionable and rule.auto_select):
                errors.append(f"{rule.id}: green rule must be P0-actionable, deletable, auto-select")

    try:
        catalog_errors = validate_catalog(rules)
    except Exception as exc:  # noqa: BLE001 - a broken catalog is a rejected package
        errors.append(f"catalog validation failed: {type(exc).__name__}: {exc}")
    else:
        errors.extend(catalog_errors)

    _check_red_anchors(rules, errors)
    _check_yellow_anchors(rules, errors)
    _check_green_scope(greens, errors)
    _check_operations(tuple(operations), errors)
    return errors


def _check_red_anchors(rules: tuple[Rule, ...], errors: list[str]) -> None:
    by_id = {rule.id: rule for rule in rules if rule.tier == Tier.RED}
    for anchor in CORE_RED_ANCHORS:
        found = by_id.get(anchor.id)
        if found is None:
            errors.append(f"missing red anchor: {anchor.id}")
            continue
        if found.pattern != anchor.pattern:
            errors.append(f"red anchor {anchor.id}: pattern changed")
        if found.match != anchor.match:
            errors.append(f"red anchor {anchor.id}: match changed")
        if tuple(found.excludes) != anchor.excludes:
            errors.append(f"red anchor {anchor.id}: excludes changed")
    for rule in rules:
        if rule.tier == Tier.RED and rule.id not in {a.id for a in CORE_RED_ANCHORS}:
            if rule.deletable or rule.auto_select or rule.p0_actionable:
                errors.append(f"{rule.id}: extra red rule must not be deletable/auto-select/P0-actionable")
            if rule.excludes:
                errors.append(f"{rule.id}: extra red rule must not define excludes")


def _check_yellow_anchors(rules: tuple[Rule, ...], errors: list[str]) -> None:
    by_id = {rule.id: rule for rule in rules if rule.tier == Tier.YELLOW}
    for anchor in CORE_YELLOW_ANCHORS:
        found = by_id.get(anchor.id)
        if found is None:
            errors.append(f"missing yellow anchor: {anchor.id}")
            continue
        if found.pattern != anchor.pattern:
            errors.append(f"yellow anchor {anchor.id}: pattern changed")
        if found.match != anchor.match:
            errors.append(f"yellow anchor {anchor.id}: match changed")
        if tuple(found.excludes) != anchor.excludes:
            errors.append(f"yellow anchor {anchor.id}: excludes changed")


def _pattern_scope(rule: Rule) -> str:
    pattern = prepare_pattern(rule.pattern)
    positions = [pos for pos in (pattern.find("*"), pattern.find("?")) if pos >= 0]
    if positions:
        prefix = pattern[: min(positions)]
        if prefix.endswith("\\"):
            scope = prefix if len(prefix) <= 3 else prefix.rstrip("\\")
        else:
            # Wildcard attaches to a partial component name (e.g. Temp**):
            # scope is the parent directory so sibling prefixes cannot escape.
            scope = os.path.dirname(prefix)
        if scope:
            return scope
        raise ValueError("pattern has no fixed prefix")
    if rule.match == "exact":
        parent = os.path.dirname(pattern)
        if not parent:
            raise ValueError("exact rule has no parent directory")
        return parent
    return pattern


def _check_green_scope(greens: tuple[Rule, ...], errors: list[str]) -> None:
    builtins = {rule.id: rule for rule in CORE_GREEN_ANCHORS}
    present = {rule.id: rule for rule in greens}
    # A package may add green rules, but it may not remove a built-in green
    # anchor.  Otherwise an update could quietly delete a rule and let a path
    # fall through to a broader rule.  Environment-derived rules are excluded:
    # they are not shipped in the static package.
    for anchor in CORE_GREEN_ANCHORS:
        if anchor.id not in present:
            errors.append(f"missing green anchor: {anchor.id}")
    for rule in greens:
        builtin = builtins.get(rule.id)
        if builtin is not None:
            if rule.pattern != builtin.pattern:
                errors.append(f"green anchor {rule.id}: pattern changed")
            if rule.match != builtin.match:
                errors.append(f"green anchor {rule.id}: match changed")
            continue
        try:
            scope = _pattern_scope(rule)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{rule.id}: cannot determine green scope: {exc}")
            continue
        if not any(is_under(scope, root) for root in _SAFE_GREEN_ROOTS):
            errors.append(f"{rule.id}: new green rule is outside every built-in safe root ({scope})")


def _check_operations(operations: tuple[Operation, ...], errors: list[str]) -> None:
    ids: set[str] = set()
    builtin_by_id = {op.id: op for op in BUILTIN_OPERATIONS}
    for operation in operations:
        if not isinstance(operation, Operation):
            errors.append(f"not an Operation instance: {operation!r}")
            continue
        if operation.id in ids:
            errors.append(f"duplicate operation id: {operation.id}")
        ids.add(operation.id)
        if operation.p0_actionable:
            errors.append(f"{operation.id}: operation must not be P0-actionable")
        builtin = builtin_by_id.get(operation.id)
        if builtin is not None:
            if operation.command != builtin.command:
                errors.append(f"{operation.id}: built-in operation command changed")
            if operation.requires_admin != builtin.requires_admin:
                errors.append(f"{operation.id}: built-in operation requires_admin changed")


def _exact_keys(payload: dict, expected: Iterable[str], where: str) -> None:
    expected_set = set(expected)
    actual = set(payload)
    missing = sorted(expected_set - actual)
    extra = sorted(actual - expected_set)
    if missing:
        raise RuleLoadError(f"{where}: missing fields: {missing}")
    if extra:
        raise RuleLoadError(f"{where}: unknown fields: {extra}")


def _text(payload: dict, key: str, where: str, *, empty: bool = False) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise RuleLoadError(f"{where}.{key}: expected string")
    if not empty and not value.strip():
        raise RuleLoadError(f"{where}.{key}: must not be empty")
    return value


def _boolean(payload: dict, key: str, where: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise RuleLoadError(f"{where}.{key}: expected boolean")
    return value


def _integer(payload: dict, key: str, where: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise RuleLoadError(f"{where}.{key}: expected integer")
    return value


def _string_list(payload: dict, key: str, where: str) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise RuleLoadError(f"{where}.{key}: expected array of strings")
    return tuple(value)


def rule_from_dict(payload: dict, where: str = "rule") -> Rule:
    _exact_keys(payload, RULE_KEYS, where)
    rule_id = _text(payload, "id", where)
    if not _ID_RE.match(rule_id):
        raise RuleLoadError(f"{where}.id: invalid rule id {rule_id!r}")
    try:
        tier = Tier(_text(payload, "tier", where))
    except ValueError as exc:
        raise RuleLoadError(f"{where}.tier: invalid tier") from exc
    match = _text(payload, "match", where)
    if match not in _MATCHES:
        raise RuleLoadError(f"{where}.match: invalid match kind {match!r}")
    confidence = _text(payload, "confidence", where)
    if confidence not in _CONFIDENCES:
        raise RuleLoadError(f"{where}.confidence: invalid confidence {confidence!r}")
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=_text(payload, "pattern", where),
        match=match,
        category=_text(payload, "category", where),
        title=_text(payload, "title", where),
        explain=_text(payload, "explain", where),
        why=_text(payload, "why", where),
        auto_select=_boolean(payload, "auto_select", where),
        deletable=_boolean(payload, "deletable", where),
        requires_admin=_boolean(payload, "requires_admin", where),
        requires_closed=_string_list(payload, "requires_closed", where),
        source=_text(payload, "source", where, empty=True),
        confidence=confidence,
        official_only=_boolean(payload, "official_only", where),
        official_route=_text(payload, "official_route", where, empty=True),
        p0_actionable=_boolean(payload, "p0_actionable", where),
        excludes=_string_list(payload, "excludes", where),
    )


def operation_from_dict(payload: dict, where: str = "operation") -> Operation:
    _exact_keys(payload, OPERATION_KEYS, where)
    operation_id = _text(payload, "id", where)
    if not _ID_RE.match(operation_id):
        raise RuleLoadError(f"{where}.id: invalid operation id {operation_id!r}")
    return Operation(
        id=operation_id,
        category=_text(payload, "category", where),
        title=_text(payload, "title", where),
        command=_text(payload, "command", where),
        explain=_text(payload, "explain", where),
        estimated=_text(payload, "estimated", where),
        duration=_text(payload, "duration", where),
        requires_admin=_boolean(payload, "requires_admin", where),
        official_route=_text(payload, "official_route", where),
        p0_actionable=_boolean(payload, "p0_actionable", where),
    )


@lru_cache(maxsize=8)
def _schema_validator(schema_name: str):
    if jsonschema is None:
        return None
    path = schema_dir() / schema_name
    if not path.is_file():
        raise RuleLoadError(f"schema file not found: {path}")
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema)
    except Exception as exc:  # noqa: BLE001
        raise RuleLoadError(f"schema {schema_name} is invalid: {exc}") from exc
    return jsonschema.Draft202012Validator(schema)


def _validate_schema(payload: dict, schema_name: str, where: str) -> None:
    validator = _schema_validator(schema_name)
    if validator is None:
        return
    errors = sorted(validator.iter_errors(payload), key=lambda err: (len(err.path), list(err.path)))
    if errors:
        first = errors[0]
        path = "/".join(str(part) for part in first.path) or "<root>"
        raise RuleLoadError(f"{where}: schema error at {path}: {first.message}")


def _read_json(path: Path, where: str) -> dict:
    try:
        before = path.stat()
        raw = path.read_bytes()
        after = path.stat()
    except OSError as exc:
        raise RuleLoadError(f"{where}: cannot read {path}: {exc}") from exc
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuleLoadError(f"{where}: file changed while reading: {path}")
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RuleLoadError(f"{where}: invalid JSON in {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuleLoadError(f"{where}: top-level JSON must be an object")
    return payload


def _safe_file_path(base: Path, name: str, where: str) -> Path:
    if not isinstance(name, str) or not name:
        raise RuleLoadError(f"{where}: missing file name")
    candidate = Path(name)
    if candidate.is_absolute() or candidate.name != name or candidate.suffix.lower() != ".json":
        raise RuleLoadError(f"{where}: unsafe relative file name {name!r}")
    resolved = (base / name).resolve()
    base_resolved = base.resolve()
    if resolved.parent != base_resolved:
        raise RuleLoadError(f"{where}: file escapes rule directory: {name!r}")
    return resolved


def _validate_manifest(payload: dict, manifest_path: Path) -> None:
    _validate_schema(payload, "rules-manifest.v1.schema.json", "manifest")
    _exact_keys(payload, MANIFEST_KEYS, "manifest")
    if _integer(payload, "schema_version", "manifest") != PACKAGE_SCHEMA_VERSION:
        raise RuleLoadError("manifest.schema_version: unsupported version")
    if _text(payload, "package", "manifest") != PACKAGE_NAME:
        raise RuleLoadError(f"manifest.package: expected {PACKAGE_NAME!r}")
    version = _text(payload, "version", "manifest")
    if not _VERSION_RE.match(version):
        raise RuleLoadError("manifest.version: invalid version")
    generated_at = _text(payload, "generated_at", "manifest")
    try:
        parsed = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RuleLoadError("manifest.generated_at: invalid ISO timestamp") from exc
    if parsed.tzinfo is None:
        raise RuleLoadError("manifest.generated_at: timezone is required")
    _text(payload, "source", "manifest")
    rules_hash = _text(payload, "rules_hash", "manifest")
    if not _HASH_RE.match(rules_hash):
        raise RuleLoadError("manifest.rules_hash: invalid sha256 value")

    files = payload.get("files")
    if not isinstance(files, dict):
        raise RuleLoadError("manifest.files: expected object")
    _exact_keys(files, FILE_KEYS, "manifest.files")
    for key in FILE_KEYS:
        _safe_file_path(manifest_path.parent, _text(files, key, "manifest.files"), f"manifest.files.{key}")

    counts = payload.get("counts")
    if not isinstance(counts, dict):
        raise RuleLoadError("manifest.counts: expected object")
    _exact_keys(counts, COUNT_KEYS, "manifest.counts")
    for key in COUNT_KEYS:
        value = _integer(counts, key, "manifest.counts")
        if value < 0:
            raise RuleLoadError(f"manifest.counts.{key}: must be >= 0")


def _parse_rule_file(payload: dict, expected_tier: Tier, where: str) -> tuple[Rule, ...]:
    _validate_schema(payload, "rules.v1.schema.json", where)
    _exact_keys(payload, RULE_FILE_KEYS, where)
    if _integer(payload, "schema_version", where) != PACKAGE_SCHEMA_VERSION:
        raise RuleLoadError(f"{where}: unsupported schema_version")
    if _text(payload, "tier", where) != expected_tier.value:
        raise RuleLoadError(f"{where}: tier must be {expected_tier.value!r}")
    raw_rules = payload.get("rules")
    if not isinstance(raw_rules, list):
        raise RuleLoadError(f"{where}.rules: expected array")
    out: list[Rule] = []
    for index, raw in enumerate(raw_rules):
        if not isinstance(raw, dict):
            raise RuleLoadError(f"{where}.rules[{index}]: expected object")
        rule = rule_from_dict(raw, f"{where}.rules[{index}]")
        if rule.tier != expected_tier:
            raise RuleLoadError(f"{where}.rules[{index}]: tier mismatch")
        out.append(rule)
    return tuple(out)


def _parse_operations_file(payload: dict, where: str) -> tuple[Operation, ...]:
    _validate_schema(payload, "operations.v1.schema.json", where)
    _exact_keys(payload, OPERATIONS_FILE_KEYS, where)
    if _integer(payload, "schema_version", where) != PACKAGE_SCHEMA_VERSION:
        raise RuleLoadError(f"{where}: unsupported schema_version")
    raw_operations = payload.get("operations")
    if not isinstance(raw_operations, list):
        raise RuleLoadError(f"{where}.operations: expected array")
    out: list[Operation] = []
    for index, raw in enumerate(raw_operations):
        if not isinstance(raw, dict):
            raise RuleLoadError(f"{where}.operations[{index}]: expected object")
        out.append(operation_from_dict(raw, f"{where}.operations[{index}]"))
    return tuple(out)


class RuleLoader:
    """Load and fully validate one self-contained JSON rule package."""

    def __init__(self, manifest_path: Optional[Path | str] = None) -> None:
        self.manifest_path = resolve_manifest_path(manifest_path)

    def load(self) -> RulePackage:
        manifest_path = self.manifest_path
        base = manifest_path.parent
        try:
            manifest_sig = (manifest_path.stat().st_size, manifest_path.stat().st_mtime_ns)
        except OSError as exc:
            raise RuleLoadError(f"cannot stat manifest {manifest_path}: {exc}") from exc
        manifest = _read_json(manifest_path, "manifest")
        _validate_manifest(manifest, manifest_path)

        paths: dict[str, Path] = {}
        signatures: dict[str, tuple[int, int]] = {}
        for key in FILE_KEYS:
            path = _safe_file_path(base, manifest["files"][key], f"manifest.files.{key}")
            paths[key] = path
            try:
                signatures[key] = (path.stat().st_size, path.stat().st_mtime_ns)
            except OSError as exc:
                raise RuleLoadError(f"{key}: cannot stat {path}: {exc}") from exc

        red = _parse_rule_file(_read_json(paths["red"], "red.json"), Tier.RED, "red.json")
        yellow = _parse_rule_file(_read_json(paths["yellow"], "yellow.json"), Tier.YELLOW, "yellow.json")
        green = _parse_rule_file(_read_json(paths["green"], "green.json"), Tier.GREEN, "green.json")
        operations = _parse_operations_file(_read_json(paths["operations"], "operations.json"), "operations.json")

        for key, path in paths.items():
            try:
                now = (path.stat().st_size, path.stat().st_mtime_ns)
            except OSError as exc:
                raise RuleLoadError(f"{key}: disappeared while loading: {exc}") from exc
            if now != signatures[key]:
                raise RuleLoadError(f"{key}: file changed while loading: {path}")
        try:
            if (manifest_path.stat().st_size, manifest_path.stat().st_mtime_ns) != manifest_sig:
                raise RuleLoadError("manifest changed while loading")
        except OSError as exc:
            raise RuleLoadError(f"manifest disappeared while loading: {exc}") from exc

        rules = red + yellow + green
        errors = validate_rule_set(rules, green, operations)
        if errors:
            raise RuleLoadError("rule package invalid: " + "; ".join(errors[:20]))

        expected_counts = manifest["counts"]
        actual_counts = {
            "red": len(red),
            "yellow": len(yellow),
            "green": len(green),
            "operations": len(operations),
        }
        for key in COUNT_KEYS:
            if expected_counts[key] != actual_counts[key]:
                raise RuleLoadError(
                    f"manifest.counts.{key}: expected {expected_counts[key]}, found {actual_counts[key]}"
                )

        rules_hash = rules_fingerprint(rules)
        if manifest["rules_hash"] != rules_hash:
            raise RuleLoadError(
                f"manifest.rules_hash: mismatch (expected {manifest['rules_hash']}, computed {rules_hash})"
            )

        return RulePackage(
            version=manifest["version"],
            rules_hash=rules_hash,
            generated_at=manifest["generated_at"],
            source=manifest["source"],
            manifest_path=str(manifest_path),
            rules=rules,
            red_rules=red,
            yellow_rules=yellow,
            green_rules=green,
            operations=operations,
            counts=actual_counts,
        )

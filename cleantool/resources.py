"""Resolve runtime resources from the application root, never from CWD.

The embeddable build ships `rules/`, `schemas/` and `release/` next to
`python.exe`.  This module is deliberately small and has no imports from the
rest of the package so it can be used while the rule layer is booting.

Fail-closed contract:
- Resource paths are anchored at the application root.
- A path that escapes the root is rejected.
- In a packaged build, a missing rules manifest must raise; it must never
  silently fall back to the built-in catalog or to another directory.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PACKAGED_MARKER = "packaged.json"


class ResourceError(RuntimeError):
    """A required application resource is missing or outside the package root."""


def app_root() -> Path:
    """Return the directory that owns rules/, schemas/, release/ and source.

    Order:
    1. `CLEANTOOL_HOME` (explicit embedding / tests / support override)
    2. directory containing the frozen executable
    3. repository root for a source checkout
    """
    override = os.environ.get("CLEANTOOL_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def is_packaged() -> bool:
    """True when the running tree is a distributed package, not a checkout.

    The marker is intentional: a source checkout without `rules/manifest.json`
    keeps the historical P0/P1 fallback, while a package with a missing or
    damaged rules file refuses to start.  This is the difference between
    "developer convenience" and "user safety".
    """
    if os.environ.get("CLEANTOOL_PACKAGED") == "1":
        return True
    if getattr(sys, "frozen", False):
        return True
    try:
        return (app_root() / PACKAGED_MARKER).is_file()
    except OSError:
        return False


def resource_path(*parts: str) -> Path:
    """Build a path below the application root; reject absolute/escaping paths."""
    if not parts:
        raise ResourceError("resource path must not be empty")
    relative = Path(*parts)
    if relative.is_absolute():
        raise ResourceError(f"resource path must be relative: {relative}")
    root = app_root()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ResourceError(f"resource escapes application root: {relative}") from exc
    return candidate


def require_file(*parts: str) -> Path:
    path = resource_path(*parts)
    if not path.is_file():
        raise ResourceError(f"required file is missing: {path}")
    return path


def require_dir(*parts: str) -> Path:
    path = resource_path(*parts)
    if not path.is_dir():
        raise ResourceError(f"required directory is missing: {path}")
    return path

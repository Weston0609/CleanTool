"""Stable, non-identifying machine label for the beta drill wrapper."""
from __future__ import annotations

import hashlib
import os


def main() -> int:
    name = os.environ.get("COMPUTERNAME", "")
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
    print(f"machine-{digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

r"""Run the P2.4 end-to-end drill on this machine.

The drill creates only synthetic files under
  %LOCALAPPDATA%\Temp\CleanTool-Drill\<run_id>\
then performs: P2 read-only scan -> plan -> quarantine -> restore -> quarantine
-> simulated 72h due (retention_days=0) -> explicit release.  It never touches
user files and never uses a path outside its own run directory.

A single run is one machine's evidence.  The 3-machine gate requires three
different machine_label / host_fingerprint reports; tools/verify_drills.py
refuses to count the same machine twice.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cleantool.catalog import RULES  # noqa: E402
from cleantool.indexer import ScanOptions  # noqa: E402
from cleantool.paths import classify, is_under, normcase  # noqa: E402
from cleantool.service import ScanService, ServiceError  # noqa: E402
from cleantool.version import TOOL_VERSION  # noqa: E402

DRILL_SCHEMA = "cleantool.p2.drill.v1"
FILE_SIZES = (4096, 8192, 12288)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def host_fingerprint() -> tuple[str, str]:
    raw = "|".join(
        [platform.node(), platform.machine(), platform.processor(), platform.system()]
    )
    source = "platform"
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
        )
        try:
            guid, _ = winreg.QueryValueEx(key, "MachineGuid")
        finally:
            winreg.CloseKey(key)
        raw = f"{guid}|{platform.node()}|{platform.machine()}"
        source = "machine-guid+hostname"
    except Exception:
        pass
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest(), source


def classify_ok(path: Path) -> tuple[bool, str]:
    verdict = classify(str(path), RULES, verify_reparse=True)
    return (
        verdict.tier.value == "green"
        and verdict.rule_id == "GREEN-USER-TEMP"
        and verdict.deletable,
        f"{verdict.tier.value}/{verdict.rule_id}/deletable={verdict.deletable}",
    )


def make_files(base: Path) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for index, size in enumerate(FILE_SIZES, start=1):
        path = base / f"drill-{index:02d}.bin"
        payload = (f"cleantool-p2-drill|{index}|".encode("ascii") + b"x" * size)[:size]
        with path.open("xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        ok, detail = classify_ok(path)
        if not ok:
            raise RuntimeError(f"drill file is not GREEN-USER-TEMP: {path} ({detail})")
        files.append(
            {
                "path": str(path),
                "name": path.name,
                "size": size,
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    return files


def page_candidates(service: ScanService, base: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    offset = 0
    while offset < 20000:
        trace(f"p2_candidates offset={offset}")
        page = service.p2_candidates(
            offset=offset, limit=1000, rule_id="GREEN-USER-TEMP", order="size_asc"
        )
        items = list(page.get("items", []) or [])
        for item in items:
            if is_under(str(item.get("path", "")), str(base)):
                found.append(item)
        if len(items) < 1000:
            break
        offset += 1000
    return found


def entries_under(service: ScanService, base: Path, status: str | None = None) -> list[dict[str, Any]]:
    listing = service.quarantine_entries(status=status)
    return [
        entry
        for entry in listing.get("entries", []) or []
        if is_under(str(entry.get("original_path", "")), str(base))
    ]


def jsonable(value: Any) -> Any:
    """Make service dataclasses and Paths safe for the JSON report."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            return jsonable(to_dict())
        except Exception:  # noqa: BLE001 - fall through to __dict__
            pass
    data = getattr(value, "__dict__", None)
    if isinstance(data, dict):
        return {str(key): jsonable(item) for key, item in data.items() if not key.startswith("_")}
    return str(value)


_SENSITIVE_KEYS = {"computer_name", "user_domain", "username", "user_name", "hostname"}
_PACKAGE_PLACEHOLDER = "<package>"


def _redact_username_component(text: str, username: str) -> str:
    """Replace a path component equal to the Windows account name.

    Prefix substitutions handle the normal C:\\Users\\<name> layout.  This
    second pass catches a package extracted under a custom root such as
    D:\\alice\\tools, where the account name is not under \\Users.
    """
    if not username or not re.match(r"^[A-Za-z]:[\\/]", text):
        return text
    pieces = re.split(r"([\\/])", text)
    return "".join(
        "%USERNAME%" if piece.lower() == username.lower() else piece
        for piece in pieces
    )


def sanitize_policy(policy: Any, *, package_root: Path = ROOT) -> Any:
    """Hide where the allowlist file lives; callers only need its identity.

    In a packaged build this is <package>\\release\\p2_allowlist.json.  An
    allowlist overridden through CLEANTOOL_P2_ALLOWLIST may live anywhere, so
    only the basename is kept in that case.  Never write the raw absolute path
    (it can contain a WeChat/profile directory or the account name).
    """
    if not isinstance(policy, dict):
        return policy
    output = dict(policy)
    raw = str(output.get("path", "") or "")
    if raw and not raw.startswith(_PACKAGE_PLACEHOLDER):
        try:
            relative = Path(raw).resolve().relative_to(Path(package_root).resolve())
            output["path"] = _PACKAGE_PLACEHOLDER + "\\" + str(relative)
        except Exception:
            output["path"] = _PACKAGE_PLACEHOLDER + "\\" + PureWindowsPath(raw).name
    environment = output.get("environment")
    if isinstance(environment, dict):
        details = environment.get("details")
        if isinstance(details, dict) and details.get("localappdata"):
            # The raw env value can mix separators; never echo it into
            # evidence, even when it is not a prefix-matchable string.
            environment_out = dict(environment)
            details_out = dict(details)
            details_out["localappdata"] = "%LOCALAPPDATA%"
            environment_out["details"] = details_out
            output["environment"] = environment_out
    return output


def sanitize_report(value: Any, *, package_root: Path = ROOT) -> Any:
    """Remove account/computer/package identifiers before writing evidence.

    Paths are rewritten to <package>, %LOCALAPPDATA% or %USERPROFILE%; the
    fingerprint and every drill assertion stay untouched.  policy.path is also
    normalized through sanitize_policy() so an external allowlist path cannot
    leak the profile directory it was stored under.
    """
    local_raw = os.environ.get("LOCALAPPDATA", "")
    home_raw = os.environ.get("USERPROFILE", "") or str(Path.home())
    # Environment values may use mixed separators (for example when a shell
    # sets LOCALAPPDATA to C:/Users/.../AppData/Local).  Normalize them so the
    # replacement still matches real Windows paths, which use backslashes.
    local = str(Path(local_raw)) if local_raw else ""
    home = str(Path(home_raw)) if home_raw else ""
    username = os.environ.get("USERNAME", "")
    host = platform.node()
    replacements = [
        (str(package_root), _PACKAGE_PLACEHOLDER),
        (local, "%LOCALAPPDATA%"),
        (home, "%USERPROFILE%"),
        ("\\Users\\" + username, "\\Users\\%USERNAME%"),
        (host, "<hostname>"),
    ]
    replacements = [(needle, repl) for needle, repl in replacements if needle]
    # Longest prefix first: a package under %LOCALAPPDATA% must become
    # <package>, not %LOCALAPPDATA%\...\<package>.
    replacements.sort(key=lambda pair: len(pair[0]), reverse=True)

    def clean(item: Any) -> Any:
        if isinstance(item, str):
            text = item
            for needle, repl in replacements:
                text = re.sub(re.escape(needle), lambda _m, r=repl: r, text, flags=re.IGNORECASE)
            return _redact_username_component(text, username)
        if isinstance(item, list):
            return [clean(entry) for entry in item]
        if isinstance(item, dict):
            output: dict[str, Any] = {}
            for key, entry in item.items():
                key_text = str(key)
                if key_text.lower() in _SENSITIVE_KEYS:
                    output[key_text] = "<redacted>"
                elif key_text.lower() == "policy" and isinstance(entry, dict):
                    output[key_text] = clean(sanitize_policy(entry, package_root=package_root))
                else:
                    output[key_text] = clean(entry)
            return output
        return item

    return clean(value)


def trace(message: str) -> None:
    print(f"[drill {time.strftime('%H:%M:%S')}] {message}", file=sys.stderr, flush=True)


def step(name: str, fn) -> dict[str, Any]:
    trace(f"{name} start")
    started = time.monotonic()
    try:
        payload = fn()
        ok = True
        error = ""
    except Exception as exc:  # noqa: BLE001 - drill records every failure as data
        payload = {}
        ok = False
        error = f"{type(exc).__name__}: {exc}"
    trace(f"{name} done ok={ok} error={error}")
    return {
        "name": name,
        "ok": ok,
        "error": error,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "payload": jsonable(payload),
    }


def run(args: argparse.Namespace) -> dict[str, Any]:
    label = args.label
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    control_root = local / "Temp" / "CleanTool-Drill" / run_id
    quarantine_root = local / "CleanTool" / "drill-quarantine" / run_id
    index_dir = local / "CleanTool" / "drill-index" / run_id
    cache_path = local / "CleanTool" / "drill-cache" / f"{run_id}.json"
    report_path = args.out or (ROOT / "reports" / "drills" / f"{label}-{run_id}.json")

    report: dict[str, Any] = {
        "schema": DRILL_SCHEMA,
        "tool_version": TOOL_VERSION,
        "run_id": run_id,
        "machine_label": label,
        "host_fingerprint": "",
        "fingerprint_source": "",
        "started_at_utc": utc_now(),
        "finished_at_utc": "",
        "control_root": str(control_root),
        "quarantine_root": str(quarantine_root),
        "index_dir": str(index_dir),
        "simulated_due": True,
        "retention_days": 0,
        "steps": [],
        "files": [],
        "pass": False,
        "failure": "",
        "deleted_anything": False,
        "notes": [
            "Synthetic files only; control root is under %LOCALAPPDATA%\\Temp.",
            "retention_days=0 is used only to exercise the due/release path; product default is 3 days.",
            "This run proves one machine. The public-beta gate needs three distinct machines.",
        ],
    }

    fingerprint, source = host_fingerprint()
    report["host_fingerprint"] = fingerprint
    report["fingerprint_source"] = source

    service: ScanService | None = None
    entry_ids: list[str] = []
    try:
        trace(f"creating control root {control_root}")
        control_root.mkdir(parents=True, exist_ok=False)
        report["steps"].append(
            {
                "name": "create_synthetic_files",
                "ok": True,
                "error": "",
                "duration_ms": 0,
                "payload": {"root": str(control_root)},
            }
        )
        report["files"] = make_files(control_root)

        service = ScanService(
            index_dir=str(index_dir),
            cache_path=str(cache_path),
            quarantine_root=str(quarantine_root),
            quarantine_retention_days=0,
            load_cache=False,
        )
        policy = service.p2_policy()
        trace(f"policy enabled={policy.get('enabled')} code={policy.get('code')}")
        report["policy"] = sanitize_policy(policy)
        if not policy.get("enabled"):
            raise RuntimeError(
                f"P2 policy disabled: {policy.get('code')} {policy.get('message')}"
            )

        scan_start = step(
            "p2_scan_start",
            lambda: service.p2_scan(
                ScanOptions(max_seconds=args.max_seconds, max_files=args.max_files)
            ),
        )
        report["steps"].append(scan_start)
        if not scan_start["ok"] or scan_start["payload"].get("status") != "started":
            raise RuntimeError(f"p2_scan did not start: {scan_start}")

        scan = step("p2_scan_wait", lambda: service.wait_scan(timeout=args.max_seconds + 60))
        report["steps"].append(scan)
        scan_report = scan["payload"]
        if not scan["ok"] or scan_report is None:
            raise RuntimeError("p2 scan did not finish")
        by_tier = scan_report.get("by_tier", {}) or {}
        report["scan"] = {
            "scan_id": scan_report.get("scan_id", ""),
            "status": scan_report.get("status", ""),
            "coverage": scan_report.get("coverage", ""),
            "mode": scan_report.get("mode", ""),
            "files": sum(int((item or {}).get("files", 0)) for item in by_tier.values()),
            "bytes": sum(int((item or {}).get("bytes", 0)) for item in by_tier.values()),
        }
        if report["scan"]["status"] != "complete" or report["scan"]["mode"] != "p2_cleanup":
            raise RuntimeError(f"unexpected scan result: {report['scan']}")

        cands = step("p2_candidates", lambda: page_candidates(service, control_root))
        report["steps"].append(cands)
        candidates = cands["payload"]
        by_path = {normcase(str(item.get("path", ""))): item for item in candidates}
        missing = [
            item["path"]
            for item in report["files"]
            if normcase(str(item["path"])) not in by_path
        ]
        if missing:
            raise RuntimeError(f"drill files missing from P2 candidates: {missing}")
        record_ids = [int(by_path[normcase(item["path"])]["record_id"]) for item in report["files"]]

        plan = step(
            "p2_plan",
            lambda: service.p2_plan(record_ids, apps_closed=True),
        )
        report["steps"].append(plan)
        if not plan["ok"] or plan["payload"].get("status") != "planned":
            raise RuntimeError(f"p2_plan failed: {plan}")
        report["plan"] = {
            "plan_id": plan["payload"].get("plan_id", ""),
            "count": (plan["payload"].get("summary") or {}).get("count", 0),
            "bytes": (plan["payload"].get("summary") or {}).get("bytes", 0),
        }
        if report["plan"]["count"] != len(report["files"]):
            raise RuntimeError(f"plan count mismatch: {report['plan']}")

        apply1 = step(
            "p2_quarantine_apply",
            lambda: service.p2_apply(plan["payload"]["plan_id"], apply=True),
        )
        report["steps"].append(apply1)
        if not apply1["ok"] or apply1["payload"].get("status") != "completed":
            raise RuntimeError(f"quarantine apply failed: {apply1}")
        if (apply1["payload"].get("summary") or {}).get("succeeded") != len(report["files"]):
            raise RuntimeError(f"quarantine apply count mismatch: {apply1['payload']}")
        if apply1["payload"].get("deleted_anything"):
            raise RuntimeError("quarantine must not report deleted_anything=true")
        entries = entries_under(service, control_root, status="quarantined")
        entry_ids = [str(entry["entry_id"]) for entry in entries]
        if len(entry_ids) != len(report["files"]):
            raise RuntimeError(f"quarantined entry count mismatch: {entry_ids}")
        entries_by_original = {
            normcase(str(entry.get("original_path", ""))): entry for entry in entries
        }
        for item in report["files"]:
            entry = entries_by_original.get(normcase(str(item["path"])))
            if entry is None:
                raise RuntimeError(f"no quarantined entry for {item['path']}")
            if Path(item["path"]).exists():
                raise RuntimeError(f"source still exists after quarantine: {item['path']}")
            target = Path(str(entry.get("quarantine_path", "")))
            if not target.is_file() or target.stat().st_size != item["size"]:
                raise RuntimeError(
                    f"quarantine target missing/size mismatch: {target} "
                    f"(expected {item['size']}, got "
                    f"{target.stat().st_size if target.is_file() else 'missing'})"
                )

        restore = step(
            "p2_restore_apply",
            lambda: service.p2_restore_entries(entry_ids, apply=True),
        )
        report["steps"].append(restore)
        if not restore["ok"] or restore["payload"].get("status") != "completed":
            raise RuntimeError(f"restore failed: {restore}")
        if (restore["payload"].get("summary") or {}).get("succeeded") != len(report["files"]):
            raise RuntimeError(f"restore count mismatch: {restore['payload']}")
        for item in report["files"]:
            path = Path(item["path"])
            if not path.is_file() or sha256_file(path) != item["sha256"]:
                raise RuntimeError(f"restored file hash mismatch: {path}")

        apply2 = step(
            "p2_quarantine_apply_again",
            lambda: service.p2_apply(plan["payload"]["plan_id"], apply=True),
        )
        report["steps"].append(apply2)
        if not apply2["ok"] or apply2["payload"].get("status") != "completed":
            raise RuntimeError(f"second quarantine failed: {apply2}")
        entries2 = entries_under(service, control_root, status="quarantined")
        entry_ids = [str(entry["entry_id"]) for entry in entries2]
        if len(entry_ids) != len(report["files"]):
            raise RuntimeError(f"second quarantine count mismatch: {entry_ids}")

        due = step("p2_due", service.p2_due)
        report["steps"].append(due)
        due_ids = [
            str(entry["entry_id"])
            for entry in due["payload"].get("entries", []) or []
            if is_under(str(entry.get("original_path", "")), str(control_root))
        ]
        if sorted(due_ids) != sorted(entry_ids):
            raise RuntimeError(f"due set mismatch: due={due_ids} entries={entry_ids}")

        release = step(
            "p2_release_apply",
            lambda: service.p2_release(entry_ids, confirm="释放", apply=True),
        )
        report["steps"].append(release)
        if not release["ok"] or release["payload"].get("status") != "completed":
            raise RuntimeError(f"release failed: {release}")
        released = int(release["payload"].get("bytes_released", 0) or 0)
        if not release["payload"].get("deleted_anything"):
            raise RuntimeError("release did not report deleted_anything=true")
        if released != sum(int(item["size"]) for item in report["files"]):
            raise RuntimeError(f"released bytes mismatch: {released}")
        report["deleted_anything"] = True
        report["released_bytes"] = released
        for item in report["files"]:
            if Path(item["path"]).exists():
                raise RuntimeError(f"source reappeared after release: {item['path']}")
        final_entries = {
            str(entry.get("entry_id")): entry
            for entry in entries_under(service, control_root)
        }
        not_purged = [
            final_entries.get(entry_id, {"entry_id": entry_id, "status": "missing"})
            for entry_id in entry_ids
            if final_entries.get(entry_id, {}).get("status") != "purged"
        ]
        if not_purged:
            raise RuntimeError(f"released entry status is not purged: {not_purged}")
        report["pass"] = True
    except Exception as exc:  # noqa: BLE001 - the report must record the failure
        report["failure"] = f"{type(exc).__name__}: {exc}"
        if service is not None and entry_ids:
            try:
                recovery = service.p2_restore_entries(entry_ids, apply=True)
                report["steps"].append(
                    {
                        "name": "failure_recovery_restore",
                        "ok": recovery.get("status") == "completed",
                        "error": "",
                        "duration_ms": 0,
                        "payload": recovery,
                    }
                )
            except Exception as recovery_exc:  # noqa: BLE001
                report["steps"].append(
                    {
                        "name": "failure_recovery_restore",
                        "ok": False,
                        "error": f"{type(recovery_exc).__name__}: {recovery_exc}",
                        "duration_ms": 0,
                        "payload": {},
                    }
                )
    finally:
        report["finished_at_utc"] = utc_now()
        sanitized = sanitize_report(report)
        report.clear()
        report.update(sanitized)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if report["pass"] and args.clean_empty_dirs:
            shutil.rmtree(control_root, ignore_errors=True)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P2.4 one-machine quarantine drill")
    parser.add_argument("--label", required=True, help="unique machine label, e.g. machine-1")
    parser.add_argument("--max-seconds", type=float, default=180.0)
    parser.add_argument("--max-files", type=int, default=500000)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--clean-empty-dirs", action="store_true")
    args = parser.parse_args(argv)
    if not args.label.strip():
        parser.error("--label must not be empty")
    report = run(args)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

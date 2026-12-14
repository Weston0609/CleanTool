"""Smoke-test an extracted embeddable package, including fail-closed rules.

Run from the build checkout:
  python tools/smoke_embeddable.py --dir release/CleanTool-0.9.4-p2.4-embed-win64

Checks:
1. packaged.json exists and the bundled python runs;
2. CLI --version matches packaged.json;
3. selfcheck is OK;
4. a damaged rules/manifest.json makes selfcheck fail (no catalog fallback);
5. restoring the manifest makes selfcheck pass again;
6. diagnostics emits the expected schema and deleted_anything=false.

The script restores the manifest byte-for-byte in a finally block.  It does
not touch user data, quarantine, or the release zip.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

RELEASE_FORBIDDEN = (
    "DRILL.md",
    "run-drill.bat",
    "verify-drills.bat",
    "生成测试文件.bat",
    "生成演练报告.bat",
    "定位演练文件.bat",
    "定位并隔离演练文件.bat",
    "测试工具说明.txt",
    "cleantool/test_helper.py",
    "reports",
    "tools",
)


def run(package: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONPATH", "CLEANTOOL_HOME", "CLEANTOOL_PACKAGED"):
        env.pop(key, None)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [str(package / "python.exe"), *args],
        cwd=str(package),
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=180,
    )


def _find_json_object(text: str, schema: str) -> dict | None:
    decoder = json.JSONDecoder()
    for start in (index for index, char in enumerate(text) if char == "{"):
        try:
            value, _ = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and value.get("schema") == schema:
            return value
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test an embeddable package")
    parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args(argv)
    package = args.dir.expanduser().resolve()
    result: dict[str, object] = {
        "schema": "cleantool.p2.embed_smoke.v1",
        "package": str(package),
        "deleted_anything": False,
        "checks": [],
    }
    errors: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        result["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            errors.append(f"{name}: {detail}")

    marker_path = package / "packaged.json"
    marker = {}
    if marker_path.is_file():
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"packaged.json invalid: {exc}")
    check("packaged_marker", marker_path.is_file(), str(marker_path))
    check("python_runtime", (package / "python.exe").is_file() and (package / "main.py").is_file())

    version = run(package, ["main.py", "--version"])
    expected = str(marker.get("tool_version", ""))
    check(
        "version",
        version.returncode == 0 and expected in version.stdout,
        version.stdout.strip() or version.stderr.strip(),
    )

    baseline = run(package, ["main.py", "selfcheck"])
    check(
        "selfcheck_ok",
        baseline.returncode == 0 and "selfcheck: OK" in baseline.stdout,
        baseline.stdout.strip()[-400:] or baseline.stderr.strip()[-400:],
    )

    manifest = package / "rules" / "manifest.json"
    backup = manifest.read_bytes() if manifest.is_file() else None
    if backup is None:
        check("manifest_present", False, str(manifest))
    else:
        try:
            manifest.write_text("{ broken", encoding="utf-8")
            broken = run(package, ["main.py", "selfcheck"])
            check(
                "broken_manifest_fails_closed",
                broken.returncode != 0 and "selfcheck: OK" not in broken.stdout,
                broken.stdout.strip()[-400:] or broken.stderr.strip()[-400:],
            )
        finally:
            manifest.write_bytes(backup)
        restored = run(package, ["main.py", "selfcheck"])
        check(
            "restored_manifest_ok",
            restored.returncode == 0 and "selfcheck: OK" in restored.stdout,
            restored.stdout.strip()[-400:] or restored.stderr.strip()[-400:],
        )

    diagnostics = run(package, ["main.py", "diagnostics", "--log-lines", "2", "--json"])
    payload = _find_json_object(diagnostics.stdout, "cleantool.diagnostics.v1")
    check(
        "diagnostics",
        isinstance(payload, dict)
        and payload.get("schema") == "cleantool.diagnostics.v1"
        and payload.get("deleted_anything") is False,
        "" if isinstance(payload, dict) else diagnostics.stdout[-400:] or diagnostics.stderr[-400:],
    )

    if marker.get("gui_included"):
        tk = run(package, ["-c", "import tkinter; print(tkinter.TkVersion)"])
        check("tkinter", tk.returncode == 0, tk.stdout.strip() or tk.stderr.strip()[-300:])

    if marker.get("release_build"):
        present = [name for name in RELEASE_FORBIDDEN if (package / name).exists()]
        check("release_no_test_tools", not present, ", ".join(present))

        policy_code = (
            "import json;"
            "from cleantool.p2 import load_policy, default_allowlist_path, inspect_environment;"
            "from cleantool.service import RuleService;"
            "env=inspect_environment({'ok': True, 'issues': [], 'warnings': [], 'details': {'smoke_check': True}});"
            "p=load_policy(RuleService().snapshot(), path=default_allowlist_path(), "
            "environment=env);"
            "print(json.dumps(p.status(), ensure_ascii=False))"
        )
        policy_run = run(package, ["-c", policy_code])
        policy_payload = _find_json_object(policy_run.stdout, "cleantool.p2.allowlist.v1")
        expected_rules_hash = ""
        try:
            expected_rules_hash = str(
                json.loads(manifest.read_text(encoding="utf-8")).get("rules_hash", "")
            )
        except Exception:  # noqa: BLE001
            pass
        check(
            "p2_policy_enabled",
            isinstance(policy_payload, dict)
            and policy_payload.get("enabled") is True
            and policy_payload.get("code") != "RULES_CHANGED",
            json.dumps(policy_payload, ensure_ascii=False)[:500]
            if isinstance(policy_payload, dict)
            else policy_run.stdout[-500:] or policy_run.stderr[-500:],
        )
        check(
            "p2_policy_rules_hash",
            isinstance(policy_payload, dict)
            and expected_rules_hash != ""
            and policy_payload.get("rules_hash") == expected_rules_hash,
            f"expected {expected_rules_hash!r}, got "
            f"{policy_payload.get('rules_hash') if isinstance(policy_payload, dict) else None!r}",
        )
        check(
            "p2_policy_entries",
            isinstance(policy_payload, dict) and policy_payload.get("entries") == 82,
            str(policy_payload.get("entries") if isinstance(policy_payload, dict) else None),
        )

    result["ok"] = not errors
    result["errors"] = errors
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())

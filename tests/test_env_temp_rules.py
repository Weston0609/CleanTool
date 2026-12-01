from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CUSTOM_TEMP = str(ROOT / "_env_temp_custom")


def _env(temp: str = CUSTOM_TEMP, localappdata: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["TEMP"] = temp
    env["TMP"] = temp
    env["PYTHONIOENCODING"] = "utf-8"
    if localappdata is not None:
        env["LOCALAPPDATA"] = localappdata
    return env


def _run(code: str, *, env: dict[str, str], args: list[str] | None = None) -> subprocess.CompletedProcess[str]:
    command = [sys.executable]
    if args is None:
        command += ["-c", code]
    else:
        command += args
    return subprocess.run(
        command,
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )


class EnvironmentDerivedTempRuleTests(unittest.TestCase):
    def test_user_temp_pattern_is_stable_with_custom_temp(self) -> None:
        code = (
            "import json;"
            "from cleantool.catalog import GREEN_RULES, ENV_DERIVED_RULE_IDS;"
            "print(json.dumps({"
            "'main': next(r.pattern for r in GREEN_RULES if r.id == 'GREEN-USER-TEMP'),"
            "'env': next((r.pattern for r in GREEN_RULES if r.id == 'GREEN-USER-TEMP-ENV'), None),"
            "'green': len(GREEN_RULES),"
            "'env_ids': sorted(ENV_DERIVED_RULE_IDS),"
            "}, ensure_ascii=False))"
        )
        proc = _run(code, env=_env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["main"], r"%LOCALAPPDATA%\Temp")
        self.assertIsNotNone(data["env"])
        self.assertEqual(data["green"], 98)
        self.assertEqual(data["env_ids"], ["GREEN-USER-TEMP-ENV"])

    def test_package_loads_with_temp_on_another_drive(self) -> None:
        code = (
            "from cleantool.rules_store import load_default_package;"
            "p = load_default_package(required=True);"
            "print(p.counts['green'], len(p.green_rules), p.version)"
        )
        proc = _run(code, env=_env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "97 97 p1.2-catalog-1")

    def test_selfcheck_succeeds_with_custom_temp(self) -> None:
        proc = _run("", env=_env(), args=["main.py", "selfcheck"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("selfcheck: OK", proc.stdout)
        self.assertIn("green=98", proc.stdout)
        self.assertIn("rules_version=p1.2-catalog-1", proc.stdout)

    def test_temp_ancestor_does_not_create_a_broad_green_rule(self) -> None:
        fake_local = str(ROOT / "_env_localappdata_ancestor")
        code = (
            "import json;"
            "from cleantool.catalog import GREEN_RULES;"
            "print(json.dumps({"
            "'main': next(r.pattern for r in GREEN_RULES if r.id == 'GREEN-USER-TEMP'),"
            "'env': next((r.pattern for r in GREEN_RULES if r.id == 'GREEN-USER-TEMP-ENV'), None),"
            "'green': len(GREEN_RULES),"
            "}, ensure_ascii=False))"
        )
        proc = _run(code, env=_env(temp=fake_local, localappdata=fake_local))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["main"], r"%LOCALAPPDATA%\Temp")
        self.assertIsNone(data["env"])
        self.assertEqual(data["green"], 97)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
import unittest
from pathlib import Path

from cleantool.resources import ResourceError, app_root, resource_path

ROOT = Path(__file__).resolve().parent.parent


class PackagedResourceTests(unittest.TestCase):
    def _temp_root(self) -> Path:
        base = ROOT / "tests" / "_p1tmp"
        base.mkdir(mode=0o777, exist_ok=True)
        root = base / ("pkgres-" + uuid.uuid4().hex[:10])
        root.mkdir(mode=0o777)
        return root

    def _run(self, root: Path, code: str) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop("PYTHONHOME", None)
        env["CLEANTOOL_HOME"] = str(root)
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=60,
        )

    def test_resource_path_cannot_escape_root(self) -> None:
        with self.assertRaises(ResourceError):
            resource_path("..", "outside.txt")

    def test_packaged_missing_manifest_does_not_fall_back(self) -> None:
        root = self._temp_root()
        try:
            (root / "packaged.json").write_text("{}\n", encoding="utf-8")
            result = self._run(
                root,
                "from cleantool.service import RuleService\n"
                "RuleService()\n",
            )
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn("rule manifest not found", result.stderr)
            self.assertIn("must not fall back", result.stderr)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_packaged_broken_manifest_fails_selfcheck(self) -> None:
        root = self._temp_root()
        try:
            (root / "packaged.json").write_text("{}\n", encoding="utf-8")
            shutil.copytree(ROOT / "rules", root / "rules")
            (root / "rules" / "manifest.json").write_text("{ broken", encoding="utf-8")
            result = self._run(root, "from cleantool.cli import main\nraise SystemExit(main(['selfcheck']))\n")
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertNotIn("selfcheck: OK", result.stdout)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_packaged_missing_allowlist_disables_cleanup(self) -> None:
        root = self._temp_root()
        try:
            (root / "packaged.json").write_text("{}\n", encoding="utf-8")
            shutil.copytree(ROOT / "rules", root / "rules")
            shutil.copytree(ROOT / "schemas", root / "schemas")
            code = (
                "import json\n"
                "from cleantool.service import RuleService\n"
                "from cleantool.p2 import load_policy\n"
                "s=RuleService().snapshot()\n"
                "p=load_policy(s, environment={'ok': True, 'issues': [], 'warnings': [], 'details': {}})\n"
                "print(json.dumps({'enabled': p.enabled, 'code': p.code}))\n"
            )
            result = self._run(root, code)
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout.strip().splitlines()[-1])
            self.assertFalse(payload["enabled"])
            self.assertEqual(payload["code"], "ALLOWLIST_MISSING")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_source_root_still_has_rules_and_allowlist(self) -> None:
        self.assertTrue((app_root() / "rules" / "manifest.json").is_file())
        self.assertTrue((app_root() / "release" / "p2_allowlist.json").is_file())


if __name__ == "__main__":
    unittest.main()

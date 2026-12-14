"""1.6.2 code-signing scope, governance metadata, and two-phase packaging tests."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cleantool.version import TOOL_VERSION

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_tool(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SigningScopeAndPrepTests(unittest.TestCase):
    def test_discover_signable_files_strictly_returns_only_root_cleantool_exe(self) -> None:
        sign_mod = _load_tool("sign_release_test", "tools/sign_release.py")
        with tempfile.TemporaryDirectory(prefix="ct-sign-scope-") as td_s:
            td = Path(td_s)
            (td / "CleanTool.exe").write_bytes(b"MZ-OWN")
            internal = td / "_internal"
            (internal / "tcl" / "dde1.4").mkdir(parents=True)
            (internal / "python.exe").write_bytes(b"MZ-PSF")
            (internal / "python312.dll").write_bytes(b"MZ-PSF")
            (internal / "vcruntime140.dll").write_bytes(b"MZ-MS")
            (internal / "tcl" / "dde1.4" / "tcldde14.dll").write_bytes(b"MZ-TCL")
            # Even a decoy CleanTool.exe placed under _internal must NEVER be selected
            (internal / "CleanTool.exe").write_bytes(b"MZ-DECOY")

            own = sign_mod.discover_own_signable_files(td)
            default_signable = sign_mod.discover_signable_files(td)
            all_pe = sign_mod.discover_all_pe_files(td)

            self.assertEqual([p.resolve() for p in own], [(td / "CleanTool.exe").resolve()])
            self.assertEqual(own, default_signable)
            self.assertEqual(len(all_pe), 6)

    def test_sign_files_rejects_third_party_or_internal_binaries(self) -> None:
        sign_mod = _load_tool("sign_release_guard", "tools/sign_release.py")
        with tempfile.TemporaryDirectory(prefix="ct-sign-guard-") as td_s:
            td = Path(td_s)
            (td / "_internal").mkdir()
            third_party = td / "_internal" / "python312.dll"
            third_party.write_bytes(b"MZ-PSF")
            res = sign_mod.sign_files([third_party], thumbprint="deadbeef", release_dir=td)
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "THIRD_PARTY_BINARY_FORBIDDEN")

            decoy = td / "_internal" / "CleanTool.exe"
            decoy.write_bytes(b"MZ-DECOY")
            res2 = sign_mod.sign_files([decoy], thumbprint="deadbeef", release_dir=td)
            self.assertFalse(res2["ok"])
            self.assertEqual(res2["code"], "THIRD_PARTY_BINARY_FORBIDDEN")

    def test_license_governance_docs_and_launcher_version_sync(self) -> None:
        lic = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("MIT License", lic)
        self.assertIn("Permission is hereby granted, free of charge", lic)

        cs_policy = (REPO_ROOT / "CODE_SIGNING.md").read_text(encoding="utf-8")
        self.assertIn("SignPath.io", cs_policy)
        self.assertIn("SignPath Foundation", cs_policy)
        self.assertIn("CleanTool.exe", cs_policy)
        self.assertIn("Weston0609", cs_policy)

        sec = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
        self.assertIn("Security Policy", sec)

        en_readme = (REPO_ROOT / "README.en.md").read_text(encoding="utf-8")
        self.assertIn("MIT License", en_readme)
        self.assertIn("CODE_SIGNING.md", en_readme)

        privacy = (REPO_ROOT / "docs" / "PRIVACY.md").read_text(encoding="utf-8")
        self.assertIn("English Summary", privacy)
        self.assertIn("user-stash", privacy)

        launcher = (REPO_ROOT / "tools" / "launcher_src.cs").read_text(encoding="utf-8")
        expected_prefix = ".".join(TOOL_VERSION.split("-")[0].split(".")[:3]) + "."
        self.assertIn(f'AssemblyVersion("{expected_prefix}', launcher)
        self.assertIn(f'AssemblyFileVersion("{expected_prefix}', launcher)

    def test_release_workflow_zero_pfx_and_signpath_ready(self) -> None:
        wf = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        # Zero private key / PFX secrets allowed in CI workflow
        self.assertNotIn("CLEANTOOL_SIGN_PFX", wf)
        self.assertNotIn("CLEANTOOL_SIGN_PASSWORD", wf)
        # SignPath cloud HSM action & origin verification wiring present
        self.assertIn("signpath/github-action-submit-signing-request", wf)
        self.assertIn("SIGNPATH_API_TOKEN", wf)
        self.assertIn("--prepare-only", wf)
        self.assertIn("--finalize-dir", wf)
        self.assertIn("verify-install", wf)

    def test_finalize_dir_recomputes_sha256sums_after_exe_replacement_and_enforces_require_signed(self) -> None:
        build_mod = _load_tool("build_embeddable_test", "tools/build_embeddable.py")
        with tempfile.TemporaryDirectory(prefix="ct-finalize-") as td_s:
            td = Path(td_s)
            stage_dir = td / "CleanTool-test-stage"
            out_release_dir = td / "out-release"
            out_release_dir.mkdir()
            (stage_dir / "_internal").mkdir(parents=True)
            exe = stage_dir / "CleanTool.exe"
            exe.write_bytes(b"UNSIGNED-V1")
            (stage_dir / "_internal" / "marker.txt").write_text("ok", encoding="utf-8")

            # Write stale SHA256SUMS, then simulate SignPath replacing CleanTool.exe
            build_mod.write_sha256sums(stage_dir)
            old_hash = build_mod.sha256_file(exe)
            exe.write_bytes(b"SIGNED-V2-DIFFERENT-BYTES")
            new_hash = build_mod.sha256_file(exe)
            self.assertNotEqual(old_hash, new_hash)

            with mock.patch.object(build_mod, "RELEASE_DIR", out_release_dir):
                # Fail-closed when --require-signed is passed on unsigned binary
                with self.assertRaises(SystemExit):
                    build_mod.main(["--release", "--finalize-dir", str(stage_dir), "--require-signed"])

                # Unsigned finalize succeeds when --require-signed is not set and recomputes SHA256SUMS
                rc = build_mod.main(["--release", "--finalize-dir", str(stage_dir)])
                self.assertEqual(rc, 0)

            sums_text = (stage_dir / "SHA256SUMS.txt").read_text(encoding="utf-8")
            self.assertIn(f"{new_hash}  CleanTool.exe", sums_text)
            self.assertNotIn(old_hash, sums_text)
            zip_file = out_release_dir / f"{build_mod.FINAL_NAME}.zip"
            sha_file = out_release_dir / f"{build_mod.FINAL_NAME}.zip.sha256"
            latest_file = out_release_dir / "latest.json"
            self.assertTrue(zip_file.is_file() and sha_file.is_file() and latest_file.is_file())
            latest = json.loads(latest_file.read_text(encoding="utf-8"))
            self.assertEqual(latest["latest_version"], TOOL_VERSION)
            self.assertEqual(latest["package_sha256"], f"sha256:{build_mod.sha256_file(zip_file)}")


if __name__ == "__main__":
    unittest.main()

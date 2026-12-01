from __future__ import annotations

import json
import shutil
import unittest
import uuid
from pathlib import Path

from cleantool.rollout import (
    ROLLOUT_SCHEMA,
    RolloutError,
    evaluate_rollout,
    load_manifest,
    machine_bucket,
    validate_manifest,
)


def _tmp_dir() -> Path:
    base = Path.cwd() / "build" / f"test-tmp-rollout-{uuid.uuid4().hex[:8]}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _manifest(**overrides) -> dict:
    base = {
        "schema": ROLLOUT_SCHEMA,
        "channel": "stable",
        "target_version": "1.7.0",
        "min_version": "1.5.0",
        "rollout_percent": 100,
        "package_sha256": "sha256:" + "a" * 64,
        "signed_required": True,
        "notes": "P5 rollout test",
    }
    base.update(overrides)
    return base


class RolloutTests(unittest.TestCase):
    def test_valid_manifest_and_deterministic_bucket(self) -> None:
        m = validate_manifest(_manifest(rollout_percent=50))
        self.assertEqual(m["channel"], "stable")
        b1 = machine_bucket("seed-xyz", salt="stable:1.7.0")
        b2 = machine_bucket("seed-xyz", salt="stable:1.7.0")
        self.assertEqual(b1, b2)
        self.assertTrue(0 <= b1 < 100)

    def test_invalid_percent_channel_and_hash_rejected(self) -> None:
        with self.assertRaises(RolloutError) as ctx:
            validate_manifest(_manifest(rollout_percent=101))
        self.assertEqual(ctx.exception.code, "ROLLOUT_PERCENT")
        with self.assertRaises(RolloutError) as ctx2:
            validate_manifest(_manifest(channel="nightly"))
        self.assertEqual(ctx2.exception.code, "ROLLOUT_CHANNEL")
        with self.assertRaises(RolloutError) as ctx3:
            validate_manifest(_manifest(package_sha256="bad"))
        self.assertEqual(ctx3.exception.code, "ROLLOUT_HASH")

    def test_evaluate_channel_version_pause_and_eligibility(self) -> None:
        # Eligible at 100%
        res = evaluate_rollout(_manifest(rollout_percent=100), current_version="1.6.0-p4", channel="stable", seed="s1")
        self.assertTrue(res["eligible"])
        self.assertEqual(res["code"], "ELIGIBLE")
        self.assertFalse(res["deleted_anything"])

        # Paused at 0%
        paused = evaluate_rollout(_manifest(rollout_percent=0), current_version="1.6.0-p4", channel="stable", seed="s1")
        self.assertFalse(paused["eligible"])
        self.assertEqual(paused["code"], "ROLLOUT_PAUSED")

        # Channel mismatch
        mismatch = evaluate_rollout(_manifest(channel="canary"), current_version="1.6.0-p4", channel="stable", seed="s1")
        self.assertFalse(mismatch["eligible"])
        self.assertEqual(mismatch["code"], "CHANNEL_MISMATCH")

        # Up to date
        uptodate = evaluate_rollout(_manifest(target_version="1.6.0"), current_version="1.6.0-p4", channel="stable", seed="s1")
        self.assertFalse(uptodate["eligible"])
        self.assertEqual(uptodate["code"], "UP_TO_DATE")

    def test_load_manifest_and_cli_registered(self) -> None:
        from cleantool.cli import build_parser

        self.assertIn("rollout-check", build_parser().format_help())
        td = _tmp_dir()
        try:
            p = td / "rollout.json"
            p.write_text(json.dumps(_manifest()), encoding="utf-8")
            loaded = load_manifest(p)
            self.assertEqual(loaded["target_version"], "1.7.0")
        finally:
            shutil.rmtree(td, ignore_errors=True)

    def test_sign_release_sha256sums_verifier(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("sign_release", Path("tools/sign_release.py"))
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        td = _tmp_dir()
        try:
            sample = td / "hello.txt"
            sample.write_bytes(b"hello")
            digest = mod._sha256_file(sample)
            (td / "SHA256SUMS.txt").write_text(f"{digest}  hello.txt\n", encoding="utf-8")
            check = mod.verify_sha256sums(td)
            self.assertTrue(check["present"])
            self.assertEqual(check["checked"], 1)
            self.assertEqual(check["mismatches"], [])
        finally:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import contextlib
import json
import shutil
import uuid
from pathlib import Path
from datetime import datetime, timedelta

import unittest

from cleantool.models import Rule, Tier
from cleantool.quarantine import QuarantineService
from cleantool.service import RuleService, ScanService
from cleantool.p4 import P4Service
from cleantool.settings import (
    DEFAULT_QUOTA_BYTES,
    DEFAULT_RETENTION_DAYS,
    SETTINGS_SCHEMA,
    load_settings,
    normalize,
    save_settings,
)


def _rule(rule_id: str, tier: Tier, pattern: str) -> Rule:
    green = tier == Tier.GREEN
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match="subtree",
        category="test",
        title=rule_id,
        explain="test",
        why="test",
        auto_select=green,
        deletable=green,
        p0_actionable=green,
    )


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("settings-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _service(
    root: Path,
    *,
    quota_bytes: int = 0,
    retention_days: int = 3,
    encryptor=None,
    decryptor=None,
):
    cache = root / "cache"
    cache.mkdir()
    green = _rule("TEST-GREEN", Tier.GREEN, str(cache))
    rules = RuleService([green], green_rules=[green], version="test-v1")
    svc = QuarantineService(
        rules,
        root=str(root / "quarantine"),
        retention_days=retention_days,
        quota_bytes=quota_bytes,
        encryptor=encryptor,
        decryptor=decryptor,
    )
    return svc, cache


class SettingsFileTests(unittest.TestCase):
    def test_missing_file_returns_defaults(self) -> None:
        with _temp_dir() as td:
            data = load_settings(str(td / "missing.json"))
            self.assertEqual(data["retention_days"], DEFAULT_RETENTION_DAYS)
            self.assertEqual(data["quota_bytes"], DEFAULT_QUOTA_BYTES)

    def test_roundtrip_persists_values(self) -> None:
        with _temp_dir() as td:
            target = td / "settings.json"
            save_settings(
                {"schema": SETTINGS_SCHEMA, "retention_days": 7, "quota_bytes": 1024},
                str(target),
            )
            data = load_settings(str(target))
            self.assertEqual(data["retention_days"], 7)
            self.assertEqual(data["quota_bytes"], 1024)

    def test_corrupt_file_returns_defaults(self) -> None:
        with _temp_dir() as td:
            target = td / "settings.json"
            target.write_text("{not json", encoding="utf-8")
            data = load_settings(str(target))
            self.assertEqual(data["retention_days"], DEFAULT_RETENTION_DAYS)
            self.assertEqual(data["quota_bytes"], DEFAULT_QUOTA_BYTES)

    def test_out_of_range_values_fall_back(self) -> None:
        data = normalize({"retention_days": 9999, "quota_bytes": -5})
        self.assertEqual(data["retention_days"], DEFAULT_RETENTION_DAYS)
        self.assertEqual(data["quota_bytes"], DEFAULT_QUOTA_BYTES)

    def test_numeric_strings_are_accepted(self) -> None:
        data = normalize({"retention_days": "7", "quota_bytes": "2048"})
        self.assertEqual(data["retention_days"], 7)
        self.assertEqual(data["quota_bytes"], 2048)


class QuarantineQuotaTests(unittest.TestCase):
    def test_quota_rejects_move_when_staging_is_full(self) -> None:
        with _temp_dir() as td:
            svc, cache = _service(td, quota_bytes=10)
            first = cache / "a.tmp"
            first.write_bytes(b"12345678")
            self.assertEqual(svc.quarantine_file(str(first), apply=True)["status"], "quarantined")
            second = cache / "b.tmp"
            second.write_bytes(b"12345678")
            result = svc.quarantine_file(str(second), apply=True)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(result["code"], "QUARANTINE_QUOTA_EXCEEDED")
            self.assertEqual(result["deleted_anything"], False)
            self.assertTrue(second.is_file(), "被拒绝的文件必须留在原处")
            self.assertIn("暂存上限", result["message"])
            capacity = svc.capacity()
            self.assertEqual(capacity["used_bytes"], 8)
            self.assertEqual(capacity["remaining_bytes"], 2)

    def test_zero_quota_means_unlimited(self) -> None:
        with _temp_dir() as td:
            svc, cache = _service(td, quota_bytes=0)
            for name in ("a.tmp", "b.tmp"):
                target = cache / name
                target.write_bytes(b"12345678")
                self.assertEqual(
                    svc.quarantine_file(str(target), apply=True)["status"], "quarantined"
                )
            self.assertTrue(svc.capacity()["unlimited"])

    def test_set_policy_raises_quota_and_retention_live(self) -> None:
        with _temp_dir() as td:
            svc, cache = _service(td, quota_bytes=10)
            first = cache / "a.tmp"
            first.write_bytes(b"12345678")
            svc.quarantine_file(str(first), apply=True)
            second = cache / "b.tmp"
            second.write_bytes(b"12345678")
            self.assertEqual(
                svc.quarantine_file(str(second), apply=True)["code"],
                "QUARANTINE_QUOTA_EXCEEDED",
            )
            svc.set_policy(quota_bytes=1024, retention_days=7)
            self.assertEqual(svc.retention_days, 7)
            self.assertEqual(svc.quarantine_file(str(second), apply=True)["status"], "quarantined")
            entry = svc.list_entries()["entries"][0]
            purge_after = datetime.fromisoformat(svc.purge_after_utc(entry))
            moved = datetime.fromisoformat(entry["moved_at"])
            self.assertGreaterEqual(purge_after - moved, timedelta(days=7))

    def test_restored_entries_do_not_count_against_quota(self) -> None:
        with _temp_dir() as td:
            svc, cache = _service(td, quota_bytes=10)
            first = cache / "a.tmp"
            first.write_bytes(b"12345678")
            svc.quarantine_file(str(first), apply=True)
            entry = svc.list_entries()["entries"][0]
            self.assertEqual(svc.restore(entry["entry_id"], apply=True)["status"], "restored")
            self.assertEqual(svc.capacity()["used_bytes"], 0)


class ServiceSettingsTests(unittest.TestCase):
    def test_service_reads_and_persists_settings(self) -> None:
        with _temp_dir() as td:
            settings_file = td / "settings.json"
            service = ScanService(
                quarantine_root=str(td / "quarantine"),
                settings_path=str(settings_file),
                load_cache=False,
            )
            data = service.quarantine_settings()
            self.assertEqual(data["retention_days"], DEFAULT_RETENTION_DAYS)
            self.assertEqual(data["quota_bytes"], DEFAULT_QUOTA_BYTES)

            updated = service.update_quarantine_settings(retention_days=7, quota_bytes=1024)
            self.assertEqual(updated["retention_days"], 7)
            self.assertEqual(updated["quota_bytes"], 1024)
            self.assertTrue(settings_file.is_file())

            reloaded = ScanService(
                quarantine_root=str(td / "quarantine"),
                settings_path=str(settings_file),
                load_cache=False,
            )
            self.assertEqual(reloaded.quarantine_settings()["retention_days"], 7)

    def test_invalid_values_are_rejected(self) -> None:
        with _temp_dir() as td:
            service = ScanService(
                quarantine_root=str(td / "quarantine"),
                settings_path=str(td / "settings.json"),
                load_cache=False,
            )
            with self.assertRaises(ValueError):
                service.update_quarantine_settings(retention_days=400)
            with self.assertRaises(ValueError):
                service.update_quarantine_settings(quota_bytes=-1)

    def test_update_quarantine_settings_preserves_uninstall_mode(self) -> None:
        with _temp_dir() as td:
            settings_file = td / "settings.json"
            service = ScanService(
                quarantine_root=str(td / "quarantine"),
                settings_path=str(settings_file),
                load_cache=False,
            )
            service.set_p4_mode("report")
            service.update_quarantine_settings(retention_days=7, quota_bytes=2048)
            self.assertEqual(load_settings(str(settings_file))["uninstall_mode"], "report")

    def test_disabling_encryption_still_allows_restoring_previously_encrypted_file(self) -> None:
        calls: list[str] = []
        with _temp_dir() as td:
            cache = td / "cache"
            cache.mkdir()
            green = _rule("TEST-GREEN", Tier.GREEN, str(cache))
            rs = RuleService([green], green_rules=[green], version="test-v1")
            service = ScanService(
                rules=rs,
                quarantine_root=str(td / "quarantine"),
                settings_path=str(td / "settings.json"),
                load_cache=False,
                quarantine_encrypt=True,
                quarantine_encryptor=lambda p: (calls.append("enc") or True, ""),
                quarantine_decryptor=lambda p: (calls.append("dec") or True, ""),
            )
            f = cache / "secret.tmp"
            f.write_bytes(b"payload")
            moved = service.quarantine_file(str(f), apply=True)
            self.assertEqual(moved["status"], "quarantined")
            # Now turn OFF encryption for new moves; restoring old encrypted file must still work.
            service.update_quarantine_settings(encrypt_quarantine=False)
            self.assertFalse(service.quarantine_settings()["encrypt_quarantine"])
            restored = service.restore_quarantine(moved["entry"]["entry_id"], apply=True)
            self.assertEqual(restored["status"], "restored", restored)
            self.assertEqual(calls, ["enc", "dec"])


class EncryptionTests(unittest.TestCase):
    def test_encrypt_and_decrypt_roundtrip(self) -> None:
        calls: list[tuple[str, str]] = []

        def enc(path: str):
            calls.append(("enc", path))
            return True, "ok"

        def dec(path: str):
            calls.append(("dec", path))
            return True, "ok"

        with _temp_dir() as td:
            svc, cache = _service(td, encryptor=enc, decryptor=dec)
            self.assertTrue(svc.encryption_enabled())
            target = cache / "a.tmp"
            target.write_bytes(b"12345678")
            result = svc.quarantine_file(str(target), apply=True)
            self.assertEqual(result["status"], "quarantined")
            self.assertEqual([kind for kind, _ in calls], ["enc"])
            listed = svc.list_entries()["entries"]
            self.assertTrue(listed[0]["encrypted"])
            restored = svc.restore(result["entry"]["entry_id"], apply=True)
            self.assertEqual(restored["status"], "restored")
            self.assertEqual([kind for kind, _ in calls], ["enc", "dec"])
            self.assertTrue(target.is_file())

    def test_encrypt_failure_keeps_copy_restorable(self) -> None:
        with _temp_dir() as td:
            svc, cache = _service(
                td, encryptor=lambda path: (False, "卷不支持 EFS"), decryptor=lambda p: (True, "")
            )
            target = cache / "a.tmp"
            target.write_bytes(b"12345678")
            result = svc.quarantine_file(str(target), apply=True)
            self.assertEqual(result["status"], "needs_review")
            self.assertEqual(result["code"], "ENCRYPT_FAILED")
            self.assertIn("EFS", result["message"])
            self.assertFalse(svc.list_entries()["entries"][0]["encrypted"])
            restored = svc.restore(result["entry"]["entry_id"], apply=True)
            self.assertEqual(restored["status"], "restored")

    def test_restore_without_decryptor_is_rejected(self) -> None:
        with _temp_dir() as td:
            svc, cache = _service(td, encryptor=lambda p: (True, ""))
            target = cache / "a.tmp"
            target.write_bytes(b"12345678")
            result = svc.quarantine_file(str(target), apply=True)
            svc.set_encryption(None, None)
            restored = svc.restore(result["entry"]["entry_id"], apply=True)
            self.assertEqual(restored["status"], "rejected")
            self.assertEqual(restored["code"], "ENCRYPTION_UNAVAILABLE")

    def test_decrypt_failure_is_rejected(self) -> None:
        with _temp_dir() as td:
            svc, cache = _service(
                td,
                encryptor=lambda p: (True, ""),
                decryptor=lambda p: (False, "密钥不可用"),
            )
            target = cache / "a.tmp"
            target.write_bytes(b"12345678")
            result = svc.quarantine_file(str(target), apply=True)
            restored = svc.restore(result["entry"]["entry_id"], apply=True)
            self.assertEqual(restored["status"], "rejected")
            self.assertEqual(restored["code"], "DECRYPT_FAILED")
            self.assertFalse(target.exists())

class UninstallModeTests(unittest.TestCase):
    def test_invalid_mode_falls_back_to_compare(self) -> None:
        self.assertEqual(normalize({"uninstall_mode": "bogus"})["uninstall_mode"], "compare")
        self.assertEqual(normalize({})["uninstall_mode"], "compare")
        self.assertEqual(normalize({"uninstall_mode": "report"})["uninstall_mode"], "report")

    def test_p4_service_records_mode(self) -> None:
        with _temp_dir() as td:
            svc = P4Service(
                state_dir=td / "p4",
                space_reader=lambda: (100 * 1024**3, 50 * 1024**3),
            )
            self.assertEqual(svc.uninstall_mode, "compare")
            svc.set_uninstall_mode("baseline")
            began = svc.uninstall_begin("Demo")
            self.assertEqual(began["uninstall_mode"], "baseline")
            self.assertIn("只记录基线", began["message"])
            svc.set_uninstall_mode("report")
            ended = svc.uninstall_end()
            self.assertEqual(ended["status"], "recorded")
            self.assertTrue(ended["report_suggested"])

    def test_service_persists_mode(self) -> None:
        with _temp_dir() as td:
            settings_file = td / "settings.json"
            service = ScanService(
                quarantine_root=str(td / "quarantine"),
                settings_path=str(settings_file),
                load_cache=False,
            )
            self.assertEqual(service.p4_mode()["uninstall_mode"], "compare")
            self.assertEqual(service.set_p4_mode("report")["uninstall_mode"], "report")
            reloaded = ScanService(
                quarantine_root=str(td / "quarantine"),
                settings_path=str(settings_file),
                load_cache=False,
            )
            self.assertEqual(reloaded.p4_mode()["uninstall_mode"], "report")
            with self.assertRaises(ValueError):
                service.set_p4_mode("nope")

    def test_baseline_mode_allows_multiple_baselines_without_wedging(self) -> None:
        with _temp_dir() as td:
            svc = P4Service(
                state_dir=td / "p4",
                space_reader=lambda: (100 * 1024**3, 50 * 1024**3),
                uninstall_mode="baseline",
            )
            first = svc.uninstall_begin("AppA")
            second = svc.uninstall_begin("AppB")
            self.assertEqual(first["status"], "recorded")
            self.assertEqual(second["status"], "recorded")

    def test_zero_quota_reports_none_remaining_and_aborted_does_not_use_quota(self) -> None:
        with _temp_dir() as td:
            svc, cache = _service(td, quota_bytes=0)
            self.assertIsNone(svc.capacity()["remaining_bytes"])
            # Write a fake aborted manifest and verify it does not count against quota.
            batch = Path(svc.root) / "batch-aborted"
            batch.mkdir(parents=True)
            (batch / "manifest.json").write_text(
                json.dumps({"entries": [{"entry_id": "x", "status": "aborted", "size": 999999}]}),
                encoding="utf-8",
            )
            self.assertEqual(svc.usage_bytes(), 0)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import contextlib
import hashlib
import json
import shutil
import unittest
import uuid
from pathlib import Path

from cleantool.consumer_gui import (
    DEV_CACHE_GUIDES,
    DEV_CACHE_MANAGERS,
    ConsumerCleanToolApp,
)
from cleantool.service import ScanService
from cleantool.updater import (
    UPDATE_MANIFEST_SCHEMA,
    UpdateError,
    build_latest_manifest,
    check_update,
    download_update,
    validate_update_manifest,
    verify_installation_integrity,
)


@contextlib.contextmanager
def _temp_dir():
    base = Path(__file__).resolve().parent / "_p1tmp"
    base.mkdir(mode=0o777, exist_ok=True)
    path = base / ("updater-" + uuid.uuid4().hex[:10])
    path.mkdir(mode=0o777)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class UpdaterManifestAndCheckTests(unittest.TestCase):
    def test_rejects_insecure_http_urls(self) -> None:
        raw = {
            "schema": UPDATE_MANIFEST_SCHEMA,
            "channel": "stable",
            "latest_version": "2.0.0",
            "package_sha256": _sha256_bytes(b"zip"),
            "download_url": "http://example.com/app.zip",
        }
        with self.assertRaises(UpdateError) as ctx:
            validate_update_manifest(raw)
        self.assertEqual(ctx.exception.code, "INSECURE_URL")

        res = check_update("http://example.com/latest.json")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "INSECURE_URL")

    def test_check_update_from_local_manifest_and_https_fetcher(self) -> None:
        payload = b"fake-release-zip-bytes"
        manifest = build_latest_manifest(
            version="2.0.0",
            package_filename="CleanTool-2.0.0-win64.zip",
            package_sha256=_sha256_bytes(payload),
            channel="stable",
            download_url="https://example.org/releases/CleanTool-2.0.0-win64.zip",
            release_page_url="https://example.org/releases/v2.0.0",
            notes="新增多项易用性改进",
        )
        with _temp_dir() as td:
            local_file = td / "latest.json"
            local_file.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

            # New version detected from local file
            res = check_update(str(local_file), current_version="1.6.0-p4", channel="stable", seed="fixed-seed")
            self.assertTrue(res["ok"])
            self.assertTrue(res["update_available"])
            self.assertEqual(res["status"], "update_available")
            self.assertEqual(res["latest_version"], "2.0.0")

            # Already up to date
            up = check_update(str(local_file), current_version="2.0.0", channel="stable", seed="fixed-seed")
            self.assertTrue(up["ok"])
            self.assertFalse(up["update_available"])
            self.assertEqual(up["code"], "UP_TO_DATE")

            # Channel mismatch
            mm = check_update(str(local_file), current_version="1.0.0", channel="beta", seed="fixed-seed")
            self.assertTrue(mm["ok"])
            self.assertFalse(mm["update_available"])
            self.assertEqual(mm["code"], "CHANNEL_MISMATCH")

            # Simulated HTTPS fetch (zero real network)
            raw_bytes = json.dumps(manifest).encode("utf-8")
            remote = check_update(
                "https://example.org/latest.json",
                current_version="1.6.0-p4",
                channel="stable",
                seed="fixed-seed",
                fetcher=lambda _u: raw_bytes,
            )
            self.assertTrue(remote["ok"])
            self.assertTrue(remote["update_available"])

    def test_download_update_verifies_sha256_and_discards_tampered_file(self) -> None:
        good_bytes = b"clean-zip-content-v2"
        manifest = build_latest_manifest(
            version="2.0.0",
            package_filename="CleanTool-2.0.0-win64.zip",
            package_sha256=_sha256_bytes(good_bytes),
            download_url="https://example.org/CleanTool-2.0.0-win64.zip",
        )
        with _temp_dir() as td:
            # Tampered download must fail and leave no file behind
            bad_dir = td / "bad"
            bad_res = download_update(manifest, bad_dir, downloader=lambda _u: b"tampered-bytes")
            self.assertFalse(bad_res["ok"])
            self.assertEqual(bad_res["code"], "HASH_MISMATCH")
            self.assertEqual(list(bad_dir.glob("*")), [])

            # Valid download succeeds and matches expected content
            ok_dir = td / "ok"
            ok_res = download_update(manifest, ok_dir, downloader=lambda _u: good_bytes)
            self.assertTrue(ok_res["ok"], ok_res)
            saved = Path(ok_res["saved_path"])
            self.assertTrue(saved.is_file())
            self.assertEqual(saved.read_bytes(), good_bytes)


class IntegrityAndServiceTests(unittest.TestCase):
    def test_verify_installation_integrity_detects_tampering(self) -> None:
        with _temp_dir() as td:
            f1 = td / "hello.txt"
            f1.write_text("original", encoding="utf-8")
            h1 = hashlib.sha256(f1.read_bytes()).hexdigest()
            (td / "SHA256SUMS.txt").write_text(f"{h1}  hello.txt\n", encoding="utf-8")

            ok = verify_installation_integrity(td)
            self.assertTrue(ok["sums_present"])
            self.assertTrue(ok["integrity_ok"])
            self.assertEqual(ok["checked_files"], 1)
            self.assertEqual(ok["mismatch_count"], 0)

            # Tamper with file
            f1.write_text("tampered!", encoding="utf-8")
            bad = verify_installation_integrity(td)
            self.assertFalse(bad["integrity_ok"])
            self.assertEqual(bad["mismatch_count"], 1)

    def test_service_update_settings_persist_and_validate(self) -> None:
        with _temp_dir() as td:
            settings_file = td / "settings.json"
            svc = ScanService(
                quarantine_root=str(td / "quarantine"),
                settings_path=str(settings_file),
                load_cache=False,
            )
            with self.assertRaises(ValueError):
                svc.set_update_settings(update_url="http://insecure.example/latest.json")

            updated = svc.set_update_settings(
                update_url="https://example.org/latest.json",
                update_channel="beta",
            )
            self.assertEqual(updated["update_url"], "https://example.org/latest.json")
            self.assertEqual(updated["update_channel"], "beta")

            # Updating quarantine retention preserves update_url/update_channel
            svc.update_quarantine_settings(retention_days=7)
            reloaded = ScanService(
                quarantine_root=str(td / "quarantine"),
                settings_path=str(settings_file),
                load_cache=False,
            )
            self.assertEqual(reloaded.update_settings()["update_url"], "https://example.org/latest.json")
            self.assertEqual(reloaded.update_settings()["update_channel"], "beta")
            self.assertEqual(reloaded.quarantine_settings()["retention_days"], 7)


class AdvancedGuidesAndUpdateTabUiTests(unittest.TestCase):
    def test_all_dev_cache_managers_have_beginner_guides(self) -> None:
        for mgr in DEV_CACHE_MANAGERS:
            self.assertIn(mgr, DEV_CACHE_GUIDES)
            guide = DEV_CACHE_GUIDES[mgr]
            self.assertTrue(guide["title"])
            self.assertTrue(guide["who"])
            self.assertTrue(guide["what"])
            self.assertTrue(guide["impact"])

    def test_settings_has_updates_tab_and_switches_dev_guides(self) -> None:
        with _temp_dir() as td:
            svc = ScanService(
                quarantine_root=str(td / "quarantine"),
                settings_path=str(td / "settings.json"),
                load_cache=False,
            )
            app = ConsumerCleanToolApp(service=svc, defer_probes=True)
            try:
                app.withdraw()
                app._select_section("settings")
                app.update_idletasks()
                tab_texts = [
                    app._settings_notebook.tab(tab_id, "text")
                    for tab_id in app._settings_notebook.tabs()
                ]
                self.assertEqual(tab_texts, ["常规设置", "高级工具", "版本与更新", "使用说明与隐私"])

                # Switch dev tool selection and verify plain-language guide updates
                app._dev_manager_var.set("pip")
                app._update_dev_guide_text()
                self.assertIn("Python", app._dev_guide_title_var.get())
                self.assertIn("谁会用到", app._dev_guide_body_var.get())

                app._dev_manager_var.set("pnpm")
                app._update_dev_guide_text()
                self.assertIn("pnpm", app._dev_guide_title_var.get())
            finally:
                app._on_close()


class AppIconAndShortcutTests(unittest.TestCase):
    def test_icon_exists_and_shortcut_creates_lnk_in_temp_dir(self) -> None:
        from cleantool.shortcuts import (
            create_desktop_shortcut,
            resolve_icon_path,
            resolve_launch_target,
        )

        icon = resolve_icon_path()
        self.assertIsNotNone(icon)
        raw = icon.read_bytes()
        # Standard ICO header starts with 00 00 01 00
        self.assertEqual(raw[:4], b"\x00\x00\x01\x00")
        target = resolve_launch_target()
        self.assertTrue(target["target_path"])

        with _temp_dir() as td:
            res = create_desktop_shortcut(override_dir=td)
            self.assertTrue(res["ok"], res)
            lnk = Path(res["path"])
            self.assertTrue(lnk.is_file())
            self.assertEqual(lnk.suffix.lower(), ".lnk")

    def test_verify_integrity_detects_parent_root_when_home_is_internal(self) -> None:
        import os

        with _temp_dir() as td:
            internal = td / "_internal"
            internal.mkdir()
            f = internal / "main.py"
            f.write_text("print('ok')\n", encoding="utf-8")
            h = hashlib.sha256(f.read_bytes()).hexdigest()
            (td / "SHA256SUMS.txt").write_text(f"{h}  _internal/main.py\n", encoding="utf-8")

            old_home = os.environ.get("CLEANTOOL_HOME")
            old_inst = os.environ.get("CLEANTOOL_INSTALL_DIR")
            try:
                os.environ["CLEANTOOL_HOME"] = str(internal)
                os.environ.pop("CLEANTOOL_INSTALL_DIR", None)
                rep = verify_installation_integrity()
                self.assertTrue(rep["sums_present"])
                self.assertTrue(rep["integrity_ok"])
                self.assertEqual(rep["checked_files"], 1)
            finally:
                if old_home is None:
                    os.environ.pop("CLEANTOOL_HOME", None)
                else:
                    os.environ["CLEANTOOL_HOME"] = old_home
                if old_inst is not None:
                    os.environ["CLEANTOOL_INSTALL_DIR"] = old_inst


if __name__ == "__main__":
    unittest.main()

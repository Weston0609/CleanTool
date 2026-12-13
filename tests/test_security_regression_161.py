"""Comprehensive security regression tests for CleanTool 1.6.1 (H0–H5, M1–M5).

All tests run strictly inside fresh TemporaryDirectory sandboxes and never
access or modify any real user profile directory or real system directory.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from cleantool.models import Rule, Tier
from cleantool.paths import normalize_path, try_normalize
from cleantool.purge import PurgeService, purge_user_stash_entry
from cleantool.quarantine import QuarantineService
from cleantool.service import RuleService, ScanService
from cleantool.user_stash import USER_STASH_SCHEMA, UserStashError, UserStashService


def _sha256(path: Path | str) -> str:
    h = hashlib.sha256()
    ext = ("\\\\?\\" + str(path)) if (os.name == "nt" and not str(path).startswith("\\\\?\\")) else str(path)
    with open(ext, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _rule(rule_id: str, tier: Tier, pattern: str, title: str = "") -> Rule:
    green = tier == Tier.GREEN
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match="subtree",
        category="system" if tier == Tier.RED else "temp",
        title=title or rule_id,
        explain=f"{title or rule_id} 说明",
        why="回归测试规则",
        auto_select=green,
        deletable=green,
        p0_actionable=green,
    )


def _create_junction(link_path: Path, target_path: Path) -> bool:
    if os.name != "nt":
        return False
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0 and os.path.lexists(link_path)


@contextlib.contextmanager
def _sandbox():
    td_obj = tempfile.TemporaryDirectory(prefix="cleantool-reg161-")
    td = Path(td_obj.name)
    try:
        yield td
    finally:
        # Detach any junctions first without touching targets
        for p in sorted(td.rglob("*"), reverse=True):
            try:
                ext = ("\\\\?\\" + str(p)) if os.name == "nt" else str(p)
                attrs = getattr(os.lstat(ext), "st_file_attributes", 0)
                if attrs & 0x400:
                    os.rmdir(ext)
                    continue
                if os.path.isfile(ext):
                    os.chmod(ext, 0o666)
            except OSError:
                pass
        try:
            td_obj.cleanup()
        except OSError:
            shutil.rmtree(td, ignore_errors=True)


def _build(td: Path):
    green_dir = td / "green_zone"
    red_dir = td / "red_zone"
    user_dir = td / "user_zone"
    for d in (green_dir, red_dir, user_dir):
        d.mkdir(parents=True, exist_ok=True)
    r_green = _rule("REG-GREEN", Tier.GREEN, str(green_dir), "测试绿色缓存")
    r_red = _rule("REG-RED", Tier.RED, str(red_dir), "测试红区核心")
    rules = RuleService([r_red, r_green], green_rules=[r_green], version="reg-1.6.1")
    svc = ScanService(
        rules=rules,
        index_dir=str(td / "index"),
        cache_path=str(td / "cache.json"),
        quarantine_root=str(td / "q_green"),
        quarantine_yellow_root=str(td / "q_yellow"),
        user_stash_root=str(td / "q_user"),
        settings_path=str(td / "settings.json"),
        p4_state_dir=str(td / "p4"),
        load_cache=False,
    )
    return svc, rules, green_dir, red_dir, user_dir


class SecurityRegression161Tests(unittest.TestCase):
    # ------------------------------------------------------------------
    # H0: Multi-layer nested NTFS Junction & Symlink protection
    # ------------------------------------------------------------------
    def test_h0_multi_layer_nested_junction_blocked_on_stash_and_purge(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows NTFS Junction test")
        with _sandbox() as td:
            svc, _, _, _, user_dir = _build(td)
            outside = td / "outside_precious"
            outside.mkdir()
            secret = outside / "do_not_delete.txt"
            secret.write_bytes(b"CRITICAL_EXTERNAL_USER_DATA")
            h_secret = _sha256(secret)

            # 3-level deep nested junction inside user_dir/top/mid/deep/junc
            top = user_dir / "top_folder"
            deep = top / "mid" / "deep"
            deep.mkdir(parents=True)
            (top / "normal.txt").write_bytes(b"normal")
            junc = deep / "nested_junc"
            self.assertTrue(_create_junction(junc, outside))

            # 1. Intake (stash_path) MUST refuse immediately
            sres = svc._user_stash.stash_path(str(top))
            self.assertEqual(sres["status"], "rejected")
            self.assertEqual(sres["code"], "REPARSE_DESCENDANT")
            self.assertTrue(top.is_dir())
            self.assertEqual(_sha256(secret), h_secret)

            # 2. Even if a legacy staged directory already contains a nested junction,
            #    purge_user_stash_entry MUST refuse before deleting ANY external file!
            legacy_eid = "usr-legacyjunc0001"
            legacy_dir = Path(svc._user_stash.root) / legacy_eid
            legacy_payload = legacy_dir / "payload"
            (legacy_payload / "sub").mkdir(parents=True)
            (legacy_payload / "inner.txt").write_bytes(b"inner")
            self.assertTrue(_create_junction(legacy_payload / "sub" / "escape_junc", outside))
            legacy_manifest = {
                "schema": USER_STASH_SCHEMA,
                "entry_id": legacy_eid,
                "kind": "dir",
                "original_path": str(user_dir / "legacy_orig"),
                "file_name": "legacy_orig",
                "stash_path": str(legacy_payload),
                "size": 5,
                "owner": "旧版目录",
                "what": "旧版暂存测试",
                "impact": "测试",
                "status": "quarantined",
                "moved_at": (datetime.now().astimezone() - timedelta(days=5)).isoformat(timespec="seconds"),
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "restored_at": "",
                "purged_at": "",
                "error": "",
            }
            svc._user_stash._write_manifest(legacy_dir, legacy_manifest)

            pres = purge_user_stash_entry(
                svc._user_stash,
                legacy_eid,
                apply=True,
                ignore_retention=True,
                allow_unverified_legacy=True,
            )
            self.assertEqual(pres["status"], "rejected")
            self.assertEqual(pres["code"], "REPARSE_DESCENDANT")
            self.assertFalse(pres["deleted_anything"])
            self.assertTrue(secret.is_file())
            self.assertEqual(_sha256(secret), h_secret)

    # ------------------------------------------------------------------
    # H1: Atomic non-overwriting restore (TOCTOU & concurrent restore)
    # ------------------------------------------------------------------
    def test_h1_toctou_race_cannot_overwrite_new_file_on_restore(self) -> None:
        with _sandbox() as td:
            svc, _, _, _, user_dir = _build(td)
            f = user_dir / "race.txt"
            f.write_bytes(b"OLD_STASHED_BYTES")
            h_old = _sha256(f)
            s = svc._user_stash.stash_path(str(f))
            self.assertEqual(s["status"], "quarantined")
            eid = s["entry"]["entry_id"]

            f.write_bytes(b"NEW_LIVE_USER_BYTES_MUST_SURVIVE")
            h_new = _sha256(f)
            real_lexists = os.path.lexists

            def fake_lexists(p):
                if os.path.normcase(str(p)).endswith(os.path.normcase("race.txt")):
                    return False
                return real_lexists(p)

            with mock.patch("cleantool.user_stash.os.path.lexists", side_effect=fake_lexists):
                r = svc._user_stash.restore(eid)

            self.assertEqual(r["status"], "rejected")
            self.assertEqual(r["code"], "TARGET_EXISTS")
            self.assertEqual(_sha256(f), h_new)
            self.assertEqual(_sha256(s["entry"]["stash_path"]), h_old)

    # ------------------------------------------------------------------
    # H2: Intent-first pending manifest, crash reconcile & orphan discovery
    # ------------------------------------------------------------------
    def test_h2_pending_reconcile_and_legacy_orphan_surfaced(self) -> None:
        with _sandbox() as td:
            svc, _, _, _, user_dir = _build(td)
            # 1. Pending move completed before finalize crash -> reconcile recovers safely
            f1 = user_dir / "after_move_crash.txt"
            f1.write_bytes(b"RECOVERABLE_PENDING_BYTES")
            h1 = _sha256(f1)
            s1 = svc._user_stash.stash_path(str(f1))
            eid1 = s1["entry"]["entry_id"]
            ed1, m1 = svc._user_stash.find_entry(eid1)
            m1["status"] = "pending"
            m1["moved_at"] = ""
            svc._user_stash._write_manifest(ed1, m1)

            # 2. Legacy hard-crash orphan without manifest.json
            orphan_dir = Path(svc._user_stash.root) / "usr-orphan000001"
            (orphan_dir / "payload").mkdir(parents=True)
            orphan_file = orphan_dir / "payload" / "precious.txt"
            orphan_file.write_bytes(b"ORPHAN_MUST_BE_VISIBLE_AND_KEPT")
            h_orphan = _sha256(orphan_file)

            rec = svc.reconcile_quarantine()
            self.assertFalse(rec["deleted_anything"])
            u_rec = rec["user_stash"]
            self.assertEqual(u_rec["orphan_count"], 1)
            self.assertEqual(u_rec["changed_entries"], 1)

            # Pending entry became quarantined with empty moved_at (not due!) and restores cleanly
            _, m1_after = svc._user_stash.find_entry(eid1)
            self.assertEqual(m1_after["status"], "quarantined")
            self.assertEqual(m1_after["moved_at"], "")
            self.assertFalse(svc._user_stash.is_purge_due(m1_after))
            r1 = svc.stash_restore([eid1])
            self.assertEqual(r1["status"], "completed")
            self.assertEqual(_sha256(f1), h1)

            # Orphan is visible in unified stash_list as needs_review & preserved untouched
            lst = svc.stash_list()
            orphan_items = [it for it in lst["items"] if it.get("orphan")]
            self.assertEqual(len(orphan_items), 1)
            self.assertEqual(orphan_items[0]["status"], "needs_review")
            self.assertFalse(orphan_items[0]["can_purge"])
            self.assertEqual(_sha256(orphan_file), h_orphan)

    # ------------------------------------------------------------------
    # H3, H4, H5: RED ancestor, restore reparse, tampered manifest RED restore
    # ------------------------------------------------------------------
    def test_h3_h4_h5_red_ancestor_reparse_restore_and_tampered_manifest(self) -> None:
        with _sandbox() as td:
            svc, _, green_dir, red_dir, user_dir = _build(td)

            # H3: Parent containing nested RED subtree is rejected
            parent = td / "holder"
            nested_red = parent / "sys_core"
            nested_red.mkdir(parents=True)
            (nested_red / "k.dll").write_bytes(b"CORE")
            r_nested = _rule("REG-NESTED-RED", Tier.RED, str(nested_red), "嵌套红区")
            r_green = _rule("REG-G2", Tier.GREEN, str(green_dir), "绿区")
            rules2 = RuleService([r_nested, r_green], green_rules=[r_green], version="reg-h3")
            u2 = UserStashService(rules2, root=str(td / "q_u2"))
            res_h3 = u2.stash_path(str(parent))
            self.assertEqual(res_h3["status"], "rejected")
            self.assertEqual(res_h3["code"], "PROTECTED_SYSTEM_ANCESTOR")
            self.assertTrue((nested_red / "k.dll").is_file())

            # H5: Tampered manifest original_path pointing into RED is rejected
            uf = user_dir / "legit.txt"
            uf.write_bytes(b"LEGIT_PAYLOAD")
            h_uf = _sha256(uf)
            s = svc._user_stash.stash_path(str(uf))
            eid = s["entry"]["entry_id"]
            ed, m = svc._user_stash.find_entry(eid)
            orig_bak = m["original_path"]
            m["original_path"] = str(red_dir / "evil.dll")
            svc._user_stash._write_manifest(ed, m)
            r_h5 = svc._user_stash.restore(eid)
            self.assertEqual(r_h5["status"], "rejected")
            self.assertEqual(r_h5["code"], "PROTECTED_SYSTEM")
            self.assertFalse((red_dir / "evil.dll").exists())
            self.assertEqual(_sha256(s["entry"]["stash_path"]), h_uf)

            # Restore manifest original_path and test H4 (parent replaced with Junction)
            if os.name == "nt":
                orig_p = user_dir / "sub_orig"
                orig_p.mkdir()
                m["original_path"] = str(orig_p / "legit.txt")
                svc._user_stash._write_manifest(ed, m)
                outside = td / "junc_outside"
                outside.mkdir()
                orig_p.rmdir()
                self.assertTrue(_create_junction(orig_p, outside))
                r_h4 = svc._user_stash.restore(eid)
                self.assertEqual(r_h4["status"], "rejected")
                self.assertEqual(r_h4["code"], "REPARSE")
                self.assertFalse((outside / "legit.txt").exists())
                self.assertEqual(_sha256(s["entry"]["stash_path"]), h_uf)
            else:
                m["original_path"] = orig_bak
                svc._user_stash._write_manifest(ed, m)

    # ------------------------------------------------------------------
    # M1, M2, M3, M4, M5: Manifest errors, partial purge, SHA-256, retention, trailing space
    # ------------------------------------------------------------------
    def test_m1_m2_m3_m4_m5_all_fixed(self) -> None:
        with _sandbox() as td:
            svc, _, green_dir, _, user_dir = _build(td)

            # M5: Trailing space path rejected by normalize_path and services
            gf = green_dir / "ok.tmp"
            gf.write_bytes(b"SPACE_TEST")
            h_gf = _sha256(gf)
            norm, err = try_normalize(str(gf) + " ")
            self.assertIsNone(norm)
            self.assertIn("dot/space", str(err))
            qr = svc._quarantine.quarantine_file(str(gf) + " ", apply=True)
            self.assertEqual(qr["status"], "rejected")
            self.assertEqual(_sha256(gf), h_gf)
            ur = svc.user_stash_items([str(gf) + " "])
            self.assertEqual(ur["stashed"], 0)
            self.assertEqual(_sha256(gf), h_gf)

            # M4: purge_user_stash_entry defaults to ignore_retention=False
            uf = user_dir / "m4.txt"
            uf.write_bytes(b"UNEXPIRED_USER_FILE")
            h_uf = _sha256(uf)
            su = svc._user_stash.stash_path(str(uf))
            eid = su["entry"]["entry_id"]
            p_def = purge_user_stash_entry(svc._user_stash, eid, apply=True)
            self.assertEqual(p_def["status"], "rejected")
            self.assertEqual(p_def["code"], "RETENTION_NOT_DUE")
            self.assertEqual(_sha256(su["entry"]["stash_path"]), h_uf)

            # M3: Tampered payload caught by SHA-256 on restore & purge
            sp = Path(su["entry"]["stash_path"])
            orig_bytes = sp.read_bytes()
            sp.write_bytes(b"TAMPERED_SAME_LEN!!")
            r_tamper = svc._user_stash.restore(eid)
            self.assertEqual(r_tamper["status"], "rejected")
            self.assertEqual(r_tamper["code"], "HASH_MISMATCH")
            p_tamper = purge_user_stash_entry(svc._user_stash, eid, apply=True, ignore_retention=True)
            self.assertEqual(p_tamper["status"], "rejected")
            self.assertEqual(p_tamper["code"], "HASH_MISMATCH")
            sp.write_bytes(orig_bytes)

            # M1: Manifest finalize failure on restore is NOT swallowed
            with mock.patch.object(
                svc._user_stash, "_write_manifest", side_effect=UserStashError("MANIFEST_WRITE_FAILED", "disk full")
            ):
                r_m1 = svc._user_stash.restore(eid)
            self.assertEqual(r_m1["status"], "needs_review")
            self.assertEqual(r_m1["code"], "MANIFEST_FINALIZE_FAILED")
            self.assertEqual(_sha256(uf), h_uf)

            # M2: Partial directory purge transitions status to needs_review
            pdir = user_dir / "partial_dir"
            pdir.mkdir()
            (pdir / "a_free.bin").write_bytes(b"free")
            (pdir / "z_locked.bin").write_bytes(b"locked_bytes")
            h_locked = _sha256(pdir / "z_locked.bin")
            sp_res = svc._user_stash.stash_path(str(pdir))
            peid = sp_res["entry"]["entry_id"]
            locked_in_stash = Path(sp_res["entry"]["stash_path"]) / "z_locked.bin"
            with open(locked_in_stash, "rb"):
                pm2 = purge_user_stash_entry(svc._user_stash, peid, apply=True, ignore_retention=True)
            self.assertEqual(pm2["status"], "needs_review")
            self.assertEqual(pm2["code"], "PARTIAL_PURGE_FAILED")
            self.assertTrue(pm2["deleted_anything"])
            _, m_after = svc._user_stash.find_entry(peid)
            self.assertEqual(m_after["status"], "needs_review")
            self.assertEqual(_sha256(locked_in_stash), h_locked)

    # ------------------------------------------------------------------
    # Legacy 1.6.0-p4 compatibility (no auto-delete, no fabricated hash)
    # ------------------------------------------------------------------
    def test_legacy_v1_stash_compatibility_and_review_gate(self) -> None:
        with _sandbox() as td:
            svc, _, _, _, user_dir = _build(td)
            legacy_eid = "usr-legacyv100001"
            legacy_dir = Path(svc._user_stash.root) / legacy_eid
            legacy_dir.mkdir(parents=True)
            payload = legacy_dir / "payload"
            payload.write_bytes(b"LEGACY_USER_IMPORTANT_DATA")
            h_leg = _sha256(payload)
            orig_target = user_dir / "legacy_doc.txt"
            past = (datetime.now().astimezone() - timedelta(days=10)).isoformat(timespec="seconds")
            manifest = {
                "schema": USER_STASH_SCHEMA,
                "entry_id": legacy_eid,
                "kind": "file",
                "original_path": str(orig_target),
                "file_name": "legacy_doc.txt",
                "stash_path": str(payload),
                "size": len(b"LEGACY_USER_IMPORTANT_DATA"),
                "owner": "旧版用户文件",
                "what": "1.6.0-p4 暂存",
                "impact": "测试",
                "status": "quarantined",
                "moved_at": past,
                "updated_at": past,
                "restored_at": "",
                "purged_at": "",
                "error": "",
            }
            svc._user_stash._write_manifest(legacy_dir, manifest)

            # 1. Listing marks it legacy_unverified, NEVER fabricates sha256, and excludes from auto expired purge
            lst = svc.stash_list()
            self.assertEqual(lst["total_count"], 1)
            row = lst["items"][0]
            self.assertEqual(row["integrity_status"], "legacy_unverified")
            self.assertFalse(row["can_purge"])
            _, disk_m = svc._user_stash.find_entry(legacy_eid)
            self.assertNotIn("sha256", disk_m)

            # 2. Automatic expired purge MUST NOT delete legacy unverified entry
            exp = svc.stash_purge_expired(confirm_permanent=True)
            self.assertEqual(exp["purged"], 0)
            self.assertEqual(_sha256(payload), h_leg)

            # 3. Default restore rejects until explicit review confirmation
            r_deny = svc.stash_restore([legacy_eid])
            self.assertEqual(r_deny["restored"], 0)
            self.assertEqual(r_deny["items"][0]["code"], "LEGACY_UNVERIFIED_REVIEW_REQUIRED")
            self.assertEqual(_sha256(payload), h_leg)

            # 4. Confirmed legacy restore succeeds cleanly with exact SHA-256
            r_ok = svc.stash_restore([legacy_eid], allow_unverified_legacy=True)
            self.assertEqual(r_ok["status"], "completed")
            self.assertEqual(r_ok["restored"], 1)
            self.assertEqual(_sha256(orig_target), h_leg)

    # ------------------------------------------------------------------
    # Real Cross-Volume test (C: vs D:)
    # ------------------------------------------------------------------
    def test_real_cross_volume_rejected_with_zero_mutation(self) -> None:
        if os.name != "nt" or not (Path("C:\\").exists() and Path("D:\\").exists()):
            self.skipTest("Requires both C: and D: drives on Windows")
        d_tmp_obj = tempfile.TemporaryDirectory(prefix="cleantool-xvol-d-", dir="D:\\")
        try:
            with _sandbox() as td_c:
                # Ensure td_c and d_tmp are actually on different volumes
                d_dir = Path(d_tmp_obj.name)
                if os.stat(td_c).st_dev == os.stat(d_dir).st_dev:
                    self.skipTest("Temp dir and D: are on the same volume")
                svc, _, _, _, _ = _build(td_c)
                src_d = d_dir / "cross_vol_file.dat"
                src_d.write_bytes(b"CROSS_VOLUME_DATA_MUST_NOT_MOVE")
                h0 = _sha256(src_d)

                res_u = svc._user_stash.stash_path(str(src_d))
                self.assertEqual(res_u["status"], "rejected")
                self.assertEqual(res_u["code"], "CROSS_VOLUME")
                self.assertTrue(src_d.is_file())
                self.assertEqual(_sha256(src_d), h0)
        finally:
            d_tmp_obj.cleanup()

    # ------------------------------------------------------------------
    # Long path (>260 chars) & large directory (1,500 files)
    # ------------------------------------------------------------------
    def test_long_path_and_large_directory_stash_restore_purge(self) -> None:
        with _sandbox() as td:
            svc, _, _, _, user_dir = _build(td)
            # 1. >300-char deep nested path inside temp dir
            deep = user_dir / "lp_root"
            cur = deep
            for i in range(12):
                cur = cur / f"long_segment_folder_name_{i:02d}_abcdefghij"
            ext_cur = ("\\\\?\\" + str(cur)) if os.name == "nt" else str(cur)
            os.makedirs(ext_cur, exist_ok=True)
            deep_file = cur / "deep_payload.bin"
            self.assertGreater(len(str(deep_file)), 280)
            ext_file = ("\\\\?\\" + str(deep_file)) if os.name == "nt" else str(deep_file)
            with open(ext_file, "wb") as fh:
                fh.write(b"LONG_PATH_PAYLOAD_VERIFY")
            h_deep = _sha256(deep_file)

            s_lp = svc._user_stash.stash_path(str(deep))
            self.assertEqual(s_lp["status"], "quarantined", s_lp)
            r_lp = svc._user_stash.restore(s_lp["entry"]["entry_id"])
            self.assertEqual(r_lp["status"], "restored", r_lp)
            self.assertEqual(_sha256(deep_file), h_deep)

            # 2. Large directory (1,500 files)
            big = user_dir / "large_1500"
            big.mkdir()
            sample_hashes = {}
            for i in range(1500):
                p = big / f"f_{i:04d}.dat"
                data = f"file-content-{i:04d}".encode("utf-8")
                p.write_bytes(data)
                if i in (0, 750, 1499):
                    sample_hashes[i] = hashlib.sha256(data).hexdigest()

            s_big = svc._user_stash.stash_path(str(big))
            self.assertEqual(s_big["status"], "quarantined")
            self.assertEqual(s_big["entry"]["file_count"], 1500)
            r_big = svc._user_stash.restore(s_big["entry"]["entry_id"])
            self.assertEqual(r_big["status"], "restored")
            for idx, exp_h in sample_hashes.items():
                self.assertEqual(_sha256(big / f"f_{idx:04d}.dat"), exp_h)
            # Re-stash & purge
            s_big2 = svc._user_stash.stash_path(str(big))
            p_big = purge_user_stash_entry(svc._user_stash, s_big2["entry"]["entry_id"], apply=True, ignore_retention=True)
            self.assertEqual(p_big["status"], "purged")
            self.assertFalse(Path(s_big2["entry"]["stash_path"]).exists())

    # ------------------------------------------------------------------
    # Concurrent threads & multi-process simultaneous restore race
    # ------------------------------------------------------------------
    def test_concurrent_threads_and_multiprocess_restore_safety(self) -> None:
        with _sandbox() as td:
            svc, _, _, _, user_dir = _build(td)
            f = user_dir / "mp_target.bin"
            f.write_bytes(b"MULTIPROC_CONCURRENT_DATA_" * 200)
            h0 = _sha256(f)
            s = svc._user_stash.stash_path(str(f))
            eid = s["entry"]["entry_id"]

            # Launch 2 separate OS Python processes racing to restore the exact same entry_id
            worker_code = (
                "import json, sys; "
                "from cleantool.models import Rule, Tier; "
                "from cleantool.service import RuleService; "
                "from cleantool.user_stash import UserStashService; "
                "td, eid = sys.argv[1], sys.argv[2]; "
                "rg = Rule(id='G', tier=Tier.GREEN, pattern=td + '\\\\green_zone', match='subtree', "
                "category='temp', title='G', explain='G', why='G', auto_select=True, deletable=True, p0_actionable=True); "
                "rr = Rule(id='R', tier=Tier.RED, pattern=td + '\\\\red_zone', match='subtree', "
                "category='system', title='R', explain='R', why='R', auto_select=False, deletable=False, p0_actionable=False); "
                "u = UserStashService(RuleService([rr, rg], green_rules=[rg]), root=td + '\\\\q_user'); "
                "print(json.dumps(u.restore(eid), ensure_ascii=False))"
            )
            p1 = subprocess.Popen([sys.executable, "-c", worker_code, str(td), eid], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            p2 = subprocess.Popen([sys.executable, "-c", worker_code, str(td), eid], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out1, _ = p1.communicate(timeout=30)
            out2, _ = p2.communicate(timeout=30)
            r1 = json.loads(out1.strip())
            r2 = json.loads(out2.strip())
            statuses = sorted([r1["status"], r2["status"]])
            self.assertIn("restored", statuses)
            self.assertEqual(statuses.count("restored"), 1)
            self.assertTrue(f.is_file())
            self.assertEqual(_sha256(f), h0)

            # In-process concurrent thread clicks on ScanService.stash_restore
            f2 = user_dir / "thr_target.bin"
            f2.write_bytes(b"THREAD_CONCURRENT_DATA")
            h2 = _sha256(f2)
            s2 = svc._user_stash.stash_path(str(f2))
            eid2 = s2["entry"]["entry_id"]
            results: list[dict] = []
            barrier = threading.Barrier(4)

            def _worker():
                barrier.wait()
                results.append(svc.stash_restore([eid2]))

            threads = [threading.Thread(target=_worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15)
            self.assertEqual(sum(1 for r in results if r.get("restored") == 1), 1)
            self.assertTrue(f2.is_file())
            self.assertEqual(_sha256(f2), h2)

    # ------------------------------------------------------------------
    # Real EFS at-rest quarantine encryption & restore (when OS supports EFS)
    # ------------------------------------------------------------------
    def test_real_efs_quarantine_encrypt_decrypt_restore_hash(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows-only EFS test")
        from cleantool.qcrypt import decrypt_file, encrypt_file, encrypted_attribute, probe as probe_efs

        with _sandbox() as td:
            probe = probe_efs(str(td), force=True)
            if not probe.get("available"):
                self.skipTest(f"EFS not supported on this Windows edition/volume: {probe.get('reason')}")
            green_dir = td / "efs_green"
            green_dir.mkdir()
            f = green_dir / "secret.tmp"
            f.write_bytes(b"EFS_TEMP_SANDBOX_CONTENT_" * 120)
            h0 = _sha256(f)
            rg = _rule("REG-EFS-G", Tier.GREEN, str(green_dir), "EFS 绿区")
            q = QuarantineService(
                RuleService([rg], green_rules=[rg], version="reg-efs"),
                root=str(td / "efs_q"),
                encryptor=encrypt_file,
                decryptor=decrypt_file,
            )
            qr = q.quarantine_file(str(f), apply=True)
            self.assertEqual(qr["status"], "quarantined", qr)
            qp = qr["entry"]["quarantine_path"]
            self.assertTrue(encrypted_attribute(qp))
            rr = q.restore(qr["entry"]["entry_id"], apply=True)
            self.assertEqual(rr["status"], "restored", rr)
            self.assertFalse(encrypted_attribute(str(f)))
            self.assertEqual(_sha256(f), h0)

    # ------------------------------------------------------------------
    # GUI recovery zone surfaces legacy unverified & orphan entries safely
    # ------------------------------------------------------------------
    def test_gui_stash_view_displays_legacy_and_orphan_entries_without_loss(self) -> None:
        from cleantool.consumer_gui import ConsumerCleanToolApp

        with _sandbox() as td:
            svc, _, _, _, user_dir = _build(td)
            # Legacy entry without sha256
            leg_dir = Path(svc._user_stash.root) / "usr-guilegacy0001"
            leg_dir.mkdir(parents=True)
            (leg_dir / "payload").write_bytes(b"LEGACY_GUI_DATA")
            svc._user_stash._write_manifest(
                leg_dir,
                {
                    "schema": USER_STASH_SCHEMA,
                    "entry_id": "usr-guilegacy0001",
                    "kind": "file",
                    "original_path": str(user_dir / "old.txt"),
                    "file_name": "old.txt",
                    "stash_path": str(leg_dir / "payload"),
                    "size": 15,
                    "owner": "旧版文件",
                    "what": "旧版暂存",
                    "impact": "需核对",
                    "status": "quarantined",
                    "moved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "restored_at": "",
                    "purged_at": "",
                    "error": "",
                },
            )
            # Crash orphan without manifest.json
            orp_dir = Path(svc._user_stash.root) / "usr-guiorphan0001"
            (orp_dir / "payload").mkdir(parents=True)
            (orp_dir / "payload" / "keep.txt").write_bytes(b"ORPHAN_GUI_DATA")

            app = ConsumerCleanToolApp(service=svc, defer_probes=True)
            try:
                app.withdraw()
                app._refresh_stash_view()
                app.update_idletasks()
                rows = app._stash_tree.get_children()
                self.assertEqual(len(rows), 2)
                labels = [app._stash_tree.item(r, "values")[5] for r in rows]
                self.assertTrue(any("旧版暂存" in lb for lb in labels), labels)
                self.assertTrue(any("需人工核对" in lb for lb in labels), labels)
            finally:
                app._on_close()


if __name__ == "__main__":
    unittest.main()

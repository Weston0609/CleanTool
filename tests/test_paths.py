from __future__ import annotations

import os
import unittest

from cleantool.catalog import RULES
from cleantool.models import Tier
from cleantool.paths import classify, glob_match, is_under, normalize_path


class PathTests(unittest.TestCase):
    def test_normalize_removes_dot_segments_and_trailing_slash(self) -> None:
        path = normalize_path(r"C:\Windows\Temp\..\Temp\\")
        self.assertEqual(path.lower(), r"c:\windows\temp")

    def test_normalize_removes_short_name_when_present(self) -> None:
        short = r"C:\Progra~1"
        if not os.path.exists(short):
            self.skipTest("C:\\Progra~1 not present")
        self.assertEqual(normalize_path(short).lower(), r"c:\program files")

    def test_component_boundary(self) -> None:
        self.assertTrue(is_under(r"C:\Windows\Temp\x.tmp", r"C:\Windows\Temp"))
        self.assertFalse(is_under(r"C:\Windows\TempX\x.tmp", r"C:\Windows\Temp"))
        self.assertFalse(is_under(r"C:\Windows\Tem", r"C:\Windows\Temp"))

    def test_glob_does_not_cross_component(self) -> None:
        self.assertTrue(glob_match(r"C:\A\thumbcache_1.db", r"C:\A\thumbcache_*.db"))
        self.assertFalse(glob_match(r"C:\A\sub\thumbcache_1.db", r"C:\A\thumbcache_*.db"))

    def test_temp_rule_matches_user_temp_not_sibling(self) -> None:
        self.assertEqual(classify(r"C:\Windows\Temp\x.tmp", RULES).tier, Tier.GREEN)
        self.assertEqual(classify(r"C:\Windows\TempX\x.tmp", RULES).tier, Tier.UNKNOWN)

    def test_unknown_is_protected(self) -> None:
        local_appdata = os.environ.get("LOCALAPPDATA", r"C:\Users\demo\AppData\Local")
        verdict = classify(rf"{local_appdata}\SomeRandomApp\data.bin", RULES)
        self.assertEqual(verdict.tier, Tier.UNKNOWN)
        self.assertFalse(verdict.deletable)
        self.assertFalse(verdict.auto_select)

    def test_trailing_dot_does_not_alias_temp(self) -> None:
        verdict = classify(r"C:\Windows\Temp.\x.tmp", RULES)
        self.assertEqual(verdict.tier, Tier.UNKNOWN)
        self.assertFalse(verdict.deletable)

    def test_red_beats_green_for_system32(self) -> None:
        verdict = classify(r"C:\Windows\System32\kernel32.dll", RULES)
        self.assertEqual(verdict.tier, Tier.RED)
        self.assertFalse(verdict.deletable)

    def test_alternate_data_stream_is_unknown(self) -> None:
        verdict = classify(r"C:\Windows\Temp\a.tmp:payload", RULES)
        self.assertEqual(verdict.tier, Tier.UNKNOWN)
        self.assertFalse(verdict.deletable)
        self.assertFalse(verdict.canonical_ok)

    def test_wildcard_path_is_not_treated_as_literal(self) -> None:
        verdict = classify(r"C:\Windows\Temp\*.tmp", RULES)
        self.assertEqual(verdict.tier, Tier.UNKNOWN)
        self.assertFalse(verdict.deletable)
        self.assertFalse(verdict.canonical_ok)

    def test_reparse_ancestor_is_reported_unknown(self) -> None:
        junction = r"C:\Users\All Users"
        if not os.path.exists(junction):
            self.skipTest("standard junction C:\\Users\\All Users not present")
        verdict = classify(junction, RULES)
        self.assertEqual(verdict.tier, Tier.UNKNOWN)
        self.assertFalse(verdict.deletable)
        self.assertIsNotNone(verdict.reparse_hit)

    def test_single_char_ads_and_trailing_dot_rejected(self) -> None:
        for raw in (
            r"C:\Windows\Temp\a:stream",
            r"C:\Windows\Temp\a:foo.",
            r"C:\Windows\Temp\a:<bad>",
        ):
            verdict = classify(raw, RULES)
            self.assertEqual(verdict.tier, Tier.UNKNOWN, raw)
            self.assertFalse(verdict.canonical_ok, raw)
            self.assertFalse(verdict.deletable, raw)

    def test_device_namespace_path_rejected(self) -> None:
        verdict = classify(r"\\.\C:\Windows\System32\cmd.exe", RULES)
        self.assertEqual(verdict.tier, Tier.UNKNOWN)
        self.assertFalse(verdict.canonical_ok)
        self.assertFalse(verdict.deletable)

    def test_short_name_parent_with_nonexistent_leaf_still_matches_red(self) -> None:
        if not os.path.exists(r"C:\Progra~1"):
            self.skipTest("C:\\Progra~1 not present")
        verdict = classify(r"C:\Progra~1\nonexistent_probe_xyz\a.bin", RULES, verify_reparse=False)
        self.assertEqual(verdict.tier, Tier.RED)
        self.assertFalse(verdict.deletable)


if __name__ == "__main__":
    unittest.main()

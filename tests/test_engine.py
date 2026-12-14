from __future__ import annotations

import unittest

from cleantool.engine import ENGINE, RiskEngine, self_check
from cleantool.models import Rule, Tier


def _rule(rule_id: str, tier: Tier, pattern: str, *, deletable: bool = False, auto: bool = False, p0: bool = False) -> Rule:
    return Rule(
        id=rule_id,
        tier=tier,
        pattern=pattern,
        match="subtree",
        category="test",
        title=rule_id,
        explain="test",
        why="test",
        auto_select=auto,
        deletable=deletable,
        p0_actionable=p0,
    )


class EngineTests(unittest.TestCase):
    def test_selfcheck(self) -> None:
        self_check()

    def test_red_beats_green(self) -> None:
        red = _rule("R", Tier.RED, r"C:\Test")
        green = _rule("G", Tier.GREEN, r"C:\Test\Cache", deletable=True, auto=True, p0=True)
        engine = RiskEngine([red, green])
        verdict = engine.classify(r"C:\Test\Cache\a.bin")
        self.assertEqual(verdict.tier, Tier.RED)
        self.assertFalse(verdict.deletable)
        self.assertFalse(verdict.auto_select)

    def test_green_requires_p0_actionable(self) -> None:
        green = _rule("G", Tier.GREEN, r"C:\Test\Cache", deletable=True, auto=True, p0=False)
        engine = RiskEngine([green])
        verdict = engine.classify(r"C:\Test\Cache\a.bin")
        self.assertEqual(verdict.tier, Tier.GREEN)
        self.assertFalse(verdict.deletable)
        self.assertFalse(verdict.auto_select)

    def test_yellow_beats_green(self) -> None:
        yellow = _rule("Y", Tier.YELLOW, r"C:\Test")
        green = _rule("G", Tier.GREEN, r"C:\Test\Cache", deletable=True, auto=True, p0=True)
        engine = RiskEngine([green, yellow])
        verdict = engine.classify(r"C:\Test\Cache\a.bin")
        self.assertEqual(verdict.tier, Tier.YELLOW)
        self.assertFalse(verdict.deletable)

    def test_unknown_with_no_rules(self) -> None:
        engine = RiskEngine([])
        verdict = engine.classify(r"C:\Anywhere\file.bin")
        self.assertEqual(verdict.tier, Tier.UNKNOWN)
        self.assertFalse(verdict.deletable)
        self.assertFalse(verdict.auto_select)

    def test_bad_path_is_unknown(self) -> None:
        verdict = ENGINE.classify("")
        self.assertEqual(verdict.tier, Tier.UNKNOWN)
        self.assertFalse(verdict.deletable)

    def test_representative_paths(self) -> None:
        import os

        user_profile = os.environ.get("USERPROFILE", r"C:\Users\demo")
        local_appdata = os.environ.get("LOCALAPPDATA", rf"{user_profile}\AppData\Local")
        probes = {
            r"C:\Windows\Temp\x.tmp": Tier.GREEN,
            r"C:\Windows\System32\kernel32.dll": Tier.RED,
            r"C:\Windows\WinSxS\x": Tier.RED,
            rf"{user_profile}\Documents\a.docx": Tier.RED,
            rf"{user_profile}\Downloads\a.exe": Tier.RED,
            r"C:\Program Files\App\a.exe": Tier.RED,
            r"C:\ProgramData\Package Cache\x": Tier.RED,
            r"C:\Windows\SoftwareDistribution\Download\x.cab": Tier.YELLOW,
            rf"{local_appdata}\Google\Chrome\User Data\Default\Cache\x": Tier.GREEN,
            rf"{local_appdata}\SomeRandomApp\data.bin": Tier.UNKNOWN,
        }
        for path, expected in probes.items():
            self.assertEqual(ENGINE.classify(path).tier, expected, path)


if __name__ == "__main__":
    unittest.main()

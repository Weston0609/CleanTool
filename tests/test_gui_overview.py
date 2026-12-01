from __future__ import annotations

import unittest

from cleantool.gui import tier_card_state


def _summary(**overrides):
    data = {
        "mode": "candidate",
        "scope_tiers": ["green"],
        "coverage": "partial",
        "by_tier": {
            "red": {"files": 0, "dirs": 0, "bytes": 0},
            "yellow": {"files": 0, "dirs": 0, "bytes": 0},
            "green": {"files": 2, "dirs": 1, "bytes": 2048},
            "unknown": {"files": 0, "dirs": 0, "bytes": 0},
        },
    }
    data.update(overrides)
    return data


class TierCardStateTests(unittest.TestCase):
    def test_unscanned_tier_is_not_rendered_as_zero(self) -> None:
        for tier in ("red", "yellow", "unknown"):
            with self.subTest(tier=tier):
                value, sub, muted = tier_card_state(tier, _summary())
                self.assertEqual(value, "未扫描")
                self.assertEqual(sub, "本次扫描不覆盖此区")
                self.assertTrue(muted)
                self.assertNotIn("0 B", value)

    def test_scanned_partial_tier_keeps_at_least_semantics(self) -> None:
        value, sub, muted = tier_card_state("green", _summary())
        self.assertTrue(value.startswith("≥ "))
        self.assertIn("2 文件", sub)
        self.assertIn("已测得下限", sub)
        self.assertFalse(muted)

    def test_scanned_zero_is_only_shown_when_scope_covers_it(self) -> None:
        summary = _summary(
            scope_tiers=["red", "yellow", "green", "unknown"],
            coverage="complete",
            by_tier={tier: {"files": 0, "dirs": 0, "bytes": 0} for tier in ("red", "yellow", "green", "unknown")},
        )
        value, sub, muted = tier_card_state("red", summary)
        self.assertEqual(value, "0 B")
        self.assertIn("0 文件", sub)
        self.assertFalse(muted)

    def test_missing_scope_does_not_invent_numbers(self) -> None:
        value, _sub, muted = tier_card_state("green", _summary(scope_tiers=None))
        self.assertEqual(value, "范围未知")
        self.assertTrue(muted)


if __name__ == "__main__":
    unittest.main()

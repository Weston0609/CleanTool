from __future__ import annotations

import unittest

from cleantool.catalog import (
    GREEN_RULES,
    OPERATIONS,
    RED_RULES,
    RULES,
    YELLOW_RULES,
    validate_catalog,
)
from cleantool.models import Tier
from cleantool.paths import classify, prepare_pattern


class CatalogTests(unittest.TestCase):
    def test_catalog_is_valid(self) -> None:
        self.assertEqual(validate_catalog(), [])

    def test_counts(self) -> None:
        self.assertEqual(len(RED_RULES), 66)
        self.assertEqual(len(YELLOW_RULES), 21)
        self.assertGreaterEqual(len(GREEN_RULES), 50)
        self.assertLessEqual(len(GREEN_RULES), 100)

    def test_every_rule_self_classifies(self) -> None:
        # A rule that cannot classify its own probe path is an unreachable or
        # mis-prioritized rule; this catches red/green/yellow collisions.
        for rule in RULES:
            probe = prepare_pattern(rule.pattern).replace("*", "Default").replace("?", "x")
            verdict = classify(probe, RULES)
            self.assertEqual(verdict.tier, rule.tier, f"{rule.id} probe={probe!r} -> {verdict.to_dict()}")
            self.assertEqual(verdict.rule_id, rule.id, f"{rule.id} probe={probe!r} -> {verdict.to_dict()}")

    def test_green_contract(self) -> None:
        for rule in GREEN_RULES:
            self.assertEqual(rule.tier, Tier.GREEN)
            self.assertTrue(rule.p0_actionable, rule.id)
            self.assertTrue(rule.deletable, rule.id)
            self.assertTrue(rule.auto_select, rule.id)

    def test_red_contract(self) -> None:
        for rule in RED_RULES:
            self.assertEqual(rule.tier, Tier.RED)
            self.assertFalse(rule.deletable, rule.id)
            self.assertFalse(rule.auto_select, rule.id)
            self.assertFalse(rule.p0_actionable, rule.id)

    def test_yellow_contract(self) -> None:
        for rule in YELLOW_RULES:
            self.assertEqual(rule.tier, Tier.YELLOW)
            self.assertFalse(rule.deletable, rule.id)
            self.assertFalse(rule.auto_select, rule.id)
            self.assertFalse(rule.p0_actionable, rule.id)

    def test_required_red_anchors(self) -> None:
        ids = {r.id for r in RED_RULES}
        for expected in (
            "RED-SYSTEM32",
            "RED-WINSXS",
            "RED-INSTALLER",
            "RED-DRIVERSTORE",
            "RED-PAGEFILE",
            "RED-SVI",
            "RED-PROGRAM-FILES",
            "RED-USER-DOCUMENTS",
            "RED-TENCENT-FILES",
            "RED-SSH",
            "RED-DEFENDER",
        ):
            self.assertIn(expected, ids)

    def test_required_green_anchors(self) -> None:
        ids = {r.id for r in GREEN_RULES}
        for expected in (
            "GREEN-USER-TEMP",
            "GREEN-CHROME-CACHE",
            "GREEN-EDGE-CACHE",
            "GREEN-CRASHDUMPS",
            "GREEN-THUMBCACHE",
            "GREEN-NVIDIA-DXCACHE",
        ):
            self.assertIn(expected, ids)

    def test_operations_are_not_p0_actionable(self) -> None:
        self.assertTrue(OPERATIONS)
        for operation in OPERATIONS:
            self.assertFalse(operation.p0_actionable, operation.id)


if __name__ == "__main__":
    unittest.main()

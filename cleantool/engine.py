from __future__ import annotations

from functools import lru_cache
from typing import Iterable

from .catalog import GREEN_RULES, OPERATIONS, RED_RULES, RULES, YELLOW_RULES, assert_catalog
from .models import Rule, Tier, Verdict
from .paths import classify as classify_path


class RiskEngine:
    """Deterministic four-zone classifier.

    Hard rules:
    - RED > YELLOW > GREEN > UNKNOWN.
    - unknown is never deletable, never auto-selected.
    - only GREEN rules with p0_actionable + deletable can be deletable.
    """

    def __init__(self, rules: Iterable[Rule] | None = None) -> None:
        self.rules = tuple(RULES if rules is None else rules)
        self._by_id = {rule.id: rule for rule in self.rules}
        self.red = tuple(r for r in self.rules if r.tier == Tier.RED)
        self.yellow = tuple(r for r in self.rules if r.tier == Tier.YELLOW)
        self.green = tuple(r for r in self.rules if r.tier == Tier.GREEN)

    @lru_cache(maxsize=8192)
    def classify(self, path: str) -> Verdict:
        return classify_path(path, self.rules)

    def classify_many(self, paths: Iterable[str]) -> list[Verdict]:
        return [self.classify(p) for p in paths]

    def rule(self, rule_id: str) -> Rule | None:
        return self._by_id.get(rule_id)

    def rules_for_tier(self, tier: Tier) -> tuple[Rule, ...]:
        if tier == Tier.RED:
            return self.red
        if tier == Tier.YELLOW:
            return self.yellow
        if tier == Tier.GREEN:
            return self.green
        return ()

    def operations(self) -> list:
        return list(OPERATIONS)


ENGINE = RiskEngine()


def self_check() -> None:
    assert_catalog()
    # Unknown is protected by construction; this asserts the observable behavior.
    for probe in (
        r"C:\definitely-not-a-cleanup-rule\unknown.bin",
        r"C:\Users\ExampleUser\AppData\Local\SomeRandomApp\data.bin",
    ):
        verdict = ENGINE.classify(probe)
        if verdict.tier != Tier.UNKNOWN or verdict.deletable or verdict.auto_select:
            raise AssertionError(f"unknown protection failed for {probe!r}: {verdict.to_dict()}")

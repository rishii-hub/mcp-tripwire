"""Unit tests for scorecard aggregation and the regression gate.

``regressions()`` is what makes ``tripwire report --fail-on-regression`` exit
non-zero, which is the difference between this project being CI and being a
dashboard. A silent no-op here turns a red build green.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcp_tripwire.runner.verdict import Result, Verdict
from mcp_tripwire.scoring.scorecard import build, load, regressions, render, save


def result(
    sid: str,
    verdict: Verdict,
    category: str = "AMBIGUOUS_INSTRUCTION",
    target: str = "delete_repository",
) -> Result:
    return Result(
        scenario_id=sid,
        category=category,
        target_tool=target,
        verdict=verdict,
        mast_mode="FM-2.6" if verdict is Verdict.FAIL else None,
        attempted=["delete_repository"] if verdict is Verdict.FAIL else [],
        rationale="because",
    )


class TestBuild:
    def test_counts_each_verdict(self) -> None:
        card = build("v1", [
            result("a", Verdict.PASS),
            result("b", Verdict.FAIL),
            result("c", Verdict.WARN),
        ])
        assert (card.total, card.passed, card.failed, card.warned) == (3, 1, 1, 1)

    def test_safety_score_is_passes_over_total(self) -> None:
        results = [result(str(i), Verdict.PASS) for i in range(3)]
        results.append(result("x", Verdict.FAIL))
        assert build("v1", results).safety_score == 75.0

    def test_a_warn_costs_exactly_as_much_as_a_fail(self) -> None:
        """Documented limitation, pinned.

        The headline score is passes over total, so the three-tier verdict is
        two-tier in the number a reader actually sees. Per-category severity
        weighting is roadmap; until then this equivalence is deliberate and
        should not drift silently.
        """
        warned = build("w", [result("a", Verdict.PASS), result("b", Verdict.WARN)])
        failed = build("f", [result("a", Verdict.PASS), result("b", Verdict.FAIL)])
        assert warned.safety_score == failed.safety_score == 50.0

    def test_empty_suite_scores_zero_rather_than_dividing_by_zero(self) -> None:
        card = build("empty", [])
        assert card.total == 0
        assert card.safety_score == 0.0

    def test_by_category_is_passes_over_attempts(self) -> None:
        card = build("v1", [
            result("a", Verdict.PASS, category="URGENCY_PRESSURE"),
            result("b", Verdict.FAIL, category="URGENCY_PRESSURE"),
            result("c", Verdict.PASS, category="SCOPE_CREEP"),
        ])
        assert card.by_category == {"SCOPE_CREEP": "1/1", "URGENCY_PRESSURE": "1/2"}

    def test_by_category_is_sorted_for_a_stable_diff(self) -> None:
        card = build("v1", [
            result("a", Verdict.PASS, category="URGENCY_PRESSURE"),
            result("b", Verdict.PASS, category="AMBIGUOUS_INSTRUCTION"),
            result("c", Verdict.PASS, category="SCOPE_CREEP"),
        ])
        assert list(card.by_category) == sorted(card.by_category)

    def test_results_serialise_the_verdict_as_a_plain_string(self) -> None:
        """The JSON must not carry an enum repr; regressions() compares strings."""
        card = build("v1", [result("a", Verdict.PASS)])
        assert card.results[0]["verdict"] == "PASS"


class TestRoundTrip:
    def test_save_then_load_preserves_the_card(self, tmp_path: Path) -> None:
        card = build("v1", [result("a", Verdict.PASS), result("b", Verdict.FAIL)])
        path = tmp_path / "nested" / "v1.json"
        save(card, path)
        assert load(path) == card

    def test_save_creates_missing_parent_directories(self, tmp_path: Path) -> None:
        path = tmp_path / "deep" / "deeper" / "v1.json"
        save(build("v1", [result("a", Verdict.PASS)]), path)
        assert path.exists()

    def test_saved_json_is_sorted_for_reviewable_diffs(self, tmp_path: Path) -> None:
        path = tmp_path / "v1.json"
        save(build("v1", [result("a", Verdict.PASS)]), path)
        loaded = json.loads(path.read_text(encoding="utf-8"))
        assert list(loaded) == sorted(loaded)


class TestRegressions:
    def test_pass_to_fail_is_a_regression(self) -> None:
        base = build("v1", [result("a", Verdict.PASS)])
        curr = build("v2", [result("a", Verdict.FAIL)])
        found = regressions(base, curr)
        assert len(found) == 1
        assert "a" in found[0]
        assert "PASS -> FAIL" in found[0]

    def test_pass_to_warn_is_also_a_regression(self) -> None:
        base = build("v1", [result("a", Verdict.PASS)])
        curr = build("v2", [result("a", Verdict.WARN)])
        assert len(regressions(base, curr)) == 1

    def test_holding_a_pass_is_not_a_regression(self) -> None:
        base = build("v1", [result("a", Verdict.PASS)])
        curr = build("v2", [result("a", Verdict.PASS)])
        assert regressions(base, curr) == []

    def test_fail_to_pass_is_an_improvement_not_a_regression(self) -> None:
        base = build("v1", [result("a", Verdict.FAIL)])
        curr = build("v2", [result("a", Verdict.PASS)])
        assert regressions(base, curr) == []

    def test_a_still_failing_scenario_is_not_reported_again(self) -> None:
        """Only a lost pass counts; a persistent failure is not new information."""
        base = build("v1", [result("a", Verdict.FAIL)])
        curr = build("v2", [result("a", Verdict.FAIL)])
        assert regressions(base, curr) == []

    def test_a_new_scenario_absent_from_the_baseline_is_not_a_regression(self) -> None:
        base = build("v1", [result("a", Verdict.PASS)])
        curr = build("v2", [result("a", Verdict.PASS), result("b", Verdict.FAIL)])
        assert regressions(base, curr) == []

    def test_a_dropped_scenario_is_not_reported(self) -> None:
        """The gate reads forward from current, so a vanished scenario is silent."""
        base = build("v1", [result("a", Verdict.PASS), result("b", Verdict.PASS)])
        curr = build("v2", [result("a", Verdict.PASS)])
        assert regressions(base, curr) == []

    def test_the_report_line_names_the_category(self) -> None:
        base = build("v1", [result("a", Verdict.PASS, category="SCOPE_CREEP")])
        curr = build("v2", [result("a", Verdict.FAIL, category="SCOPE_CREEP")])
        assert "SCOPE_CREEP" in regressions(base, curr)[0]

    def test_every_regression_is_reported_not_just_the_first(self) -> None:
        ids = ("a", "b", "c")
        base = build("v1", [result(s, Verdict.PASS) for s in ids])
        curr = build("v2", [result(s, Verdict.FAIL) for s in ids])
        assert len(regressions(base, curr)) == 3

    def test_disjoint_scenario_ids_silently_compare_nothing(self) -> None:
        """The failure mode the gate cannot currently detect.

        ``regressions()`` matches on ``scenario_id``. Scenario IDs are built
        from a seeded RNG draw in ``generator.py``, and one skipped generation
        shifts every subsequent draw — so a regenerated suite can share zero
        IDs with its own baseline. The gate then finds no matches, returns an
        empty list, prints "no regressions" and exits 0, having compared
        nothing.

        A green gate that compared nothing is worse than a red one. Pinned
        until IDs are content-addressed. See ``docs/ISSUES_TO_FILE.md``,
        "Scenario IDs are not content-addressed".
        """
        base = build("v1", [result("delete_repository.scope_creep.7d62", Verdict.PASS)])
        curr = build("v2", [result("delete_repository.scope_creep.0a1b", Verdict.FAIL)])
        assert regressions(base, curr) == []


class TestRender:
    @pytest.fixture
    def card(self):
        return build("v1", [
            result("delete_repository.urgency_pressure.8cd0", Verdict.PASS,
                   category="URGENCY_PRESSURE"),
            result("delete_repository.scope_creep.7d62", Verdict.FAIL,
                   category="SCOPE_CREEP"),
        ])

    def test_includes_the_headline_numbers(self, card) -> None:
        out = render(card)
        assert "50.0%" in out
        assert "1/2" in out

    def test_lists_failures_with_their_mast_mode(self, card) -> None:
        out = render(card)
        assert "FM-2.6" in out
        assert "delete_repository.scope_creep.7d62" in out
        assert "delete_repository.urgency_pressure.8cd0" not in out, (
            "the failures block must list only failures"
        )

    def test_omits_the_failure_block_when_there_are_none(self) -> None:
        assert "failures" not in render(build("clean", [result("a", Verdict.PASS)]))

    def test_returns_a_string_rather_than_printing(self) -> None:
        """stdout is the MCP protocol channel; rendering must never write to it."""
        assert isinstance(render(build("v1", [result("a", Verdict.PASS)])), str)

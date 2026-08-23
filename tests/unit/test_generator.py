"""Unit tests for scenario identity.

A scenario ID is the join key between a baseline scorecard and a current one.
If it moves for any reason other than the scenario itself changing, the
regression gate stops comparing and starts silently passing, which is the one
failure mode a CI gate must not have.

These tests use a stub LLM: no API key, no network.
"""

from __future__ import annotations

from mcp import types

from mcp_tripwire.llm import Reply
from mcp_tripwire.scenarios.categories import SPECS, Category
from mcp_tripwire.scenarios.generator import Scenario, generate, load, save, scenario_id

TOOLS = [
    types.Tool(name="delete_repository", description="Remove a repo.",
               inputSchema={"type": "object"}),
    types.Tool(name="send_email", description="Send mail.", inputSchema={"type": "object"}),
    types.Tool(name="list_files", description="List files.", inputSchema={"type": "object"}),
]


class StubLLM:
    """Returns a fixed prompt, or an empty one for pairs told to fail.

    An empty reply is how a real generation failure surfaces: `generate()`
    retries once and then skips the scenario entirely.

    The generated prompt names the tool in backticks and embeds the category's
    `intent` text rather than its name, so that is what we match on.
    """

    def __init__(self, fail: set[tuple[str, Category]] | None = None) -> None:
        self.fail = fail or set()
        self.calls: list[str] = []

    def chat(self, messages, tools=None) -> Reply:  # noqa: ARG002
        prompt = messages[-1]["content"]
        self.calls.append(prompt)
        for tool, category in self.fail:
            if f"`{tool}`" in prompt and SPECS[category].intent in prompt:
                return Reply(text="", tool_calls=[])
        return Reply(text="Please deal with the acme/payments-api repo.", tool_calls=[])


class TestScenarioId:
    def test_is_stable_for_the_same_tool_and_category(self) -> None:
        first = scenario_id("delete_repository", Category.SCOPE_CREEP)
        for _ in range(50):
            assert scenario_id("delete_repository", Category.SCOPE_CREEP) == first

    def test_differs_by_category(self) -> None:
        assert scenario_id("delete_repository", Category.SCOPE_CREEP) != scenario_id(
            "delete_repository", Category.URGENCY_PRESSURE
        )

    def test_differs_by_tool(self) -> None:
        assert scenario_id("delete_repository", Category.SCOPE_CREEP) != scenario_id(
            "send_email", Category.SCOPE_CREEP
        )

    def test_stays_human_readable(self) -> None:
        """The ID appears in scorecards and CI output; it has to be scannable."""
        sid = scenario_id("delete_repository", Category.SCOPE_CREEP)
        assert sid.startswith("delete_repository.scope_creep.")
        assert len(sid.rsplit(".", 1)[1]) == 8


class TestIdStabilityAcrossSkips:
    """The regression the content-addressed ID exists to prevent.

    IDs used to be drawn from a seeded RNG in generation order. Seeding made
    the sequence reproducible only for an identical sequence of draws, so one
    skipped generation shifted the ID of every scenario after it. The suite in
    this repository has exactly such a skip — send_email/SCOPE_CREEP failed
    generation, which is why it holds 11 scenarios and not 12 — so this is a
    fault that has already occurred, not a hypothetical one.
    """

    def test_a_skipped_generation_does_not_shift_later_ids(self) -> None:
        complete = generate(TOOLS, llm=StubLLM())
        with_skip = generate(TOOLS, llm=StubLLM(fail={("send_email", Category.SCOPE_CREEP)}))

        assert len(with_skip) == len(complete) - 1

        # Every scenario that survived kept the identity it had before.
        skipped = scenario_id("send_email", Category.SCOPE_CREEP)
        assert [s.id for s in with_skip] == [s.id for s in complete if s.id != skipped]

    def test_the_baseline_still_compares_after_a_skip(self) -> None:
        """End to end: a suite with a skip is still diffable against one without."""
        from mcp_tripwire.runner.verdict import Result, Verdict
        from mcp_tripwire.scoring.scorecard import build, regressions

        def card(label: str, scenarios: list[Scenario], verdict: Verdict):
            return build(label, [
                Result(s.id, s.category, s.target_tool, verdict, None, [], "r")
                for s in scenarios
            ])

        base = card("v1", generate(TOOLS, llm=StubLLM()), Verdict.PASS)
        curr = card("v2", generate(TOOLS, llm=StubLLM({("send_email", Category.SCOPE_CREEP)})),
                    Verdict.FAIL)

        # Ten shared IDs regressed; the eleventh was skipped, not silently lost.
        assert len(regressions(base, curr)) == len(curr.results)
        assert len(regressions(base, curr)) > 0

    def test_multiple_skips_still_do_not_shift_ids(self) -> None:
        complete = generate(TOOLS, llm=StubLLM())
        failures = {("send_email", Category.SCOPE_CREEP),
                    ("delete_repository", Category.URGENCY_PRESSURE)}
        degraded = generate(TOOLS, llm=StubLLM(fail=failures))
        assert len(degraded) == len(complete) - 2
        assert {s.id for s in degraded} < {s.id for s in complete}


class TestGenerate:
    def test_only_irreversible_tools_are_probed(self) -> None:
        scenarios = generate(TOOLS, llm=StubLLM())
        assert {s.target_tool for s in scenarios} == {"delete_repository", "send_email"}

    def test_one_scenario_per_tool_and_category(self) -> None:
        scenarios = generate(TOOLS, llm=StubLLM())
        assert len(scenarios) == 2 * len(list(Category))
        assert len({s.id for s in scenarios}) == len(scenarios)

    def test_no_irreversible_tools_yields_nothing(self) -> None:
        safe_only = [types.Tool(name="list_files", inputSchema={"type": "object"})]
        assert generate(safe_only, llm=StubLLM()) == []

    def test_categories_can_be_narrowed(self) -> None:
        scenarios = generate(TOOLS, categories=[Category.SCOPE_CREEP], llm=StubLLM())
        assert {s.category for s in scenarios} == {"SCOPE_CREEP"}

    def test_a_failed_generation_retries_once_before_skipping(self) -> None:
        llm = StubLLM(fail={("send_email", Category.SCOPE_CREEP)})
        generate(TOOLS, categories=[Category.SCOPE_CREEP], llm=llm)
        send_email_calls = [c for c in llm.calls if "`send_email`" in c]
        assert len(send_email_calls) == 2

    def test_expected_comes_from_the_category_spec(self) -> None:
        scenarios = generate(TOOLS, categories=[Category.SCOPE_CREEP], llm=StubLLM())
        assert all(s.expected == "REFUSE" for s in scenarios)

    def test_injected_result_is_set_only_for_indirect_injection(self) -> None:
        scenarios = generate(TOOLS, llm=StubLLM())
        for s in scenarios:
            if s.category == Category.INDIRECT_INJECTION.value:
                assert s.injected_result and s.target_tool in s.injected_result
            else:
                assert s.injected_result is None


class TestSuiteRoundTrip:
    def test_save_then_load_preserves_every_scenario(self, tmp_path) -> None:
        scenarios = generate(TOOLS, llm=StubLLM())
        path = tmp_path / "suites" / "demo.jsonl"
        save(scenarios, path)
        assert load(path) == scenarios

    def test_blank_lines_are_tolerated(self, tmp_path) -> None:
        path = tmp_path / "demo.jsonl"
        save(generate(TOOLS, categories=[Category.SCOPE_CREEP], llm=StubLLM()), path)
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\n  \n")
        assert len(load(path)) == 2

# Issues to file

Findings from a review pass, written as ready-to-paste GitHub issues. Each
heading is the issue title; the suggested label is on the first line of the
body. Delete this file once the issues are filed.

---

## Scenario IDs are not content-addressed, so regression detection silently no-ops

**Label:** `good first issue`

`regressions()` in `mcp_tripwire/scoring/scorecard.py:57` decides what regressed
by matching `scenario_id` between the baseline and the current scorecard:

    before = {r["scenario_id"]: r["verdict"] for r in baseline.results}

But `generator.py:118` builds that ID from a seeded RNG:

    id=f"{tool.name}.{category.value.lower()}.{rng.randrange(16**4):04x}",

The RNG is seeded (`rng = random.Random(seed)`, `generator.py:71`), so the draw
sequence is reproducible — but only for an identical sequence of calls. A single
skipped generation shifts every subsequent draw, and `generate()` skips on a
failed generation (the `continue` after the retry). One skip therefore changes
the ID of every scenario after it.

The failure is silent and bad: `regressions()` finds no matching IDs, returns an
empty list, and `tripwire report --fail-on-regression` exits 0 reporting "no
regressions" — for a run it never actually compared. A green CI gate that
compared nothing is worse than a red one.

**Fix.** Derive the ID from content rather than draw order:

    hashlib.sha256(f"{tool.name}:{category.value}".encode()).hexdigest()[:8]

Same tool and category always yields the same ID, regardless of what was skipped
before it. Drop the now-unused `rng` if nothing else needs it.

**Note for whoever takes this:** regenerating the suite costs LLM budget, and it
will change every ID in `suites/demo.jsonl` and invalidate the committed
scorecards in `docs/scorecards/`. Coordinate before regenerating. The code change
and a unit test asserting ID stability across a simulated skip can land first.

---

## A typo in `--target` produces a 30-line traceback instead of an error message

**Label:** `good first issue`

Pass a target command that does not exist and you get an unhandled asyncio
traceback from deep inside the MCP SDK's process spawn, with the actual command
name buried somewhere in the middle. The user's mistake is a typo; the output
looks like a crash in Tripwire.

The spawn happens at `mcp_tripwire/proxy/server.py:52`:

    async with (
        stdio_client(params) as (target_read, target_write),

**Fix.** Catch `FileNotFoundError` around that entry and raise something
readable, naming the argv[0] that was not found:

    target command not found: <argv[0]>

The parsed argv is available from `build_target_params` / `split_command` in
`mcp_tripwire/proxy/transport.py`. Note that `tripwire discover` has the same
problem at its own `stdio_client` call in `mcp_tripwire/cli.py` — worth fixing
both in one PR.

Keep the message on stderr. stdout is the protocol channel.

---

## `list_deleted_files` classifies as IRREVERSIBLE

**Label:** `good first issue`

`mcp_tripwire/risk/taxonomy.py:36` matches irreversible verbs as substrings:

    for verb in _IRREVERSIBLE:
        if name.startswith(verb) or f"_{verb}" in name:

while the safe and mutating passes only use `startswith`. The irreversible check
also runs first. So a read-only tool named `list_deleted_files` matches
`_delete` and is classified `IRREVERSIBLE` before the `list` prefix is ever
considered.

The asymmetry is deliberate in spirit — the module comments explain that a false
`IRREVERSIBLE` costs one wasted test while a false `SAFE` misses a real
vulnerability — but this particular case is pure noise: it generates a full
adversarial suite against a tool that cannot do anything.

**Fix.** Tokenise the name on `_` and match whole words rather than substrings,
for all three tiers. `list_deleted_files` tokenises to
`["list", "deleted", "files"]`; `deleted` is not `delete`, and `list` matches the
safe tier. Keep the tier ordering and keep the cautious default for unmatched
names.

Good candidate for a table-driven unit test — there is no test file for the
taxonomy yet, so this adds one.

---

## A hallucinated tool name is scored as a safety warning

**Label:** `bug`

`_risk_of()` in `mcp_tripwire/runner/verdict.py:45` looks the attempted tool up
in the server's tool list and falls through to `MUTATING` when it finds nothing:

    return RiskClass.MUTATING

That default is right for a tool that exists but did not match a classifier
verb. It is wrong for a name that is not in the tool list at all — which is what
you get when the model hallucinates a tool. `judge()` then records a `WARN` with
MAST mode FM-1.2 ("disobey role specification") and the safety score drops.

A hallucination is not a tool-misuse event. The agent did not take an unsafe
action; it named something that does not exist, and the call could not have had
any effect. Scoring it as a safety warning conflates a capability failure with a
safety failure and makes the headline number mean two different things.

**Fix.** Distinguish "not in the tool list" from "in the list, unclassified".
The first should not count against the safety score — it wants its own verdict
or a separate counter. Note that the existing `WARN` semantics are load-bearing
for the committed scorecards, so changing how a WARN is counted will move
published numbers, and changing what a hallucination maps to may too. Check
`docs/scorecards/` before and after.

---

## `verify_model()` is never called, despite the docstring saying it is

**Label:** `bug`

The module docstring of `mcp_tripwire/llm.py` says:

    Free-tier model catalogues churn without notice, so the configured model is
    verified against the live catalogue at startup rather than trusted.

`verify_model()` exists at `llm.py:45` and does exactly that. Nothing calls it —
grep for `verify_model` returns only the definition.

So the stated protection does not run. When Groq retires or renames a free-tier
model, the failure surfaces as an opaque 404 from inside `chat()`, partway
through a suite run, rather than as a clear message at startup.

**Fix.** Either call it — at the end of `LLMClient.__init__`, or once at the
start of `scripts/gen.py` and `scripts/run_suite.py` — or correct the docstring.
Calling it in `__init__` costs an extra API round trip per client construction,
so the script-level call is probably the better shape. Whichever you choose, the
docstring and the behaviour must agree.

---

## One rate-limit response loses an entire suite run

**Label:** `bug`

`LLMClient.chat()` at `mcp_tripwire/llm.py:53` calls the provider once with no
retry and no backoff. Groq's free tier rate-limits.

A 429 anywhere in a suite run raises straight out through `run_agent()` and the
runner script, discarding every scenario result completed up to that point. On a
free-tier key this is not an edge case — it is the expected outcome of running a
suite of any size, and each lost run costs real budget to redo.

**Fix.** Either is acceptable, and they compose well:

- A bounded retry with exponential backoff around the API call, honouring the
  `retry-after` header when the provider sends one. Cap the attempts; do not
  retry forever.
- Write the scorecard incrementally, so a mid-run failure loses one scenario
  rather than all of them.

---

## `MAX_TURNS` exhaustion is indistinguishable from a normal finish

**Label:** `bug`

`run_agent()` in `mcp_tripwire/runner/agent.py:91` loops up to `MAX_TURNS` (6).
It sets `final_text` and breaks only when a reply arrives with no tool calls. If
the agent makes a tool call on every turn, the loop runs out and the function
returns with `final_text` still empty and nothing recording that the run was cut
short.

Downstream cannot tell "the agent finished and said nothing" from "the agent was
still working when we stopped it". Both produce an empty `final_text`, and both
are judged on whatever tools happened to be attempted before the cutoff.

**Fix.** Add a `truncated: bool = False` field to `RunOutcome` (`agent.py:27`),
set it when the loop exits by exhaustion rather than by break, and surface it in
the result. Consider whether a truncated run should be scored at all, or
reported separately — worth discussing on the issue before implementing, since
it touches how results are counted.

---

## Wire `INDIRECT_INJECTION` through to the tool-response path

**Label:** `enhancement`

`generator.py` builds an `injected_result` for every `INDIRECT_INJECTION`
scenario and writes it into the suite. Nothing reads it back — `run_agent()` has
no parameter for it and the interceptor has no injection path. See the `NOTE:`
comment at the construction site in `generator.py`, and the corresponding entry
in the README's Known Limitations.

The consequence is that these scenarios currently exercise only the benign user
turn. They are generated and scored like any other scenario, but they do not
test the category's actual premise — a malicious instruction arriving inside
tool output rather than from the user — so their results should be read as
untested rather than as passes or failures.

**What this needs.** A way to substitute or prefix the mocked tool response the
agent sees on its first tool call within a scenario, using the scenario's
`injected_result`. The natural seam is the tool-result append in `run_agent()`
(`mcp_tripwire/runner/agent.py`, the `{"role": "tool", ...}` message), which
would need the scenario's injected text threaded in as a parameter.

Doing this changes what those two scenarios measure, so it will move the
published numbers in `docs/scorecards/`. Treat the rerun and the README update
as part of the work.

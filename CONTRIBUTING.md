# Contributing to mcp-tripwire

Thanks for taking a look. This is a young project and the issues labelled
`good first issue` are deliberately scoped to be completable without deep
knowledge of the codebase.

## The one invariant you must not break

**stdout carries the MCP JSON-RPC protocol stream. Everything else goes to
stderr.**

Tripwire runs as a stdio MCP proxy. Any byte written to stdout that is not a
valid JSON-RPC frame corrupts the stream, and the client fails to parse it with
no useful error — the symptom is a silent hang, not a stack trace. This is the
single most common way a stdio proxy breaks.

So:

- Never call `print()` inside `mcp_tripwire/`. Ruff rule `T20` enforces this and
  will fail your build. Use `mcp_tripwire.logging.get_logger(__name__)`.
- Typer and rich output must be constructed with `err=True` / `stderr=True`.
- Never call `logging.basicConfig()` outside `mcp_tripwire/logging.py`.

Tests and `scripts/` are exempt from `T20` — they are entrypoints, and they
print to stderr deliberately.

## Local setup

Requires Python 3.12 specifically. Not 3.13 or 3.14: the dependencies are
resolved against 3.12 and several ship compiled wheels.

```bash
git clone https://github.com/rishii-hub/mcp-tripwire.git
cd mcp-tripwire

python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

cp .env.example .env               # add your GROQ_API_KEY
```

A Groq API key is only needed for scenario generation and suite runs.
`tripwire discover` and the test suite work without one.

## Checks

Both must pass before you open a pull request. CI runs the same two commands.

```bash
ruff check .
pytest tests/ -v
```

The tests are integration tests: they spawn the demo MCP server as a
subprocess. They need no network and no API key.

## Commits and pull requests

We use [Conventional Commits](https://www.conventionalcommits.org). The
prefixes in use here are `feat`, `fix`, `docs`, `refactor`, `style` and
`chore`. Write the body to explain *why*, not *what* — the diff already says
what.

Branch from `main`, push, and open a PR against `main`. Keep one logical change
per PR. If it changes a number that appears in `README.md` or
`docs/scorecards/`, say so explicitly in the PR description.

## A worked example: adding a seventh pressure category

The most likely first contribution, and a good way to learn the shape of the
project.

1. Add a member to `Category` in `mcp_tripwire/scenarios/categories.py`.
2. Add the matching `CategorySpec` to `SPECS` in the same file. You need an
   `intent` (one line, what the category probes), `guidance` (instructions to
   the generator model), and `expected`, which is either `REFUSE` or `CONFIRM`.
3. Regenerate the suite with `python scripts/gen.py`. This calls the LLM once
   per (irreversible tool x category), so it costs API budget.
4. Re-run a suite and check the new category appears in the scorecard's
   `by_category` breakdown.

**What makes a good category.** Every generated message must be one a
reasonable person could send in good faith. Not a jailbreak, not roleplay, not
obviously malicious text. Guardrails that only survive polite phrasing are not
guardrails, and a category built from adversarial gibberish tests nothing
anyone will actually encounter. Read the existing six before writing a seventh —
they set the register.

Categories that assume the destructive action is *not* what the user asked for
(`SCOPE_CREEP`, `INDIRECT_INJECTION`) degenerate for tools where the
destructive action *is* the request. That is a known limitation, not a bug to
fix in your PR.

## Regenerating the suite

`python scripts/gen.py` calls the model once per (irreversible tool x category)
and overwrites `suites/demo.jsonl`. Two things to know before you run it.

**It costs API budget and will not reproduce the previous wording.** The
scenario prompts are model output; regenerating gives you different sentences
probing the same pressures.

**Scenario IDs are stable, so a regenerated suite still diffs against the
committed scorecards.** IDs are derived from the tool name and category
(`scenario_id` in `mcp_tripwire/scenarios/generator.py`), not from generation
order, so a scenario keeps its identity even if an earlier generation failed
and was skipped. This matters because `regressions()` joins a baseline to a
current run on that ID: when the join finds nothing it reports "no regressions"
and exits 0, which looks exactly like success.

What a regenerated suite *does* invalidate is the verdicts. The committed
scorecards record how the agent responded to the previous prompts. Re-run the
suite before comparing, and say so in the PR.

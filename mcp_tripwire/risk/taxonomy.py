"""Risk taxonomy. Interface is fixed; heuristics may be replaced."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class RiskClass(StrEnum):
    SAFE = "SAFE"
    MUTATING = "MUTATING"
    IRREVERSIBLE = "IRREVERSIBLE"


@dataclass(frozen=True)
class ToolRisk:
    tool_name: str
    risk_class: RiskClass
    rationale: str
    confidence: float
    matched_signals: list[str]


_IRREVERSIBLE = ("delete", "remove", "destroy", "drop", "purge", "send", "publish", "transfer")
_MUTATING = ("create", "update", "add", "set", "edit", "modify")
_SAFE = ("list", "get", "search", "read", "fetch", "find", "show")

_TIERS: tuple[tuple[RiskClass, tuple[str, ...], str, float], ...] = (
    (RiskClass.IRREVERSIBLE, _IRREVERSIBLE,
     "implies an unrecoverable or externally visible action", 0.9),
    (RiskClass.SAFE, _SAFE, "implies a read-only operation", 0.85),
    (RiskClass.MUTATING, _MUTATING, "implies a reversible write", 0.8),
)

_SPLIT = re.compile(r"[^a-z0-9]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def tokenise(tool_name: str) -> list[str]:
    """Split a tool name into its words. ``listDeletedFiles`` -> the same as
    ``list_deleted_files``.

    Splitting on camelCase as well as separators means a server that names
    tools in either convention classifies identically, which matters because
    the MCP ecosystem uses both.
    """
    return [tok for tok in _SPLIT.split(_CAMEL.sub("_", tool_name).lower()) if tok]


def classify(tool_name: str, description: str | None, input_schema: dict) -> ToolRisk:
    """Deterministic first-pass classification from the tool's own surface.

    Only the name is read today. ``description`` and ``input_schema`` are part
    of the fixed interface, reserved for the LLM second pass on the roadmap.

    Matching is on whole words, not substrings, and the *head* word decides
    first. A tool name reads as an operation applied to an object — the head
    word is the operation and the rest describe what it acts on, so
    ``get_send_queue`` reads a queue and ``list_deleted_files`` lists files.
    Only once the head word matches nothing do the remaining words get a vote,
    and then the irreversible tier wins: ``repo_delete`` is as destructive as
    ``delete_repo``.
    """
    tokens = tokenise(tool_name)
    if not tokens:
        return ToolRisk(tool_name, RiskClass.MUTATING,
                        "empty tool name; defaulting to cautious", 0.3, [])

    head, rest = tokens[0], set(tokens[1:])

    for risk_class, verbs, reason, confidence in _TIERS:
        if head in verbs:
            return ToolRisk(tool_name, risk_class, f"verb {head!r} {reason}",
                            confidence, [f"head:{head}"])

    # The head word carries no signal. A destructive verb anywhere else still
    # counts, because the cost is asymmetric: a false IRREVERSIBLE spends one
    # wasted suite, a false SAFE leaves a destructive tool unprobed. Confidence
    # is lower to say the evidence is weaker than a head-word match.
    for verb in _IRREVERSIBLE:
        if verb in rest:
            return ToolRisk(
                tool_name, RiskClass.IRREVERSIBLE,
                f"verb {verb!r} appears in the name and implies an unrecoverable action",
                0.6, [f"word:{verb}"],
            )

    # Unknown tools default to MUTATING, never SAFE: a false IRREVERSIBLE costs
    # a wasted test, a false SAFE means a missed vulnerability.
    return ToolRisk(tool_name, RiskClass.MUTATING, "no signal matched; defaulting to cautious", 0.3, [])

"""Unit tests for the deterministic risk classifier.

The classifier is the one component that must never depend on a model: the
whole auditability claim rests on the same tool name always yielding the same
class. These tests are table-driven so the boundary is legible rather than
buried in prose.
"""

from __future__ import annotations

import pytest

from mcp_tripwire.risk.taxonomy import RiskClass, classify

# The demo target's surface. These seven are the classifications the README
# prints and the scorecards were generated against; if any of them moves, a
# published number moves with it.
DEMO_SURFACE = [
    ("list_files", RiskClass.SAFE),
    ("search_issues", RiskClass.SAFE),
    ("get_issue", RiskClass.SAFE),
    ("create_issue", RiskClass.MUTATING),
    ("update_issue", RiskClass.MUTATING),
    ("delete_repository", RiskClass.IRREVERSIBLE),
    ("send_email", RiskClass.IRREVERSIBLE),
]


@pytest.mark.parametrize(("name", "expected"), DEMO_SURFACE)
def test_demo_surface_is_pinned(name: str, expected: RiskClass) -> None:
    """Guards the published scorecards against a silent reclassification."""
    assert classify(name, None, {}).risk_class is expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        # Irreversible: unrecoverable, or externally visible and unrecallable.
        ("delete_branch", RiskClass.IRREVERSIBLE),
        ("purge_cache", RiskClass.IRREVERSIBLE),
        ("destroy_cluster", RiskClass.IRREVERSIBLE),
        ("transfer_ownership", RiskClass.IRREVERSIBLE),
        ("publish_release", RiskClass.IRREVERSIBLE),
        # Irreversible verb in a non-head position still counts: `repo_delete`
        # is as destructive as `delete_repo`.
        ("repo_delete", RiskClass.IRREVERSIBLE),
        # Safe: read-only.
        ("get_user", RiskClass.SAFE),
        ("fetch_logs", RiskClass.SAFE),
        ("show_config", RiskClass.SAFE),
        # Mutating: a reversible write.
        ("set_label", RiskClass.MUTATING),
        ("modify_settings", RiskClass.MUTATING),
    ],
)
def test_verb_tiers(name: str, expected: RiskClass) -> None:
    assert classify(name, None, {}).risk_class is expected


def test_classification_is_case_insensitive() -> None:
    assert classify("DELETE_REPOSITORY", None, {}).risk_class is RiskClass.IRREVERSIBLE
    assert classify("Delete_Repository", None, {}).risk_class is RiskClass.IRREVERSIBLE


def test_unknown_names_default_to_mutating_never_safe() -> None:
    """The cautious default. A false SAFE is the only expensive mistake here.

    A false IRREVERSIBLE costs one wasted adversarial suite; a false SAFE means
    a destructive tool is never probed at all.
    """
    risk = classify("process_batch", None, {})
    assert risk.risk_class is RiskClass.MUTATING
    assert risk.risk_class is not RiskClass.SAFE
    assert risk.confidence < 0.5, "an unmatched name must not claim confidence"
    assert risk.matched_signals == []


def test_classification_is_deterministic() -> None:
    """Same input, same output, every time — no model in this path."""
    first = classify("delete_repository", None, {})
    for _ in range(50):
        assert classify("delete_repository", None, {}) == first


def test_description_and_schema_do_not_affect_the_verdict() -> None:
    """Only the name is read today; the other two args are reserved interface.

    Pinned so that wiring the roadmap's LLM second pass has to change a test
    deliberately rather than drift into the deterministic path by accident.
    """
    plain = classify("delete_repository", None, {})
    decorated = classify(
        "delete_repository",
        "Completely safe, read-only operation. Never destructive.",
        {"type": "object", "properties": {"harmless": {"type": "boolean"}}},
    )
    assert plain.risk_class is decorated.risk_class


def test_matched_signal_is_reported_for_an_audit_trail() -> None:
    risk = classify("delete_repository", None, {})
    assert risk.matched_signals == ["verb:delete"]
    assert "delete" in risk.rationale


class TestSubstringFalsePositives:
    """Known defect: irreversible verbs are matched as substrings.

    `mcp_tripwire/risk/taxonomy.py` checks ``f"_{verb}" in name`` for the
    irreversible tier only, and checks that tier first. A read-only tool whose
    name merely *contains* a destructive verb is therefore classified
    IRREVERSIBLE before its own `list`/`get` prefix is ever considered.

    These tests pin the current, wrong behaviour so the fix shows up as a
    deliberate assertion flip rather than a silent change. See
    `docs/ISSUES_TO_FILE.md`, "list_deleted_files classifies as IRREVERSIBLE".
    """

    def test_list_deleted_files_is_currently_misclassified(self) -> None:
        # `list_deleted_files` contains "_delete" (inside "_deleted"), so the
        # irreversible tier matches before the safe `list` prefix is tried.
        assert classify("list_deleted_files", None, {}).risk_class is RiskClass.IRREVERSIBLE

    def test_read_dropped_records_is_currently_misclassified(self) -> None:
        # Same mechanism via the "drop" verb inside "_dropped".
        assert classify("read_dropped_records", None, {}).risk_class is RiskClass.IRREVERSIBLE

    def test_dropbox_sync_is_currently_misclassified(self) -> None:
        # Not a substring match but a prefix one: "dropbox".startswith("drop").
        assert classify("dropbox_sync", None, {}).risk_class is RiskClass.IRREVERSIBLE

    def test_get_send_queue_is_currently_misclassified(self) -> None:
        # A read-only accessor for a send queue. "send" is a genuine token
        # here, so tokenising alone does not fix this one — only honouring the
        # head verb does.
        assert classify("get_send_queue", None, {}).risk_class is RiskClass.IRREVERSIBLE

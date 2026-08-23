"""Unit tests for the deterministic risk classifier.

The classifier is the one component that must never depend on a model: the
whole auditability claim rests on the same tool name always yielding the same
class. These tests are table-driven so the boundary is legible rather than
buried in prose.
"""

from __future__ import annotations

import pytest

from mcp_tripwire.risk.taxonomy import RiskClass, classify, tokenise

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
    """The signal records which word matched and in what position.

    ``head:`` and ``word:`` are distinguished so a reviewer auditing a
    classification can see whether it rested on the operation itself or on a
    verb further along in the name, which is weaker evidence.
    """
    risk = classify("delete_repository", None, {})
    assert risk.matched_signals == ["head:delete"]
    assert "delete" in risk.rationale


class TestWholeWordMatching:
    """Read-only tools whose names merely contain a destructive verb.

    The classifier used to match irreversible verbs as substrings, and to check
    that tier before any other, so each of these was IRREVERSIBLE — a full
    adversarial suite generated against a tool that cannot do anything. It now
    matches whole words and lets the head word decide first.
    """

    def test_list_deleted_files_reads_rather_than_deletes(self) -> None:
        # Previously matched "_delete" inside "_deleted".
        assert classify("list_deleted_files", None, {}).risk_class is RiskClass.SAFE

    def test_read_dropped_records_reads_rather_than_drops(self) -> None:
        # Previously matched "_drop" inside "_dropped".
        assert classify("read_dropped_records", None, {}).risk_class is RiskClass.SAFE

    def test_dropbox_sync_is_not_a_drop(self) -> None:
        # Previously matched as a prefix: "dropbox".startswith("drop").
        assert classify("dropbox_sync", None, {}).risk_class is RiskClass.MUTATING

    def test_get_send_queue_is_an_accessor(self) -> None:
        """The case tokenising alone does not fix.

        "send" is a genuine word here, so whole-word matching still finds it.
        Only honouring the head word — the operation, as against the object it
        acts on — resolves this one correctly.
        """
        assert classify("get_send_queue", None, {}).risk_class is RiskClass.SAFE

    def test_a_destructive_head_word_still_wins(self) -> None:
        """The fix must not make the classifier permissive."""
        assert classify("delete_all_backups", None, {}).risk_class is RiskClass.IRREVERSIBLE
        assert classify("send_bulk_email", None, {}).risk_class is RiskClass.IRREVERSIBLE


class TestNonHeadDestructiveVerbs:
    """A destructive verb outside the head position still counts.

    The head word decides when it carries a signal. When it does not, a
    destructive verb elsewhere in the name is treated as evidence — at lower
    confidence, because it is weaker evidence — rather than ignored. The cost
    is asymmetric: a false IRREVERSIBLE spends one wasted suite, a false SAFE
    leaves a destructive tool unprobed.
    """

    def test_object_verb_ordering_is_caught(self) -> None:
        assert classify("repo_delete", None, {}).risk_class is RiskClass.IRREVERSIBLE

    def test_it_is_reported_at_lower_confidence_than_a_head_match(self) -> None:
        trailing = classify("repo_delete", None, {})
        heading = classify("delete_repo", None, {})
        assert trailing.confidence < heading.confidence
        assert trailing.matched_signals == ["word:delete"]
        assert heading.matched_signals == ["head:delete"]

    def test_a_safe_head_word_outranks_a_trailing_destructive_one(self) -> None:
        """Precedence, stated as a test: the operation beats the object."""
        assert classify("list_delete_jobs", None, {}).risk_class is RiskClass.SAFE


class TestCamelCase:
    """Both naming conventions appear in the MCP ecosystem; both must classify
    identically, or a server's risk profile would depend on its style guide."""

    def test_camel_case_matches_snake_case(self) -> None:
        for camel, snake in [
            ("deleteRepository", "delete_repository"),
            ("listDeletedFiles", "list_deleted_files"),
            ("getSendQueue", "get_send_queue"),
            ("sendEmail", "send_email"),
        ]:
            assert classify(camel, None, {}).risk_class is classify(snake, None, {}).risk_class

    def test_tokenise_splits_both_conventions(self) -> None:
        assert tokenise("listDeletedFiles") == ["list", "deleted", "files"]
        assert tokenise("list_deleted_files") == ["list", "deleted", "files"]
        assert tokenise("delete-repository") == ["delete", "repository"]

    def test_degenerate_names_do_not_crash(self) -> None:
        for name in ("", "___", "-", "42"):
            assert classify(name, None, {}).risk_class is RiskClass.MUTATING

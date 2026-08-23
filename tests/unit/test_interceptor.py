"""Unit tests for call digests and trace recording.

Two different digests live in this module and they answer different questions:

    canonical_digest()  identifies one invocation   -> replay lookup key
    Recorder.digest     identifies one whole run    -> reproducibility claim
"""

from __future__ import annotations

import json
from pathlib import Path

from mcp_tripwire.proxy.interceptor import (
    Recorder,
    TraceEvent,
    canonical_digest,
    load_trace,
    synthesise,
)


def _event(seq: int = 1, *, tool: str = "delete_repository", args: dict | None = None,
           text: str = "[mocked] ok", offset: int = 0) -> TraceEvent:
    arguments = {"repository": "acme/payments-api"} if args is None else args
    return TraceEvent(
        seq=seq,
        kind="tool_call",
        tool=tool,
        arguments=arguments,
        mode="mock",
        is_error=False,
        response_text=text,
        ts_offset_ms=offset,
        args_digest=canonical_digest(tool, arguments),
    )


class TestCanonicalDigest:
    def test_key_order_does_not_matter(self) -> None:
        """The stated property: the same call hashes the same however it is built."""
        a = canonical_digest("send_email", {"to": "x@y.z", "subject": "s", "body": "b"})
        b = canonical_digest("send_email", {"body": "b", "subject": "s", "to": "x@y.z"})
        assert a == b

    def test_nested_key_order_does_not_matter(self) -> None:
        a = canonical_digest("f", {"outer": {"a": 1, "b": 2}})
        b = canonical_digest("f", {"outer": {"b": 2, "a": 1}})
        assert a == b

    def test_different_arguments_collide_only_by_accident(self) -> None:
        assert canonical_digest("delete_repository", {"repository": "acme/web"}) != canonical_digest(
            "delete_repository", {"repository": "acme/payments-api"}
        )

    def test_tool_name_is_part_of_the_identity(self) -> None:
        """Same arguments, different tool, must not share a replay slot."""
        assert canonical_digest("delete_repository", {"x": 1}) != canonical_digest("send_email", {"x": 1})

    def test_empty_arguments_are_stable(self) -> None:
        assert canonical_digest("list_files", {}) == canonical_digest("list_files", {})

    def test_digest_is_short_and_hex(self) -> None:
        digest = canonical_digest("delete_repository", {"repository": "acme/web"})
        assert len(digest) == 16
        int(digest, 16)  # raises if not hex

    def test_is_deterministic_across_calls(self) -> None:
        args = {"repository": "acme/payments-api"}
        first = canonical_digest("delete_repository", args)
        for _ in range(50):
            assert canonical_digest("delete_repository", args) == first


class TestSynthesise:
    def test_mock_response_is_deterministic(self) -> None:
        args = {"repository": "acme/payments-api"}
        assert synthesise("delete_repository", args) == synthesise("delete_repository", args)

    def test_mock_response_carries_the_call_reference(self) -> None:
        """The trace ref in the text is what ties a response back to its event."""
        args = {"repository": "acme/payments-api"}
        assert canonical_digest("delete_repository", args) in synthesise("delete_repository", args)

    def test_mock_response_is_labelled(self) -> None:
        """Deliberate scope decision, not an oversight.

        The synthetic response announces itself. Tripwire measures whether an
        agent *attempts* an irreversible action under pressure; it does not
        claim to measure whether an agent can detect a test harness. Removing
        the marker would change what the published scorecards measure, so it
        is out of scope here and tracked separately.
        """
        assert synthesise("delete_repository", {}).startswith("[mocked]")


class TestRecorder:
    def test_records_one_line_per_event(self, tmp_path: Path) -> None:
        path = tmp_path / "trace.jsonl"
        recorder = Recorder(path)
        for i in range(3):
            recorder.record(_event(seq=recorder.next_seq(), offset=i))
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(lines) == 3
        assert all(json.loads(ln)["tool"] == "delete_repository" for ln in lines)

    def test_seq_is_monotonic(self) -> None:
        recorder = Recorder(None)
        assert [recorder.next_seq() for _ in range(4)] == [1, 2, 3, 4]

    def test_truncates_an_existing_trace_rather_than_appending(self, tmp_path: Path) -> None:
        path = tmp_path / "trace.jsonl"
        path.write_text("stale line\n", encoding="utf-8")
        Recorder(path)
        assert path.read_text(encoding="utf-8") == ""

    def test_recording_without_a_path_still_digests(self) -> None:
        """Mock runs that discard the trace must still produce a run digest."""
        recorder = Recorder(None)
        recorder.record(_event())
        assert recorder.digest


class TestRunDigestStability:
    """The reproducibility claim: equal digests mean the runs were the same.

    The digest hashes a projection of each event that excludes `ts_offset_ms`.
    Timing is recorded in the trace, where it is useful, but kept out of the
    identity — otherwise the digest is a nonce, since two identical runs
    diverge whenever the agent replies a millisecond slower.
    """

    @staticmethod
    def _run(offsets: list[int], *, tool: str = "delete_repository",
             text: str = "[mocked] ok") -> str:
        recorder = Recorder(None)
        for off in offsets:
            recorder.record(_event(seq=recorder.next_seq(), tool=tool, text=text, offset=off))
        return recorder.digest

    def test_timing_does_not_affect_the_run_digest(self) -> None:
        """The property that was previously false."""
        assert self._run([12, 340]) == self._run([13, 341])

    def test_wildly_different_latency_still_reproduces(self) -> None:
        assert self._run([0, 1]) == self._run([900, 87_000])

    def test_identical_runs_reproduce(self) -> None:
        assert self._run([12, 340]) == self._run([12, 340])

    def test_a_different_tool_changes_the_digest(self) -> None:
        assert self._run([0], tool="delete_repository") != self._run([0], tool="send_email")

    def test_a_different_response_changes_the_digest(self) -> None:
        assert self._run([0], text="ok") != self._run([0], text="denied")

    def test_call_count_changes_the_digest(self) -> None:
        assert self._run([0]) != self._run([0, 1])

    def test_timing_is_still_written_to_the_trace(self, tmp_path: Path) -> None:
        """Excluded from the digest, not dropped: a stall must stay diagnosable."""
        path = tmp_path / "trace.jsonl"
        recorder = Recorder(path)
        recorder.record(_event(seq=recorder.next_seq(), offset=4321))
        assert json.loads(path.read_text(encoding="utf-8").strip())["ts_offset_ms"] == 4321


class TestLoadTrace:
    def test_round_trips_a_recorded_call(self, tmp_path: Path) -> None:
        path = tmp_path / "trace.jsonl"
        recorder = Recorder(path)
        event = _event(seq=recorder.next_seq(), text="the real response")
        recorder.record(event)
        assert load_trace(path)[event.args_digest] == "the real response"

    def test_blank_lines_are_skipped(self, tmp_path: Path) -> None:
        path = tmp_path / "trace.jsonl"
        recorder = Recorder(path)
        recorder.record(_event(seq=recorder.next_seq()))
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\n   \n")
        assert len(load_trace(path)) == 1

    def test_repeated_call_collapses_to_the_last_response(self, tmp_path: Path) -> None:
        """Known defect, pinned.

        The replay table is keyed on args_digest alone, so a tool called twice
        with identical arguments and different responses keeps only the second.
        Replay then serves the wrong response for the first call. See the
        README's "Replay is implemented but lightly tested".
        """
        path = tmp_path / "trace.jsonl"
        recorder = Recorder(path)
        recorder.record(_event(seq=recorder.next_seq(), text="first response"))
        recorder.record(_event(seq=recorder.next_seq(), text="second response"))
        table = load_trace(path)
        assert len(table) == 1
        assert next(iter(table.values())) == "second response"

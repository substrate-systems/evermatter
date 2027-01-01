"""Voice prints and recurring unknown voices (design D7, D8), on the real store, audit and doors.

Voices are synthetic vectors: each speaker is one axis with a little noise, so no voice model runs. The print
join values are invented to exercise the join rule, not calibrated ones.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from fastmcp import Client

from evermatter import __main__ as cli
from evermatter import (
    audit,
    commands,
    enroll_speaker,
    media_jobs,
    memory_refs,
    speaker_policy,
    speech_attach,
    voice_print_review,
    voice_prints,
    voice_profiles,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.cli_ops import OpError
from evermatter.governance.principal import library_scope
from evermatter.vault import parse_frontmatter

WIDTH = 16
TURNS = ((0.0, 6.0), (10.0, 16.0), (20.0, 26.0))
LATE_TURNS = tuple((start + 4.0, end + 4.0) for start, end in TURNS)
LINES = ["Thanks for having me.", "The barn roof needs work.", "We start on Monday."]


def _vector(axis: int, seed: int) -> np.ndarray:
    noise = np.random.default_rng(seed).normal(0.0, 0.05, WIDTH)
    vector = np.zeros(WIDTH)
    vector[axis] = 1.0
    return (vector + noise).astype(np.float32)


@pytest.fixture
def policy(monkeypatch: pytest.MonkeyPatch):
    """The speaker policy with join values present, as a calibrated release would ship it."""
    calibrated = dataclasses.replace(
        speaker_policy.current(), print_join=0.8, print_margin=0.05, ignored_prints_max=2,
    )
    monkeypatch.setattr(speaker_policy, "current", lambda: calibrated)
    return calibrated


@pytest.fixture
def uncalibrated(monkeypatch: pytest.MonkeyPatch):
    """The speaker policy without join values, as a release ships it until a calibration passes."""
    policy = dataclasses.replace(speaker_policy.current(), print_join=None, print_margin=None)
    monkeypatch.setattr(speaker_policy, "current", lambda: policy)
    return policy


@pytest.fixture
def prints_on(vault: Path) -> Path:
    voice_prints.turn_on(vault)
    return vault


@pytest.fixture(autouse=True)
def _known_duration(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recordings are placeholder bytes; their length is what attaching a transcript checks."""
    monkeypatch.setattr(speech_attach, "container_duration", lambda _path: 120.0)


def _recording(vault: Path, name: str, *, other_first: bool = False) -> str:
    """A recording with an attached transcript in which one voice says LINES and another says "Mm."; its Source ref.

    The voice speaks at TURNS, or LATE_TURNS when the other speaker opens, which makes it `Speaker B` there.
    """
    binary = vault / "Knowledge Base" / "Evidence" / "Audio" / f"{name}.m4a"
    binary.parent.mkdir(parents=True, exist_ok=True)
    audio = f"{name} recording".encode()
    binary.write_bytes(audio)
    relative = binary.relative_to(vault).as_posix()
    segments, turns = [], []
    for (start, end), line in zip(LATE_TURNS if other_first else TURNS, LINES, strict=True):
        other = (start - 4.0, start) if other_first else (end, end + 4.0)
        spoken = [({"start": start, "end": end, "text": line}, "voice"), ({"start": other[0], "end": other[1], "text": "Mm."}, "other")]
        for segment, who in sorted(spoken, key=lambda pair: pair[0]["start"]):
            segments.append(segment)
            turns.append({"start": segment["start"], "end": segment["end"], "label": who})
    commands.op_process_media(vault, path=relative, operation="process")
    commands.op_process_media(
        vault, path=relative, operation="attach-speech", binary_sha256=hashlib.sha256(audio).hexdigest(),
        binary_size=len(audio), segments=segments, turns=turns, engine="whisper + pyannote",
    )
    page = binary.with_name(f"{name}.m4a.md").read_text(encoding="utf-8")
    return memory_refs.memory_ref(memory_refs.read_identity(parse_frontmatter(page)[0]).id)


def _page(vault: Path, name: str) -> str:
    return (vault / "Knowledge Base" / "Evidence" / "Audio" / f"{name}.m4a.md").read_text(encoding="utf-8")


def _heard(vault: Path, ref: str, axis: int, seed: int, policy, turns=TURNS) -> list[str]:
    """Process one recording in which the voice on `axis` speaks `turns` unnamed; the voice ids stored."""
    timed = [(start, end, "SPEAKER_01") for start, end in turns]
    found = voice_prints.candidates(
        timed, [_vector(axis, seed + i) for i in range(len(timed))],
        speaker_of={}, claimed=(), named_turns=(), policy=policy,
    )
    return voice_prints.record(vault, ref, found, policy=policy)


def test_one_speaker_in_two_recordings_raises_one_item_with_their_lines(prints_on: Path, policy) -> None:
    """Catches a recurring stranger that never reaches the owner, or one that raises an item per recording."""
    first, second = _recording(prints_on, "monday"), _recording(prints_on, "friday")
    _heard(prints_on, first, axis=3, seed=1, policy=policy)
    _heard(prints_on, second, axis=3, seed=50, policy=policy)

    [item] = audit.recurring_voice_findings(prints_on)

    assert item.category == "recurring_unknown_voice"
    assert [recording["path"] for recording in item.meta["recordings"]] == [
        "Knowledge Base/Evidence/Audio/monday.m4a.md", "Knowledge Base/Evidence/Audio/friday.m4a.md",
    ]
    assert any("Thanks for having me." in line for line in item.meta["recordings"][0]["lines"])
    assert "voice_prints.answer" in item.proposed_fix and "Keep a voice" in item.proposed_fix


def test_a_vault_without_a_recurring_voice_makes_no_release_filter(prints_on: Path, monkeypatch) -> None:
    """Catches an audit that pays for the release filter of the whole vault when no voice print is kept."""
    from evermatter.governance import egress

    made = []
    monkeypatch.setattr(egress, "release_walk_filter", lambda *_args, **_options: made.append(1))

    assert audit.recurring_voice_findings(prints_on) == []
    assert not made


def test_two_different_speakers_raise_no_item(prints_on: Path, policy) -> None:
    """Catches strangers joined into one voice, which would ask the owner to name two people as one."""
    _heard(prints_on, _recording(prints_on, "monday"), axis=3, seed=1, policy=policy)
    _heard(prints_on, _recording(prints_on, "friday"), axis=7, seed=50, policy=policy)

    assert audit.recurring_voice_findings(prints_on) == []
    assert len(voice_prints.voices(prints_on)) == 2


def test_a_short_or_mostly_named_cluster_stores_no_print(prints_on: Path, policy) -> None:
    """Catches a print from a few seconds of speech, or from a known voice that per-turn matching named."""
    ref = _recording(prints_on, "monday")
    assert _heard(prints_on, ref, axis=3, seed=1, policy=policy, turns=((0.0, 2.0), (5.0, 7.0))) == []

    timed = [(start, end, "SPEAKER_01") for start, end in TURNS]
    vectors = [_vector(3, i) for i in range(3)]
    mostly_named = voice_prints.candidates(
        timed, vectors, speaker_of={}, claimed=(), named_turns=(0, 1), policy=policy,
    )
    claimed = voice_prints.candidates(
        timed, vectors, speaker_of={"SPEAKER_01": "Sam"}, claimed=("Sam",), named_turns=(), policy=policy,
    )
    assert mostly_named == [] and claimed == []
    assert voice_prints.voices(prints_on) == []


def test_an_ignored_voice_raises_nothing_again_and_keeps_only_its_newest_prints(prints_on: Path, policy) -> None:
    """Catches an ignored stranger that returns to the queue, or a store that grows without end for one."""
    refs = [_recording(prints_on, name) for name in ("monday", "tuesday", "wednesday")]
    [voice] = _heard(prints_on, refs[0], axis=3, seed=1, policy=policy)
    _heard(prints_on, refs[1], axis=3, seed=20, policy=policy)

    with library_scope():
        reply = commands.op_manage_voice_prints(prints_on, "answer", voice=voice, answer="ignore")
    _heard(prints_on, refs[2], axis=3, seed=40, policy=policy)

    assert reply["outcome"] == "ignored"
    assert audit.recurring_voice_findings(prints_on) == []
    kept = voice_prints.voice(prints_on, voice)
    assert kept.state == voice_prints.IGNORED
    assert kept.recordings == refs[1:]  # ignored_prints_max is 2: the oldest print went


def test_a_print_whose_source_was_deleted_by_hand_goes_at_the_next_sweep(prints_on: Path, policy) -> None:
    """Catches a voiceprint that outlives the recording it came from."""
    first, second = _recording(prints_on, "monday"), _recording(prints_on, "friday")
    [voice] = _heard(prints_on, first, axis=3, seed=1, policy=policy)
    _heard(prints_on, second, axis=3, seed=50, policy=policy)

    (prints_on / "Knowledge Base" / "Evidence" / "Audio" / "monday.m4a.md").unlink()
    swept = voice_prints.sweep(prints_on, policy=policy)

    assert swept["prints"] == 1
    assert voice_prints.voice(prints_on, voice).recordings == [second]
    assert audit.recurring_voice_findings(prints_on) == []


def test_without_the_join_values_no_print_is_stored_and_no_item_arises(prints_on: Path, uncalibrated) -> None:
    """Catches a stranger's voiceprint kept while no calibrated rule can ever join or name it."""
    for name in ("monday", "friday"):
        assert _heard(prints_on, _recording(prints_on, name), axis=3, seed=1, policy=uncalibrated) == []

    assert voice_prints.voices(prints_on) == []
    assert audit.recurring_voice_findings(prints_on) == []


def test_a_recording_diarized_again_keeps_its_voice_by_turn_overlap(prints_on: Path, policy) -> None:
    """Catches a re-diarized recording that starts a new voice and loses the owner's earlier answer."""
    first, second = _recording(prints_on, "monday"), _recording(prints_on, "friday")
    [voice] = _heard(prints_on, first, axis=3, seed=1, policy=policy)
    _heard(prints_on, second, axis=3, seed=50, policy=policy)
    with library_scope():
        commands.op_manage_voice_prints(prints_on, "answer", voice=voice, answer="ignore")

    # The new run's turns shift and its vector sits far from the old one: only the overlap can carry the voice.
    shifted = tuple((start + 0.5, end + 0.5) for start, end in TURNS)
    again = _heard(prints_on, first, axis=9, seed=90, policy=policy, turns=shifted)

    assert again == [voice]
    assert voice_prints.voice(prints_on, voice).state == voice_prints.IGNORED
    assert len(voice_prints.voices(prints_on)) == 1


class Terminal(io.StringIO):
    """Standard input that reports a terminal, holding what the person types."""

    def isatty(self) -> bool:
        return True


def test_voice_prints_on_takes_only_a_typed_confirmation_at_a_terminal(
    vault: Path, uncalibrated, monkeypatch, capsys,
) -> None:
    """Catches an agent's one-line shell call that turns voice prints on."""
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{voice_prints.CONFIRMATION}\n"))
    assert cli._voice_prints_main(["on", "--vault", str(vault)]) == 2
    assert "CONFIRMATION_REQUIRED" in capsys.readouterr().err
    assert voice_prints.consent_at(vault) is None and not voice_prints.store_dir(vault).exists()

    monkeypatch.setattr("sys.stdin", Terminal(f"{voice_prints.CONFIRMATION}\n"))
    assert cli._voice_prints_main(["on", "--vault", str(vault)]) == 0

    out = capsys.readouterr().out
    assert "consent is not yours to give" in out
    # Without join values the owner is told that nothing is stored yet.
    assert "wait for calibrated values" in out
    assert voice_prints.consent_at(vault) is not None


def test_voice_prints_off_deletes_every_print_with_counts_and_leaves_no_bytes(prints_on: Path, policy, capsys) -> None:
    """Catches a stranger's voiceprint left readable on disk after the owner forgot it or turned prints off."""
    first, second = _recording(prints_on, "monday"), _recording(prints_on, "friday")
    [voice] = _heard(prints_on, first, axis=3, seed=1, policy=policy)
    [other] = _heard(prints_on, second, axis=7, seed=50, policy=policy)
    forgotten = voice_prints.voice(prints_on, other).prints[0].centroid.tobytes()

    assert voice_prints.forget(prints_on, other) == 1
    # secure_delete overwrites the row in the file; the bytes of a forgotten centroid are gone.
    assert forgotten not in voice_prints.store_path(prints_on).read_bytes()

    assert cli._voice_prints_main(["off", "--vault", str(prints_on)]) == 0
    assert "Deleted 1 print(s) of 1 voice(s)" in capsys.readouterr().out
    assert not voice_prints.store_dir(prints_on).exists()
    assert voice_prints.consent_at(prints_on) is None and voice_prints.voice(prints_on, voice) is None


@pytest.fixture
def doors(vault, monkeypatch, tmp_path):
    """Call `manage_memory` with one operation, as a connector host does."""
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    mcp = server_module.build_server(require_auth=False)

    def call(operation: str, arguments: dict) -> dict:
        async def run():
            async with Client(mcp) as client:
                result = await client.call_tool(
                    "manage_memory", {"operation": operation, "arguments": arguments}, raise_on_error=False,
                )
                return json.loads(" ".join(getattr(b, "text", "") for b in result.content))

        return asyncio.run(run())

    yield call
    writer_lease.reset_managers_for_tests()


def test_an_agent_can_relay_an_answer_but_never_name_a_voice(prints_on: Path, policy, doors) -> None:
    """Catches an agent that names a stranger on the owner's behalf through a connector."""
    first, second = _recording(prints_on, "monday"), _recording(prints_on, "friday")
    [voice] = _heard(prints_on, first, axis=3, seed=1, policy=policy)
    _heard(prints_on, second, axis=3, seed=50, policy=policy)

    named = doors("voice_prints.answer", {"voice": voice, "answer": "not_now", "name": "Sam Fixture"})
    deferred = doors("voice_prints.answer", {"voice": voice, "answer": "not_now"})

    assert named["error"]["code"] == "VOICE_NAME_REFUSED" and "Keep a voice" in json.dumps(named["error"]), named
    assert "error" not in deferred and '"deferred"' in json.dumps(deferred), deferred
    assert not voice_profiles.voice_profiles_path(prints_on).exists()
    # Not now holds until the voice is heard once more; then the item returns as a new signal.
    assert voice_print_review.recurring(prints_on) and voice_prints.voice(prints_on, voice).state == voice_prints.OPEN


def test_a_caller_sees_only_the_recordings_it_may_see_and_no_item_below_the_count(
    prints_on: Path, policy, monkeypatch,
) -> None:
    """Catches an item that reveals a recording the caller may not read, by path or by quoted lines."""
    from evermatter.governance import egress

    first, second = _recording(prints_on, "monday"), _recording(prints_on, "friday")
    _heard(prints_on, first, axis=3, seed=1, policy=policy)
    _heard(prints_on, second, axis=3, seed=50, policy=policy)
    monkeypatch.setattr(egress, "release_walk_filter", lambda *_a, **_k: lambda path: "friday" not in path)

    assert audit.recurring_voice_findings(prints_on) == []


def test_the_owner_answer_needs_the_owner(prints_on: Path, policy, monkeypatch) -> None:
    """Catches a scoped connector that forgets or ignores a voice the owner may still want to name."""
    from evermatter.governance import raw_protection

    [voice] = _heard(prints_on, _recording(prints_on, "monday"), axis=3, seed=1, policy=policy)
    monkeypatch.setattr(raw_protection, "has_unrestricted_access", lambda *_a, **_k: False)

    with library_scope(), pytest.raises(OpError) as refused:
        commands.op_manage_voice_prints(prints_on, "answer", voice=voice, answer="forget")

    assert refused.value.code == "VOICE_PRINTS_OWNER_ONLY"
    assert voice_prints.voice(prints_on, voice) is not None


def test_keeping_a_voice_names_it_in_every_recording_that_holds_it(prints_on: Path, policy) -> None:
    """Catches a kept voice whose recordings still show the anonymous label, or whose prints stay stored."""
    first, second = _recording(prints_on, "monday"), _recording(prints_on, "friday", other_first=True)
    # The voice is Speaker A on Monday and Speaker B on Friday: its label is found per recording.
    assert "[Speaker A]: Thanks for having me." in _page(prints_on, "monday")
    assert "[Speaker B]: Thanks for having me." in _page(prints_on, "friday")
    [voice] = _heard(prints_on, first, axis=3, seed=1, policy=policy)
    _heard(prints_on, second, axis=3, seed=50, policy=policy, turns=LATE_TURNS)
    shown = []

    with library_scope():
        kept = enroll_speaker.keep_voice(
            voice, "Sam Fixture", confirm=lambda sample: shown.append(sample.lines) or True, vault_root=prints_on,
        )

    assert any("Thanks for having me." in line for line in shown[0])
    assert kept["not_relabelled"] == [] and len(kept["relabelled"]) == 2
    for name in ("monday", "friday"):
        text = _page(prints_on, name)
        assert "[Sam Fixture]: Thanks for having me." in text and "Mm." in text
    assert voice_prints.voice(prints_on, voice) is None
    assert "Sam Fixture" in voice_profiles.load_profiles(voice_profiles.voice_profiles_path(prints_on), vault_root=prints_on)


def _finished_job(vault: Path, prints: object) -> tuple[media_jobs.MediaJobStore, bool]:
    """A media child's finished recording whose result carries `prints`; the job store and whether it took the result."""
    store = media_jobs.MediaJobStore(vault)
    binary = vault / "Knowledge Base" / "Evidence" / "talk.m4a"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"x")
    binary.with_name("talk.m4a.md").write_text("---\nmedia_type: audio\n---\n", encoding="utf-8")
    store.enqueue(media_jobs.MediaJob(binary, binary.with_name("talk.m4a.md"), "audio"))
    taken = store.record_result(
        store.claim_next(), kind="extraction", sidecar_before_hash="a" * 64,
        binary_identity={"stat": [1, 2, 3, 4, 5], "sha256": "b" * 64},
        payload={"text": "t", "engine": "e", "voice_prints": prints},
    )
    return store, taken


def test_a_measured_print_reaches_the_parent_and_never_the_job_ledger(prints_on: Path) -> None:
    """Catches a voiceprint in the media job ledger, which every backup copies and `off` does not clear."""
    found = voice_prints.Candidate(_vector(3, 1), 18.0, TURNS, TURNS[:1]).payload()
    token = voice_prints.hand_over(prints_on, [found])
    store, taken = _finished_job(prints_on, token)
    assert taken

    [result] = store.pending_results()
    held = b"".join(path.read_bytes() for path in store.path.parent.glob(store.path.name + "*"))
    assert token.encode() in held and json.dumps(found["centroid"][5]).encode() not in held
    [carried] = voice_prints.take(prints_on, result.payload["voice_prints"])
    assert np.allclose(carried["centroid"], found["centroid"]) and carried["turns"] == found["turns"]
    assert voice_prints.take(prints_on, token) is None


def test_the_job_ledger_refuses_a_print(vault: Path) -> None:
    """Catches a caller that writes the vector itself into the ledger."""
    found = voice_prints.Candidate(_vector(3, 1), 18.0, TURNS, TURNS[:1]).payload()

    assert not _finished_job(vault, [found])[1]


def test_a_waiting_print_goes_with_off_and_after_a_day(prints_on: Path) -> None:
    """Catches the print of a result that was never published, kept without an end."""
    found = [voice_prints.Candidate(_vector(3, 1), 18.0, TURNS, TURNS[:1]).payload()]
    late = datetime.now(UTC) + timedelta(days=voice_prints.WAITING_DAYS, hours=1)
    kept = voice_prints.hand_over(prints_on, found, now=late)
    old = voice_prints.hand_over(prints_on, found)

    voice_prints.sweep(prints_on, now=late)
    assert voice_prints.take(prints_on, old) is None and voice_prints.take(prints_on, kept)

    voice_prints.turn_off(prints_on)
    assert voice_prints.hand_over(prints_on, found) is None and not voice_prints.store_path(prints_on).exists()


def test_a_damaged_waiting_print_is_not_stored(prints_on: Path) -> None:
    found = voice_prints.Candidate(_vector(3, 1), 18.0, TURNS, TURNS[:1]).payload()
    token = voice_prints.hand_over(prints_on, [{**found, "centroid": [float("nan")] * WIDTH}])

    assert voice_prints.take(prints_on, token) is None


def test_off_removes_a_damaged_store(prints_on: Path, capsys) -> None:
    """Catches `off` that stops at a store it cannot read and leaves the prints on disk."""
    voice_prints.store_path(prints_on).write_bytes(b"not a database" * 500)

    assert cli._voice_prints_main(["off", "--vault", str(prints_on)]) == 0
    assert "without a count" in capsys.readouterr().out and not voice_prints.store_dir(prints_on).exists()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs a file that this user cannot open")
def test_off_removes_a_store_that_cannot_be_opened(prints_on: Path) -> None:
    """Catches `off` that takes every failure to open the store for a busy one."""
    voice_prints.store_path(prints_on).chmod(0)

    assert voice_prints.turn_off(prints_on)["prints"] is None and not voice_prints.store_dir(prints_on).exists()


def test_off_leaves_a_busy_store_for_the_next_try(prints_on: Path, monkeypatch) -> None:
    """Catches `off` that deletes the files under another process and says that it is done."""
    monkeypatch.setattr(voice_prints, "BUSY_TIMEOUT_MS", 50)
    with sqlite3.connect(voice_prints.store_path(prints_on)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError):
            voice_prints.turn_off(prints_on)
    assert voice_prints.store_path(prints_on).exists()


def test_a_sweep_reads_the_vault_before_it_locks_the_store(prints_on: Path, policy, monkeypatch) -> None:
    """Catches `off` and the media child failing on a store that is locked while a large vault is read."""
    monkeypatch.setattr(voice_prints, "BUSY_TIMEOUT_MS", 50)
    _heard(prints_on, _recording(prints_on, "monday"), axis=3, seed=1, policy=policy)
    found = [voice_prints.Candidate(_vector(4, 1), 18.0, TURNS, TURNS[:1]).payload()]
    old = voice_prints.hand_over(prints_on, found, now=datetime.now(UTC) - timedelta(days=voice_prints.WAITING_DAYS + 1))
    tokens = []

    voice_prints.sweep(prints_on, policy=policy,
                       gone=lambda _ref: bool(tokens.append(voice_prints.hand_over(prints_on, found))))

    assert voice_prints.take(prints_on, old) is None and voice_prints.take(prints_on, tokens[0])


def test_the_store_refuses_a_newer_schema_instead_of_writing_over_it(prints_on: Path) -> None:
    """Catches a rollback release that rewrites a newer release's voice-print store."""
    with sqlite3.connect(voice_prints.store_path(prints_on)) as connection:
        connection.execute("PRAGMA user_version=99")

    with pytest.raises(sqlite3.DatabaseError):
        voice_prints.voices(prints_on)


def test_many_recordings_cost_one_census_and_a_few_transcripts(prints_on: Path, policy, monkeypatch) -> None:
    """Defect: each sweep and each review pass reads every recording of a voice, however often it was heard."""
    refs = [_recording(prints_on, f"day-{day}") for day in range(5)]
    for index, ref in enumerate(refs):
        _heard(prints_on, ref, axis=3, seed=1 + 50 * index, policy=policy)
    read = []
    whole_text = voice_print_review.extraction_parts.whole_text
    monkeypatch.setattr(voice_print_review.extraction_parts, "whole_text",
                        lambda root, page, content: read.append(page) or whole_text(root, page, content))

    def one_by_one(*_args):
        raise AssertionError("a ref was resolved alone")

    monkeypatch.setattr(memory_refs, "resolve_identifier_read_only", one_by_one)

    assert voice_prints.sweep(prints_on, policy=policy) == {"prints": 0, "voices": 0}
    [voice] = voice_print_review.recurring(prints_on, policy=policy)

    assert len(voice.recordings) == 5
    assert [bool(recording.lines) for recording in voice.recordings] == [True] * 3 + [False] * 2
    assert len(read) == voice_print_review.QUOTED_RECORDINGS


def test_a_store_turned_off_during_a_recording_is_not_made_again(prints_on: Path, policy, monkeypatch) -> None:
    """Defect: prints turned off between the question and the write come back without consent."""
    ref = _recording(prints_on, "monday")
    voice_prints.turn_off(prints_on)
    monkeypatch.setattr(voice_prints, "wanted", lambda *_args: True)

    assert _heard(prints_on, ref, axis=3, seed=1, policy=policy) == []
    assert not voice_prints.store_path(prints_on).exists()


def test_an_unread_print_store_leaves_the_rest_of_the_audit(prints_on: Path, policy) -> None:
    """Defect: a print store of a newer release fails the whole audit."""
    with sqlite3.connect(voice_prints.store_path(prints_on)) as connection:
        connection.execute("PRAGMA user_version=99")

    report = audit.audit(prints_on, categories=["recurring_unknown_voice"])

    assert report.findings == []
    assert report.metadata["coverage"]["recurring_unknown_voice"] == "unknown"


def test_release_rules_that_cannot_be_read_leave_the_rest_of_the_audit(prints_on: Path, policy, monkeypatch) -> None:
    """Defect: release rules that cannot be decided fail the whole audit, and with it the attention list."""
    from evermatter.governance import egress

    for index, day in enumerate(("monday", "tuesday", "friday")):
        _heard(prints_on, _recording(prints_on, day), axis=3, seed=1 + 50 * index, policy=policy)

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("release rules unavailable")

    monkeypatch.setattr(egress, "release_walk_filter", unavailable)

    report = audit.audit(prints_on, categories=["recurring_unknown_voice"])

    assert report.findings == []
    assert report.metadata["coverage"]["recurring_unknown_voice"] == "unknown"

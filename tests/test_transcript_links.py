"""A recording and the transcript that arrived as its own file, linked by their wording (OpenSpec
match-standalone-transcripts).

The vault, the media worker, its ledger and the full-text index are real. The speech engine is
scripted: it hears, in each window it is given, the words that the scripted talk holds there, with
their times, so a recording's samples are what an engine would return. Every talk is invented.
"""

from __future__ import annotations

import os
import random
import struct
from pathlib import Path

import pytest
import yaml

from exomem import (
    extract,
    media_jobs,
    media_processing,
    media_worker,
    preserve,
    semantic_segments,
    transcript_links,
    transcript_match,
)

SECONDS = 300.0
CUE_SECONDS = 5.0


def invented_talk(seed: int, cues: int = int(SECONDS / CUE_SECONDS)) -> list[str]:
    """Lines of an invented talk: random words of an invented vocabulary, so every triple is rare."""
    rng = random.Random(seed)
    words = ["".join(rng.choice("bdfgklmnprstvz") + rng.choice("aeiou") for _ in range(3)) for _ in range(400)]
    return [" ".join(rng.choice(words) for _ in range(12)) for _ in range(cues)]


def srt(lines: list[str], *, shift: float = 0.0) -> str:
    def stamp(seconds: float) -> str:
        whole = int(seconds)
        return f"{whole // 3600:02d}:{whole % 3600 // 60:02d}:{whole % 60:02d},{int(round((seconds - whole) * 1000)):03d}"

    return "\n".join(
        f"{at + 1}\n{stamp(at * CUE_SECONDS + shift)} --> {stamp(at * CUE_SECONDS + shift + CUE_SECONDS - 0.5)}\n{line}\n"
        for at, line in enumerate(lines)
    )


def wav(seconds: float = SECONDS, rate: int = 8000) -> bytes:
    """Silence of the recording's length: the scripted engine decides what is heard, PyAV what is decoded."""
    data = b"\0\0" * int(seconds * rate)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(data), b"WAVE", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16, b"data", len(data)
    )
    return header + data


class ScriptedEngine:
    """Hears `talk` in each sample window: the window's index in its file name says where it starts."""

    def __init__(self, talk: list[str], duration: float = SECONDS) -> None:
        self.talk = talk
        self.duration = duration
        self.windows = 0

    def transcribe(self, path: Path):
        self.windows += 1
        index = int(Path(path).stem.rsplit("-", 1)[1])
        start = self.duration * transcript_match.SAMPLE_POSITIONS[index]
        heard = []
        for at, line in enumerate(self.talk):
            begins = at * CUE_SECONDS
            if start <= begins < start + transcript_match.SAMPLE_SECONDS:
                heard.append(Segment(begins - start, begins - start + CUE_SECONDS, line))
        return heard, "scripted"


class Segment:
    def __init__(self, start: float, end: float, text: str) -> None:
        self.start, self.end, self.text = start, end, text


@pytest.fixture
def speech(monkeypatch: pytest.MonkeyPatch):
    """The scripted engine for samples and for whole transcriptions, and the whole transcriptions it made."""
    state = {"talk": invented_talk(1), "transcribed": []}

    def transcribe_whole(path, **kwargs):
        media_type = kwargs.get("media_type")
        if media_type not in {"audio", "video"}:
            return real_extract(path, **kwargs)
        state["transcribed"].append(Path(path).name)
        text = semantic_segments.render_timed_lines(
            [(at * CUE_SECONDS, at * CUE_SECONDS + CUE_SECONDS, line, None) for at, line in enumerate(state["talk"])]
        )
        return extract.ExtractResult(text=text, media_type=media_type, engine="scripted-engine")

    real_extract = extract.extract_text
    monkeypatch.setattr(extract, "extract_text", transcribe_whole)
    monkeypatch.setattr(extract, "get_transcriber", lambda: ScriptedEngine(state["talk"]))
    return state


@pytest.fixture
def vault(duplicate_index: Path) -> Path:
    """The fixture vault with its full-text index built, as a running service keeps it."""
    return duplicate_index


def file(vault: Path, name: str, data: bytes):
    stored = preserve.preserve_bytes(vault, scope="Talks", category="audio", filename=name, data=data)
    media_processing.reconcile_media(vault, vault / stored.path, explicit=False)
    return stored


def run_worker(vault: Path, *, rounds: int = 6) -> None:
    """The media child works the ledger until it is idle and the serving process publishes what it left, until
    no stage is left: a published text queues its comparison, which the next child runs."""
    ledger = media_jobs.MediaJobStore(vault)
    for _ in range(rounds):
        assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.05) == 0
        worker = media_worker.MediaWorker(vault, execution_mode="process")
        worker._drain_parent_results()
        worker._start_handoff()
        if worker._handoff_thread is not None:
            worker._handoff_thread.join(60)
        if not ledger.pending_result_count() and not [job for job in ledger.pending_jobs() if job.state == "pending"]:
            return


def page(vault: Path, stored) -> tuple[dict, str]:
    content = (vault / stored.sidecar_path).read_text(encoding="utf-8")
    raw, body = content.removeprefix("---\n").split("\n---\n", 1)
    return yaml.safe_load(raw), body


def link(stored) -> str:
    return transcript_links.link_to(Path(stored.sidecar_path).as_posix())


def test_subtitles_filed_before_their_recording_give_it_their_text_and_a_visible_link(vault, speech):
    subtitles = file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)

    fields, body = page(vault, recording)
    assert speech["transcribed"] == []
    assert fields["transcripts"] == [link(subtitles)]
    assert fields["transcripts_matched"] == [link(subtitles)]
    assert fields["text_from"] == link(subtitles)
    assert fields["transcripts_matched_at"]
    assert fields["extracted_by"] == "subtitles"
    assert speech["talk"][30] in body
    assert media_jobs.MediaJobStore(vault).get_by_binary(vault / recording.path) is None


def test_a_transcript_filed_after_its_recording_was_transcribed_is_linked_and_the_recording_keeps_its_text(vault, speech):
    recording = file(vault, "talk.wav", wav())
    run_worker(vault)
    assert speech["transcribed"] == ["talk.wav"]
    subtitles = file(vault, "talk.srt", srt(speech["talk"]).encode())
    run_worker(vault)

    fields, _body = page(vault, recording)
    assert fields["transcripts"] == [link(subtitles)]
    assert fields["transcripts_matched"] == [link(subtitles)]
    assert "text_from" not in fields
    assert fields["extracted_by"] == "scripted-engine"
    assert speech["transcribed"] == ["talk.wav"]
    assert media_jobs.MediaJobStore(vault).pending_jobs() == []

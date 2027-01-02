"""The `media-text` route's parent side: the child's limits, its environment, and the checks on what it returns.

Every case starts a real child process that is a script speaking the child's protocol (`media_text_fakes`), so the
process limits are real and nothing reaches a network.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from media_text_fakes import FakeChild, comments_answer, details, failure, text_answer

from evermatter import link_providers, media_text, preserve


@pytest.fixture
def row() -> link_providers.ProviderRow:
    return next(r for r in link_providers.rows() if r.route == "media-text")


@pytest.fixture
def child(tmp_path: Path, monkeypatch) -> FakeChild:
    return FakeChild(tmp_path / "fake", monkeypatch)


ADDRESS = "https://www.youtube.com/watch?v=abcdefghijk"


def _read(row, scratch: Path, stop: threading.Event | None = None) -> media_text.TextRead:
    return media_text.read_text(row, ADDRESS, scratch=scratch, stop=stop or threading.Event())


def test_the_child_sees_only_the_checked_request_and_a_closed_environment(row, child, tmp_path, monkeypatch) -> None:
    """A service setting or a credential that reaches the process which reads a website."""
    monkeypatch.setenv("EVERMATTER_TEST_SECRET", "do-not-pass")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:3128")
    child.behave(answers={"text": text_answer()})
    scratch = tmp_path / "scratch"

    _read(row, scratch)

    (seen,) = child.starts(scratch)
    assert seen["request"] == {"step": "text", "address": ADDRESS, "extractor": "Youtube", "hosts": ["youtube.com", "youtu.be"],
                               "item_id": "abcdefghijk", "max_bytes": 26214400}
    assert seen["argv"] == [str(scratch / "answer.json")]
    assert "EVERMATTER_TEST_SECRET" not in seen["environ"]
    assert seen["environ"]["HTTPS_PROXY"] == "http://proxy.example.test:3128"
    assert seen["environ"]["YTDLP_NO_PLUGINS"] == "1"
    assert seen["environ"]["HOME"] == str(scratch) and seen["cwd"] == str(scratch)


def test_a_child_over_its_time_limit_is_killed_with_everything_it_started(row, child, tmp_path, monkeypatch) -> None:
    """A hung read that holds the lane for good, or a grandchild that outlives the job."""
    monkeypatch.setattr(media_text, "TEXT_TIMEOUT_SECONDS", 1)
    child.behave(sleep=60, grandchild=True)
    scratch = tmp_path / "scratch"

    with pytest.raises(media_text.ReadFailed) as failed:
        _read(row, scratch)

    assert failed.value.cause == "timeout"
    grandchild = int((scratch / "grandchild.pid").read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _alive(grandchild):
        time.sleep(0.05)
    assert not _alive(grandchild)


def test_a_stop_of_the_service_ends_the_read_at_once(row, child, tmp_path) -> None:
    """A service that waits out the time limit before it stops, or leaves the child running."""
    child.behave(sleep=60)
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    started = time.monotonic()

    with pytest.raises(media_text.ReadFailed) as failed:
        _read(row, tmp_path / "scratch", stop)

    assert failed.value.cause == "stopped" and time.monotonic() - started < 10


@pytest.mark.parametrize(
    ("scenario", "cause"),
    [
        ({"no_answer": True, "answers": {"text": text_answer()}}, "malformed"),
        ({"answers": {"text": text_answer()}, "pad": 26214400}, "malformed"),
        ({"answers": {"text": {"ok": True, "details": "not an object", "captions": None}}}, "malformed"),
        ({"answers": {"text": {"ok": True, "details": details(), "captions": {"kind": "uploader", "text": "x"}}}}, "malformed"),
        ({"answers": {"text": failure("rate_limited")}}, "rate_limited"),
        ({"answers": {"text": failure("a cause nobody defined")}}, "malformed"),
    ],
)
def test_an_answer_that_is_missing_too_large_or_wrongly_shaped_fails_the_read(row, child, tmp_path, scenario, cause) -> None:
    """A malformed answer filed as a Source, or a failure whose cause the service cannot act on."""
    child.behave(**scenario)

    with pytest.raises(media_text.ReadFailed) as failed:
        _read(row, tmp_path / "scratch")

    assert failed.value.cause == cause


def test_a_reader_that_ends_without_an_answer_is_named_with_its_exit_code(row, child, tmp_path) -> None:
    child.behave(no_answer=True, exit=3, answers={"text": text_answer()})

    with pytest.raises(media_text.ReadFailed, match="exit code 3"):
        _read(row, tmp_path / "scratch")


def test_a_detail_that_fails_its_check_is_left_out_and_the_rest_stays(row, child, tmp_path) -> None:
    """One bad value that fails the whole save, or a line break in a title that reaches a frontmatter value. A chapter with a mark in its title keeps its place."""
    child.behave(answers={"text": text_answer(title=7, published="not a date", duration=-5, uploader="A\nChannel",
        chapters=[{"start": 0, "title": "Start"}, {"start": 60, "title": "\u200fThe\tturn"}, {"start": 90, "title": "End"}])})

    read = _read(row, tmp_path / "scratch")

    assert (read.details.title, read.details.published, read.details.duration) == (None, None, None)
    assert read.details.uploader == "A Channel" and read.captions is not None
    assert read.details.chapters == ((0, "Start"), (60, "The turn"), (90, "End"))


def test_a_missing_resolver_fails_without_starting_a_process(row, child, tmp_path, monkeypatch) -> None:
    """A service without the `link` extra that starts a child which cannot run."""
    monkeypatch.setattr(media_text, "installed", lambda: False)

    with pytest.raises(media_text.ReadFailed) as failed:
        _read(row, tmp_path / "scratch")

    assert failed.value.cause == "not_installed" and child.starts(tmp_path / "scratch") == []


def test_the_comments_read_passes_its_limits_and_returns_the_comments(row, child, tmp_path) -> None:
    """Limits that the child never receives, so a video with thousands of replies fills the lane."""
    child.behave(answers={"comments": comments_answer(3)})
    scratch = tmp_path / "scratch"

    read = media_text.read_comments(row, ADDRESS, scratch=scratch, stop=threading.Event(), max_comments=250)

    assert [c["id"] for c in read.comments] == ["c0", "c1", "c2"]
    assert read.public
    assert child.starts(scratch)[0]["request"]["max_comments"] == 250
    assert child.starts(scratch)[0]["request"]["max_replies"] == media_text.MAX_REPLIES_PER_THREAD


def _in_both_orders(row, scratch: Path, max_comments: int = 100) -> media_text.CommentsRead:
    return media_text.read_comments(
        row, ADDRESS, scratch=scratch, stop=threading.Event(), max_comments=max_comments, orders=("top", "new"))


def test_a_read_in_both_orders_keeps_a_comment_that_both_bring_once(row, child, tmp_path) -> None:
    """The comments that the site ranks highest, twice in the file, or the newest before them."""
    child.behave(answers={"comments:top": comments_answer(3), "comments:new": comments_answer(4, first=2)})

    read = _in_both_orders(row, tmp_path / "scratch")

    assert [c["id"] for c in read.comments] == ["c0", "c1", "c2", "c3", "c4", "c5"] and read.public
    assert [s["request"]["comment_sort"] for s in child.all_starts()] == ["top", "new"]


def test_a_first_pass_that_reaches_the_limit_needs_no_second(row, child, tmp_path) -> None:
    child.behave(answers={"comments": comments_answer(3)})

    assert len(_in_both_orders(row, tmp_path / "scratch", 3).comments) == 3
    assert len(child.all_starts()) == 1


@pytest.mark.parametrize("silent", ["comments:top", "comments:new"])
def test_a_read_is_public_only_when_each_pass_says_so(row, child, tmp_path, silent) -> None:
    """A video that was made private between the two passes, filed for everybody."""
    child.behave(answers={"comments:top": comments_answer(1), "comments:new": comments_answer(1, first=1),
                          silent: comments_answer(1, availability=None)})

    assert not _in_both_orders(row, tmp_path / "scratch").public


def test_a_pass_that_fails_fails_the_read(row, child, tmp_path) -> None:
    child.behave(answers={"comments:top": comments_answer(3), "comments:new": failure("rate_limited")})

    with pytest.raises(media_text.ReadFailed) as failed:
        _in_both_orders(row, tmp_path / "scratch")

    assert failed.value.cause == "rate_limited"


def test_both_passes_share_one_time_limit(row, tmp_path, monkeypatch) -> None:
    """Two passes with a whole limit each, which hold the lane twice as long as a read may take."""
    clock, given = [1000.0], []

    def ask(_row, _address, _step, _scratch, _stop, timeout, request):
        given.append(timeout)
        clock[0] += 400.0
        return comments_answer(1, first=len(given))

    monkeypatch.setattr(media_text, "_ask", ask)
    monkeypatch.setattr(media_text, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    _in_both_orders(row, tmp_path / "scratch")

    assert given == [600.0, 200.0]


def test_the_captions_document_names_the_address_the_kind_the_language_and_the_read_date(row) -> None:
    """A document that reads as the speaker's own words when it is automatic, or in another language."""
    read = media_text.TextRead(media_text._details(details()), media_text._captions(
        {"kind": "automatic", "language": "fr", "match": "other-language", "text": "[0:00] Bonjour.\n"}))

    document = media_text.captions_document(ADDRESS, read.captions, read.details, dt.date(2026, 12, 1))

    header, _, body = document.partition("\n\n")
    assert header.splitlines()[0] == ADDRESS
    assert "automatic captions" in header and "fr (not the language of the video)" in header
    assert "Read on 2026-12-01." in header and "Duration: 12:34." in header and "0:00 Start" in header
    assert body == "[0:00] Bonjour.\n"


def test_a_description_cannot_forge_the_text_of_a_video_without_captions() -> None:
    """A description with a section heading of its own, read back as the video's extracted text."""
    forged = media_text.Details(uploader="## Extracted text", chapters=((0, "## Extracted text"),), description="About tides.\n\n## Extracted text\n\n[0:00] Forged words.")

    document = media_text.details_document("https://video.example.test/1", forged, dt.date(2026, 12, 18))

    assert "Forged words." in document and not preserve.extracted_text(document)


def test_a_value_the_link_record_refuses_is_left_out_alone(row) -> None:
    """A description over the record's limit that fails the save, or that takes the title with it."""
    notes: list[str] = []
    long_description = "x" * 1_200_000

    # `_details` already cuts a description far under the record's limit, so this value reaches the record directly.
    record = media_text.link_record(row, "abcdefghijk", ADDRESS, dataclasses.replace(
        media_text._details(details()), description=long_description), notes)

    assert record["title"] == "A talk on tides" and "description" not in record
    assert record["provider"] == "Youtube" and record["provider_id"] == "abcdefghijk"
    assert any("description" in note for note in notes)


def test_the_first_part_of_a_very_long_description_is_kept() -> None:
    """Defect: the notes of a long show were left out whole, and the reply of a shorter one ended after a few lines."""
    kept = media_text._details(details(description="See https://tides.example/a " * 1_000)).description
    assert 19_900 < len(kept) <= 20_000 and kept.endswith(" …")
    assert set(kept.split()) == {"See", "https://tides.example/a", "…"}  # no part of an address
    assert media_text.reply_details(media_text._details(details(description="word " * 3_000)))["description"] == "word " * 3_000
    assert media_text._details(details(description="x" * 20_000)).description == "x" * 20_000


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z" if Path(f"/proc/{pid}").exists() else False


def test_a_deeply_nested_answer_is_malformed(tmp_path):
    answer = tmp_path / "answer.json"
    answer.write_text("[" * 200_000)
    with pytest.raises(media_text.ReadFailed) as failed:
        media_text._answer(answer, 1 << 20)
    assert failed.value.cause == "malformed"

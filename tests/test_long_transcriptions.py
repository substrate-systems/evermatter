"""A transcription longer than one page is saved whole: part pages hold the rest, and a search finds its last line.

A recording of some hours has a text over the former limit of 100,000 characters, which refused the text whole, and the
captions of a long video with it. The page cap is lowered here so that the text needs several pages.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_attachment_custody import (  # noqa: F401 - lease is a fixture
    _command,
    _hold,
    _local_session,
    _preserve,
    _source_schema,
    lease,
)

from evermatter import client_artifacts, commands, extraction_parts, preserve
from evermatter import find as find_module
from evermatter.cli_ops import OpError
from evermatter.governance import raw_protection
from evermatter.vault import parse_frontmatter

FORMER_LIMIT = 100_000
LAST = "zorblax quillfeather"
LINK = {"provider": "ExampleProvider", "provider_id": "743933", "url": "https://example.test/posts/743933",
        "title": "A long talk"}


@pytest.fixture(autouse=True)
def _small_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preserve, "_MAX_EXTRACT_BYTES", 50_000)


def _spoken() -> str:
    """The lines of a long talk; its last line says `LAST`."""
    lines = [f"Speaker note {number}: the orchard plan keeps row {number} for pears." for number in range(2_200)]
    return "\n".join([*lines, f"We close with the {LAST}."])


def _captions(lines: int) -> bytes:
    """A publisher's caption track of `lines` cues, one every four seconds; its last cue says `LAST`."""
    def at(second: int) -> str:
        return f"{second // 3600:02d}:{second // 60 % 60:02d}:{second % 60:02d}.000"

    cues = [f"{at(4 * n)} --> {at(4 * n + 3)}\nCaption {n}: the orchard plan keeps row {n} for pears.\n" for n in range(lines)]
    return ("WEBVTT\n\n" + "\n".join([*cues, f"{at(4 * lines)} --> {at(4 * lines + 3)}\nWe close with the {LAST}.\n"])).encode()


def _save_source(lease, vault: Path, key: str, text: str, **extra) -> Path:  # noqa: F811
    with _local_session("session-home"):
        handle = _hold(vault, b"\x00\x00\x00\x18ftypmp42synthetic", lane="source", name="talk.mp4",
                       content_type="video/mp4")["file"]
        reply = lease.invoke_command(
            _command("capture_source"), vault, _source_schema(vault), title="A long talk", source_kind="video",
            files=[handle], idempotency_key=key, transcriptions=[{"file_id": handle["file_id"], "text": text}], **extra,
        )
    row = reply["files"][0]
    assert row["outcome"] == "stored" and row["transcription"]["state"] == "recorded", row
    return vault / row["page"]


def _save_evidence(lease, vault: Path, key: str, text: str) -> dict:  # noqa: F811
    with _local_session("session-home"):
        handle = _hold(vault, b"synthetic recording", name="talk.mp3", content_type="audio/mpeg")["file"]
        return _preserve(lease, vault, [handle], key, transcriptions=[{"file_id": handle["file_id"], "text": text}])["files"][0]


def _assert_whole(vault: Path, page: Path, text: str) -> list[Path]:
    """The page and its parts hold `text` character for character; return the parts."""
    content = page.read_text(encoding="utf-8")
    front = parse_frontmatter(content, strict=True)[0]
    assert front["extracted_by"] == "client-transcription"
    parts = sorted(extraction_parts.folder_for(page).glob("part-*.md"))
    assert front["extraction_parts"] == len(parts) + 1 > 2
    assert extraction_parts.whole_text(vault, page, content) == text
    assert LAST not in content and LAST in parts[-1].read_text(encoding="utf-8")
    return parts


def _assert_found(vault: Path, page: Path) -> None:
    """A search for the last line gives the file's own page, and the place that the hit names opens that line."""
    [hit] = find_module.find(vault, query=LAST)
    assert hit.path == page.relative_to(vault).as_posix() and hit.matched_part > 1
    assert LAST in hit.passage["text"]
    assert LAST in commands.op_read_memory(vault, path=hit.path, offset=hit.passage["offset"])["body"]


def test_a_long_transcription_of_an_evidence_file_is_saved_whole_and_found(vault: Path, lease) -> None:  # noqa: F811
    text = _spoken()
    row = _save_evidence(lease, vault, "long-evidence", text)

    assert len(text) > FORMER_LIMIT and row["transcription"]["state"] == "recorded", row
    page = vault / row["transcription"]["page"]
    _assert_whole(vault, page, text)
    _assert_found(vault, page)


def test_a_long_transcription_of_a_saved_link_is_kept_whole_and_found(vault: Path, lease) -> None:  # noqa: F811
    """The save that `evermatter save LINK` makes: a file Source with its link, and the captions as its transcription."""
    text = _spoken()
    page = _save_source(lease, vault, "long-link", text, link=LINK)

    _assert_whole(vault, page, text)
    _assert_found(vault, page)


def test_the_captions_of_a_long_video_all_become_its_transcription() -> None:
    """The other half of that save: the command reads the whole caption track under the same limit as the save."""
    pytest.importorskip("yt_dlp")
    from evermatter import link_resolver

    text, left_out = link_resolver.transcript_from_bytes(
        _captions(2_200), max_chars=client_artifacts.MAX_TRANSCRIPTION_CHARS)

    assert left_out is None and len(text) > FORMER_LIMIT and text.endswith(f"We close with the {LAST}.")


def test_the_parts_of_an_owner_only_source_carry_the_owner_only_mark(vault: Path, lease) -> None:  # noqa: F811
    """A video saved with a login is owner-only, and so is every page that holds a piece of its text."""
    text = _spoken()
    page = _save_source(lease, vault, "long-owner-only", text, link=LINK, raw_protection=True)

    for part in _assert_whole(vault, page, text):
        assert raw_protection.marked(part.relative_to(vault).as_posix()), part


def test_a_short_transcription_of_a_source_stays_on_its_page(vault: Path, lease) -> None:  # noqa: F811
    """What worked before: one page, and no folder of parts."""
    page = _save_source(lease, vault, "short", f"We close with the {LAST}.")

    content = page.read_text(encoding="utf-8")
    assert LAST in content and "extraction_parts" not in parse_frontmatter(content)[0]
    assert not extraction_parts.folder_for(page).exists()


@pytest.mark.usefixtures("duplicate_index")
def test_the_same_file_with_the_same_long_text_reads_as_recorded(vault: Path, lease) -> None:  # noqa: F811
    """The answer about a file that was there compares the whole text, not its first page."""
    text = _spoken()
    first = _save_evidence(lease, vault, "long-first", text)
    again = _save_evidence(lease, vault, "long-again", text)

    assert (first["state"], again["state"]) == ("stored", "already_stored"), again
    assert again["transcription"]["state"] == "recorded", again


def test_a_runaway_transcription_is_refused_with_the_figure_and_the_way_on(vault: Path, lease) -> None:  # noqa: F811
    limit = client_artifacts.MAX_TRANSCRIPTION_CHARS
    with pytest.raises(OpError) as refused:
        _save_evidence(lease, vault, "runaway", "x" * (limit + 1))

    assert f"{limit + 1:,}" in refused.value.message and f"at most {limit:,}" in refused.value.message
    assert refused.value.remediation.endswith("save the text as a file of its own.")
    assert refused.value.details["field"] == "transcriptions"


def test_captions_over_the_limit_name_the_figure_and_who_writes_the_text() -> None:
    pytest.importorskip("yt_dlp")
    from evermatter import link_resolver

    text, left_out = link_resolver.transcript_from_bytes(_captions(3), max_chars=50)

    assert text is None and "at most 50 can be saved" in left_out
    assert left_out.endswith("the service transcribes the recording itself")

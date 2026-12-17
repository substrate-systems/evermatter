"""`evermatter save <link> --file`: a media file the person holds, filed for a link, against a real service surface.

No site is served here: the command must not need one. Invented extractors stand in for providers, and
invented rows give them a kind or none. Everything else is the shipped code, and the held uploads, the Evidence
filing and `save_source` run in process, as in `test_link_save`.
"""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811
from __future__ import annotations

import asyncio
import json
import socket
from types import SimpleNamespace

import pytest
from duplicate_fixtures import index, source_filing
from exomem.__main__ import _save_main
from exomem.governance import raw_protection
from exomem.vault import parse_frontmatter
from test_agent_upload_handoff import upload_env  # noqa: F401 - the fixture is used by name
from test_link_save import _FailsFirstSave, _transport_stream, service  # noqa: F401 - the fixture is used by name

from exomem import link_providers, link_save, state_paths

pytest.importorskip("av")
yt_dlp = pytest.importorskip("yt_dlp")
from yt_dlp.extractor.common import InfoExtractor  # noqa: E402
from yt_dlp.globals import extractors  # noqa: E402

# 630 bytes: under the one-shot limit that the `service` fixture sets, so the file goes up as one held upload.
MEDIA = b"invented media bytes " * 30
LINK = "https://video.example/watch?v=abc123"
NO_ID_LINK = "https://pages.example/read/a-page"


@pytest.fixture(autouse=True)
def providers(monkeypatch):
    """Invented providers: an id and no address in its row, an id and a row address, no id at all, and a playlist."""

    class ListHostIE(InfoExtractor):
        # One clip inside a playlist: the match's id is the playlist's, and the extractor may return either.
        _VALID_URL = r"https://video\.example/watch\?v=[a-z0-9]+&list=(?P<id>[A-Za-z0-9]+)"
        _RETURN_TYPE = "any"

    class VideoHostIE(InfoExtractor):
        _VALID_URL = r"https://video\.example/(?:s/|watch\?v=)(?P<id>[a-z0-9]+)"
        _RETURN_TYPE = "video"

    class PostHostIE(InfoExtractor):
        _VALID_URL = r"https://posts\.example/p/(?:[\w-]+-)?(?P<id>\d+)"

    class PageHostIE(InfoExtractor):
        _VALID_URL = r"https://pages\.example/(?:read|view)/[\w-]+"

    class ShortHostIE(InfoExtractor):
        _VALID_URL = r"https://short\.example/(?P<id>[A-Za-z0-9]+)"

    classes = {
        "ListHostIE": ListHostIE,  # first: the clip's own pattern also matches the start of a playlist link
        "VideoHostIE": VideoHostIE,
        "PostHostIE": PostHostIE,
        "PageHostIE": PageHostIE,
        "ShortHostIE": ShortHostIE,
    }
    monkeypatch.setattr(extractors, "value", {**classes, **extractors.value})
    monkeypatch.setattr(
        link_providers,
        "rows",
        lambda: (
            link_providers.ProviderRow("VideoHost", "link", False, None, "video"),
            link_providers.ProviderRow("PostHost", "link", False, "https://posts.example/p/{id}", "article"),
            link_providers.ProviderRow(None, "link", True, None, "article"),
        ),
    )


def _comment(number: int, **extra) -> dict:
    return {
        "id": f"c{number}",
        "parent": "root",
        "author": f"Reader {number}",
        "text": f"Comment {number}",
        "like_count": number,
        "_time_text": "3 months ago",
        **extra,
    }


def _comments(count: int = 3) -> list[dict]:
    return [_comment(number) for number in range(1, count + 1)]


def _info(**overrides) -> dict:
    """The processed metadata of the invented clip, as a person's downloader would write it."""
    return {
        "id": "abc123",
        "extractor_key": "VideoHost",
        "webpage_url": LINK,
        "title": "A short clip",
        "uploader": "A Creator",
        "upload_date": "20261104",
        "description": "The clip's own description.",
        "availability": "public",
        "epoch": 1793000000,
        "comment_count": 12,
        **overrides,
    }


class _Calls:
    """The service's client, recording each tool call. `entered` says whether the command opened a connection at all."""

    def __init__(self, client) -> None:
        self.client, self.calls, self.entered = client, [], False

    async def __aenter__(self):
        self.entered = True
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self.client.__aexit__(*exc)

    async def call_tool(self, name, arguments, **options):
        self.calls.append((name, arguments))
        return await self.client.call_tool(name, arguments, **options)

    @property
    def names(self) -> list[str]:
        return [name for name, _arguments in self.calls]


def _device(tmp_path, *, media: bytes = MEDIA, info: dict | None = None, name: str = "clip.mp4"):
    """The person's files, as paths for the command's `--file` and `--info`."""
    folder = tmp_path / "device"
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(media)
    arguments = ["--file", str(folder / name)]
    if info is not None:
        (folder / "clip.info.json").write_text(json.dumps(info), encoding="utf-8")
        arguments += ["--info", str(folder / "clip.info.json")]
    return arguments


def _save(service, capsys, link, *args, client=None):
    vault, service_client, transport = service
    code = _save_main(
        [link, "--service", "https://capture.example/mcp", *args],
        client_factory=lambda _url: client or service_client,
        upload_transport=transport,
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _source_path(out: str) -> str:
    return next(line.split("source: ", 1)[1] for line in out.splitlines() if "source: " in line)


def _front(vault, out: str) -> dict:
    return parse_frontmatter((vault / _source_path(out)).read_text(encoding="utf-8"))[0]


def _sources(vault) -> list:
    pages = sorted((vault / "Knowledge Base/Sources").rglob("*.md"))
    return [p for p in pages if parse_frontmatter(p.read_text(encoding="utf-8"))[0].get("type") == "source"]


def _evidence_pages(vault) -> list:
    return sorted((vault / "Knowledge Base/Evidence").rglob("*discussion*.md"))


def test_a_file_is_filed_with_no_downloader_and_no_outbound_connection(service, capsys, tmp_path, monkeypatch):
    # Failure caught: a change that routes `--file` through the downloader, or opens a connection to the site another way.
    def refuse(*_args, **_kwargs):
        raise AssertionError("the command reached for the network")

    monkeypatch.setattr(yt_dlp, "YoutubeDL", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    vault = service[0]
    index(vault)

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path), "--kind", "video")

    assert code == 0, err
    assert out.splitlines()[0] == "Saved: clip.mp4 is kept with its link; nothing was downloaded."
    page = vault / _source_path(out)
    [original] = [p for p in page.parent.iterdir() if p.suffix == ".mp4"]
    assert original.read_bytes() == MEDIA


def test_the_downloaders_processed_metadata_gives_the_seven_key_link_record(service, capsys, tmp_path):
    # Failure caught: a mapping that is tested only on the unprocessed dict the download path reads, never on the file the person has.
    vault = service[0]
    index(vault)

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=_info()))

    assert code == 0, err
    page = vault / _source_path(out)
    front, body, *_ = parse_frontmatter(page.read_text(encoding="utf-8"))
    assert (front["link_provider"], front["provider_id"], front["url"]) == ("VideoHost", "abc123", LINK)
    assert (str(front["published"]), front["uploader"], front["title"]) == ("2026-11-04", "A Creator", "A short clip")
    assert "The clip's own description." in body
    assert front["source_type"] == "video"  # the matched row's kind, as no --kind was given


def test_two_links_to_one_item_file_under_one_address_and_store_no_share_token(service, capsys, tmp_path):
    # Failure caught: two Sources for one item, or a share token kept in the Source.
    vault = service[0]
    index(vault)
    already = len(_sources(vault))  # the fixture vault holds Sources of its own
    info = _info()
    shared = "https://video.example/s/abc123?share=tok1"
    code, out, err = _save(service, capsys, shared, *_device(tmp_path, info=info))
    assert code == 0, err
    page = _source_path(out)
    assert _front(vault, out)["url"] == LINK
    assert "tok1" not in (vault / page).read_text(encoding="utf-8")
    index(vault, page)

    # Other bytes, so that only the address can say that the item is already kept.
    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=info, media=MEDIA + b"!"))

    assert code == 0 and out.startswith("Already saved:") and page in out
    assert len(_sources(vault)) == already + 1


def test_a_short_share_link_whose_id_is_a_token_is_refused_and_the_message_names_the_full_address(
    service, capsys, tmp_path
):
    # Failure caught: a share link filed under a token that names no item, or a refusal that names no fix.
    calls = _Calls(service[1])

    code, out, err = _save(
        service, capsys, "https://short.example/Zk9xQ", *_device(tmp_path, info=_info()), "--kind", "video", client=calls
    )

    assert code == 1 and "code: LINK_FILE_MISMATCH" in err and out == ""
    assert "give the post's full address as the link" in err and calls.calls == []


@pytest.mark.parametrize(
    ("link", "info"),
    [
        (LINK, _info(id="zzz999", webpage_url=None)),
        (LINK, _info(webpage_url="https://video.example/watch?v=zzz999")),
        (LINK, _info(extractor_key="OtherHost", webpage_url=None)),  # the same id at another provider
        ("https://unknown.example/clip", _info(extractor_key=None)),  # nothing but the link says whose item this is
    ],
    ids=["another-id", "another-page-address", "another-provider", "link-with-no-provider"],
)
def test_metadata_for_another_item_stops_before_any_request_to_the_service(service, capsys, tmp_path, link, info):
    # Failure caught: a copy filed under the wrong link, or a sign-in made for a pair that cannot match.
    calls = _Calls(service[1])

    code, out, err = _save(service, capsys, link, *_device(tmp_path, info=info), "--kind", "video", client=calls)

    assert code == 1 and "code: LINK_FILE_MISMATCH" in err and out == ""
    assert not calls.entered and calls.calls == []


@pytest.mark.parametrize(
    "info",
    [
        _info(
            id="100000000000000002", display_id="100000000000000001", extractor_key="PostHost",
            webpage_url="https://posts.example/p/100000000000000001",
        ),
        _info(id="100000000000000002", extractor_key="VideoHost", webpage_url="https://posts.example/p/100000000000000001"),
        _info(id="100000000000000002", display_id="100000000000000001", extractor_key="PostHost", webpage_url=None),
    ],
    ids=["the-page-ties-and-the-id-is-the-medias", "the-page-ties-and-an-embedded-player-states-its-own", "the-display-id-ties"],
)
def test_metadata_whose_id_is_the_medias_ties_to_the_post_by_its_page_or_display_id(service, capsys, tmp_path, info):
    # Failure caught: a refusal of the downloader's own file for a post whose `id` names the media, not the post.
    vault = service[0]
    index(vault)
    link = "https://posts.example/p/100000000000000001"

    code, out, err = _save(service, capsys, link, *_device(tmp_path, info=info), "--kind", "video")

    assert code == 0, err
    assert "not tied" not in out.splitlines()[0]
    front = _front(vault, out)
    assert (front["link_provider"], front["provider_id"], front["url"]) == ("PostHost", "100000000000000001", link)
    assert front["title"] == "A short clip"


def test_one_clip_inside_a_playlist_link_is_refused_and_the_message_names_the_clips_own_address(service, capsys, tmp_path):
    # Failure caught: a Source whose record names the playlist's id as the clip's.
    calls = _Calls(service[1])

    code, out, err = _save(
        service, capsys, "https://video.example/watch?v=abc123&list=PL1", *_device(tmp_path), "--kind", "video", client=calls
    )

    assert code == 1 and out == "" and "code: PLAYLIST_REFUSED" in err
    assert "https://video.example/watch?v=abc123 as the link" in err and not calls.entered


def test_an_extractor_with_no_id_takes_the_metadata_id_only_when_its_page_address_is_the_link(service, capsys, tmp_path):
    # Failure caught: a record that carries the id of another item.
    vault = service[0]
    index(vault)

    info = _info(extractor_key="PageHost", webpage_url=NO_ID_LINK)

    code, out, err = _save(service, capsys, NO_ID_LINK, *_device(tmp_path, info=info), "--kind", "video")

    assert code == 0, err
    front = _front(vault, out)
    assert (front["link_provider"], front["provider_id"], front["url"]) == ("PageHost", "abc123", NO_ID_LINK)


def test_an_extractor_with_no_id_files_untied_metadata_under_the_link_with_no_record_and_says_so(service, capsys, tmp_path):
    # Failure caught: a record, a title or a release of protection taken from metadata that nothing ties to the link.
    vault = service[0]
    index(vault)
    info = _info(
        extractor_key="PageHost", webpage_url="https://pages.example/read/another-page", title="Another item's title"
    )

    code, out, err = _save(service, capsys, NO_ID_LINK, *_device(tmp_path, info=info), "--kind", "video")

    assert code == 0, err
    assert "not tied to the link" in out.splitlines()[0]
    front = _front(vault, out)
    assert front["url"] == NO_ID_LINK and "link_provider" not in front and front["title"] == "clip"
    assert out.count("raw protected: yes") == 1  # `availability: public` is not trusted from untied metadata


def test_metadata_that_names_neither_an_id_nor_a_page_ties_to_nothing_and_keeps_raw_protection(service, capsys, tmp_path):
    # Failure caught: any JSON object read as the link's metadata, so its `availability: public` drops raw protection
    # and its title and comments are filed for an item the file never named.
    vault = service[0]
    index(vault)
    info = {"availability": "public", "title": "Some other title", "comments": _comments()}

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=info), "--kind", "video")

    assert code == 0, err
    assert "not tied to the link" in out.splitlines()[0] and "comments" not in out.splitlines()[0]
    front = _front(vault, out)
    assert front["title"] == "clip" and front["provider_id"] == "abc123"  # the record is the link's own, with no metadata
    assert out.count("raw protected: yes") == 1 and _evidence_pages(vault) == []


@pytest.mark.parametrize(
    ("link", "info", "fix"),
    [
        (NO_ID_LINK, _info(extractor_key="PageHost", webpage_url=NO_ID_LINK, id="ab\ncd", comments=_comments()), "metadata file"),
        (f"{LINK}&from={'x' * 2100}", None, "as the link"),
    ],
    ids=["a-metadata-value", "a-link-over-the-records-length"],
)
def test_a_value_the_link_record_refuses_stops_before_any_request_and_names_what_to_change(
    service, capsys, tmp_path, link, info, fix
):
    # Failure caught: a refusal found only after the comments were filed, or one that sends the person to fix a
    # metadata file they never passed.
    calls = _Calls(service[1])

    code, out, err = _save(service, capsys, link, *_device(tmp_path, info=info), "--kind", "video", client=calls)

    assert code == 1 and out == "" and "code: LINK_RECORD_INVALID" in err and fix in err
    assert ("metadata" in err) == (info is not None)
    assert not calls.entered and calls.calls == []


@pytest.mark.parametrize(
    ("link", "args", "kind"),
    [
        ("https://posts.example/p/743933", [], "article"),
        ("https://posts.example/p/743933", ["--kind", "video"], "video"),
        (NO_ID_LINK, ["--kind", "book"], "book"),
    ],
    ids=["the-matched-row", "the-agents-kind-wins", "the-agents-kind-with-no-row"],
)
def test_the_kind_comes_from_the_agent_else_from_the_matched_row(service, capsys, tmp_path, link, args, kind):
    # Failure caught: a kind that the code invents or overrides.
    vault = service[0]
    index(vault)

    code, out, err = _save(service, capsys, link, *_device(tmp_path), *args)

    assert code == 0, err
    assert _front(vault, out)["source_type"] == kind


def test_a_link_with_no_row_and_no_kind_stops_and_names_the_option(service, capsys, tmp_path):
    # Failure caught: a kind that the command makes up for a media file, as the fallback row's note kind.
    calls = _Calls(service[1])

    code, out, err = _save(service, capsys, NO_ID_LINK, *_device(tmp_path), client=calls)

    assert code == 1 and "code: KIND_REQUIRED" in err and "--kind" in err
    assert not calls.entered


def test_a_transport_stream_named_mp4_keeps_its_bytes_and_gets_its_true_type(service, capsys, tmp_path):
    # Failure caught: a remux of the person's own file, which changes its hash.
    vault = service[0]
    index(vault)
    stream = _transport_stream()

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, media=stream), "--kind", "video")

    assert code == 0, err
    page = vault / _source_path(out)
    [original] = [p for p in page.parent.iterdir() if p.suffix in (".ts", ".mp4")]
    assert original.suffix == ".ts" and original.read_bytes() == stream


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (lambda tmp_path: ["--file", str(tmp_path / "missing.mp4")], "FILE_UNREADABLE"),
        (lambda tmp_path: [*_device(tmp_path)[:2], "--info", str(_text(tmp_path, "[1, 2]"))], "INFO_UNREADABLE"),
        (lambda tmp_path: [*_device(tmp_path)[:2], "--discussion-scope", "a/b"], "OPTION_INVALID"),
        (lambda tmp_path: [*_device(tmp_path)[:2], "--browser", "firefox"], "OPTION_INVALID"),
        (lambda tmp_path: ["--kind", "video"], "OPTION_INVALID"),
    ],
    ids=["no-file", "info-not-an-object", "scope-not-a-segment", "login-with-a-file", "kind-without-a-file"],
)
def test_a_bad_local_input_stops_before_any_request_and_names_its_code(service, capsys, tmp_path, setup, code):
    # Failure caught: a sign-in, or a half-made save, for an input that the device can already tell is wrong.
    calls = _Calls(service[1])

    exit_code, _out, err = _save(service, capsys, LINK, *setup(tmp_path), client=calls)

    assert exit_code == 1 and f"code: {code}" in err and err.startswith("Not saved:")
    assert not calls.entered


def _text(tmp_path, text: str):
    path = tmp_path / "info.json"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_link_only_note_does_not_stop_the_copy_and_the_first_line_says_the_note_stays(service, capsys, tmp_path):
    # Failure caught: a copy that is refused because an earlier save kept only the link and a note.
    vault = service[0]
    already = len(_sources(vault))  # the fixture vault holds Sources of its own
    source_filing(vault, "Earlier note", "my note", url=NO_ID_LINK)

    code, out, err = _save(service, capsys, NO_ID_LINK, *_device(tmp_path), "--kind", "video")

    assert code == 0, err
    assert out.splitlines()[0].startswith("Saved:") and "The earlier note on this link stays." in out.splitlines()[0]
    assert len(_sources(vault)) == already + 2


def test_an_original_at_the_address_stops_before_any_ticket_and_files_no_discussion(service, capsys, tmp_path):
    # Failure caught: bytes sent, or a discussion filed, for a link that is already saved.
    vault = service[0]
    index(vault)
    info = _info(comments=_comments())
    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=info))
    assert code == 0, err
    index(vault, _source_path(out))
    pages = _evidence_pages(vault)
    calls = _Calls(service[1])

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=info, media=MEDIA + b"!"), client=calls)

    assert code == 0 and out.startswith("Already saved:")
    assert calls.names == ["inspect_memory"] and _evidence_pages(vault) == pages


def test_the_same_public_bytes_under_another_address_file_nothing_and_protected_bytes_keep_their_own_copy(
    service, capsys, tmp_path
):
    # Failure caught: a discussion that no Source points to; a protected capture that reuses or discloses a public copy.
    vault = service[0]
    index(vault)
    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=_info(comments=_comments())))
    assert code == 0, err
    first = _source_path(out)
    index(vault, first, *[str(p.relative_to(vault)) for p in _evidence_pages(vault)])
    other = "https://video.example/watch?v=def456"
    other_info = _info(id="def456", webpage_url=other, comments=_comments())
    calls = _Calls(service[1])

    code, out, err = _save(service, capsys, other, *_device(tmp_path, info=other_info), client=calls)

    assert code == 0 and out.startswith("Already saved: the same media is kept as") and first in out
    assert calls.names == ["inspect_memory"] and len(_evidence_pages(vault)) == 1

    code, out, err = _save(service, capsys, other, *_device(tmp_path, info={**other_info, "availability": "unlisted"}))

    assert code == 0, err
    assert out.startswith("Saved:") and _source_path(out) != first
    assert raw_protection.PREFIX in _source_path(out) and len(_evidence_pages(vault)) == 2


def test_a_save_that_fails_after_the_discussion_is_filed_reruns_to_one_page_and_one_pointing_source(
    service, capsys, tmp_path
):
    # Failure caught: a duplicate discussion page, or one that no Source points to, after an interruption.
    vault = service[0]
    index(vault)
    already = len(_sources(vault))  # the fixture vault holds Sources of its own
    flaky = _FailsFirstSave(service[1])
    info = _info(comments=_comments())

    code, _out, _err = _save(service, capsys, LINK, *_device(tmp_path, info=info), client=flaky)
    assert code == 1 and len(_evidence_pages(vault)) == 1
    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=info), client=flaky)

    assert code == 0, err
    assert len(_evidence_pages(vault)) == 1 and len(_sources(vault)) == already + 1
    assert "discussion" in _front(vault, out)
    assert not list((state_paths.state_store_root() / "link-save").glob("*/*"))


# The refusal text of the shipped dispatcher for an argument that an operation does not take, with the arguments
# that an older `sources.by_url` listed. The service sends it as a reply body, not as a protocol error.
_OLDER_REFUSAL = {
    "error": {
        "code": "INVALID_OPERATION_ARGUMENTS",
        "message": "Unexpected for by_url: sha256; by_url allowed: url; by_url requires: url. Nothing was read or changed.",
    }
}


class _OlderService:
    """The service's client, as a service that predates `sha256`, `keeps_original` and the discussion settings answers."""

    def __init__(self, client) -> None:
        self.client, self.pre_checks = client, []

    async def __aenter__(self):
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self.client.__aexit__(*exc)

    async def call_tool(self, name, arguments, **options):
        if name != "inspect_memory":
            return await self.client.call_tool(name, arguments, **options)
        self.pre_checks.append(arguments["arguments"])
        if "sha256" in arguments["arguments"]:
            return SimpleNamespace(structured_content=_OLDER_REFUSAL, is_error=False, content=[])
        result = await self.client.call_tool(name, arguments, **options)
        body = result.structured_content
        body = body.get("result") if set(body) == {"result"} else body
        body.pop("discussion")
        for source in body["sources"]:
            source.pop("keeps_original")
        return result


def test_a_service_older_than_the_command_gets_the_file_without_the_byte_check_or_a_discussion_and_is_told(
    service, capsys, tmp_path
):
    # Failure caught: a public save that fails against a service that refuses `sha256`, or that loses the check silently.
    vault = service[0]
    index(vault)
    older = _OlderService(service[1])

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=_info(comments=_comments())), client=older)

    assert code == 0, err
    assert out.splitlines()[0].startswith("Saved:") and "does not keep a discussion" in out
    assert "older than this command" in out and "upgrade Evermatter" in out
    assert [("sha256" in arguments) for arguments in older.pre_checks] == [True, False]
    assert not _evidence_pages(vault) and "discussion" not in _front(vault, out)


def test_a_pre_check_refusal_that_is_not_the_older_services_stops_the_command_before_any_upload(
    service, capsys, tmp_path
):
    # Failure caught: a refusal read as "not saved yet", which files a second Source for a saved link.
    class Refusing(_OlderService):
        async def call_tool(self, name, arguments, **options):
            if name == "inspect_memory":
                refusal = {"error": {"code": "INVALID_URL", "message": "give an absolute http or https address"}}
                return SimpleNamespace(structured_content=refusal, is_error=False, content=[])
            return await self.client.call_tool(name, arguments, **options)

    calls = _Calls(Refusing(service[1]))

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=_info()), client=calls)

    assert code == 1 and out == "" and "code: SAVE_REFUSED" in err and "give an absolute http or https address" in err
    assert calls.names == ["inspect_memory"]


@pytest.mark.parametrize(
    ("availability", "protected"),
    [("public", False), ("unlisted", True), ("subscriber_only", True), ("invented_value", True), (None, True)],
)
def test_only_a_public_item_is_filed_without_raw_protection(service, capsys, tmp_path, availability, protected):
    # Failure caught: unlisted or paid content filed without owner-only protection.
    vault = service[0]
    index(vault)
    info = _info(comments=_comments())
    if availability is None:
        del info["availability"]
    else:
        info["availability"] = availability

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=info))

    assert code == 0, err
    [discussion] = _evidence_pages(vault)
    assert (raw_protection.PREFIX in _source_path(out), raw_protection.PREFIX in str(discussion)) == (protected, protected)


def test_the_discussion_is_filed_where_the_service_says_and_where_the_agent_names(service, capsys, tmp_path):
    # Failure caught: a discussion that ignores the owner's folder, or the agent's override of it.
    vault = service[0]
    index(vault)
    info = _info(comments=_comments())

    code, _out, err = _save(service, capsys, LINK, *_device(tmp_path, info=info))
    assert code == 0, err
    assert [p.relative_to(vault).parts[2:4] for p in _evidence_pages(vault)] == [("links", "discussions")]

    other = "https://video.example/watch?v=def456"
    code, _out, err = _save(
        service, capsys, other, *_device(tmp_path, info={**info, "id": "def456", "webpage_url": other}, media=MEDIA + b"!"),
        "--discussion-scope", "notes", "--discussion-category", "threads",
    )
    assert code == 0, err
    assert ("notes", "threads") in [p.relative_to(vault).parts[2:4] for p in _evidence_pages(vault)]


def test_comments_over_one_request_go_in_parts_and_are_filed(service, capsys, tmp_path, monkeypatch):
    # Failure caught: a discussion larger than one request that the Evidence upload drops instead of sending in parts.
    vault = service[0]
    index(vault)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "2000")

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=_info(comments=_comments(40))))

    assert code == 0, err
    assert "The comments were not kept" not in out
    [page] = _evidence_pages(vault)
    assert "discussion" in _front(vault, out)


def test_comments_over_the_largest_file_the_service_keeps_are_not_kept_and_the_media_is_filed_and_the_line_says_so(
    service, capsys, tmp_path, monkeypatch
):
    # Failure caught: a service refusal of the comments that fails the whole save on every rerun, as an unreachable service.
    vault = service[0]
    index(vault)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "2000")
    monkeypatch.setenv("EVERMATTER_UPLOAD_SESSION_MAX_BYTES", "3000")

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=_info(comments=_comments(40))))

    assert code == 0, err
    first = out.splitlines()[0]
    assert first.startswith("Saved: clip.mp4 is kept with its link;") and "The comments were not kept:" in first
    assert "the service refused their file. This file is" in first and "EVERMATTER_UPLOAD_SESSION_MAX_BYTES" in first
    assert "Nothing was saved" not in first and ".." not in first
    assert _evidence_pages(vault) == [] and "discussion" not in _front(vault, out)


class _RefusesMediaTicket(_Calls):
    """A service that answers the media's ticket request with a refusal body, as a busy store does."""

    def __init__(self, client, error) -> None:
        super().__init__(client)
        self.error = error

    async def call_tool(self, name, arguments, **options):
        if self.error is not None and name == "upload_files" and arguments["lane"] == "source":
            self.calls.append((name, arguments))
            return SimpleNamespace(structured_content={"error": self.error}, is_error=False, content=[])
        return await super().call_tool(name, arguments, **options)


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (
            {"code": "MEDIA_STORE_BUSY", "message": "The media store is busy. Nothing was saved.", "retry": {"after_s": 30}},
            "The media store is busy; run the command again in 30 seconds",
        ),
        ({"code": "REFUSED"}, "it gave no reason"),
    ],
)
def test_a_refused_media_upload_names_the_services_reason_and_the_next_run_saves(service, capsys, tmp_path, error, said):
    # Failure caught: a refusal kept as an upload ticket and reported as a failed transfer, which hides the one thing to fix.
    index(service[0])
    device = _device(tmp_path, info=_info())
    client = _RefusesMediaTicket(service[1], error)

    code, out, err = _save(service, capsys, LINK, *device, client=client)

    assert code != 0 and said in out + err and "None" not in out + err
    assert "SAVE_REFUSED" in out + err and "UPLOAD_FAILED" not in out + err
    assert client.names.count("upload_files") == 1 and "save_source" not in client.names

    client.error = None
    code, out, err = _save(service, capsys, LINK, *device, client=client)
    assert code == 0 and out.startswith("Saved:"), err


def test_a_save_the_service_refuses_names_the_services_reason(service, capsys, tmp_path):
    # Failure caught: a refused save reported as unconfirmed with "run the command again", which can never succeed.
    vault = service[0]
    index(vault)

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=_info()), "--kind", "con")

    assert code != 0 and "source_kind 'con' is not usable" in out + err, out + err
    assert "did not confirm" not in out + err and "Saved:" not in out


def test_the_first_line_states_the_sites_comment_count_beside_the_comments_kept(service, capsys, tmp_path, monkeypatch):
    # Failure caught: a first line that compares the kept comments only with the metadata, so the person cannot see how
    # many the site states.
    index(service[0])
    monkeypatch.setenv("EVERMATTER_LINK_DISCUSSION_MAX_COMMENTS", "2")
    info = _info(comment_count=1500, comments=_comments(3))

    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=info))

    assert code == 0, err
    assert out.splitlines()[0] == "Saved: clip.mp4 is kept with its link and 2 of 3 comments (the site states 1500); nothing was downloaded."
    assert "the site's total is unknown" not in out

    del info["comment_count"]
    other = "https://video.example/watch?v=def456"
    code, out, err = _save(
        service, capsys, other, *_device(tmp_path, info={**info, "id": "def456", "webpage_url": other}, media=MEDIA + b"!")
    )
    assert code == 0, err
    assert "and 2 of 3 comments (the site's total is unknown);" in out.splitlines()[0]

    # Failure caught: a file cut by the bytes one query reads, with a first line that does not say so.
    monkeypatch.setattr(link_save.query_data, "MAX_FILE_BYTES", 50)  # below one comment, so the bound stops the file
    third = "https://video.example/watch?v=ghi789"
    code, out, err = _save(
        service, capsys, third, *_device(tmp_path, info={**info, "id": "ghi789", "webpage_url": third}, media=MEDIA + b"!!")
    )
    assert code == 0, err
    assert "; the rest would make the file too large to read back" in out.splitlines()[0]

    # Failure caught: the downloader's default output (a count, no comments) saved with no word that none were kept.
    fourth = "https://video.example/watch?v=jkl012"
    code, out, err = _save(
        service, capsys, fourth,
        *_device(tmp_path, info=_info(comment_count=1500, id="jkl012", webpage_url=fourth), media=MEDIA + b"!!!"),
    )
    assert code == 0, err
    assert "The metadata holds none of the 1500 comments the site states, so this post is saved without them" in out.splitlines()[0]


def test_the_comments_are_read_back_from_the_discussion_file_with_the_record_path_the_guidance_names(
    service, capsys, tmp_path
):
    # Failure caught: guidance that sends an agent to a query that finds no rows, because the comments sit under a key.
    vault, client, _transport = service
    index(vault)
    code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=_info(comments=_comments())))
    assert code == 0, err
    assert "'record_path': 'comments'" in out
    [stored] = (vault / "Knowledge Base/Evidence").rglob("*discussion.json")
    path = stored.relative_to(vault).as_posix()

    async def query(arguments):
        async with client:
            result = await client.call_tool(
                "inspect_memory", {"operation": "dataset.query", "arguments": arguments}, raise_on_error=False
            )
        return result.structured_content

    rows = asyncio.run(query({"path": path, "record_path": "comments"}))

    assert [row["text"] for row in rows["rows"]] == ["Comment 1", "Comment 2", "Comment 3"]


def test_nothing_but_the_record_and_the_reduced_comments_leaves_the_device(service, capsys, tmp_path, caplog):
    # Failure caught: a leak of data that the person never meant to share: signed addresses, headers, cookies, thumbnails, author ids.
    vault = service[0]
    index(vault)
    secrets = ["SIGNED-ADDRESS-SECRET", "HEADER-COOKIE-SECRET", "THUMBNAIL-SECRET", "AVATAR-SECRET", "AUTHOR-ID-SECRET"]
    info = _info(
        formats=[{"url": f"https://cdn.example/seg.ts?Signature={secrets[0]}", "http_headers": {"Cookie": secrets[1]}}],
        thumbnails=[{"url": f"https://img.example/{secrets[2]}.jpg"}],
        thumbnail=f"https://img.example/{secrets[2]}.jpg",
        comments=[
            _comment(
                number,
                author_id=secrets[4],
                author_thumbnail=f"https://img.example/{secrets[3]}.png",
                author_url=f"https://video.example/user/{secrets[4]}",
            )
            for number in (1, 2, 3)
        ],
    )
    calls = _Calls(service[1])

    with caplog.at_level("DEBUG"):
        code, out, err = _save(service, capsys, LINK, *_device(tmp_path, info=info), client=calls)

    assert code == 0, err
    first, *rest = out.splitlines()
    assert first == "Saved: clip.mp4 is kept with its link and 3 comments (the site states 12); nothing was downloaded."
    assert "Diagnostics:" in rest and "dataset.query" in out
    everything = [out, err, caplog.text, json.dumps(calls.calls)]
    for root in (vault, state_paths.state_store_root()):
        everything += [p.read_bytes().decode("latin-1") for p in root.rglob("*") if p.is_file() and p.suffix != ".mp4"]
    haystack = "\n".join(everything)
    assert not [secret for secret in secrets if secret in haystack]
    assert "Comment 2" in haystack  # the reduced comments did arrive

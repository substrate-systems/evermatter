"""The resolver child of the `media-text` route: which captions it saves, and how it reports a failure.

The caption choice runs on invented extractor output, so these cases need no downloader. The last cases run the real
child with yt-dlp (the `link` extra) against an invented extractor that stands in for the site, so nothing reaches a
network.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from evermatter import link_resolver_child as child

HOSTS = ["youtube.com", "youtu.be"]
ITEM_ID = "abcdefghijk"
ADDRESS = f"https://www.youtube.com/watch?v={ITEM_ID}"


def _tracks(*codes: str, translated: tuple[str, ...] = ()) -> dict[str, list[dict]]:
    """Caption tracks as the extractor lists them: a WebVTT format and a JSON format per language."""
    base = "https://www.youtube.com/api/timedtext?v=abcdefghijk"
    tracks = {code: [{"ext": "json3", "url": f"{base}&lang={code}&fmt=json3"}, {"ext": "vtt", "url": f"{base}&lang={code}&fmt=vtt"}]
              for code in codes}
    for code in translated:
        tracks[code] = [{"ext": "vtt", "url": f"{base}&lang=en&tlang={code}&fmt=vtt"}]
    return tracks


def _audio(language: str, *, original: bool) -> dict:
    return {"format_id": f"audio-{language}", "acodec": "mp4a", "vcodec": "none", "language": language,
            "language_preference": 10 if original else -1}


def _choice(info: dict) -> child.Choice | None:
    return child.choose_captions(info)


def test_a_dubbed_video_takes_the_uploader_track_whose_primary_language_matches_the_original_audio() -> None:
    """A regional audio code (en-US) that matches no caption code (en) and drops the uploader's own captions."""
    info = {
        "formats": [_audio("en-US", original=True), _audio("de", original=False)],
        "subtitles": _tracks("en", "fr"),
        "automatic_captions": _tracks("en-orig", translated=("de",)),
    }

    choice = _choice(info)

    assert (choice.kind, choice.language, choice.match) == ("uploader", "en", "video-language")


def test_the_whole_code_beats_a_shared_primary_language() -> None:
    """Two uploader tracks of one language where the video's own regional one is passed over."""
    info = {"formats": [_audio("pt-BR", original=True)], "subtitles": _tracks("pt-PT", "pt-BR")}

    assert _choice(info).language == "pt-br"


def test_a_video_without_an_uploader_track_takes_the_automatic_track_of_its_original_language_never_a_translation() -> None:
    """A machine translation saved as what the video says, or the uploader's track in another language over the original."""
    info = {
        "formats": [_audio("en", original=True)],
        "subtitles": _tracks("fr"),
        "automatic_captions": _tracks("en-orig", "en", translated=("fr", "de")),
    }

    choice = _choice(info)

    assert (choice.kind, choice.language, choice.match) == ("automatic", "en", "video-language")
    assert "tlang" not in choice.track["url"]


def test_only_a_foreign_uploader_track_is_saved_and_marked_as_not_the_video_language() -> None:
    """Captions in another language that read as what the speaker said."""
    info = {"formats": [_audio("en", original=True)], "subtitles": _tracks("fr"), "automatic_captions": {}}

    choice = _choice(info)

    assert (choice.kind, choice.language, choice.match) == ("uploader", "fr", "other-language")


def test_the_live_chat_replay_is_never_a_caption_track() -> None:
    """A stream's viewers' messages saved as the speaker's words."""
    info = {"formats": [_audio("en", original=True)], "subtitles": {"live_chat": _tracks("live_chat")["live_chat"]}}

    assert _choice(info) is None


def test_the_video_language_comes_from_the_one_original_automatic_track_when_no_audio_is_marked() -> None:
    """A video whose audio has no marked original, which loses its automatic captions."""
    info = {"formats": [], "subtitles": {}, "automatic_captions": _tracks("es-orig", "es", translated=("en",))}

    choice = _choice(info)

    assert (choice.kind, choice.language, choice.match) == ("automatic", "es", "video-language")


def test_a_video_of_unknown_language_takes_the_first_uploader_track_and_says_so_or_nothing() -> None:
    """A guess at the language, or an automatic track chosen among several originals."""
    several = {"formats": [], "subtitles": {}, "automatic_captions": _tracks("en-orig", "de-orig")}
    uploader = {"formats": [], "subtitles": _tracks("fr", "en"), "automatic_captions": _tracks("en-orig", "de-orig")}

    assert _choice(several) is None
    chosen = _choice(uploader)
    assert (chosen.kind, chosen.language, chosen.match) == ("uploader", "fr", "language-unknown")


def test_a_track_without_a_webvtt_format_is_not_chosen() -> None:
    """A choice that the child cannot read, which saves nothing where another track would have worked."""
    info = {
        "formats": [_audio("en", original=True)],
        "subtitles": {"en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=en"}]},
        "automatic_captions": _tracks("en-orig"),
    }

    assert _choice(info).kind == "automatic"


@pytest.mark.parametrize("message", [
    "failed https://example.test/a?sig=SECRET and more", "no file " + "\\".join(["C:", "Users", "SECRET", "captions.vtt"]), "x" * 1000])
def test_a_diagnostic_line_holds_no_address_and_stays_short(message: str) -> None:
    """A signed address in the stored diagnostics, or an unbounded line from a site's own error text."""
    scrubbed = child.scrub(message)

    assert "SECRET" not in scrubbed and "example.test" not in scrubbed
    assert len(scrubbed) <= 300


def test_a_request_with_an_address_off_its_hosts_is_refused() -> None:
    """A request whose address names another site, which the extractor would then read."""
    request = {"step": "text", "hosts": HOSTS, "extractor": "Youtube", "max_bytes": 4096, "item_id": ITEM_ID,
               "address": "https://evil.example.test/watch?v=abcdefghijk"}

    with pytest.raises(child.ChildError) as refused:
        child.parse_request(json.dumps(request).encode())

    assert refused.value.cause == "malformed"


def _comments_request(**changes) -> bytes:
    return json.dumps({"step": "comments", "hosts": HOSTS, "extractor": "Youtube", "max_bytes": 4096, "item_id": ITEM_ID,
                       "address": ADDRESS, "max_comments": 10, "max_replies": 5, **changes}).encode()


@pytest.mark.parametrize(("sent", "order"), [({}, "top"), ({"comment_sort": "top"}, "top"), ({"comment_sort": "new"}, "new")])
def test_the_order_of_a_comments_request_reaches_the_extractor(sent: dict, order: str) -> None:
    """A second pass that reads the site's own order again, and so brings nothing new."""
    options = child._options(child.parse_request(_comments_request(**sent)))

    assert options["extractor_args"]["youtube"]["comment_sort"] == [order]


@pytest.mark.parametrize("order", ["oldest", "", None, 1, ["new"]])
def test_a_comments_request_with_another_order_is_refused(order) -> None:
    with pytest.raises(child.ChildError) as refused:
        child.parse_request(_comments_request(comment_sort=order))

    assert refused.value.cause == "malformed"


# --- the real child with an invented extractor ----------------------------------------------------------------------

BOOTSTRAP = textwrap.dedent('''
    import io
    import sys
    from urllib.request import Request

    import yt_dlp
    import yt_dlp.extractor
    from yt_dlp.extractor.common import InfoExtractor
    from yt_dlp.globals import extractors
    from yt_dlp.networking.common import Response
    from yt_dlp.networking.exceptions import HTTPError
    from yt_dlp.utils import ExtractorError

    yt_dlp.extractor.import_extractors()
    CASE = sys.argv.pop(1)

    def caption_response(downloader, request):
        assert request.headers["X-Track"] == "captions"
        assert "Cookie" not in request.headers
        data = b"WEBVTT\\n\\n00:00:00.000 --> 00:00:02.000\\nAbout tides.\\n"
        response = Response(io.BytesIO(data), request.url, {
            "Content-Length": str(len(data)), "Set-Cookie": "pref=sample; Path=/"})
        downloader.cookiejar.extract_cookies(response, Request(request.url))
        assert not downloader.cookiejar.get_cookie_header(request.url)
        return response

    class YoutubeIE(InfoExtractor):
        IE_NAME = "youtube"
        _VALID_URL = r"https://www\\.youtube\\.com/watch\\?v=(?P<id>[\\w-]{11})"

        def _real_extract(self, url):
            self._set_cookie(".youtube.com", "pref", "sample")
            assert not self._get_cookies(url)
            video_id = self._match_id(url)
            if CASE == "rate-limited":
                response = type("R", (), {"status": 429, "url": url, "headers": {}, "reason": "Too Many Requests",
                                          "read": lambda self, *a: b"", "close": lambda self: None})()
                raise ExtractorError("Unable to download webpage", cause=HTTPError(response))
            if CASE in ("url", "url_transparent") and "&form=alternate" not in url:
                return {"_type": CASE, "id": video_id, "ie_key": self.ie_key(), "url": url + "&form=alternate"}
            info = {"id": video_id, "title": "A talk", "uploader": "A Channel", "upload_date": "20261104",
                    "duration": 754.4, "availability": "public", "description": "About tides.\\nSecond line.",
                    "chapters": [{"start_time": 0, "end_time": 60, "title": "Start"},
                                 {"start_time": 60, "end_time": 90, "title": "A\\tlook \\u200fback"}],
                    "formats": [], "subtitles": {}, "automatic_captions": {}, "comment_count": 12}
            if CASE == "comments":
                def read_comments():
                    self._set_cookie(".youtube.com", "pref", "sample")
                    assert not self._get_cookies(url)
                    return {"comments": [
                        {"id": "c1", "parent": "root", "text": "first", "author": "A Reader", "author_id": "UC-SECRET",
                         "author_thumbnail": "https://img.example.test/a.png", "like_count": 4},
                        {"id": "c2", "parent": "c1", "text": "a reply", "author": "B Reader"}],
                        "comment_count": 2}
                info["__post_extractor"] = read_comments
            if CASE == "captions":
                headers = {"CoOkIe": "pref=sample", "X-Track": "captions"}
                info["http_headers"] = headers
                info["subtitles"] = {"en": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext"}]}
            if CASE == "other-id":
                info["id"] = "zyxwvutsrqp"
            if CASE == "missing-id":
                del info["id"]
            if CASE in ("withheld", "withheld-with-images"):
                self.raise_no_formats("Sign in to confirm that you are not a robot", expected=True)
            if CASE == "withheld-with-images":
                info["formats"] = [{"format_id": "sb0", "ext": "mhtml", "vcodec": "none", "acodec": "none"}]
            return info

    class YoutubeSearchURLIE(InfoExtractor):
        IE_NAME = "youtube:search_url"
        _VALID_URL = r"https://www\\.youtube\\.com/results\\?(?P<id>.+)"

        def _real_extract(self, url):
            if CASE == "search-fails":
                raise ExtractorError("no results page for " + url)

            def entries():
                for number in range(100):
                    if number > 5:
                        raise AssertionError("the child read past its limit")
                    yield {"_type": "url", "ie_key": "Youtube", "id": f"video-id-{number:02}", "title": f"Talk {number}",
                           "url": "https://elsewhere.example.test/watch", "duration": 60, "view_count": 7,
                           "thumbnails": [{"url": "https://img.example.test/a.png"}], "description": "left out"}
            return {"_type": "playlist", "id": url, "title": url, "entries": entries()}

    if CASE == "captions":
        yt_dlp.YoutubeDL.urlopen = caption_response
    extractors.value["YoutubeIE"] = YoutubeIE
    extractors.value["YoutubeSearchURLIE"] = YoutubeSearchURLIE
    from evermatter import link_resolver_child
    sys.exit(link_resolver_child.main())
''')


def _run_child(tmp_path: Path, case: str, request: dict) -> dict:
    pytest.importorskip("yt_dlp")
    script = tmp_path / "bootstrap.py"
    script.write_text(BOOTSTRAP)
    answer = tmp_path / "scratch" / "answer.json"
    answer.parent.mkdir()
    full = {"hosts": HOSTS, "extractor": "Youtube", "address": ADDRESS, "item_id": ITEM_ID, "max_bytes": 1 << 20, **request}
    done = subprocess.run(  # noqa: S603 - the interpreter and an invented script
        [sys.executable, "-I", str(script), case, str(answer)], input=json.dumps(full).encode(), cwd=answer.parent,
        env={"YTDLP_NO_PLUGINS": "1", "HOME": str(tmp_path)}, capture_output=True, timeout=60, check=False,
    )
    assert done.returncode == 0, done.stderr.decode()[-500:]
    return json.loads(answer.read_text())


def test_the_child_reads_a_video_with_no_captions_and_reports_its_details(tmp_path: Path) -> None:
    """Details that never reach the parent when the video has no captions, or a duration kept as a float."""
    answer = _run_child(tmp_path, "details", {"step": "text"})

    assert answer["ok"] is True and answer["captions"] is None
    assert answer["details"] == {
        "title": "A talk", "uploader": "A Channel", "published": "2026-11-04", "description": "About tides.\nSecond line.",
        "duration": 754, "availability": "public", "chapters": [
            {"start": 0, "title": "Start"}, {"start": 60, "title": "A look back"}], "comment_count": 12}


def test_a_rate_limit_from_the_site_is_reported_as_its_own_cause(tmp_path: Path) -> None:
    """A 429 saved as a link-only video for good, when a later save would read it."""
    answer = _run_child(tmp_path, "rate-limited", {"step": "text"})

    assert answer["ok"] is False and answer["cause"] == "rate_limited"


def test_the_comments_step_returns_only_the_keys_the_discussion_file_reads(tmp_path: Path) -> None:
    """An author id or an avatar address that reaches the parent, and from there a stored file."""
    answer = _run_child(tmp_path, "comments", {"step": "comments", "max_comments": 10, "max_replies": 5})

    assert answer["ok"] is True
    assert answer["availability"] == "public"
    assert [c["id"] for c in answer["comments"]] == ["c1", "c2"]
    assert "UC-SECRET" not in json.dumps(answer) and "img.example.test" not in json.dumps(answer)


def test_caption_requests_discard_cookies_from_headers_and_responses(tmp_path: Path) -> None:
    """The text downloader can forward a site's cookie header even with an empty jar."""
    answer = _run_child(tmp_path, "captions", {"step": "text"})

    assert answer["ok"] is True
    assert answer["captions"]["text"] == "[0:00] About tides."


@pytest.mark.parametrize(("case", "step"), [
    ("other-id", "text"), ("url", "text"), ("missing-id", "comments"), ("url_transparent", "comments"),
])
def test_only_a_direct_result_for_the_checked_item_is_accepted(tmp_path: Path, case: str, step: str) -> None:
    """A different or unidentified item supplies the title, captions or comments under the checked address."""
    answer = _run_child(tmp_path, case, {"step": step, "max_comments": 10, "max_replies": 5})

    assert answer["ok"] is False and answer["cause"] == "extractor"
    assert "requested item" in answer["message"]


# --- the mark of a withheld video, and the search step --------------------------------------------------------------


@pytest.mark.parametrize("case", ["withheld", "withheld-with-images"])
def test_a_video_that_the_site_withholds_is_marked_beside_its_details(tmp_path: Path, case: str) -> None:
    """A refused video that reads like one without captions, because the refusal is only a warning or images are listed."""
    answer = _run_child(tmp_path, case, {"step": "text"})

    assert (answer["ok"], answer["withheld"], answer["captions"]) == (True, True, None)
    assert answer["details"]["title"] == "A talk"


def test_a_video_that_only_lacks_captions_carries_no_mark(tmp_path: Path) -> None:
    """Every video without captions reported as one that the site refused."""
    assert _run_child(tmp_path, "details", {"step": "text"})["withheld"] is False


SEARCH = {"step": "search", "kind": "videos", "extractor": "YoutubeSearchURL", "limit": 5, "query": "tent poles & pegs",
          "address": "https://www.youtube.com/results?search_query={query}"}


def test_a_search_returns_bounded_flat_entries_without_addresses(tmp_path: Path) -> None:
    """A listing that is read past its limit, opens a video, or hands the parent an address of the page's choice."""
    answer = _run_child(tmp_path, "search", SEARCH)

    assert [entry["id"] for entry in answer["entries"]] == [f"video-id-{n:02}" for n in range(5)]
    assert answer["entries"][0] == {"id": "video-id-00", "title": "Talk 0", "duration": 60, "view_count": 7}
    assert "example.test" not in json.dumps(answer)


def test_a_failed_search_never_repeats_the_question(tmp_path: Path) -> None:
    """The words of a question that reach the diagnostics through an extractor error."""
    answer = _run_child(tmp_path, "search-fails", SEARCH)

    assert answer["ok"] is False and answer["cause"] == "extractor"
    assert "tent" not in json.dumps(answer) and "pegs" not in json.dumps(answer)


@pytest.mark.parametrize("change", [
    {"query": ""}, {"query": "  "}, {"query": "x" * 201}, {"query": None}, {"limit": 0}, {"limit": 51}, {"kind": "playlists"},
    {"kind": "uploads", "channel": "../results"}, {"kind": "uploads", "channel": None}, {"address": "https://example.test/{query}"},
])
def test_a_search_request_outside_its_bounds_is_refused(change: dict) -> None:
    """A page kind, a query, a limit, a channel id or a host that nothing checked before the extractor ran."""
    request = {**SEARCH, "hosts": HOSTS, "max_bytes": 1 << 20, **change}
    with pytest.raises(child.ChildError) as refused:
        child.parse_request(json.dumps(request).encode())
    assert refused.value.cause == "malformed"


def test_the_query_and_the_channel_fill_only_their_own_slots() -> None:
    """A query that adds a parameter or a slot of its own to the address."""
    request = {**SEARCH, "hosts": HOSTS, "max_bytes": 1 << 20, "kind": "channel_videos", "query": "a&b={channel}", "channel": "UC_x-1",
               "address": "https://www.youtube.com/channel/{channel}/search?query={query}"}
    assert child.parse_request(json.dumps(request).encode())["address"] == (
        "https://www.youtube.com/channel/UC_x-1/search?query=a%26b%3D%7Bchannel%7D")


def test_a_librarys_words_never_reach_the_answer(monkeypatch, tmp_path: Path) -> None:
    """Part of a proxy's password, quoted by the library that failed to parse the proxy's address."""
    def broken(*_args):
        raise ValueError("Port could not be cast to integer value as 'Zq9xSECRET'")

    monkeypatch.setattr(child, "_text_step", broken)

    assert child._answer({"step": "text"}, tmp_path) == {"ok": False, "cause": "extractor", "message": "ValueError"}

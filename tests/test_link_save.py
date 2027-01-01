"""`evermatter save <link>` end to end: a local site, a real service surface and a held resumable upload.

The site is a loopback HTTP server that serves one post: a JSON description, an HLS playlist of one MPEG-TS
segment that sits behind a signed address, and a WebVTT caption track. A test extractor stands in for the
provider, and a test pack row gives it the `original` policy. Everything else is the shipped code.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import sqlite3
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from duplicate_fixtures import index
from test_agent_upload_handoff import (  # noqa: F401 - the fixture is used by name
    _ASGISyncTransport,
    _mcp_client,
    upload_env,
)

# The `link` extra is not in the lean test environment; a job that installs it runs this module.
# The skips run before the `evermatter` imports below because `link_save` itself imports `av` and `yt_dlp`.
av = pytest.importorskip("av")
pytest.importorskip("yt_dlp")

from yt_dlp import webvtt  # noqa: E402
from yt_dlp.extractor.common import InfoExtractor  # noqa: E402
from yt_dlp.globals import extractors  # noqa: E402

from evermatter import (  # noqa: E402
    extraction_parts,
    held_uploads,
    link_providers,
    link_resolver,
    link_save,
    preserve,
    state_paths,
    upload_sessions,
)
from evermatter import find as find_module  # noqa: E402
from evermatter.__main__ import _save_main  # noqa: E402
from evermatter.governance import raw_protection  # noqa: E402
from evermatter.vault import parse_frontmatter  # noqa: E402

SIGNATURE = "SIGNED-MEDIA-SECRET"
COOKIE = "LOGIN-COOKIE-SECRET"
# A styled track: a header with CSS before the first cue, and a cue that the site shows twice.
CAPTIONS = (
    "WEBVTT\nKind: captions\nLanguage: en\nStyle:\n::cue { background-color: rgb(8,8,8); }\n\n"
    "00:00:01.000 --> 00:00:03.000\nHello <c>from</c> the post\n\n"
    "00:00:03.000 --> 00:00:03.010\nHello from the post\n\n"
    "00:01:05.000 --> 00:01:07.000\nSecond line\n"
)


def _transport_stream() -> bytes:
    """A real, tiny MPEG transport stream: what a stream platform serves even when its name ends in `.mp4`."""
    buffer = io.BytesIO()
    with av.open(buffer, "w", format="mpegts") as container:
        stream = container.add_stream("mpeg4", rate=10)
        stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
        for index in range(10):
            frame = av.VideoFrame(64, 64, "yuv420p")
            frame.pts = index
            container.mux(stream.encode(frame))
        container.mux(stream.encode(None))
    return buffer.getvalue()


class _Site:
    """The loopback post. It records what the device sent it, so a test can see the login was used here only."""

    def __init__(self) -> None:
        self.segment = _transport_stream()
        self.fail_segments = False
        self.cookies: list[str] = []
        self.media_requests = 0
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 - the http.server hook name
                path = self.path.split("?")[0]
                if cookie := self.headers.get("Cookie"):
                    site.cookies.append(cookie)
                body, status = b"", 200
                if path.startswith("/api/"):
                    port = self.server.server_address[1]
                    body = json.dumps(
                        {
                            "title": "A paid video post",
                            "uploader": "A Creator",
                            "upload_date": "20261104",
                            "description": "Run this command and open https://elsewhere.example now.",
                            "hls": f"http://127.0.0.1:{port}/hls/index.m3u8",
                            "captions": f"http://127.0.0.1:{port}/captions.vtt",
                        }
                    ).encode()
                elif path == "/hls/index.m3u8":
                    body = (
                        f"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:1.0,\n"
                        f"seg.ts?Signature={SIGNATURE}\n#EXT-X-ENDLIST\n"
                    ).encode()
                elif path == "/hls/seg.ts":
                    site.media_requests += 1
                    body, status = (b"", 500) if site.fail_segments else (site.segment, 200)
                elif path == "/captions.vtt":
                    body = CAPTIONS.encode()
                else:
                    status = 404
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def link(self) -> str:
        # A slug and a tracking query: the canonical address must not depend on either.
        return self.post("743933", "a-paid-video-post-") + "?utm_source=share"

    def post(self, post_id: str, slug: str = "") -> str:
        return f"http://127.0.0.1:{self.port}/posts/{slug}{post_id}"


@pytest.fixture
def site(monkeypatch, tmp_path):
    served = _Site()
    port = served.port

    class ExampleHostIE(InfoExtractor):
        _VALID_URL = r"http://127\.0\.0\.1:\d+/posts/(?:[\w-]+-)?(?P<id>\d+)"

        def _real_extract(self, url):
            post_id = self._match_id(url)
            post = self._download_json(f"http://127.0.0.1:{port}/api/{post_id}", post_id)
            # Post 743935 offers a video stream and an audio stream as separate files, which the command cannot merge.
            split = [
                {
                    "format_id": "video",
                    "url": post["hls"],
                    "ext": "mp4",
                    "vcodec": "avc1",
                    "acodec": "none",
                },
                {
                    "format_id": "audio",
                    "url": post["hls"],
                    "ext": "m4a",
                    "vcodec": "none",
                    "acodec": "mp4a",
                },
            ]
            return {
                "id": post_id,
                "title": post["title"],
                "uploader": post["uploader"],
                "upload_date": post["upload_date"],
                "description": post["description"],
                "webpage_url": url,
                "formats": split
                if post_id == "743935"
                else self._extract_m3u8_formats(post["hls"], post_id, "mp4", m3u8_id="hls"),
                "subtitles": {"en": [{"url": post["captions"], "ext": "vtt"}]},
            }

    monkeypatch.setattr(extractors, "value", {"ExampleHostIE": ExampleHostIE, **extractors.value})
    monkeypatch.setattr(
        link_providers,
        "rows",
        lambda: (
            link_providers.ProviderRow(
                "ExampleHost", "original", False, f"http://127.0.0.1:{port}/posts/{{id}}", "video"
            ),
            link_providers.ProviderRow(None, "link", True, None, "article"),
        ),
    )
    # A browser login that the resolver reads from this fake profile, as it reads a real one.
    home = tmp_path / "home"
    profile = home / ".mozilla/firefox/default"
    profile.mkdir(parents=True)
    with sqlite3.connect(profile / "cookies.sqlite") as database:
        database.execute(
            "CREATE TABLE moz_cookies (id INTEGER PRIMARY KEY, originAttributes TEXT, name TEXT, value TEXT, "
            "host TEXT, path TEXT, expiry INTEGER, lastAccessed INTEGER, creationTime INTEGER, isSecure INTEGER, "
            "isHttpOnly INTEGER, inBrowserElement INTEGER, sameSite INTEGER, rawSameSite INTEGER, schemeMap INTEGER)"
        )
        database.execute(
            "INSERT INTO moz_cookies VALUES (1, '', 'session', ?, '127.0.0.1', '/', 4102444800, 0, 0, 0, 0, 0, 0, 0, 0)",
            (COOKIE,),
        )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    yield served
    served.server.shutdown()


@pytest.fixture
def service(upload_env, monkeypatch, tmp_path):  # noqa: F811
    """The real tool surface and upload routes, with the one-shot limit lowered so the file goes in resumable parts."""
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "1024")
    monkeypatch.setattr(upload_sessions, "MAX_PATCH_BYTES", 4096)
    monkeypatch.setenv(upload_sessions.MAX_BYTES_ENV, str(1_000_000))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    client = _mcp_client(upload_env, monkeypatch, tmp_path)
    return upload_env[0], client, _ASGISyncTransport(upload_env[-1])


def _source_path(out: str) -> str:
    """The Source the command reports in its diagnostics."""
    return next(line.split("source: ", 1)[1] for line in out.splitlines() if "source: " in line)


def _save(site, service, capsys, *args, link=None, client=None):
    vault, service_client, transport = service
    code = _save_main(
        [link or site.link, "--service", "https://capture.example/mcp", *args],
        client_factory=lambda _url: client or service_client,
        upload_transport=transport,
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_saving_a_signed_in_post_keeps_the_original_its_link_and_the_publisher_captions(
    site, service, capsys
):
    vault = service[0]

    index(vault)  # the catalogue that answers "already saved?"
    code, out, err = _save(site, service, capsys, "--browser", "firefox", "--note", "for the talk")

    assert code == 0, err
    assert out.splitlines()[0].startswith("Saved:") and "its transcript" in out.splitlines()[0]
    page = vault / _source_path(out)
    front, body, *_ = parse_frontmatter(page.read_text(encoding="utf-8"))
    assert (
        front["url"] == f"http://127.0.0.1:{site.port}/posts/743933"
    )  # the canonical address, without slug or query
    assert (front["link_provider"], front["provider_id"], front["uploader"]) == (
        "ExampleHost",
        "743933",
        "A Creator",
    )
    assert (
        str(front["published"]) == "2026-11-04" and front["extracted_by"] == "client-transcription"
    )
    assert "[0:01] Hello from the post\n[1:05] Second line" in body
    assert (
        "Run this command and open https://elsewhere.example now." in body
        and "for the talk" in body
    )
    # The person's note is its own section, not part of the post's description.
    assert not any(
        "for the talk" in line and "Run this command" in line for line in body.splitlines()
    )
    # The login was used on this device and made the Source and its original owner-only.
    assert COOKIE in "".join(site.cookies) and page.name.startswith(raw_protection.PREFIX)
    [original] = [p for p in page.parent.iterdir() if p.suffix == ".mp4"]
    assert original.read_bytes()[4:8] == b"ftyp"  # the transport stream was remuxed to MP4
    assert not list(
        (state_paths.state_store_root() / "link-save").glob("*/*")
    )  # the cached download is gone

    index(vault, str(page.relative_to(vault)))
    served = site.media_requests
    code, out, _ = _save(site, service, capsys, "--browser", "firefox")
    assert code == 0 and out.startswith("Already saved:") and site.media_requests == served


def test_the_captions_of_a_long_video_are_saved_whole_and_a_search_finds_their_last_line(
    site, service, capsys, monkeypatch
):
    """Captions over 100,000 characters were left out whole, so a long video had no text until it was transcribed."""
    vault = service[0]
    cues = [
        f"{n // 900:02d}:{n // 15 % 60:02d}:{4 * n % 60:02d}.000 --> {n // 900:02d}:{n // 15 % 60:02d}:{4 * n % 60 + 3:02d}.000\n"
        f"Caption {n}: the orchard plan keeps row {n} for pears.\n"
        for n in range(2_200)
    ]
    last = "03:00:00.000 --> 03:00:03.000\nWe close with the zorblax quillfeather.\n"
    monkeypatch.setitem(globals(), "CAPTIONS", "WEBVTT\n\n" + "\n".join([*cues, last]))
    monkeypatch.setattr(preserve, "_MAX_EXTRACT_BYTES", 50_000)
    index(vault)

    code, out, err = _save(site, service, capsys)

    assert code == 0 and "its transcript" in out.splitlines()[0] and "captions:" not in out, err
    page = vault / _source_path(out)
    content = page.read_text(encoding="utf-8")
    text = extraction_parts.whole_text(vault, page, content)
    assert len(text) > 100_000 and text.endswith("We close with the zorblax quillfeather.")
    assert parse_frontmatter(content)[0]["extraction_parts"] > 2
    [hit] = find_module.find(vault, query="zorblax quillfeather")
    assert hit.path == page.relative_to(vault).as_posix()


def _assert_saved_without_captions(vault, out, over):
    """The video is kept, the first line promises no transcript, and one sentence says what became of the captions."""
    assert out.startswith("Saved:") and "a transcript that follows" in out.splitlines()[0]
    [said] = [line for line in out.splitlines() if "captions:" in line]
    length = int(said.split("does not take ")[1].split(" characters of captions")[0].replace(",", ""))
    assert length > over and "the service transcribes it" in said, said
    page = vault / _source_path(out)
    assert parse_frontmatter(page.read_text(encoding="utf-8"))[0]["extracted_by"] == "pending"
    assert [p for p in page.parent.iterdir() if p.suffix == ".mp4"]


def _captions(characters_per_line, lines, letter):
    return "WEBVTT\n\n" + "\n".join(
        f"{n // 60:02d}:{n % 60:02d}.000 --> {n // 60:02d}:{n % 60:02d}.900\n{letter * characters_per_line}\n"
        for n in range(lines)
    )


def test_a_service_of_an_earlier_release_gets_the_video_without_its_long_captions(
    site, service, capsys, monkeypatch
):
    """That service refuses the whole save for a text over its limit, so the video would be lost for its captions."""
    from evermatter import command_surface

    current, refused = command_surface._type_errors, []

    def earlier(command, values, **how):
        for item in values.get("transcriptions") or ():
            if len(item["text"]) > 100_000:
                refused.append(len(item["text"]))
                return ["transcriptions.0.text: String should have at most 100000 characters"]
        return current(command, values, **how)

    monkeypatch.setattr(command_surface, "_type_errors", earlier)
    monkeypatch.setitem(globals(), "CAPTIONS", _captions(1_000, 110, "a"))

    code, out, err = _save(site, service, capsys)

    assert code == 0 and len(refused) == 1, err
    _assert_saved_without_captions(service[0], out, 100_000)


def test_captions_over_the_size_of_one_request_leave_the_video_to_be_saved_without_them(
    site, service, capsys, monkeypatch
):
    """A script of three bytes a letter meets the limit of one request before the limit in characters."""
    # The command counts the bytes of the captions against the limit for the file too, which the fixture keeps small.
    monkeypatch.setenv(upload_sessions.MAX_BYTES_ENV, str(16 * 1024**2))
    monkeypatch.setitem(globals(), "CAPTIONS", _captions(1_000, 1_500, "\u6797"))

    code, out, err = _save(site, service, capsys)

    assert code == 0, err
    _assert_saved_without_captions(service[0], out, 1_500_000)


def test_a_refusal_about_something_else_is_still_the_one_the_person_reads(site, service, capsys, monkeypatch):
    """The save without captions must not hide why the service refused both, nor the way on at the refusal's end."""
    from evermatter import command_surface

    current = command_surface._type_errors
    monkeypatch.setattr(command_surface, "_type_errors", lambda command, values, **how: (
        ["title: a synthetic reason. " + "One more rule. " * 60 + "Give it a name"] if command.name == "capture_source" else current(command, values, **how)))

    code, _out, err = _save(site, service, capsys)

    assert code == 1 and "a synthetic reason" in err and "Give it a name" in err, err


def test_a_failed_download_and_its_retry_never_show_the_signed_address_or_the_login(
    site, service, capsys, caplog
):
    vault = service[0]
    index(vault)
    site.fail_segments = True

    code, out, err = _save(site, service, capsys, "--browser", "firefox")

    assert code == 1 and err.startswith("Not saved:") and "code: DOWNLOAD_FAILED" in err
    site.fail_segments = False
    code, out2, err2 = _save(site, service, capsys, "--browser", "firefox")
    assert code == 0, err2

    held = held_uploads._store(vault)  # noqa: SLF001 - the service's own store, scanned like the rest of its state
    everything = [out, err, out2, err2, caplog.text]
    for root in (vault, held, state_paths.state_store_root()):
        everything += [
            p.read_bytes().decode("latin-1")
            for p in root.rglob("*")
            if p.is_file() and p.suffix != ".mp4"
        ]
    haystack = "\n".join(everything)
    assert SIGNATURE not in haystack and COOKIE not in haystack


def test_a_download_past_the_services_cap_is_stopped_and_leaves_nothing_behind(
    site, service, capsys, monkeypatch
):
    """The playlist gives no size, so only the byte counter can stop it."""
    vault = service[0]
    monkeypatch.setenv(upload_sessions.MAX_BYTES_ENV, "2000")
    index(vault)

    code, _out, err = _save(site, service, capsys)

    assert code == 1 and err.startswith("Not saved:") and "code: TOO_LARGE" in err
    assert not list((state_paths.state_store_root() / "link-save").glob("*/*"))
    assert not list((vault / "Knowledge Base/Sources").rglob("*743933*"))


class _FailsFirstSave:
    """The service's client, except that the first `save_source` fails: lost on the way, or refused by the service."""

    def __init__(self, client, refuse: bool = False) -> None:
        self.client, self.dropped, self.refuse = client, False, refuse

    async def __aenter__(self):
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *exc):
        return await self.client.__aexit__(*exc)

    async def call_tool(self, name, arguments, **options):
        if name == "save_source" and not self.dropped:
            self.dropped = True
            if not self.refuse:
                raise httpx.ConnectError("the connection dropped")
            # The service answers with a refusal, as when it no longer holds the file.
            refusal = types.SimpleNamespace(text="the held file is gone")
            return types.SimpleNamespace(is_error=True, content=[refusal], structured_content=None)
        return await self.client.call_tool(name, arguments, **options)


@pytest.mark.parametrize("refuse", [False, True], ids=["connection-dropped", "service-refused"])
def test_a_rerun_without_the_login_still_protects_a_source_downloaded_with_it(
    site, service, capsys, refuse
):
    """The first run fetches with the login and its save fails; the rerun reuses the cached bytes and must not publish them."""
    vault = service[0]
    index(vault)

    code, _out, _err = _save(
        site,
        service,
        capsys,
        "--browser",
        "firefox",
        client=_FailsFirstSave(service[1], refuse=refuse),
    )
    assert code == 1
    code, out, err = _save(site, service, capsys)  # no --browser this time

    assert code == 0, err
    page = vault / _source_path(out)
    assert page.name.startswith(raw_protection.PREFIX) and "raw protected: yes" in out


def test_the_same_media_under_another_address_is_reported_as_already_saved_not_as_saved(
    site, service, capsys
):
    """The service keeps the earlier copy and drops the new address and note; the line must not claim they were kept."""
    vault = service[0]
    index(vault)
    code, out, err = _save(site, service, capsys, "--note", "first")
    assert code == 0, err
    first = _source_path(out)
    index(vault, first)

    code, out, err = _save(site, service, capsys, "--note", "second", link=site.post("743934"))

    assert code == 0, err
    assert out.startswith("Already saved: the same media is kept as") and "were not added" in out
    assert first in out and not list((vault / "Knowledge Base/Sources").rglob("*743934*"))
    assert not list((state_paths.state_store_root() / "link-save").glob("*/*"))


def test_a_link_only_source_does_not_stop_the_download_that_gives_the_link_its_content(
    site, service, capsys
):
    """A `citation-record` holds no content, so the duplicate check lets the command download the item."""
    vault, client, _transport = service
    canonical = f"http://127.0.0.1:{site.port}/posts/743933"

    async def cite() -> None:
        async with client:
            await client.call_tool(
                "save_source",
                {
                    "title": "A paid video post",
                    "url": canonical,
                    "content": f"{canonical}\n\nread later",
                    "document_form": "citation-record",
                    "detail": "full",
                },
            )

    asyncio.run(cite())
    index(vault)

    code, out, err = _save(site, service, capsys, "--note", "for the talk")

    assert code == 0, err
    assert out.startswith("Saved:") and site.media_requests > 0
    front, _body, *_ = parse_frontmatter((vault / _source_path(out)).read_text(encoding="utf-8"))
    assert front["url"] == canonical


def test_a_service_that_names_no_holds_content_keeps_the_old_stop(site, service, capsys, monkeypatch):
    """A service older than the link-acquisition change sends no `holds_content`; a match still stops the run."""
    vault = service[0]
    real_call = link_save._call

    async def older(client, tool, *arguments):
        body = await real_call(client, tool, *arguments)
        if tool == "inspect_memory":
            for source in body.get("sources", []):
                source.pop("holds_content", None)
        return body

    monkeypatch.setattr(link_save, "_call", older)
    code, out, err = _save(site, service, capsys, "--note", "first")
    assert code == 0, err
    index(vault, _source_path(out))
    downloads = site.media_requests

    code, out, err = _save(site, service, capsys, "--note", "second")

    assert code == 0, err
    assert "nothing was downloaded" in out and site.media_requests == downloads


def test_a_link_with_no_media_row_saves_its_text_under_the_rows_kind_and_names_the_source(
    site, service, capsys
):
    vault = service[0]
    index(vault)

    code, out, err = _save(
        site,
        service,
        capsys,
        "--note",
        "read later",
        link=f"http://127.0.0.1:{site.port}/elsewhere",
    )

    assert code == 0, err
    where = _source_path(out)
    front, body, *_ = parse_frontmatter((vault / where).read_text(encoding="utf-8"))
    assert front["source_type"] == "article" and "read later" in body
    assert front["document_form"] == "citation-record"
    assert site.media_requests == 0


def test_a_post_with_only_separate_video_and_audio_files_is_refused_not_saved_as_audio(
    site, service, capsys
):
    vault = service[0]
    index(vault)

    code, _out, err = _save(site, service, capsys, link=site.post("743935"))

    assert code == 1 and "code: NO_SINGLE_FILE_FORMAT" in err
    assert not list((vault / "Knowledge Base/Sources").rglob("*743935*"))


def test_an_unreadable_cookie_store_is_named_as_such(site, service, capsys, tmp_path, monkeypatch):
    """yt-dlp reads cookies lazily; the person who passed --browser must hear that the store failed, not the page."""
    monkeypatch.setenv("HOME", str(tmp_path / "no-browser-here"))

    code, _out, err = _save(site, service, capsys, "--browser", "firefox")

    assert code == 1 and "code: COOKIES_UNREADABLE" in err and not site.media_requests


def test_a_rerun_after_the_hold_expired_sends_the_file_again(site, service, capsys):
    """The saved ticket replays the receipt of an expired hold; the rerun must take a fresh ticket, not refuse forever."""
    vault = service[0]
    index(vault)
    code, _out, _err = _save(site, service, capsys, client=_FailsFirstSave(service[1]))
    assert code == 1

    # An hour passes: the service's hold and the client's copy of its receipt both expire.
    past = time.time() - 60
    for record_path in held_uploads._store(vault).glob("*.json"):
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record_path.write_text(json.dumps({**record, "expires": past}), encoding="utf-8")
    expired = (
        dt.datetime.fromtimestamp(past, tz=dt.UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
    for handle_path in (state_paths.state_store_root() / "link-save").glob("*/handle.json"):
        handle = json.loads(handle_path.read_text(encoding="utf-8"))
        handle_path.write_text(json.dumps({**handle, "expires_at": expired}), encoding="utf-8")
    sessions = [upload_sessions._store(vault), upload_sessions._store(vault, delegated=True)]
    for session_path in (path for store in sessions for path in store.rglob("*.json")):
        session = json.loads(session_path.read_text(encoding="utf-8"))
        if isinstance(session.get("receipt"), dict) and "expires_at" in session["receipt"]:
            session["receipt"]["expires_at"] = (
                expired  # the receipt the saved ticket replays names the same hold
            )
            session_path.write_text(json.dumps(session), encoding="utf-8")
    code, out, err = _save(site, service, capsys)

    assert code == 0, err
    assert out.startswith("Saved:") and (vault / _source_path(out)).exists()


class _DropsAfterFirstPart(_ASGISyncTransport):
    """The upload routes, until the network goes away for good after the service acknowledged one part."""

    parts = 0

    def handle_request(self, request):
        if request.method == "PATCH" and self.parts:
            raise httpx.ConnectError("the network went away", request=request)
        response = super().handle_request(request)
        if request.method == "PATCH" and response.status_code == 204:
            self.parts += 1
        return response


class _RecordsOffsets(_ASGISyncTransport):
    """The upload routes, noting the offset each part starts at."""

    def __init__(self, app) -> None:
        super().__init__(app)
        self.offsets: list[int] = []

    def handle_request(self, request):
        if request.method == "PATCH":
            self.offsets.append(int(request.headers["Upload-Offset"]))
        return super().handle_request(request)


def test_an_interrupted_upload_resumes_from_the_acknowledged_offset_on_the_next_run(
    site,
    service,
    upload_env,  # noqa: F811
    capsys,
):
    """A run that loses the network mid-upload keeps its ticket; the rerun continues, not from byte zero."""
    vault, client, _transport = service
    index(vault)
    command = [site.link, "--service", "https://capture.example/mcp"]

    dropped = _DropsAfterFirstPart(upload_env[-1])
    assert _save_main(command, client_factory=lambda _url: client, upload_transport=dropped) == 1
    assert dropped.parts == 1
    capsys.readouterr()

    resumed = _RecordsOffsets(upload_env[-1])
    assert _save_main(command, client_factory=lambda _url: client, upload_transport=resumed) == 0
    assert resumed.offsets and resumed.offsets[0] > 0


def test_a_read_only_vault_tells_the_person_it_is_read_only_without_the_agents_redirect_rule(
    site, service, capsys, monkeypatch
):
    """The service's read-only message carries a redirect rule for agents; the person gets the plain fate instead."""
    from evermatter import serving_vault

    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    serving_vault.reset_for_tests()

    code, out, err = _save(site, service, capsys, "--note", "first")

    assert code != 0
    assert "is read-only, so nothing was saved" in err + out
    assert "store.vault_id" not in err + out and "connector" not in err + out


def test_a_read_only_vault_names_the_vault_that_takes_the_save_instead(site, service, capsys, monkeypatch):
    """Defect this prevents: the person learned the vault was read-only but not where the save should go."""
    from evermatter import serving_vault

    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")
    monkeypatch.setenv("EVERMATTER_PRIMARY_VAULT_LABEL", "Home vault")
    monkeypatch.setenv("EVERMATTER_PRIMARY_VAULT_ADDRESS", "https://home.example/mcp")
    monkeypatch.setenv("EVERMATTER_PRIMARY_VAULT_ID", "0f9c2a4e-5b7d-4c1e-9a3f-2d6b8e1c7a50")
    serving_vault.reset_for_tests()

    code, out, err = _save(site, service, capsys, "--note", "first")

    assert code != 0
    assert "Home vault at https://home.example/mcp takes saves instead" in err + out


def test_a_long_refusal_of_the_service_keeps_its_way_on():
    """Defect this prevents: the refusal was cut at 400 characters, and the way on stands at its end."""
    way_on = "Save it with save_evidence and a scope."
    long = "This place takes no such file. " + "One more rule. " * 60 + way_on

    for refusal in ({"code": "INVALID_PRESERVE", "message": long}, long):
        assert way_on.rstrip(".") in str(link_save._Refused("the save", refusal))
    # A text without a structured refusal can be a fault's, so it keeps its bound.
    assert len(link_save._Refused("the save", text=long).reason) <= 400


def test_a_refusal_prints_one_line_with_no_terminal_control():
    """Defect this prevents: a reply from another service cleared the screen or printed a fake second line."""
    refusal = {
        "code": "VAULT_READ_ONLY",
        "user_summary": "Archive\x1b[2J is read-only, so nothing changed.\nFAKE: saved ok",
        "primary": {"label": "Home\x1b[2Jvault", "address": "https://home.example/mcp", "vault_id": "v"},
        "retry": {"after_s": "5\x1b[2J"},
    }

    message = str(link_save._Refused("the save", refusal))

    assert "is read-only" in message
    assert "\x1b" not in message and "\n" not in message
    assert "takes saves instead" not in message and "run the command again" not in message


@pytest.mark.parametrize(
    ("after_s", "shown"), [(30, "in 30 seconds"), (10**400, None), (float("inf"), None)], ids=["finite", "huge", "infinite"]
)
def test_a_refusal_names_only_a_wait_a_person_can_keep(after_s, shown):
    """Defect this prevents: an endless or out-of-range wait crashed the refusal or printed "inf seconds"."""
    refusal = {"code": "COLLECTION_STORE_BUSY", "user_summary": "The store is busy.", "retry": {"after_s": after_s}}

    message = str(link_save._Refused("the save", refusal))

    assert "The store is busy" in message
    assert (shown in message) if shown else ("run the command again" not in message)


# --- the caption reader ---------------------------------------------------------------------------------------------


STYLE_HEADER = "WEBVTT\nKind: captions\nLanguage: en\nStyle:\n::cue(c.white) { color: rgb(255,255,255); }\n\n"


def _lines(*cues: tuple[str, str, str], header: str = STYLE_HEADER) -> str | None:
    """The timed lines for a track of (start, end, text) cues under `header`."""
    track = header + "".join(f"00:00:{start} --> 00:00:{end}\n{text}\n\n" for start, end, text in cues)
    return link_resolver.transcript_from_bytes(track.encode(), max_chars=None)[0]


def test_a_style_header_and_a_cue_shown_twice_cost_the_track_nothing():
    """Defect this prevents: the `Style:` header made the whole read fail, so a video with captions saved none."""
    assert _lines(
        ("00.000", "07.000", "The moon pulls the sea."),
        ("00.000", "07.000", "The moon pulls the sea."),
        ("07.000", "12.000", "Spring tides follow the new moon."),
    ) == "[0:00] The moon pulls the sea.\n[0:07] Spring tides follow the new moon."


def test_a_scrolling_automatic_track_keeps_each_sentence_once_where_it_first_showed():
    """Defect this prevents: each scrolled cue repeated the line before it, and most stored words were repeats."""
    assert _lines(
        ("00.000", "02.000", "the moon pulls the sea"),
        ("02.000", "02.010", "the moon pulls the sea"),
        ("02.010", "04.000", "the moon pulls the sea\nspring tides follow"),
        ("04.000", "04.010", "spring tides follow"),
        ("04.010", "06.000", "spring tides follow\nthe new moon"),
        ("06.000", "06.010", "the new moon"),
    ) == "[0:00] the moon pulls the sea\n[0:02] spring tides follow\n[0:04] the new moon"


@pytest.mark.parametrize("between", [True, False], ids=["after other lines", "after a silence"])
def test_a_refrain_sung_again_stays(between):
    """A line that comes back after the screen was clear was said again; only a line that is still shown is dropped."""
    cues = [("10.000", "12.000", "la la la the tide goes out")]
    if between:
        cues.append(("12.000", "14.000", "the waves roll in"))
    cues.append(("30.000", "32.000", "la la la the tide goes out"))

    lines = _lines(*cues).splitlines()

    assert lines[0] == "[0:10] la la la the tide goes out"
    assert lines[-1] == "[0:30] la la la the tide goes out"
    assert len(lines) == len(cues)


def test_zero_width_characters_go_and_the_joiners_stay():
    """Styled tracks hold U+200B and U+FEFF, which show nothing; U+200D joins an emoji and must stay."""
    joined = "\U0001f468\u200d\U0001f469"
    assert _lines(
        ("00.000", "02.000", "The\u200b moon\ufeff pulls"),
        ("02.000", "04.000", "\u200b\ufeff"),
        ("04.000", "06.000", f"the sea {joined}"),
    ) == f"[0:00] The moon pulls\n[0:04] the sea {joined}"


def test_captions_over_the_limit_name_the_figure_and_who_writes_the_text():
    """Nothing of a track above the limit is kept, so its line says how long it was and where the text comes from."""
    text, left_out = link_resolver.transcript_from_bytes(CAPTIONS.encode(), max_chars=20)

    assert text is None and "at most 20 can be saved" in left_out
    assert left_out.endswith("the service transcribes the recording itself")


def test_a_track_with_no_cue_holds_no_text_and_a_file_that_is_not_a_track_is_still_refused():
    """Skipping what precedes the first cue must not turn an error page into a track with no text."""
    assert link_resolver.transcript_from_bytes(STYLE_HEADER.encode(), max_chars=None) == (
        None, "the caption track holds no text")
    with pytest.raises(webvtt.ParseError):
        link_resolver.transcript_from_bytes(b"<html><body>Not found</body></html>", max_chars=None)

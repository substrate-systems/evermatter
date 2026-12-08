"""link-acquisition: `save_source(title, url)` fetches the link and files what it finds.

Every case calls the real tool surface under the upload-handoff fixture's owner session, and the fetch reaches a local
TLS origin through the real hardened fetcher. Only DNS is stubbed, because a test origin has no public address.
"""

# ruff: noqa: F811 - fixtures imported from the upload-handoff module are redefined as test arguments
from __future__ import annotations

import asyncio
import datetime
import ipaddress
import json
import ssl
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from duplicate_fixtures import index
from test_agent_upload_handoff import (  # noqa: F401 - upload_env is a fixture
    _mcp_client,
    _reply,
    upload_env,
)

from evermatter import client_artifacts, link_acquisition

ARTICLE = (
    b"<html><head><title>Notes on tides</title></head><body><nav>Home About</nav><article>"
    b"<h1>Notes on tides</h1><p>The moon pulls the sea twice a day, and the pull is strongest when sun and moon line up. "
    b"Fishers along this coast have kept tide tables for two centuries, and the tables still agree with the almanac.</p>"
    b"<p>A neap tide comes when the sun and the moon pull at right angles, so the sea moves least.</p>"
    b"</article><footer>Cookie notice</footer></body></html>"
)


@dataclass
class Page:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    content_type: str | None = "text/html; charset=utf-8"
    #: A `Content-Length` that differs from the body, to meet a size check before a byte is read.
    declared_length: int | None = None


class Origin:
    """A local HTTPS origin. A path with no page answers 404, which also reads as no robots.txt and no tdmrep.json."""

    def __init__(self) -> None:
        self.pages: dict[str, Page] = {}
        self.turns: dict[str, list[Page]] = {}
        self.requests: list[tuple[str, str]] = []
        #: While set and not yet released, every answer waits, so a fetch stays open for as long as a test needs.
        self.hold: threading.Event | None = None
        self.port = 0

    def serve(self, path: str, body: bytes = b"", *, status: int = 200, content_type: str | None = "text/html; charset=utf-8",
              headers: dict[str, str] | None = None, declared_length: int | None = None) -> None:
        self.pages[path] = Page(status, body, headers or {}, content_type, declared_length)

    def serve_in_turn(self, path: str, *pages: Page) -> None:
        """Answer each request for `path` with the next page; the last page answers every later one."""
        self.turns[path] = list(pages)

    def url(self, path: str) -> str:
        return f"https://localhost:{self.port}{path}"


@pytest.fixture
def origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Disposable link origin")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName(
            [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "origin.crt", tmp_path / "origin.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
    monkeypatch.setattr(client_artifacts, "resolve_public_addresses", lambda *_args, **_kwargs: ("127.0.0.1",))
    # Each tool call here builds a server that stops its workers when the call ends. A serving runtime outlives its calls,
    # so the acquirer keeps running until this fixture's teardown, which stops every acquirer.
    monkeypatch.setattr(link_acquisition, "stop", lambda *_args, **_kwargs: None)
    # A loaded machine can run past the 10 s window and answer still_working; the tests of the window set their own.
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 60.0)
    served = Origin()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's handler name
            path = self.path.split("?", 1)[0]
            served.requests.append((self.path, self.headers.get("User-Agent", "")))
            if served.hold is not None:
                served.hold.wait(30)
            turns = served.turns.get(path)
            page = (turns.pop(0) if len(turns) > 1 else turns[0]) if turns else served.pages.get(
                path, Page(404, b"not here", content_type="text/plain"))
            self.send_response(page.status)
            if page.content_type:
                self.send_header("Content-Type", page.content_type)
            for name, value in page.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(page.body) if page.declared_length is None else page.declared_length))
            self.end_headers()
            self.wfile.write(page.body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    served.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield served
    finally:
        server.shutdown()
        server.server_close()
        link_acquisition.stop_all()


def _call(upload_env, monkeypatch, tmp_path, tool: str, arguments: dict) -> dict:
    """The tool's reply body. `_reply` overlays its own `text` on the body, so the body is read back from the JSON."""
    index(upload_env[0])  # the catalogue that answers "already saved?"; a vault with none answers unknown

    async def call():
        async with _mcp_client(upload_env, monkeypatch, tmp_path) as client:
            reply = await _reply(client, tool, arguments)
            return {**json.loads(reply["text"]), "is_error": reply["is_error"]} if not reply["is_error"] else reply

    return asyncio.run(call())


def _save(upload_env, monkeypatch, tmp_path, arguments: dict) -> dict:
    return _call(upload_env, monkeypatch, tmp_path, "save_source", arguments)


def _pages(vault: Path, suffix: str = ".html.md") -> list[Path]:
    """The Source pages that a fetch filed, by the file kind they sit beside; the fixture vault's own pages are others."""
    return sorted((vault / "Knowledge Base" / "Sources").rglob(f"*{suffix}"))


def _read(upload_env, monkeypatch, tmp_path, ref: str) -> dict:
    return _call(upload_env, monkeypatch, tmp_path, "read_page", {"page": ref})


def test_a_page_address_saves_the_page_text_and_a_link_record(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article?utm_source=feed")})

    assert (reply["outcome"], reply["text"]) == ("saved", "ready")
    (page,) = _pages(upload_env[0])
    text = page.read_text(encoding="utf-8")
    assert "neap tide" in text and "Cookie notice" not in text
    assert origin.url("/article?utm_source=feed") in text and "link_provider: web-page" in text
    assert page.with_suffix("").read_bytes() == ARTICLE


def test_a_second_call_for_a_saved_page_fetches_nothing(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    requests = len(origin.requests)

    second = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert second["outcome"] == "already_saved" and second["source"] == first["source"]
    assert len(origin.requests) == requests


PAID = (b'<html><head><title>Members</title><script type="application/ld+json">%s</script></head>'
        b"<body><article><p>Subscribers only.</p></article></body></html>")


def _holding(vault: Path, url: str) -> list[Path]:
    """The Source pages that carry this address."""
    return [page for page in (vault / "Knowledge Base" / "Sources").rglob("*.md") if url in page.read_text(encoding="utf-8")]


@pytest.mark.parametrize("marker", [
    b'{"@type": "NewsArticle", "isAccessibleForFree": false}',
    b'{"@graph": [{"@type": "WebPage"}, {"@type": "Article", "isAccessibleForFree": "False"}]}',
])
def test_a_page_marked_as_paid_is_kept_as_a_link_only(upload_env, origin, monkeypatch, tmp_path, marker):
    origin.serve("/members", PAID % marker)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    assert (reply["outcome"], reply["reason"]) == ("saved_link_only", "behind a paywall")
    (page,) = _holding(upload_env[0], origin.url("/members"))
    assert "document_form: citation-record" in page.read_text(encoding="utf-8")
    assert not page.with_suffix("").exists()  # no HTML original was kept


def test_a_repeat_that_is_still_link_only_returns_the_source_that_is_there(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/members", PAID % b'{"isAccessibleForFree": false}')
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    second = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    assert second["outcome"] == "saved_link_only" and second["source"] == first["source"]
    assert len(_holding(upload_env[0], origin.url("/members"))) == 1


def test_a_link_only_source_does_not_stop_a_fetch_of_the_same_address(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)
    url = origin.url("/article")
    _save(upload_env, monkeypatch, tmp_path, {
        "title": "Notes on tides", "url": url, "content": url, "source_kind": "article", "document_form": "citation-record"})

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": url})

    assert reply["outcome"] == "saved"
    assert len(_holding(upload_env[0], url)) == 2


def test_an_abstract_does_not_stop_a_document_fetch(upload_env, origin, monkeypatch, tmp_path):
    pdf = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"
    origin.serve("/paper.pdf", pdf, content_type="application/pdf")
    url = origin.url("/paper.pdf")
    _save(upload_env, monkeypatch, tmp_path, {
        "title": "Tide paper", "url": url, "content": "An abstract of the paper.", "source_kind": "article",
        "document_form": "abstract"})

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Tide paper", "url": url})

    assert (reply["outcome"], reply["text"]) == ("saved", "pending")
    assert any(page.with_suffix("").suffix == ".pdf" for page in _holding(upload_env[0], url))


def test_a_page_that_serves_a_document_type_with_other_bytes_is_not_kept(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/paper.pdf", b"<html><body>Sign in to read</body></html>", content_type="application/pdf")

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Tide paper", "url": origin.url("/paper.pdf")})

    assert reply["outcome"] == "failed" and not _holding(upload_env[0], origin.url("/paper.pdf"))


def test_a_site_that_asks_for_a_bot_check_is_reported_and_nothing_is_written(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/walled", b"challenge", status=403, headers={"cf-mitigated": "challenge"})

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Walled", "url": origin.url("/walled")})

    assert reply["outcome"] == "failed" and "bot check" in reply["reason"] and "next_step" in reply
    assert not _holding(upload_env[0], origin.url("/walled"))


def test_a_long_throttle_is_reported_with_its_wait_and_is_not_retried(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/slow", b"", status=429, headers={"Retry-After": "120"})

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Slow", "url": origin.url("/slow")})

    assert (reply["outcome"], reply["retry_after_ms"]) == ("failed", 120_000)
    assert [path for path, _agent in origin.requests].count("/slow") == 1


def test_a_short_throttle_is_waited_out_and_fetched_again(upload_env, origin, monkeypatch, tmp_path):
    origin.serve_in_turn("/article", Page(503, b"", {"Retry-After": "1"}), Page(200, ARTICLE))

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved"
    assert [path for path, _agent in origin.requests].count("/article") == 2


def _hosted(monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": "hosted"}))


def test_robots_txt_that_disallows_the_agent_refuses_the_fetch(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/robots.txt", b"User-agent: Evermatter\nDisallow: /private\n", content_type="text/plain")
    origin.serve("/private/post", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Private post", "url": origin.url("/private/post")})

    assert (reply["outcome"], reply["reason"]) == ("refused", "the site asks not to be fetched")
    assert "/private/post" not in [path for path, _agent in origin.requests]


def test_a_redirect_to_an_origin_that_asks_not_to_be_fetched_is_refused_before_the_body(
        upload_env, origin, monkeypatch, tmp_path):
    """A cross-origin redirect reads the final origin's site policy too, before a body byte is read."""
    origin.serve("/robots.txt", b"User-agent: Evermatter\nDisallow: /article\n", content_type="text/plain")
    origin.serve("/go", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/go")})

    assert (reply["outcome"], reply["reason"]) == ("refused", "the site asks not to be fetched")
    # The same server answers for both origins: one robots.txt read for each, and nothing was filed.
    assert [path for path, _agent in origin.requests].count("/robots.txt") == 2
    assert not _pages(upload_env[0])


def test_a_page_on_an_install_without_the_page_text_extractor_files_the_original(
        upload_env, origin, monkeypatch, tmp_path):
    """An install without trafilatura keeps the HTML original as `saved` with `text: none`, never `unclassified`."""
    monkeypatch.setitem(sys.modules, "trafilatura", None)
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["text"]) == ("saved", "none")
    (page,) = _pages(upload_env[0])
    assert page.with_suffix("").read_bytes() == ARTICLE
    assert "neap tide" not in page.read_text(encoding="utf-8")


def test_a_hosted_fetch_that_meets_a_reservation_in_the_header_keeps_only_the_link(upload_env, origin, monkeypatch, tmp_path):
    _hosted(monkeypatch)
    origin.serve("/article", ARTICLE, headers={"tdm-reservation": "1"})

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["reason"]) == ("saved_link_only", "this site reserves its pages")
    (page,) = _holding(upload_env[0], origin.url("/article"))
    assert not page.with_suffix("").exists() and "neap tide" not in page.read_text(encoding="utf-8")


def test_a_hosted_fetch_of_audio_under_a_tdmrep_rule_fetches_no_audio(upload_env, origin, monkeypatch, tmp_path):
    _hosted(monkeypatch)
    origin.serve("/.well-known/tdmrep.json", b'[{"location": "/audio/*", "tdm-reservation": 1}]', content_type="application/json")
    origin.serve("/audio/episode.mp3", b"ID3" + bytes(64), content_type="audio/mpeg")

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Episode", "url": origin.url("/audio/episode.mp3")})

    assert reply["outcome"] == "saved_link_only"
    assert "/audio/episode.mp3" not in [path for path, _agent in origin.requests]


def test_a_tdmrep_rule_for_another_path_does_not_stop_the_fetch(upload_env, origin, monkeypatch, tmp_path):
    _hosted(monkeypatch)
    origin.serve("/.well-known/tdmrep.json", b'[{"location": "/audio/*", "tdm-reservation": 1}]', content_type="application/json")
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved"


def test_a_personal_fetch_that_meets_a_reservation_files_the_page_and_records_it(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE, headers={"tdm-reservation": "1"})

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved"
    (page,) = _pages(upload_env[0])
    assert "reserves text and data mining, found in its response header" in page.read_text(encoding="utf-8")


def test_the_business_column_keeps_only_the_link_of_a_public_article(upload_env, origin, monkeypatch, tmp_path):
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"column": "business"}))
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved_link_only"
    assert "/article" not in [path for path, _agent in origin.requests]


def test_an_operator_override_turns_page_links_off_without_a_release(upload_env, origin, monkeypatch, tmp_path):
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"routes": {"page-capture": "off"}}))
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "refused" and "turned this kind of link off" in reply["reason"]
    assert not _pages(upload_env[0])


def test_a_document_over_its_cap_is_refused_naming_the_cap(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/paper.pdf", b"%PDF-1.4", content_type="application/pdf", declared_length=200 * 1024 * 1024)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Tide paper", "url": origin.url("/paper.pdf")})

    assert reply["outcome"] == "refused" and "100 MiB" in reply["reason"]


FEED = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>Tides</title>%s</channel></rss>')


def _item(index: int, base: str) -> bytes:
    return (f'<item><title>Episode {index}</title><enclosure url="{base}/audio/e{index}.mp3" type="audio/mpeg" '
            'length="70"/></item>').encode()


def test_a_feed_lists_five_episodes_and_one_of_them_saves_as_audio(upload_env, origin, monkeypatch, tmp_path):
    items = b"".join(_item(index, f"https://localhost:{origin.port}") for index in range(1, 8))
    origin.serve("/feed.xml", FEED % items, content_type="application/rss+xml")
    origin.serve("/audio/e2.mp3", b"ID3" + bytes(64), content_type="audio/mpeg")

    listed = _save(upload_env, monkeypatch, tmp_path, {"title": "Tides feed", "url": origin.url("/feed.xml")})
    saved = _save(upload_env, monkeypatch, tmp_path, {"title": "Episode 2", "url": listed["episodes"][1]["enclosure_url"]})

    assert listed["outcome"] == "refused" and [e["title"] for e in listed["episodes"]] == [f"Episode {n}" for n in range(1, 6)]
    assert (saved["outcome"], saved["text"]) == ("saved", "pending")
    assert "source_type: audio" in next(iter(_pages(upload_env[0], ".mp3.md"))).read_text(encoding="utf-8")


def test_an_address_over_2048_characters_is_refused_with_its_fix_and_nothing_is_fetched(upload_env, origin, monkeypatch, tmp_path):
    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Long", "url": origin.url("/a?" + "x" * 2048)})

    assert reply["error"]["code"] == "URL_TOO_LONG" and "horten the address (remove tracking parameters)" in reply["error"]["message"]
    assert origin.requests == []


@pytest.mark.parametrize(("url", "fix"), [
    ("http://example.org/page", "se the https address"),
    ("tide tables", "Give the item's web address; find it with your own web search first."),
])
def test_an_address_that_is_not_an_https_url_is_refused_with_its_fix(upload_env, origin, monkeypatch, tmp_path, url, fix):
    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Page", "url": url})

    assert reply["error"]["code"] == "INVALID_URL" and fix in reply["error"]["message"]


def test_an_empty_files_list_and_blank_content_still_ask_for_a_fetch(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {
        "title": "Notes on tides", "url": origin.url("/article"), "content": "  \n", "files": [], "options": {}})

    assert reply["outcome"] == "saved"


def test_a_reserved_source_kind_is_refused_before_anything_is_fetched(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {
        "title": "Notes on tides", "url": origin.url("/article"), "source_kind": "episode"})

    assert reply["error"]["code"] == "EPISODE_KIND_RESERVED"
    assert origin.requests == []


def test_the_fetch_drops_the_fragment_and_the_source_keeps_the_canonical_address(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article#section-2")})

    assert reply["outcome"] == "saved"
    assert [path for path, _agent in origin.requests if path.startswith("/article")] == ["/article"]
    (page,) = _pages(upload_env[0])
    assert origin.url("/article") in page.read_text(encoding="utf-8") and "#section-2" not in page.read_text(encoding="utf-8")


def _poll(upload_env, monkeypatch, tmp_path, ref: str) -> dict:
    """Read the ref, which never waits, until the job reaches an outcome."""
    for _ in range(20):
        reply = _read(upload_env, monkeypatch, tmp_path, ref)
        if reply["outcome"] != "still_working":
            return reply
        time.sleep(0.5)
    raise AssertionError("the job never closed")


def test_a_slow_fetch_answers_still_working_and_a_repeat_joins_it_until_the_ref_reads_saved(
        upload_env, origin, monkeypatch, tmp_path):
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.3)
    origin.hold = threading.Event()
    origin.serve("/article", ARTICLE)
    arguments = {"title": "Notes on tides", "url": origin.url("/article")}

    first = _save(upload_env, monkeypatch, tmp_path, arguments)
    repeat = _save(upload_env, monkeypatch, tmp_path, arguments)
    waiting = _read(upload_env, monkeypatch, tmp_path, first["ref"])
    origin.hold.set()
    done = _poll(upload_env, monkeypatch, tmp_path, first["ref"])

    assert (first["outcome"], repeat["outcome"], waiting["outcome"]) == ("still_working",) * 3
    assert repeat["ref"] == first["ref"]
    assert (done["outcome"], done["text"]) == ("saved", "ready")
    assert len(_pages(upload_env[0])) == 1


def test_a_fetch_that_a_restart_interrupted_runs_again_and_saves(upload_env, origin, monkeypatch, tmp_path):
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.3)
    origin.hold = threading.Event()
    origin.serve("/article", ARTICLE)
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    threading.Timer(0.5, origin.hold.set).start()
    link_acquisition.stop_all()  # the service stops while the fetch is open
    restarted_reply = _read(upload_env, monkeypatch, tmp_path, first["ref"])
    link_acquisition.start(upload_env[0])
    done = _poll(upload_env, monkeypatch, tmp_path, first["ref"])

    assert (first["outcome"], restarted_reply["outcome"]) == ("still_working", "still_working")
    assert done["outcome"] == "saved" and len(_pages(upload_env[0])) == 1


def test_only_the_caller_who_started_a_fetch_reads_its_ref(upload_env, origin, monkeypatch, tmp_path):
    from evermatter import auth_sessions
    from evermatter.governance import principal

    origin.serve("/article", ARTICLE)
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    authority = upload_env[2]
    _bearer, record = asyncio.run(authority.issue(
        client_id="another-agent", scopes=["mcp"], identity=auth_sessions.SessionIdentity(github_user_id=42, github_login="example")))
    other = principal.RequestPrincipal(
        audience_id="owner", surface="mcp", issuer_family="mcp-oauth:synthetic", remote_owner=True,
        client_binding=principal.ClientBinding(authority.issuer, record.client_id),
        origin_session=principal.OriginSessionBinding(record.session_id, record.generation, record.audience))

    reply = _read((upload_env[0], other, *upload_env[2:]), monkeypatch, tmp_path, first["ref"])

    assert reply["error"]["code"] == "NOT_FOUND"


def test_a_sixth_open_fetch_in_one_vault_is_answered_busy_with_a_retry_hint(upload_env, origin, monkeypatch, tmp_path):
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.1)
    origin.hold = threading.Event()
    for number in range(6):
        origin.serve(f"/article-{number}", ARTICLE)

    replies = [_save(upload_env, monkeypatch, tmp_path, {"title": f"Page {number}", "url": origin.url(f"/article-{number}")})
               for number in range(6)]
    origin.hold.set()

    assert [r["outcome"] for r in replies] == ["still_working"] * 5 + ["failed"]
    assert "the service is busy; call again" in replies[5]["reason"] and replies[5]["retry_after_ms"] > 0


def test_a_stdio_call_with_no_client_binding_files_the_fetched_original(upload_env, origin, monkeypatch, tmp_path):
    """A plain stdio server resolves the owner with no client binding; its fetch still files the original."""
    from evermatter.governance import principal

    origin.serve("/article", ARTICLE)
    stdio = (upload_env[0], principal.owner_principal(surface="mcp"), *upload_env[2:])

    reply = _save(stdio, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["text"]) == ("saved", "ready")
    (page,) = _pages(upload_env[0])
    assert page.with_suffix("").read_bytes() == ARTICLE


def _cold_check(monkeypatch, misses: int = 2) -> None:
    """`sources.by_url` answers `unknown` for the next `misses` lookups, as the cold catalogue does after a start."""
    from evermatter import sources_by_url

    real_lookup = sources_by_url.lookup
    calls = {"n": 0}

    def cold(vault_root, url):
        calls["n"] += 1
        return {"state": "unknown", "sources": []} if calls["n"] <= misses else real_lookup(vault_root, url)

    monkeypatch.setattr(sources_by_url, "lookup", cold)


def _cold_call_check(monkeypatch) -> None:
    """`unknown` on the calling thread only: the job's own check, on the acquirer thread, gets the real answer."""
    from evermatter import sources_by_url

    real_lookup = sources_by_url.lookup
    monkeypatch.setattr(
        sources_by_url, "lookup",
        lambda vault_root, url: real_lookup(vault_root, url)
        if threading.current_thread().name == "exomem-link-acquirer"
        else {"state": "unknown", "sources": []})


def test_a_call_waits_for_the_earlier_save_check_inside_its_answer_window(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)
    _cold_check(monkeypatch)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved"


def test_a_check_still_unknown_at_the_windows_end_answers_still_working_and_the_job_fetches(
        upload_env, origin, monkeypatch, tmp_path):
    """The call gives the ref rather than failing; the job continues and files once it can."""
    origin.serve("/article", ARTICLE)
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.4)
    _cold_call_check(monkeypatch)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    done = _poll(upload_env, monkeypatch, tmp_path, reply["ref"])

    assert reply["outcome"] == "still_working" and reply["ref"]
    assert done["outcome"] == "saved" and len(_pages(upload_env[0])) == 1


def test_a_job_that_deferred_the_earlier_save_check_still_answers_already_saved(
        upload_env, origin, monkeypatch, tmp_path):
    """A check that becomes ready inside the job stops a second save of the same address."""
    origin.serve("/article", ARTICLE)
    url = origin.url("/article")
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": url})
    requests = len(origin.requests)
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.4)
    _cold_call_check(monkeypatch)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": url})
    done = _poll(upload_env, monkeypatch, tmp_path, reply["ref"])

    assert reply["outcome"] == "still_working"
    assert (done["outcome"], done["source"]) == ("already_saved", first["source"])
    assert len(origin.requests) == requests


def test_a_link_only_reply_says_plainly_only_the_link_was_kept_and_names_the_next_step(
        upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/members", PAID % b'{"isAccessibleForFree": false}')

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    assert reply["outcome"] == "saved_link_only"
    assert reply["user_summary"].startswith("Only the link to Members post was kept")
    assert "not stored" in reply["user_summary"]
    assert reply["next_step"]


def _job_check(monkeypatch, misses: int) -> None:
    """`unknown` on the calling thread always; on the acquirer thread for the first `misses` lookups."""
    from evermatter import sources_by_url

    real_lookup = sources_by_url.lookup
    left = {"n": misses}

    def cold(vault_root, url):
        if threading.current_thread().name == "exomem-link-acquirer":
            if left["n"] > 0:
                left["n"] -= 1
                return {"state": "unknown", "sources": []}
            return real_lookup(vault_root, url)
        return {"state": "unknown", "sources": []}

    monkeypatch.setattr(sources_by_url, "lookup", cold)


def test_a_job_waits_for_an_unready_earlier_save_check_before_it_fetches(
        upload_env, origin, monkeypatch, tmp_path):
    """A check that becomes ready inside the job's wait still stops a second save."""
    origin.serve("/article", ARTICLE)
    url = origin.url("/article")
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": url})
    requests = len(origin.requests)
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.4)
    _job_check(monkeypatch, misses=2)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": url})
    done = _poll(upload_env, monkeypatch, tmp_path, reply["ref"])

    assert reply["outcome"] == "still_working"
    assert (done["outcome"], done["source"]) == ("already_saved", first["source"])
    assert len(origin.requests) == requests


def test_a_check_unready_at_the_jobs_budget_end_fetches_and_says_so(
        upload_env, origin, monkeypatch, tmp_path):
    """The budget bounds the wait; the job then fetches, and its diagnostics carry the skipped check."""
    from evermatter import sources_by_url

    origin.serve("/article", ARTICLE)
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.4)
    monkeypatch.setattr(link_acquisition, "_JOB_CHECK_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(sources_by_url, "lookup", lambda *args: {"state": "unknown", "sources": []})

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    done = _poll(upload_env, monkeypatch, tmp_path, reply["ref"])

    assert reply["outcome"] == "still_working"
    assert done["outcome"] == "saved" and done["diagnostics"]["earlier_save_check"] == "unknown"

"""link-acquisition: `save_source(title, url)` fetches the link and files what it finds.

Every case calls the real tool surface under the upload-handoff fixture's owner session, and the fetch reaches a local
TLS origin through the real hardened fetcher. Only DNS is stubbed, because a test origin has no public address.
"""

# ruff: noqa: F811 - fixtures imported from the upload-handoff module are redefined as test arguments
from __future__ import annotations

import asyncio
import datetime
import gzip
import importlib.util
import ipaddress
import json
import os
import sqlite3
import ssl
import sys
import threading
import time
import zlib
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

from evermatter import acquisition_policy as policy
from evermatter import client_artifacts, link_acquisition, page_pictures, preserve
from evermatter.cli_ops import OpError


# The page-text extractor is an optional extra (`media-cpu`): cases that assert `text: ready`
# skip on a lean install, and `test_a_page_on_an_install_without_the_page_text_extractor`
# keeps the `text: none` cover.
def _needs_trafilatura(test):
    """`page_text` selects these cases in the CI step that installs the extractor; every other job skips them."""
    absent = importlib.util.find_spec("trafilatura") is None
    return pytest.mark.page_text(pytest.mark.skipif(absent, reason="the page-text extractor (trafilatura) is not installed")(test))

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
        #: Paths whose body write waits on their event after the head is sent, so a download stays open mid-stream.
        self.body_holds: dict[str, threading.Event] = {}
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
            body_hold = served.body_holds.get(path)
            if body_hold is not None:
                body_hold.wait(30)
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


def _source_page(reply: dict) -> str:
    """The page a reply's `source` names. The id's tail is the page's version, which background work after a save can advance."""
    return reply["source"]["id"].partition(".")[0]


def _pages(vault: Path, suffix: str = ".html.md") -> list[Path]:
    """The Source pages that a fetch filed, by the file kind they sit beside; the fixture vault's own pages are others."""
    return sorted((vault / "Knowledge Base" / "Sources").rglob(f"*{suffix}"))


def _read(upload_env, monkeypatch, tmp_path, ref: str) -> dict:
    return _call(upload_env, monkeypatch, tmp_path, "read_page", {"page": ref})


@_needs_trafilatura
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

    assert second["outcome"] == "already_saved" and _source_page(second) == _source_page(first)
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


def test_a_paywall_marker_after_a_long_inline_script_is_still_found(upload_env, origin, monkeypatch, tmp_path):
    """The parse covers the whole page: a head of inline script never hides a paywall marker."""
    padding = b"<script>" + b"x" * (300 * 1024) + b"</script>"
    page = (b"<html><head>" + padding
            + b'<script type="application/ld+json">{"isAccessibleForFree": false}</script></head><body></body></html>')
    origin.serve("/members", page)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    assert (reply["outcome"], reply["reason"]) == ("saved_link_only", "behind a paywall")


def test_a_paywall_marker_past_the_extraction_budget_is_still_found(upload_env, origin, monkeypatch, tmp_path):
    """A page over the extraction budget keeps no text either way: it must still answer link-only when it is paid."""
    padding = b"<p>" + b"x" * (policy.MAX_EXTRACT_HTML_BYTES + 100) + b"</p>"
    page = (b"<html><head></head><body>" + padding
            + b'<script type="application/ld+json">{"isAccessibleForFree": false}</script></body></html>')
    origin.serve("/members", page)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    assert (reply["outcome"], reply["reason"]) == ("saved_link_only", "behind a paywall")


def test_a_hosted_fetch_with_a_tdm_meta_after_a_long_inline_style_keeps_only_the_link(
        upload_env, origin, monkeypatch, tmp_path):
    """On Cloud only the cell checks the meta tag, and its parse covers the whole page too."""
    _hosted(monkeypatch)
    padding = b"<style>" + b"x" * (300 * 1024) + b"</style>"
    page = b"<html><head>" + padding + b'<meta name="tdm-reservation" content="1"></head><body></body></html>'
    origin.serve("/article", page)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["reason"]) == ("saved_link_only", "this site reserves its pages")


def test_a_repeat_that_is_still_link_only_returns_the_source_that_is_there(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/members", PAID % b'{"isAccessibleForFree": false}')
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    second = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    assert second["outcome"] == "saved_link_only" and _source_page(second) == _source_page(first)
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


def test_a_403_without_a_bot_check_names_the_automated_access_refusal(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/walled", b"members only", status=403)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Walled", "url": origin.url("/walled")})

    assert (reply["outcome"], reply["reason"]) == ("failed", "the site is refusing automated access")
    assert not _holding(upload_env[0], origin.url("/walled"))


def test_an_origin_error_is_a_named_retryable_failure(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/down", b"", status=503)  # no Retry-After: the caller waits a minute
    origin.serve("/error", b"", status=500, headers={"Retry-After": "5"})

    down = _save(upload_env, monkeypatch, tmp_path, {"title": "Down", "url": origin.url("/down")})
    error = _save(upload_env, monkeypatch, tmp_path, {"title": "Error", "url": origin.url("/error")})

    assert (down["outcome"], down["reason"], down["retry_after_ms"]) == (
        "failed", "the site had an error; try again later", 60_000)
    assert error["retry_after_ms"] == 5_000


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


def test_a_personal_fetch_under_a_tdmrep_rule_records_where_the_rule_was_found(
        upload_env, origin, monkeypatch, tmp_path):
    """Provenance names its real source: a `tdmrep.json` rule, not the response header."""
    origin.serve("/.well-known/tdmrep.json", b'[{"location": "/article", "tdm-reservation": 1}]', content_type="application/json")
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved"
    (page,) = _pages(upload_env[0])
    assert "reserves text and data mining, found in its tdmrep.json (/article)" in page.read_text(encoding="utf-8")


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
    assert "holds 2 more" in listed["next_step"] and "audio file" in listed["next_step"]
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


@_needs_trafilatura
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
    link_acquisition.stop_all()  # the service stops while the fetch is open, and releases the job's lease
    # No wait and no stale window: a clean stop hands its jobs to the next start at once. (A read in between
    # would honestly answer failed — the owner is gone — and close the record, so the read comes after.)
    origin.hold = threading.Event()  # re-armed, so the resumed fetch is still open when the read happens
    link_acquisition.start(upload_env[0])
    restarted_reply = _read(upload_env, monkeypatch, tmp_path, first["ref"])
    origin.hold.set()
    done = _poll(upload_env, monkeypatch, tmp_path, first["ref"])

    assert (first["outcome"], restarted_reply["outcome"]) == ("still_working", "still_working")
    assert done["outcome"] == "saved" and len(_pages(upload_env[0])) == 1


def test_an_expired_record_answers_as_gone_and_the_read_sweeps_nothing(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    assert first["outcome"] == "saved"

    vault = upload_env[0]
    job_id = first["ref"].rsplit("/", 1)[-1]
    record = link_acquisition._read(vault, job_id)
    record["expires_at"] = "2000-01-01T00:00:00Z"
    link_acquisition._write(vault, record)
    path = link_acquisition._record_path(vault, job_id)

    reply = _read(upload_env, monkeypatch, tmp_path, first["ref"])

    assert reply["error"]["code"] == "NOT_FOUND"
    assert path.exists()  # a read is one primary-key read; the sweep stays on the acquirer's schedule


def test_an_owner_that_finishes_after_a_reader_closed_failed_keeps_that_answer(upload_env, origin, monkeypatch, tmp_path):
    """The late owner neither overwrites the failed record nor files the page it went on fetching."""
    origin.hold = threading.Event()
    origin.serve("/article", ARTICLE)
    box: dict[str, dict] = {}
    call = threading.Thread(target=lambda: box.setdefault(
        "save", _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})),
        daemon=True)
    call.start()
    vault = upload_env[0]
    deadline = time.monotonic() + 10
    record = None
    while time.monotonic() < deadline and record is None and call.is_alive():
        paths = sorted(link_acquisition._store(vault).glob("*.json"))
        if paths:
            record = link_acquisition._read(vault, paths[0].stem)
        if record is None or record.get("phase") != "fetching":
            record = None
            time.sleep(0.05)
    assert record is not None
    job_id = record["id"]

    # Close exactly as an orphaned-record reader does, while the owner's fetch is paused.
    record.update(state="closed", result={
        "outcome": "failed", "reason": "the save stopped when the app closed", "fix": "save the link again"},
        updated_at=link_acquisition._now(), grant=None)
    link_acquisition._write(vault, record)
    link_acquisition._drop_lease(vault, job_id)
    origin.hold.set()
    call.join(30)

    assert not call.is_alive()
    latest = link_acquisition._read(vault, job_id)
    assert latest["result"]["outcome"] == "failed"
    assert box["save"]["outcome"] == "failed"
    assert not _pages(vault)


def _stranded_open_record(
        upload_env, monkeypatch, tmp_path, origin, *, lease_age: float, path: str = "/article",
        save_asked: bool = False) -> str:
    """A real job's record flipped back to open with no thread and no owner process — the shape a death mid-fetch leaves."""
    origin.serve(path, ARTICLE)
    save = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url(path)})
    assert save["outcome"] == "saved"
    vault = upload_env[0]
    job_id = save["ref"].rsplit("/", 1)[-1]
    record = link_acquisition._read(vault, job_id)
    record["state"], record["save_asked"] = "open", save_asked
    record.pop("result", None)
    with link_acquisition._record_mutex(vault, job_id):
        link_acquisition._write(vault, record)
        lease = link_acquisition._lease_path(vault, job_id)
        lease.touch()
        moment = time.time() - lease_age
        os.utime(lease, (moment, moment))
    return save["ref"]


def test_a_record_whose_lease_is_stale_answers_failed_with_a_next_step(upload_env, origin, monkeypatch, tmp_path):
    """A stdio session that closed mid-download stopped rewriting the lease: the caller saves again."""
    ref = _stranded_open_record(
        upload_env, monkeypatch, tmp_path, origin, lease_age=link_acquisition.LEASE_STALE_SECONDS + 60)

    reply = _read(upload_env, monkeypatch, tmp_path, ref)

    assert (reply["outcome"], reply["reason"], reply["next_step"]) == (
        "failed", "the save stopped when the app closed", "save the link again")


def test_a_record_whose_owner_went_away_while_filing_is_not_called_not_saved(upload_env, origin, monkeypatch, tmp_path):
    """The page is stored here, so "Not saved" would be false; saving again finds it."""
    ref = _stranded_open_record(
        upload_env, monkeypatch, tmp_path, origin, lease_age=link_acquisition.LEASE_STALE_SECONDS + 60, save_asked=True)

    reply = _read(upload_env, monkeypatch, tmp_path, ref)
    again = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "unclassified" and reply["user_summary"].startswith("Not confirmed: ")
    assert again["outcome"] == "already_saved"


def test_an_orphaned_record_closes_failed_and_no_resume_brings_it_back(upload_env, origin, monkeypatch, tmp_path):
    """The failed answer is final: a ref the caller already saved again never answers saved later."""
    ref = _stranded_open_record(
        upload_env, monkeypatch, tmp_path, origin, lease_age=link_acquisition.LEASE_STALE_SECONDS + 60)
    first = _read(upload_env, monkeypatch, tmp_path, ref)
    assert first["outcome"] == "failed"

    vault = upload_env[0]
    origin.requests.clear()
    acquirer = link_acquisition._acquirer(vault)[0]
    try:
        acquirer.resume()  # a restart must not adopt a closed record
        again = _read(upload_env, monkeypatch, tmp_path, ref)
    finally:
        acquirer.stop(timeout=1)

    assert again["outcome"] == "failed"
    assert not [path for path, _agent in origin.requests if path == "/article"]  # no second fetch happened


def test_a_record_whose_lease_is_live_stays_still_working(upload_env, origin, monkeypatch, tmp_path):
    """A lease the owner still rewrites belongs to a running process: the caller waits, it never fails."""
    ref = _stranded_open_record(upload_env, monkeypatch, tmp_path, origin, lease_age=0)

    reply = _read(upload_env, monkeypatch, tmp_path, ref)

    assert reply["outcome"] == "still_working"


def test_resume_adopts_a_stale_lease_but_leaves_a_live_one(upload_env, origin, monkeypatch, tmp_path):
    """A restart runs the dead owner's open jobs again; a running process's jobs are its own."""
    vault = upload_env[0]
    stale_ref = _stranded_open_record(
        upload_env, monkeypatch, tmp_path, origin, lease_age=link_acquisition.LEASE_STALE_SECONDS + 60)
    live_ref = _stranded_open_record(upload_env, monkeypatch, tmp_path, origin, lease_age=0, path="/other")
    stale, live = stale_ref.rsplit("/", 1)[-1], live_ref.rsplit("/", 1)[-1]
    acquirer = link_acquisition._acquirer(vault)[0]
    # The page is saved already, so a real run can finish before this test looks: only the start is recorded.
    started = []
    monkeypatch.setattr(acquirer, "_run", started.append)
    try:
        acquirer.resume()

        assert started == [stale]
        assert stale in acquirer._open and live not in acquirer._open
    finally:
        acquirer.stop(timeout=1)


def test_the_heartbeat_adopts_a_lease_that_goes_stale_after_start(upload_env, origin, monkeypatch, tmp_path):
    """A restart inside the stale window does not strand the job until a caller reads it failed."""
    monkeypatch.setattr(link_acquisition, "LEASE_HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(link_acquisition, "LEASE_STALE_SECONDS", 0.2)
    ref = _stranded_open_record(upload_env, monkeypatch, tmp_path, origin, lease_age=0)
    origin.hold = threading.Event()  # the adopted fetch stays open long enough to observe it
    vault = upload_env[0]
    job_id = ref.rsplit("/", 1)[-1]
    first_owner = link_acquisition._read(vault, job_id)["owner"]
    acquirer = link_acquisition.start(vault)  # the serving runtime's acquirer
    assert link_acquisition._read(vault, job_id)["owner"] == first_owner

    # The claim writes the new owner's token; the adopted job may already have finished by the time we look.
    deadline = time.monotonic() + 5
    while link_acquisition._read(vault, job_id)["owner"] == first_owner and time.monotonic() < deadline:
        time.sleep(0.05)

    assert link_acquisition._read(vault, job_id)["owner"] != first_owner
    origin.hold.set()
    acquirer.stop(timeout=1)


def test_a_call_scoped_acquirer_never_adopts_another_jobs_stale_lease(upload_env, origin, monkeypatch, tmp_path):
    """A stdio or CLI call's acquirer runs only its own call's jobs, however stale another lease is."""
    monkeypatch.setattr(link_acquisition, "LEASE_HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(link_acquisition, "LEASE_STALE_SECONDS", 0.2)
    ref = _stranded_open_record(upload_env, monkeypatch, tmp_path, origin, lease_age=0)
    vault = upload_env[0]
    job_id = ref.rsplit("/", 1)[-1]
    acquirer = link_acquisition.acquirer_for(vault)
    try:
        time.sleep(0.6)  # several heartbeats after the lease went stale

        assert job_id not in acquirer._open
    finally:
        acquirer.stop(timeout=1)


def test_the_runtime_start_resumes_after_a_call_created_the_acquirer(upload_env, origin, monkeypatch, tmp_path):
    """A save that reaches the vault before the runtime starts must not leave a clean stop's unfinished job behind."""
    ref = _stranded_open_record(upload_env, monkeypatch, tmp_path, origin, lease_age=0)
    vault = upload_env[0]
    job_id = ref.rsplit("/", 1)[-1]
    link_acquisition._lease_path(vault, job_id).unlink()  # a clean stop drops the lease of a job it could not finish
    first_owner = link_acquisition._read(vault, job_id)["owner"]
    link_acquisition.acquirer_for(vault)  # a call arrives first
    acquirer = link_acquisition.start(vault)
    try:
        assert link_acquisition._read(vault, job_id)["owner"] != first_owner
    finally:
        acquirer.stop(timeout=1)


def test_a_second_adopter_of_one_stale_job_loses_the_claim(upload_env, origin, monkeypatch, tmp_path):
    """Two runtimes that both see the stale lease run the job once: the claim touches the lease under the mutex."""
    ref = _stranded_open_record(
        upload_env, monkeypatch, tmp_path, origin, lease_age=link_acquisition.LEASE_STALE_SECONDS + 60)
    vault = upload_env[0]
    job_id = ref.rsplit("/", 1)[-1]
    first = link_acquisition.Acquirer(vault)
    second = link_acquisition.Acquirer(vault)
    try:
        assert first._claim(job_id) is not None
        assert second._claim(job_id) is None
        assert job_id in first._open and job_id not in second._open
    finally:
        first.stop(timeout=1)
        second.stop(timeout=1)


def test_an_owner_that_wakes_after_another_adopted_the_job_writes_nothing(upload_env, origin, monkeypatch, tmp_path):
    ref = _stranded_open_record(
        upload_env, monkeypatch, tmp_path, origin, lease_age=link_acquisition.LEASE_STALE_SECONDS + 60)
    vault = upload_env[0]
    job_id = ref.rsplit("/", 1)[-1]
    paused_owner = link_acquisition._read(vault, job_id).get("owner")
    adopter = link_acquisition.Acquirer(vault)
    try:
        assert adopter._claim(job_id) is not None

        assert link_acquisition._write_while_open(vault, job_id, {"phase": "filing"}, owner=paused_owner) is None
        assert link_acquisition._write_while_open(
            vault, job_id, {"phase": "filing"}, owner=adopter.token(job_id)) is not None
    finally:
        adopter.stop(timeout=1)


def test_a_closed_record_keeps_no_mutex_file(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)
    save = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    assert save["outcome"] == "saved"
    store = link_acquisition._store(upload_env[0])

    assert not list(store.glob("*.write.lock"))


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


@_needs_trafilatura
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
    assert (done["outcome"], _source_page(done)) == ("already_saved", _source_page(first))
    assert len(origin.requests) == requests


def test_a_link_only_reply_says_plainly_only_the_link_was_kept_and_names_the_next_step(
        upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/members", PAID % b'{"isAccessibleForFree": false}')

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    assert reply["outcome"] == "saved_link_only"
    assert reply["user_summary"].startswith('Only the link to "Members post" was kept')
    assert "not stored" in reply["user_summary"]
    # The agent repeats the summary to the person as it is, so the agent's own step stays out of it.
    assert reply["next_step"].lower() not in reply["user_summary"].lower()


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
    assert (done["outcome"], _source_page(done)) == ("already_saved", _source_page(first))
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


# --- round 4: hop and final-host verdicts -----------------------------------------------------------------


def test_a_redirect_onto_a_host_the_setting_keeps_link_only_files_only_the_link(
        upload_env, origin, monkeypatch, tmp_path):
    """The row verdict applies to each hop's host: the link-only host is never asked for the page."""
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"hosts": {"127.0.0.1": "link-only"}}))
    origin.serve("/go", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/go")})

    assert reply["outcome"] == "saved_link_only"
    assert "/article" not in [path for path, _agent in origin.requests]


def test_a_redirect_onto_a_host_the_setting_turns_off_is_refused(
        upload_env, origin, monkeypatch, tmp_path):
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"hosts": {"127.0.0.1": "off"}}))
    origin.serve("/go", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/go")})

    assert reply["outcome"] == "refused"
    assert "/article" not in [path for path, _agent in origin.requests]


def test_the_longest_host_suffix_wins_the_override(upload_env, origin, monkeypatch, tmp_path):
    """A longer matching suffix is the more specific override, whatever order the setting lists them in."""
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"hosts": {"0.0.1": "off", "127.0.0.1": "link-only"}}))
    origin.serve("/go", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/go")})

    assert reply["outcome"] == "saved_link_only"


@pytest.mark.parametrize(("answers", "named"), [
    (["no row"], True),
    (["no row"] * 3, False),
    (["nothing"], True),
    (["reply lost"], True),
    (["no row", "refused", "refused"], False),
    (["no row", "failed row", "failed row"], False),
    (["unknown"], True),
])
def test_a_save_that_landed_is_never_reported_as_failed_when_its_reply_names_no_page(
        upload_env, origin, monkeypatch, tmp_path, answers, named):
    """The reply filter drops the row, or the whole reply, of a page that background work rewrites while it looks."""
    from evermatter import write_intake, writer_lease

    real, forms = write_intake.invoke_in_background, iter(answers)

    def answered(*args, **kwargs):
        reply = real(*args, **kwargs)
        form = next(forms, None)
        if form == "reply lost":
            raise writer_lease._PostCommitOutcomeUncertain()
        if form == "refused":
            raise sqlite3.OperationalError("database is locked")
        if form == "unknown":
            raise OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "the store has not answered", "Send it again.",
                          details={"committed": None})
        if form == "nothing":
            return None
        rows = [{"outcome": "failed"}] if form == "failed row" else []
        return reply if form is None else {**{k: v for k, v in reply.items() if k != "path"}, "files": rows}

    monkeypatch.setattr(write_intake, "invoke_in_background", answered)
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved" and ("source" in reply) is named
    assert len(_pages(upload_env[0])) == 1  # asking again for the reply saved nothing twice


def test_a_save_whose_outcome_stays_unknown_is_never_called_not_saved(upload_env, origin, monkeypatch, tmp_path):
    """A busy refusal of a repeat proves nothing about the first attempt, which can still commit."""
    from evermatter import write_intake

    answers = iter([None, False, False])

    def unanswered(*_args, **_kwargs):
        raise OpError("MUTATION_BUSY", "the store is busy", "Send it again.", details={"committed": next(answers)})

    monkeypatch.setattr(write_intake, "invoke_in_background", unanswered)
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "unclassified"
    assert reply["user_summary"].startswith("Not confirmed: ")
    assert "save the link again" in reply["next_step"]


def test_a_refused_queued_save_does_not_settle_an_earlier_call_without_an_answer(
        upload_env, origin, monkeypatch, tmp_path):
    from evermatter import write_intake

    answers = iter([OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "the store has not answered", "Send it again.",
                            details={"committed": None}), {"queued_write": {"ref": "wr-1", "status": "accepted"}}])

    def queued(*_args, **_kwargs):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(write_intake, "invoke_in_background", queued)
    monkeypatch.setattr(write_intake, "read", lambda *a, **kw: {"queued_write": {
        "ref": "wr-1", "state": "failed", "error": {"message": "the store refused it", "committed": False}}})
    origin.serve("/article", ARTICLE)
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    assert first["outcome"] == "still_working"

    reply = _read(upload_env, monkeypatch, tmp_path, first["ref"])

    assert reply["outcome"] == "unclassified" and reply["user_summary"].startswith("Not confirmed: ")


@pytest.mark.parametrize(("stored", "hold_lives", "outcome", "summary"), [
    (True, False, "already_saved", "Already saved: "),
    (False, True, "saved", "Saved "),
    (False, False, "unclassified", "Not confirmed: "),
])
def test_a_save_the_service_stopped_in_is_settled_at_the_next_start(
        upload_env, origin, monkeypatch, tmp_path, stored, hold_lives, outcome, summary):
    """The site fails at the next start: that says nothing about the save that the earlier run sent."""
    from evermatter import write_intake

    vault, real = upload_env[0], write_intake.invoke_in_background
    saving_acquirer = link_acquisition.acquirer_for(vault)
    response_lost = threading.Event()

    def stopped(*args, **kwargs):
        if stored:
            real(*args, **kwargs)
        # Looking up a stopped acquirer creates another one and leaves this job's thread behind.
        saving_acquirer._stop.set()
        response_lost.set()
        raise OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "the store has not answered", "Send it again.",
                      details={"committed": None})

    monkeypatch.setattr(write_intake, "invoke_in_background", stopped)
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.5)
    origin.serve("/article", ARTICLE)
    ref = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})["ref"]
    assert response_lost.wait(30)
    link_acquisition.stop_all(timeout=30)
    job_id = ref.rsplit("/", 1)[-1]
    record = link_acquisition._read(vault, job_id)
    assert record["state"] == "open"

    monkeypatch.setattr(write_intake, "invoke_in_background", real)
    origin.serve("/article", b"", status=503)
    if not hold_lives:
        record["handle"]["expires_at"] = link_acquisition._now()
        link_acquisition._write(vault, record)
    acquirer = link_acquisition.start(vault)
    deadline = time.monotonic() + 30
    while link_acquisition._read(vault, job_id)["state"] == "open" and time.monotonic() < deadline:
        time.sleep(0.05)
    acquirer.stop(timeout=5)

    reply = _read(upload_env, monkeypatch, tmp_path, ref)
    assert reply["outcome"] == outcome
    assert reply["user_summary"].startswith(summary)
    assert len(_pages(vault)) == (0 if outcome == "unclassified" else 1)


def test_a_redirect_target_with_a_fragment_is_fetched_without_the_fragment(
        upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/go", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article#section-2"})
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/go")})

    assert reply["outcome"] == "saved"
    assert "/article#section-2" not in [path for path, _agent in origin.requests]
    assert "/article" in [path for path, _agent in origin.requests]


def test_an_https_to_http_redirect_is_refused_with_a_named_reason(
        upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/go", status=302, headers={"Location": f"http://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/go")})

    assert reply["outcome"] == "refused"
    assert reply["reason"] == "the link redirects to a plain http address"
    assert reply["next_step"] == "give the item's https address"
    assert "/article" not in [path for path, _agent in origin.requests]


# --- round 4: robots.txt (RFC 9309) -----------------------------------------------------------------------


def test_a_robots_rule_with_a_wildcard_and_an_anchor_refuses_the_page(
        upload_env, origin, monkeypatch, tmp_path):
    """`*.pdf$` is a wildcard plus an end anchor: protego honours both where robotparser on 3.11/3.12 misses them."""
    origin.serve("/robots.txt", b"User-agent: Evermatter\nDisallow: /*.pdf$\n", content_type="text/plain")
    origin.serve("/files/paper.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n", content_type="application/pdf")

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "A paper", "url": origin.url("/files/paper.pdf")})

    assert (reply["outcome"], reply["reason"]) == ("refused", "the site asks not to be fetched")
    assert "/files/paper.pdf" not in [path for path, _agent in origin.requests]


def test_an_allow_listed_before_a_disallow_still_refuses_the_longer_match(
        upload_env, origin, monkeypatch, tmp_path):
    """RFC 9309 picks the most specific rule, not the first: `/private/` beats `/` wherever each line sits."""
    origin.serve("/robots.txt", b"User-agent: Evermatter\nAllow: /\nDisallow: /private/\n", content_type="text/plain")
    origin.serve("/private/post", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/private/post")})

    assert (reply["outcome"], reply["reason"]) == ("refused", "the site asks not to be fetched")
    assert "/private/post" not in [path for path, _agent in origin.requests]


def test_a_robots_txt_over_the_size_bound_is_cut_and_parsed(
        upload_env, origin, monkeypatch, tmp_path):
    """A robots.txt past the read bound is truncated and parsed, as crawlers do — it is not a failure."""
    from evermatter import acquisition_policy

    body = (b"User-agent: Evermatter\nDisallow: /private/\n" + b"#" * acquisition_policy.POLICY_FILE_BYTES)
    origin.serve("/robots.txt", body, content_type="text/plain")
    origin.serve("/private/post", ARTICLE)
    origin.serve("/article", ARTICLE)

    refused = _save(upload_env, monkeypatch, tmp_path, {"title": "Private", "url": origin.url("/private/post")})
    saved = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert refused["outcome"] == "refused"
    assert saved["outcome"] == "saved"


# --- round 4: the fetched page ----------------------------------------------------------------------------


@_needs_trafilatura
def test_a_page_in_a_legacy_encoding_extracts_real_text(upload_env, origin, monkeypatch, tmp_path):
    """trafilatura reads the charset from the raw bytes; a UTF-8 decode first would garble the text."""
    body = ARTICLE.replace(b"the tides turn twice", "un caf\u00e9".encode("cp1252")).replace(
        b'<meta charset="utf-8">', b'<meta charset="windows-1252">')
    origin.serve("/article", body, content_type="text/html; charset=windows-1252")

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved" and reply["text"] == "ready"


@_needs_trafilatura
def test_main_text_reads_a_legacy_encoding_from_the_raw_bytes():
    """The bytes go to trafilatura, which reads the charset itself; a UTF-8 decode first would garble cp1252."""
    from evermatter import acquisition_policy

    body = (b'<html><head><meta charset="windows-1252"></head><body><article>'
            + "un caf\u00e9 au lait ".encode("cp1252") * 30 + b"</article></body></html>")
    assert "un caf\u00e9" in acquisition_policy.main_text(body)


def test_a_page_over_the_extraction_budget_files_the_original_without_extracting(
        upload_env, origin, monkeypatch, tmp_path):
    """Extraction runs in the serving process: a page over the budget is filed without the read, and
    `text` follows the deployment's stages as for any unextracted original."""
    from evermatter import acquisition_policy, media_engines, media_types

    body = ARTICLE.replace(b"</article>", b"x" * acquisition_policy.MAX_EXTRACT_HTML_BYTES + b"</article>")
    origin.serve("/article", body)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    engine = media_engines.engine_for(media_types.media_type_for("notes-on-tides.html"))
    expected = "pending" if engine is not None and engine in media_engines.enabled_engines() else "none"
    assert reply["outcome"] == "saved" and reply["text"] == expected
    assert reply["diagnostics"]["main_text"] == "the page is over the extraction budget"


@_needs_trafilatura
@pytest.mark.parametrize("body", [gzip.compress(ARTICLE), zlib.compress(ARTICLE)], ids=["gzip", "zlib"])
def test_main_text_reads_a_page_as_it_is_and_unpacks_nothing(body):
    assert "neap tide" not in (policy.main_text(body) or "")


def test_a_page_whose_body_is_not_text_is_kept_as_its_original_without_text(upload_env, origin, monkeypatch, tmp_path):
    body = gzip.compress(ARTICLE)
    origin.serve("/article", body)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["text"]) == ("saved", "none")
    (page,) = _pages(upload_env[0])
    assert page.with_suffix("").read_bytes() == body
    assert "neap tide" not in page.read_text(encoding="utf-8")


def _restart_inside(step: str, upload_env, origin, monkeypatch, tmp_path, *, expire_hold: bool = False, module=policy, **served) -> tuple[dict, list, int]:
    """Save `/article`, end the job's thread inside `<module>.<step>` as a process that ends there would, and start again.

    Returns the final reply, one entry for each call of the step, and how often the page was fetched after the start.
    """
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.3)
    origin.serve("/article", served.pop("body", ARTICLE), **served)
    calls: list[int] = []
    inside = threading.Event()

    def ends_the_process(*_args, **_kwargs):
        calls.append(1)
        inside.set()
        raise SystemExit  # no handler of the job runs its outcome, so the record stays as the step left it

    monkeypatch.setattr(module, step, ends_the_process)
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    assert inside.wait(20)
    link_acquisition.stop_all()
    vault = upload_env[0]
    if expire_hold:
        record = link_acquisition._read(vault, first["ref"].rsplit("/", 1)[-1])
        record["handle"]["expires_at"] = "2000-01-01T00:00:00Z"
        link_acquisition._write(vault, record)
    fetched = sum(path == "/article" for path, _agent in origin.requests)
    link_acquisition.start(vault)
    done = _poll(upload_env, monkeypatch, tmp_path, first["ref"])
    return done, calls, sum(path == "/article" for path, _agent in origin.requests) - fetched


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("expire_hold", [False, True], ids=["held", "hold-expired"])
def test_a_restart_during_the_text_step_files_the_original_without_text(
        upload_env, origin, monkeypatch, tmp_path, expire_hold):
    done, calls, fetches = _restart_inside(
        "main_text", upload_env, origin, monkeypatch, tmp_path, expire_hold=expire_hold)

    assert done["outcome"] == "saved" and done["text"] != "ready"
    assert (len(calls), fetches) == (1, int(expire_hold))
    (page,) = _pages(upload_env[0])
    assert page.with_suffix("").read_bytes() == ARTICLE


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_restart_while_the_page_markers_are_read_keeps_only_the_link(upload_env, origin, monkeypatch, tmp_path):
    """Nothing says whether the page is paid or reserved, so its original is not stored."""
    done, calls, fetches = _restart_inside("read_markup", upload_env, origin, monkeypatch, tmp_path)

    assert (done["outcome"], len(calls), fetches) == ("saved_link_only", 1, 0)
    assert not _pages(upload_env[0])


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_restart_while_a_feed_is_read_ends_the_job(upload_env, origin, monkeypatch, tmp_path):
    done, calls, fetches = _restart_inside(
        "feed_episodes", upload_env, origin, monkeypatch, tmp_path, body=b"<rss/>", content_type="application/rss+xml")

    assert (done["outcome"], len(calls), fetches) == ("failed", 1, 0)


def _raises(_data):
    raise RecursionError("an invented fault")


def test_a_main_text_step_that_fails_files_the_original_without_text(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)
    monkeypatch.setattr(policy, "main_text", _raises)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved" and reply["text"] != "ready"
    assert reply["diagnostics"]["main_text"] == "the page's main text could not be read"
    (page,) = _pages(upload_env[0])
    assert page.with_suffix("").read_bytes() == ARTICLE


def test_page_markers_that_cannot_be_read_keep_only_the_link(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)
    monkeypatch.setattr(policy, "read_markup", _raises)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "saved_link_only" and not _pages(upload_env[0])


def test_a_feed_that_cannot_be_read_names_the_next_step(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", b"<rss/>", content_type="application/rss+xml")
    monkeypatch.setattr(policy, "feed_episodes", _raises)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "failed" and "one episode" in reply["next_step"]


# --- the pictures of a page -------------------------------------------------------------------------------


CHART_PAGE = ARTICLE.replace(b"</article>", (
    b'<figure><img src="/media/chart.png" alt="A line"><figcaption>High water by month</figcaption></figure>'
    b'<img src="/media/map.svg" alt="Map of the coast"></article>'))


def _extracted(page: Path) -> str:
    return preserve.extracted_text(page.read_text(encoding="utf-8")).strip()


@_needs_trafilatura
def test_a_saved_page_names_its_pictures_and_fetches_none_of_them(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", CHART_PAGE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["text"]) == ("saved", "ready")
    assert reply["user_summary"].endswith("The saved text names 2 pictures of the page, which are not kept.")
    (page,) = _pages(upload_env[0])
    text = _extracted(page)
    assert text.startswith("2 pictures of this page are named at the end of this text.\n")
    assert text.endswith(
        f"Pictures on this page\n\n- High water by month — `{origin.url('/media/chart.png')}`\n"
        f"- Map of the coast — `{origin.url('/media/map.svg')}`")
    assert "neap tide" in text and page.with_suffix("").read_bytes() == CHART_PAGE
    assert not [path for path, _agent in origin.requests if path.startswith("/media/")]


@_needs_trafilatura
def test_a_relative_picture_is_read_against_the_address_that_served_the_page(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/go", status=302, headers={"Location": "/2026/article"})
    origin.serve("/2026/article", ARTICLE.replace(b"</article>", b'<img src="chart.png"></article>'))

    _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/go")})

    (page,) = _pages(upload_env[0])
    assert _extracted(page).endswith(f"- `{origin.url('/2026/chart.png')}`")


@_needs_trafilatura
def test_a_page_without_pictures_gets_no_section_and_its_reply_says_nothing_of_pictures(
        upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    (page,) = _pages(upload_env[0])
    assert reply["text"] == "ready" and "picture" not in reply["user_summary"] + _extracted(page).lower()


@_needs_trafilatura
def test_a_repeat_save_of_a_page_with_pictures_reads_nothing_and_says_nothing_of_pictures(
        upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", CHART_PAGE)
    _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    requests = len(origin.requests)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "already_saved" and len(origin.requests) == requests
    assert "picture" not in reply["user_summary"]


@_needs_trafilatura
def test_a_page_without_main_text_names_its_picture_after_the_note_of_the_person(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/comic", b'<html><body><img src="/media/comic.png" alt="A gull steals lunch"></body></html>')
    monkeypatch.setattr(policy, "main_text", lambda _html: None)

    reply = _save(upload_env, monkeypatch, tmp_path, {
        "title": "Gull comic", "url": origin.url("/comic"), "why": "For the harbour talk"})

    assert (reply["outcome"], reply["reason"]) == ("saved_link_only", "the page has no main text to keep")
    assert reply["user_summary"].endswith("The saved text names 1 picture of the page, which is not kept.")
    (page,) = _holding(upload_env[0], origin.url("/comic"))
    assert ("For the harbour talk\n\n1 picture of this page is named at the end of this text.\n\nPictures on this page\n\n"
            f"- A gull steals lunch — `{origin.url('/media/comic.png')}`") in page.read_text(encoding="utf-8")


def test_a_page_too_large_to_read_says_nothing_of_pictures(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", CHART_PAGE.replace(b"</article>", b"x" * policy.MAX_EXTRACT_HTML_BYTES + b"</article>"))

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    (page,) = _pages(upload_env[0])
    assert reply["outcome"] == "saved" and "picture" not in reply["user_summary"]
    assert page_pictures.HEADING not in page.read_text(encoding="utf-8")


def test_a_paid_page_names_no_pictures(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/members", (PAID % b'{"isAccessibleForFree": false}').replace(
        b"</article>", b'<img src="/media/chart.png" alt="Chart"></article>'))

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Members post", "url": origin.url("/members")})

    (page,) = _holding(upload_env[0], origin.url("/members"))
    assert reply["outcome"] == "saved_link_only" and "picture" not in reply["user_summary"]
    assert "/media/chart.png" not in page.read_text(encoding="utf-8")


@_needs_trafilatura
def test_a_page_whose_pictures_cannot_be_read_is_saved_with_its_text(upload_env, origin, monkeypatch, tmp_path):
    def fails(*_args, **_kwargs):
        raise RecursionError("an invented fault")

    monkeypatch.setattr(page_pictures, "read", fails)
    origin.serve("/article", CHART_PAGE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    (page,) = _pages(upload_env[0])
    assert (reply["outcome"], reply["text"]) == ("saved", "ready") and "picture" not in reply["user_summary"]
    assert "neap tide" in _extracted(page) and page_pictures.HEADING not in _extracted(page)


@_needs_trafilatura
@pytest.mark.parametrize("body", [
    ARTICLE.replace(b"</article>", b"<figure><img src='/media/chart.png' alt='Chart'<figcaption>open <b>"),
    ARTICLE + b"</div></figure></picture><img src=>",
], ids=["cut-in-a-figure", "ends-without-starts"])
def test_a_page_with_broken_html_is_saved_with_its_text(upload_env, origin, monkeypatch, tmp_path, body):
    origin.serve("/article", body)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    (page,) = _pages(upload_env[0])
    assert (reply["outcome"], reply["text"]) == ("saved", "ready") and "neap tide" in _extracted(page)


@_needs_trafilatura
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("expire_hold", [False, True], ids=["held", "hold-expired"])
def test_a_restart_while_the_pictures_are_read_files_the_text_without_them(
        upload_env, origin, monkeypatch, tmp_path, expire_hold):
    done, calls, fetches = _restart_inside(
        "read", upload_env, origin, monkeypatch, tmp_path, module=page_pictures, expire_hold=expire_hold, body=CHART_PAGE)

    assert (done["outcome"], done["text"], len(calls), fetches) == ("saved", "ready", 1, int(expire_hold))
    (page,) = _pages(upload_env[0])
    assert "neap tide" in _extracted(page) and page_pictures.HEADING not in _extracted(page)


@_needs_trafilatura
def test_the_first_part_of_a_long_page_leads_to_the_section_in_its_last_part(upload_env, origin, monkeypatch, tmp_path):
    from evermatter import commands
    from evermatter.governance import principal

    paragraphs = "".join(f"<p>On day {day} the sea stood {day % 7} feet over the quay at noon.</p>" for day in range(1000))
    origin.serve("/article", CHART_PAGE.replace(b"<figure>", paragraphs.encode() + b"<figure>"))

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["text"] == "ready"
    (page,) = _pages(upload_env[0])
    path = page.relative_to(upload_env[0]).as_posix()
    parts, offset = [], 0
    with principal.request_scope(upload_env[1]):
        while offset is not None:
            read = commands.op_read_memory(upload_env[0], path=path, offset=offset)
            parts.append(read["body"])
            offset = read["window"]["next_offset"]
    assert len(parts) > 1 and "2 pictures of this page are named at the end of this text." in parts[0]
    assert page_pictures.HEADING not in parts[0]
    assert origin.url("/media/chart.png") in parts[-1]


@_needs_trafilatura
def test_the_words_of_a_very_long_page_are_saved_where_no_engine_reads_the_file_later(
        upload_env, origin, monkeypatch, tmp_path):
    """Defect: a Cloud account kept only the file of a page of a hundred thousand characters, and a search found no word."""
    from evermatter import extraction_parts

    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "")
    days = "".join(f"<p>On day {day} the sea stood {day % 7} feet over the quay at noon.</p>" for day in range(4000))
    origin.serve("/article", ARTICLE.replace(b"</article>", days.encode() + b"</article>"))

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["text"]) == ("saved", "ready")
    (page,) = _pages(upload_env[0])
    text = extraction_parts.whole_text(upload_env[0], page, page.read_text(encoding="utf-8"))
    assert len(text) > 150_000 and all(f"On day {day} the sea" in text for day in (0, 2_000, 3_999))


@_needs_trafilatura
def test_a_page_that_is_too_long_to_store_says_so_in_the_line_for_the_person(upload_env, origin, monkeypatch, tmp_path):
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "")
    monkeypatch.setattr(policy, "MAX_SUPPLIED_TEXT_BYTES", 20)
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert (reply["outcome"], reply["text"]) == ("saved", "none")
    assert "longer than one stored page holds, so it cannot be searched" in reply["user_summary"]


# --- a link to a picture ----------------------------------------------------------------------------------


JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(64)
PNG = b"\x89PNG\r\n\x1a\n" + bytes(64)
WEBP = b"RIFF\x40\x00\x00\x00WEBPVP8 " + bytes(64)


@pytest.mark.parametrize(("declared", "body", "kept", "ending"), [
    ("image/jpeg", JPEG, "image/jpeg", "jpg"),
    ("image/jpg", JPEG, "image/jpeg", "jpg"),
    ("image/png", PNG, "image/png", "png"),
    ("image/gif", b"GIF89a" + bytes(64), "image/gif", "gif"),
    ("image/webp", WEBP, "image/webp", "webp"),
    ("image/png", JPEG, "image/jpeg", "jpg"),
    ("image/jpeg; charset=binary", WEBP, "image/webp", "webp"),
])
def test_a_picture_is_kept_unchanged_as_the_type_that_its_bytes_show(
        upload_env, origin, monkeypatch, tmp_path, declared, body, kept, ending):
    origin.serve("/media/chart", body, content_type=declared)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "High water by month", "url": origin.url("/media/chart")})

    assert reply["outcome"] == "saved"
    (page,) = _pages(upload_env[0], f".{ending}.md")
    text = page.read_text(encoding="utf-8")
    assert page.with_suffix("").read_bytes() == body
    assert f"original_content_type: {kept}" in text and "link_provider: image-file" in text


@pytest.mark.parametrize(("declared", "body"), [
    ("image/webp", b"RIFF\x40\x00\x00\x00WAVEfmt " + bytes(64)),
    ("image/png", b"<html><body>Sign in to see this chart</body></html>"),
    ("image/png", b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
    ("image/png", b""),
], ids=["sound", "html", "svg", "empty"])
def test_a_file_that_is_none_of_the_four_types_is_not_kept(upload_env, origin, monkeypatch, tmp_path, declared, body):
    origin.serve("/media/chart.png", body, content_type=declared)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Chart", "url": origin.url("/media/chart.png")})

    assert (reply["outcome"], reply["reason"]) == ("failed", "the file is not what the site says it is")
    assert not _holding(upload_env[0], origin.url("/media/chart.png"))


def test_an_svg_address_keeps_only_the_link_and_says_which_pictures_are_kept(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/media/map.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", content_type="image/svg+xml")

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Map", "url": origin.url("/media/map.svg")})

    assert reply["outcome"] == "saved_link_only" and "JPEG, PNG, GIF and WebP pictures" in reply["reason"]
    assert not _pages(upload_env[0], ".svg.md")


def test_a_picture_over_its_cap_is_refused_naming_the_cap(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/media/chart.png", PNG, content_type="image/png", declared_length=25 * 1024 * 1024 + 1)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Chart", "url": origin.url("/media/chart.png")})

    assert reply["outcome"] == "refused" and "25 MiB" in reply["reason"]


def test_a_picture_on_a_host_that_the_owner_turned_off_is_not_fetched(upload_env, origin, monkeypatch, tmp_path):
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"hosts": {"127.0.0.1": "off"}}))
    origin.serve("/media/chart.png", PNG, content_type="image/png")

    reply = _save(upload_env, monkeypatch, tmp_path, {
        "title": "Chart", "url": f"https://127.0.0.1:{origin.port}/media/chart.png"})

    assert reply["outcome"] == "refused" and "turned this kind of link off" in reply["reason"]
    assert origin.requests == []


# --- round 4: the call's own checks -----------------------------------------------------------------------


def test_a_blank_title_is_refused_before_the_fetch(upload_env, origin, monkeypatch, tmp_path):
    """A `content` save's own refusal, before the job starts: no fetch happens."""
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "   ", "url": origin.url("/article")})

    assert "`title` is required" in reply["error"]["message"]
    assert origin.requests == []


def test_a_bad_sensitivity_label_is_refused_before_the_fetch(
        upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {
        "title": "Notes on tides", "url": origin.url("/article"), "sensitivity": ["not-a-class"]})

    assert "SENSITIVITY" in reply["error"]["code"]
    assert origin.requests == []


def test_a_project_key_that_no_save_takes_is_refused_before_the_fetch(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {
        "title": "Notes on tides", "url": origin.url("/article"), "projects": ["Harbor Light"]})

    assert "Use 'harbor-light'" in reply["error"]["message"]
    assert origin.requests == []


def test_document_form_is_refused_before_the_fetch(
        upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)

    form = _save(upload_env, monkeypatch, tmp_path, {
        "title": "Notes on tides", "url": origin.url("/article"), "document_form": "section"})

    assert "document_form" in form["error"]["message"]
    assert origin.requests == []


def test_detail_is_refused_before_the_fetch(upload_env, origin, monkeypatch, tmp_path):
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {
        "title": "Notes on tides", "url": origin.url("/article"), "detail": "full"})

    assert "detail" in reply["error"]["message"]
    assert origin.requests == []


def test_fetch_link_with_content_or_files_is_refused(upload_env):
    """A REST or CLI caller that sets fetch_link with content or files gets a refusal, not a silent drop."""
    from evermatter import commands, schema

    vault = upload_env[0]
    source_schema = schema.load_source_schema(vault)
    with pytest.raises(Exception) as content:
        commands.op_capture_source(
            vault, source_schema, title="T", content="text",
            url="https://a.example/x", fetch_link=True)
    with pytest.raises(Exception) as files:
        commands.op_capture_source(
            vault, source_schema, title="T",
            files=[{"file_id": "f", "download_url": "https://a.example/f"}],
            url="https://a.example/x", fetch_link=True)

    assert "INVALID_FETCH_LINK" in str(content.value) and "INVALID_FETCH_LINK" in str(files.value)


@pytest.mark.parametrize(("arguments", "code"), [
    ({"comments": "5000"}, "INVALID_COMMENTS"),
    ({"comments": ""}, "INVALID_COMMENTS"),
    ({"comments": "all", "content": "text"}, "INVALID_FETCH_LINK"),
    ({"comments": "all", "files": [{"file_id": "f", "download_url": "https://a.example/f"}]}, "INVALID_FETCH_LINK"),
])
def test_the_grouped_command_takes_all_comments_with_a_link_alone(upload_env, arguments, code):
    from evermatter import commands, schema

    vault = upload_env[0]

    with pytest.raises(ValueError, match=code):
        commands.op_capture_source(
            vault, schema.load_source_schema(vault), title="T", url="https://a.example/x", **arguments)


def test_the_grouped_command_passes_all_comments_to_the_fetch_outside_the_writer(upload_env, monkeypatch):
    """A grouped or REST call needs no `fetch_link`, and a call that waits for comments must not hold the vault's writer."""
    from types import SimpleNamespace

    from evermatter import commands, schema

    vault, asked = upload_env[0], []
    monkeypatch.setattr(link_acquisition, "acquire", lambda _vault, **given: asked.append(given) or {"outcome": "saved"})

    commands.op_capture_source(
        vault, schema.load_source_schema(vault), title="T", url="https://a.example/x", comments="all")

    assert asked[0]["comments"] == "all" and asked[0]["url"] == "https://a.example/x"
    command = SimpleNamespace(name="capture_source")
    assert commands.invocation_writes_outside_writer(command, {"url": "https://a.example/x", "comments": "all"})


def test_a_malformed_setting_answers_failed_with_the_error_in_diagnostics(
        upload_env, origin, monkeypatch, tmp_path):
    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", "{not json")
    origin.serve("/article", ARTICLE)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})

    assert reply["outcome"] == "failed"
    assert "EVERMATTER_LINK_ACQUISITION" in reply["diagnostics"]["setting"]


def test_a_link_only_source_that_moved_before_filing_is_not_returned(
        upload_env, origin, monkeypatch, tmp_path):
    """`existing_link_only` is re-asked at filing time: a Source gone by then is not returned."""
    from evermatter import sources_by_url

    monkeypatch.setenv("EVERMATTER_LINK_ACQUISITION", json.dumps({"hosts": {"127.0.0.1": "link-only"}}))
    origin.serve("/go", status=302, headers={"Location": f"https://127.0.0.1:{origin.port}/article"})
    origin.serve("/article", ARTICLE)
    calls = {"n": 0}

    def stale_then_empty(vault, url, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"state": "ready", "sources": [
                {"ref": "stale", "path": "Sources/gone.md", "holds_content": False}]}
        return {"state": "ready", "sources": []}

    monkeypatch.setattr(sources_by_url, "lookup", stale_then_empty)

    reply = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/go")})

    assert reply["outcome"] == "saved_link_only"
    assert "gone.md" not in json.dumps(reply.get("source") or {})
    assert "stale" not in json.dumps(reply.get("source") or {})


def test_read_page_follows_a_queued_write_to_its_final_state(
        upload_env, origin, monkeypatch, tmp_path):
    """A job closed behind a queued write answers the write's settled outcome, not `still_working` forever."""
    from evermatter import link_acquisition as module
    from evermatter import write_intake

    vault = upload_env[0]
    monkeypatch.setattr(module, "WAIT_SECONDS", 0.5)
    origin.hold = threading.Event()
    origin.serve("/article", ARTICLE)

    # A real job still mid-fetch gives the record the caller's real scopes.
    first = _save(upload_env, monkeypatch, tmp_path, {"title": "Notes on tides", "url": origin.url("/article")})
    assert first["outcome"] == "still_working"
    # Stopping sets the job's abort flag; the held answer keeps it blocked on the socket so it
    # cannot race a result over the record we write next. The hold releases after the read.
    link_acquisition.stop_all(timeout=2)

    job_id = first["ref"].rsplit("/", 1)[-1]
    record = module._read(vault, job_id)
    record.update(
        state=module._CLOSED,
        result={"outcome": "still_working",
                "queued_write": {"ref": "wr-1", "status": "queued"},
                "pending": {"outcome": "saved", "text": "ready"}})
    module._write(vault, record)
    views = {
        "applied": {"ref": "wr-1", "state": "applied",
                    "outcome": {"files": [{"page": "Sources/notes-on-tides.md", "ref": "s-1"}]}},
        "failed": {"ref": "wr-1", "state": "failed", "error": {"message": "the store refused it"}},
        "unproved": {"ref": "wr-1", "state": "failed", "committed": None, "error": {"message": "no proof"}},
        "kept": {"ref": "wr-1", "state": "kept", "error": {"message": "its input is kept"}},
        "redeeming": {"ref": "wr-1", "state": "redeeming"},
        "queued": {"ref": "wr-1", "state": "queued"},
    }
    monkeypatch.setattr(write_intake, "read", lambda *a, **kw: {"queued_write": views["applied"]})
    try:
        reply = _read(upload_env, monkeypatch, tmp_path, first["ref"])
    finally:
        origin.hold.set()

    assert reply["outcome"] == "saved"

    # Every terminal write state settles the job's reply; every open one leaves it working.
    for state, expected in (("failed", "failed"), ("unproved", "unclassified"), ("kept", "failed"),
                            ("redeeming", "still_working"), ("queued", "still_working")):
        monkeypatch.setattr(write_intake, "read",
                            lambda *a, _view=views[state], **kw: {"queued_write": _view})
        follow = _read(upload_env, monkeypatch, tmp_path, first["ref"])
        assert follow["outcome"] == expected, state
    # The queued write's own ref never names the fetch's outcome, so this reply sends the agent to the same ref.
    assert follow["next_step"] == first["next_step"]
    assert reply["source"]["path"] == "Sources/notes-on-tides.md"

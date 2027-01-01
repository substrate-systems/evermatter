"""Whether a saved page's bytes are text, and the text that they hold."""

from __future__ import annotations

import gzip
import importlib.util
import zlib

import pytest

from evermatter import extract, page_text

PAGE = "<html><head><meta charset='{}'></head><body><p>Café 潮 tide</p></body></html>"


@pytest.mark.parametrize(("body", "expected"), [
    (PAGE.encode(), True),
    (b"", True),
    ("é".encode() * page_text.HEAD_BYTES, True),  # the last character of the first bytes is cut in two
    (PAGE.encode("utf-16"), True),
    (PAGE.replace("潮", "").encode("cp1252"), True),
    (PAGE.replace("é", "e").encode("shift_jis"), True),
    (PAGE.replace("é", "e").encode("iso2022_jp"), True),
    (gzip.compress(PAGE.encode() * 9, mtime=0), False),
    (zlib.compress(PAGE.encode() * 9), False),
])
def test_a_body_is_text_or_not(body, expected):
    assert page_text.is_text(body) is expected


@pytest.mark.skipif(importlib.util.find_spec("trafilatura") is None, reason="needs trafilatura")
@pytest.mark.parametrize(("encoding", "word"), [("utf-8", "Café 潮"), ("cp1252", "Café"), ("shift_jis", "潮")])
def test_a_page_is_decoded_in_its_own_encoding(encoding, word):
    page = f"<html><head><meta charset='{encoding}'></head><body><p>{word} tide</p></body></html>"

    assert page_text.decode(page.encode(encoding)) == page


def test_the_background_reader_finds_no_text_in_a_page_that_is_not_text(tmp_path):
    path = tmp_path / "page.html"
    path.write_bytes(gzip.compress(PAGE.encode(), mtime=0))

    assert extract._extract_document(path, "html").text == ""

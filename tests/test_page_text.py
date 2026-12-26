"""Whether a saved page's bytes are text, and the text that they hold."""

from __future__ import annotations

import gzip
import importlib.util
import io
import zipfile
import zlib

import pytest

from evermatter import extract, page_text

PAGE = "<html><head><meta charset='{}'></head><body><p>Café 潮 tide</p></body></html>"


def _stored_zip() -> bytes:
    """An archive whose first bytes are valid UTF-8: one stored text member, with a date and checksum that fit it."""
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr(zipfile.ZipInfo("empty.txt", (1980, 1, 1, 0, 0, 0)), b"")
    data = held.getvalue().replace(b"\x80\x01", b"\x20\x01")
    data[:page_text.HEAD_BYTES].decode("utf-8")
    return data


@pytest.mark.parametrize(("body", "expected"), [
    (PAGE.encode(), True),
    (PAGE.replace(" tide", "\x0btide").encode(), True),
    (_stored_zip(), False),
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

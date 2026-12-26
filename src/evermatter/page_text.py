"""Reading a saved web page as text: whether its bytes are text, and the text in the encoding they show."""

from __future__ import annotations

import codecs

#: The WHATWG MIME Sniffing standard decides text or binary from this many first bytes, its "resource header".
HEAD_BYTES = 1445
_MARKS = (codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE, codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)
#: The standard's "binary data bytes": control characters that no text encoding of a page uses.
_BINARY = frozenset([*range(0x00, 0x09), 0x0B, *range(0x0E, 0x1B), *range(0x1C, 0x20)])


def is_text(data: bytes) -> bool:
    """Whether the first bytes of `data` are text: a byte-order mark, UTF-8 without a zero byte, or no binary data byte.

    A body in a compressed format is not text, and its first bytes say so in every such format, also one that has
    no signature of its own. The bytes of an archive can be valid UTF-8, but its header holds zero bytes. A page in
    UTF-8 keeps its text when another control character strayed into it.
    """
    head = data[:HEAD_BYTES]
    if head.startswith(_MARKS):
        return True
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head)  # a character that the cut splits is no error
    except UnicodeDecodeError:
        return _BINARY.isdisjoint(head)
    return 0 not in head


def decode(html: bytes) -> str:
    """The page's text in the encoding that trafilatura detects, as its own reader would decode it.

    The detection reads the raw bytes: a UTF-8 decode first would garble a Shift_JIS or cp1252 page.
    """
    from trafilatura.utils import detect_encoding

    for encoding in detect_encoding(html):
        try:
            return html.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return html.decode("utf-8", errors="replace")

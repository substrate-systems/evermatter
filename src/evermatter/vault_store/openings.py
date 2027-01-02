"""The opening of a page: the one passage that a large backlog makes searchable by meaning before its full pass.

OpenSpec find-imported-pages-by-their-opening. An import can leave thousands of pages to encode, and the encoding takes
hours. A chat usually says in its first words what it is about, so the drain (`vectors.py`) encodes the title and those
words of each page first. This module cuts that passage. `EmbeddingIndex.write_openings` stores it, and `vectors.py`
decides when.
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import TYPE_CHECKING

from .. import embeddings, mail_text, media_types, preserve, source_formats
from ..markdown_regions import heading_line
from ..source_coverage import CAPTURE_HEADING, fenced_capture

if TYPE_CHECKING:
    from ..find_types import ParsedPage

#: How many tokens of a page's own text its opening holds.
OPENING_TOKENS = 64
#: The phrases of a source format that name the lines before a note's text (`export_notes`).
_NOTE_FIELDS = ("created", "updated", "tags", "source")


def opening_of(page: ParsedPage) -> tuple[str, bool]:
    """The opening passage of `page`, and whether it holds all of the page's own text; empty for a page without any.

    From its first word on, the passage is the page's text, character for character: a search finds its excerpt in
    the page by comparing them. A blank line follows the title, as in every passage (`embeddings.chunk_text`).
    """
    text = _from_first_words(_own_text(page))
    opening = embeddings.first_tokens(text, OPENING_TOKENS) if text else ""
    title = (page.title or "").strip()
    return f"{title}\n\n{opening}" if title and opening else opening, opening == text


def _own_text(page: ParsedPage) -> str:
    """What the page itself says, without the lines that say where it came from."""
    body = page.search_body
    # First, because an imported chat can hold a line that reads like the heading of an extraction.
    captured = fenced_capture(body)
    if captured is not None:
        return _after_its_fields(captured, page.title or "")
    extracted = preserve.extracted_text_bounds(body)
    if extracted is not None:
        text = body[slice(*extracted)]
        mail = Path(page.media_file or "").suffix.lower() in media_types.EMAIL_EXTS
        return _after_its_fields(text, page.title or "") if mail else text
    if page.media_file:
        # The caption is the person's own. The rest is the file's name, hash and size.
        return f"\n{body}".partition(f"\n{preserve.DESCRIPTION_HEADING}\n")[2].partition("\n## ")[0]
    _before, heading, captured = f"\n{body}".partition(f"\n{CAPTURE_HEADING}\n")
    if not heading:
        return body
    captured = captured.lstrip("\n")
    line, _, rest = captured.partition("\n")
    fence = line[: len(line) - len(line.lstrip("`"))]
    return rest.partition(f"\n{fence}\n")[0] if len(fence) >= 3 else captured


def _after_its_fields(text: str, title: str) -> str:
    """An imported text without the lines that its reader put before a mail or a note, such as the sender and the date.

    They would fill the opening. The subject stays where the title does not hold it, as of a mail that was saved under
    a file name; it is the last of a mail's lines, so the opening goes on from there. They are the reader's own names,
    one on each line up to the first blank one, so a text that begins with a name of its own keeps its first line.
    """
    names = _field_names()
    rest = text.lstrip("\n")
    line, _, after = rest.partition("\n")
    if heading_line(line) is not None:
        rest = after.lstrip("\n")
    fields, blank, own = rest.partition("\n\n")
    if blank and own.strip() and all(line.partition(": ")[0] in names for line in fields.split("\n")):
        name, _, subject = fields.rpartition("\n")[2].partition(": ")
        return f"{subject}{blank}{own}" if name == mail_text.HEADERS[-1] and subject not in title else own
    return text


@functools.cache
def _field_names() -> frozenset[str]:
    """What the readers of mail and of notes call those lines."""
    words = (known.words.items() for known in source_formats.formats(None))
    return frozenset({*mail_text.HEADERS, *(word for entry in words for key, word in entry if key in _NOTE_FIELDS)})


def _from_first_words(text: str) -> str:
    """`text` from its first line that has words and is no heading."""
    rest = text
    while rest:
        line, _, after = rest.partition("\n")
        if any(map(str.isalnum, line)) and heading_line(line) is None:
            break
        rest = after
    return rest.strip()

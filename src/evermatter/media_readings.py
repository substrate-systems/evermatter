"""Readings: the text a reader saved for a region of an original, kept in the original's own Source page.

A reading unit names the bytes it read (`original`), its region as upright fractions `[x, y, w, h]`, its text,
a confidence in [0, 1] or null when the reader measured none, bounded alternatives, and who read it (`reader`:
an engine, which is data, and a kind). Client and person units are what a caller attached. Server readings are
the words of the OCR pass whose text the page searches: one row per word, with its box and where it stands in
that text, so the text itself is never stored twice.

Units only append. A revision is a new unit that `revises` the head of its chain; a retraction is a new unit that
marks the chain `retracted`. Every earlier unit stays readable in the page.

The page holds every unit in one fenced JSON block under `## Readings`, before `## Extracted text`, so an
extraction that rewrites the text keeps the block. The front matter counts the units (`reading_units`), so a block
that a hand edit shortened reads as damaged, never as fewer readings; so does a block found anywhere else on the
page. Search reads the block only through `searched_body`: each chain's latest unretracted client or person text
beside the extracted text, which no longer holds the server words whose boxes lie inside its region.
Alternatives, superseded and retracted text, and server rows stay unsearched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import ocr_models, preserve, state_migration
from .ocr_facts import MAX_SERVER_WORD_BYTES, MAX_SERVER_WORDS, OcrWords, notice_length
from .readings_schema import MAX_ALTERNATIVES, MAX_ID_DIGITS, MAX_TEXT_CHARS
from .speech_attach_schema import MAX_ENGINE_CHARS
from .vault import document_newline, parse_frontmatter, with_newline

log = logging.getLogger(__name__)

HEADING = "## Readings"
#: The number of units the block holds, in the page's front matter: each attached unit and each server word.
COUNT_FIELD = "reading_units"
_OPEN = f"{HEADING}\n\n```json\n"
_CLOSE = "\n```\n"
_STORED_OPEN = re.compile(r"(?:^|[\r\n])" + r"(?>\r\n|[\r\n])".join(map(re.escape, _OPEN.split("\n"))))

SERVER = "server"
CLIENT = "client"
PERSON = "person"
# nosemgrep: ep-word-set -- the reader kinds the stored format fixes; code implements each one.
KINDS = (SERVER, CLIENT, PERSON)
#: The kinds a caller attaches; their readings outrank server text in their region.
ATTACHED_KINDS = (CLIENT, PERSON)

#: The client and person units one page keeps for the image's current bytes, revisions and retractions included,
#: and their encoded size.
MAX_ATTACHED_UNITS = 256
MAX_ATTACHED_BYTES = 256 * 1024
#: Decimals of a region fraction: under a pixel on a side of 100,000 pixels.
_DIGITS = 5
#: The smallest side of an attached region, the step of a rounded fraction.
MIN_SIDE = 10**-_DIGITS
#: A box edge may pass the image edge by this much after rounding.
_EDGE = 1e-4
#: A server row: the word's confidence 0-100, its box in the batch's pixels, and its span in the extracted text.
_ROW = 7

# Characters that a page parser reads as structure (a heading, a tag, a link, a sentinel, a fence).
_STRUCTURE = "#<>`[]"
# The block writes them as JSON escapes inside its strings, so no reading's text can end the block or reach a parser.
_ESCAPES = str.maketrans({ch: f"\\u{ord(ch):04x}" for ch in _STRUCTURE})
# Search reads them as spaces, as its tokenizer does, so no reading's text forms structure in the searched body.
_NEUTRAL = str.maketrans({ch: " " for ch in _STRUCTURE + "\r\n"})


class ReadingsDamaged(ValueError):
    """The page's readings block does not read: its JSON, its shape, its count or its place is wrong."""


@dataclass(frozen=True)
class Unit:
    id: str
    #: Upright fractions of the original's width and height: left, top, width, height.
    region: tuple[float, float, float, float]
    text: str
    #: The reader's own confidence in [0, 1]; None when it measured none.
    confidence: float | None
    alternatives: tuple[str, ...] = ()
    revises: str | None = None
    retracted: bool = False

    def as_json(self) -> dict[str, object]:
        value: dict[str, object] = {
            "id": self.id, "region": list(self.region), "text": self.text, "confidence": self.confidence,
        }
        if self.alternatives:
            value["alternatives"] = list(self.alternatives)
        if self.revises is not None:
            value["revises"] = self.revises
        if self.retracted:
            value["retracted"] = True
        return value


@dataclass(frozen=True)
class Word:
    """A server word as the page's extracted text holds it now."""

    id: str
    region: tuple[float, float, float, float]
    text: str
    confidence: float
    #: Offsets in the text the word was found in.
    start: int
    end: int


@dataclass(frozen=True)
class Batch:
    """The units of one write, with the original they read and the reader that made them."""

    sha256: str
    size: int
    engine: str
    kind: str
    version: str | None
    #: An attached batch's units; a server batch has none.
    units: tuple[Unit, ...] = ()
    #: The attach call's digest, so that a repeated call changes nothing.
    digest: str | None = None
    #: A server batch's upright image width and height, which its boxes count in.
    pixels: tuple[int, int] | None = None
    #: A server batch's rows: confidence 0-100, left, top, width, height, start, end.
    words: tuple[tuple[int, ...], ...] = ()
    #: The SHA-256 of the extracted text that a server batch's spans count in.
    text_sha256: str | None = None

    @property
    def count(self) -> int:
        return len(self.units) + len(self.words)

    def head(self) -> dict[str, object]:
        reader: dict[str, object] = {"engine": self.engine, "kind": self.kind}
        if self.version is not None:
            reader["version"] = self.version
        value: dict[str, object] = {"original": {"sha256": self.sha256, "size": self.size}, "reader": reader}
        if self.digest is not None:
            value["digest"] = self.digest
        if self.pixels is not None:
            value["pixels"] = list(self.pixels)
        if self.text_sha256 is not None:
            value["text_sha256"] = self.text_sha256
        return value


@dataclass(frozen=True)
class Block:
    batches: tuple[Batch, ...]
    #: Where the block stands in the text it was read from: its heading to the blank line after its fence.
    span: tuple[int, int] | None
    #: Why the block does not read; None when it reads.
    damaged: str | None = None

    def units(self) -> Iterator[tuple[Batch, Unit]]:
        """Every attached unit, in block order."""
        for batch in self.batches:
            for unit in batch.units:
                yield batch, unit

    def server(self, sha256: object) -> Batch | None:
        """The server batch of the original `sha256`, or None."""
        return next((b for b in self.batches if b.kind == SERVER and b.sha256 == sha256), None)

    def current(self, sha256: object) -> list[tuple[Batch, Unit]]:
        """Each chain's latest unretracted client or person unit that read the original `sha256`, in block order."""
        revised = {unit.revises for _batch, unit in self.units() if unit.revises is not None}
        return [
            (batch, unit) for batch, unit in self.units()
            if batch.kind in ATTACHED_KINDS and batch.sha256 == sha256 and unit.id not in revised and not unit.retracted
        ]


def on_page_of_original(frontmatter: Mapping[str, object]) -> bool:
    """Whether a page can hold readings: a media Source page, the prior-extraction page of one, or a page that counts them.

    A note that only looks like a block keeps its text: the block's heading and fence are ordinary Markdown.
    """
    return bool(frontmatter.get("media_type")) or COUNT_FIELD in frontmatter or preserve.OCR_CONFIDENCE_FIELD in frontmatter


def may_have_block(source: str) -> bool:
    """Look for a readings opener before parsing front matter or normalising the source's line endings."""
    return HEADING in source and _STORED_OPEN.search(source) is not None


def read(text: str, frontmatter: Mapping[str, object]) -> Block | None:
    """The readings of a page: `text` is its content or body, `frontmatter` its parsed front matter.

    None when the page declares no readings and holds no block. A block that does not read, that sits after the
    extracted text, whose count differs from the front matter's, or whose server words run past the text they name,
    comes back damaged with no batches.
    """
    text = with_newline(text, "\n")
    found = _find(text, frontmatter)
    count = frontmatter.get(COUNT_FIELD)
    if found is None and count is None:
        return None
    if found is None:
        return Block((), None, f"the front matter counts readings in `{COUNT_FIELD}` but the page holds no block")
    span, payload, displaced = found
    if displaced:
        return Block((), span, f"the readings block sits after `{preserve._EXTRACTED_HEADING}`, not before it")
    if payload is None:
        return Block((), span, "the readings block has no closing fence")
    try:
        batches = _batches(json.loads(payload))
    except (ValueError, TypeError) as error:
        return Block((), span, f"the readings block does not read: {error}")
    units = sum(batch.count for batch in batches)
    if type(count) is not int or count != units:
        return Block((), span, f"the readings block holds {units} units but `{COUNT_FIELD}` says {count!r}")
    if any(batch.kind == SERVER and _past_text(text, batch) for batch in batches):
        return Block((), span, "a server word's span runs past the extracted text its batch names")
    return Block(batches, span)


def _past_text(text: str, batch: Batch) -> bool:
    """Whether a server batch bound to the page's extracted text names a span past that text's end.

    Rows follow each other, so the last one ends furthest. Only a hand edit makes one: a span past the text would
    point into the notes after it. A batch for an earlier text names no place in this one and is never read.
    """
    extracted = preserve.extracted_text(text)
    return batch.words[-1][6] > len(extracted) and _digest(extracted) == batch.text_sha256


def _find(text: str, frontmatter: Mapping[str, object]) -> tuple[tuple[int, int], str | None, bool] | None:
    """The block's span, its JSON (None without a closing fence), and whether it sits after `## Extracted text`.

    The writer puts the block before the extracted text, so a block-shaped snippet after it is the page's own text,
    as an OCR'd page of Markdown holds. Only a page whose front matter counts readings and that holds no block in
    its place has lost one: the first such snippet after the heading is then the block a hand edit moved, found so
    that it is withheld.
    """
    limit = preserve.extracted_heading_at(text)
    # In its place, the fence closes before the extracted text: a fence in that text never closes the block.
    head = text if limit == -1 else text[:limit]
    start, displaced = _opening(head, 0), False
    if start == -1:
        if limit == -1 or frontmatter.get(COUNT_FIELD) is None:
            return None
        start, head, displaced = _opening(text, limit), text, True
        if start == -1:
            return None
    opened = start + len(_OPEN)
    close = head.find(_CLOSE, opened - 1)
    if close == -1:
        return (start, len(head)), None, displaced
    end = close + len(_CLOSE)
    if text.startswith("\n", end):
        end += 1
    return (start, end), text[opened:close], displaced


def _opening(text: str, begin: int) -> int:
    """Where the first line at or after `begin` that opens a block starts, or -1."""
    if begin == 0 and text.startswith(_OPEN):
        return 0
    at = text.find("\n" + _OPEN, max(begin - 1, 0))
    return -1 if at == -1 else at + 1


def render(batches: Sequence[Batch]) -> str:
    """The block that holds `batches`: an attached batch's reader on a line, then each of its units on a line;
    a server batch on one line."""
    rendered = [_batch_text(batch) for batch in batches]
    return _OPEN + "[\n" + ",\n".join(rendered) + "\n]" + _CLOSE + "\n"


def _batch_text(batch: Batch) -> str:
    head = _encode(batch.head())[:-1]
    if batch.kind == SERVER:
        rows = ",".join("[" + ",".join(str(value) for value in row) + "]" for row in batch.words)
        return f'{head},"words":[{rows}]}}'
    units = ",\n".join(_encode(unit.as_json()) for unit in batch.units)
    return f'{head},"units":[\n{units}\n]}}'


def _encode(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).translate(_ESCAPES)
    if isinstance(value, Mapping):
        return "{" + ",".join(f"{_encode(key)}:{_encode(item)}" for key, item in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_encode(item) for item in value) + "]"
    return json.dumps(value)


def encoded_size(batches: Sequence[Batch]) -> int:
    return sum(len(_batch_text(batch).encode("utf-8")) for batch in batches)


def with_block(content: str, batches: Sequence[Batch]) -> str:
    """`content` holding `batches` as its readings block and their count; with neither when there are none."""
    newline = document_newline(content)
    text = with_newline(content, "\n")
    found = _find(text, parse_frontmatter(text)[0])
    block = render(batches) if batches else ""
    if found is not None:
        start, end = found[0]
        text = text[:start] + block + text[end:]
    elif block:
        heading = text.find("\n" + preserve._EXTRACTED_HEADING)
        text = text[: heading + 1] + block + text[heading + 1 :] if heading != -1 else text.rstrip("\n") + "\n\n" + block
    if batches:
        text = preserve._set_frontmatter_field(text, COUNT_FIELD, str(sum(batch.count for batch in batches)))
    else:
        text = preserve._remove_frontmatter_fields(text, lambda key: key == COUNT_FIELD)
    return with_newline(text, newline)


def with_server_words(content: str, words: OcrWords | None) -> str:
    """`content`, whose extracted text an extraction just wrote, with the server readings of that text.

    The earlier server batch goes: its words described the text this extraction replaced. Client and person
    readings stay. A damaged block stays exactly as it is, and the page then keeps no server readings.
    """
    text = with_newline(content, "\n")
    frontmatter = parse_frontmatter(text)[0]
    block = read(text, frontmatter)
    if block is not None and block.damaged is not None:
        log.warning("left a damaged readings block as it is: %s", block.damaged)
        return content
    kept = [batch for batch in block.batches if batch.kind != SERVER] if block is not None else []
    server = server_batch(text, frontmatter, words)
    batches = [*kept, *([server] if server is not None else [])]
    if (block is None and not batches) or (block is not None and tuple(batches) == block.batches):
        return content
    page = with_block(content, batches)
    after = read(page, parse_frontmatter(with_newline(page, "\n"))[0])
    if after is None or after.damaged is not None:
        # A defect: the page must never take a block that would then read as damaged. The text still lands.
        log.error("kept the earlier readings block: the one rendered does not read: %s", after and after.damaged)
        return content
    return page


def server_batch(text: str, frontmatter: Mapping[str, object], words: OcrWords | None) -> Batch | None:
    """The server readings of the extracted text that `text` holds, from the words of the pass that read it.

    Only the words that text holds are kept, each found at its place in it. None without words, without the
    original's identity on the page, when a kept word is not found at its place in order (no reading may narrow a
    text it would misplace), or past the server bound, which the job result shares.
    """
    sha256, size = frontmatter.get("binary_sha256"), frontmatter.get("binary_size")
    if words is None or not _is_sha256(sha256) or type(size) is not int or size < 0:
        return None
    extracted = preserve.extracted_text(text)
    kept = [word for word in words.words if word.span is not None]
    lead = notice_length(extracted)  # the notice of an incomplete reading is not the picture's own text
    spans = ocr_models.word_spans(extracted[lead:], [word.text for word in kept]) if kept else None
    if not spans:
        return None
    rows = tuple(
        (round(word.confidence), *(int(value) for value in word.box), lead + start, lead + end)
        for word, (start, end) in zip(kept, spans, strict=True)
    )
    batch = Batch(
        str(sha256), size, words.engine, SERVER, words.version, pixels=words.pixels, words=rows,
        text_sha256=_digest(extracted),
    )
    return batch if encoded_size([batch]) <= MAX_SERVER_WORD_BYTES else None


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fractions(box: Sequence[int], width: int, height: int) -> tuple[float, float, float, float]:
    left, top, w, h = box
    return (round(left / width, _DIGITS), round(top / height, _DIGITS), round(w / width, _DIGITS), round(h / height, _DIGITS))


def server_words_in_text(text: str, block: Block, sha256: object) -> list[Word] | None:
    """The server words of the extracted text that `text` holds, with their offsets in `text`.

    None when the text has no boxes: no server batch for this original, or an extracted text other than the one
    the words were found in, as after a hand edit of the text.
    """
    server = block.server(sha256)
    bounds = preserve.extracted_text_bounds(text)
    if server is None or server.pixels is None or bounds is None:
        return None
    start, end = bounds
    extracted = text[start:end]
    if _digest(extracted) != server.text_sha256:
        return None
    width, height = server.pixels
    return [
        Word(
            f"s{index + 1}", _fractions(row[1:5], width, height), extracted[row[5] : row[6]], row[0] / 100,
            start + row[5], start + row[6],
        )
        for index, row in enumerate(server.words)
    ]


def covered(word: Sequence[float], region: Sequence[float]) -> bool:
    """Whether a word's box lies inside a reading's region: at least half its area, or its centre when it has none."""
    x, y, w, h = word
    rx, ry, rw, rh = region
    if w <= 0 or h <= 0:
        cx, cy = x + w / 2, y + h / 2
        return rx <= cx <= rx + rw and ry <= cy <= ry + rh
    across = max(0.0, min(x + w, rx + rw) - max(x, rx))
    down = max(0.0, min(y + h, ry + rh) - max(y, ry))
    return across * down >= 0.5 * w * h


def neutral(text: str) -> str:
    """A reading's text as the searched body holds it: one line, with no character that a page parser reads as
    structure, so a reading never forms a heading, a fence, a link or a sentinel there."""
    return text.translate(_NEUTRAL)


def sure_texts(body: str, frontmatter: Mapping[str, object]) -> list[str]:
    """The current client and person texts of a page that their reader did not doubt, in block order.

    A reader doubts a text whose confidence lies under the floor that withholds a printed word from search. A text
    without a confidence counts: nobody doubted it. Empty when the page holds no block that reads.
    """
    from . import ocr_models

    block = read(body, frontmatter) if COUNT_FIELD in frontmatter else None
    if block is None or block.damaged is not None:
        return []
    floor = ocr_models.word_floor() / 100
    return [
        unit.text for _batch, unit in block.current(frontmatter.get("binary_sha256"))
        if unit.confidence is None or unit.confidence >= floor
    ]


def searched_body(body: str, frontmatter: Mapping[str, object]) -> str:
    """`body` as search reads it: the block replaced by the current client and person texts, one per line.

    Each current reading stands beside the extracted text, not inside it, so a phrase that runs across a corrected
    word does not match. Where the extracted text has word boxes, each current reading removes the server words
    inside its region and no others. A damaged or displaced block is withheld whole and changes nothing else. Box
    tests per page are at most the server words times the current readings.
    """
    if not on_page_of_original(frontmatter):
        return body
    text = with_newline(body, "\n")
    block = read(text, frontmatter)
    if block is None or block.span is None:
        return body
    start, end = block.span
    if block.damaged is not None:
        return text[:start] + text[end:]
    sha256 = frontmatter.get("binary_sha256")
    heads = block.current(sha256)
    words = server_words_in_text(text, block, sha256) if heads else None
    removed = [word for word in words or () if any(covered(word.region, unit.region) for _b, unit in heads)]
    overlay = "".join(f"{neutral(unit.text)}\n" for _batch, unit in heads)
    # The server words lie in the extracted text, after the block, in reading order: one pass removes them.
    pieces = [text[:start], f"{overlay}\n" if overlay else ""]
    cursor = end
    for word in removed:
        pieces += [text[cursor : word.start], " "]
        cursor = word.end
    pieces.append(text[cursor:])
    return "".join(pieces)


#: The readings one shown image lists: the current client and person readings first, then the server words.
MAX_SHOWN = 100


class PageReadings:
    """The readings of one page, read once for every part of its original that one call shows."""

    def __init__(self, content: str) -> None:
        self._text = with_newline(content, "\n")
        self._block = read(self._text, parse_frontmatter(self._text)[0])
        self._words: dict[str, list[Word] | None] = {}

    def shown(self, sha256: str, box: Sequence[int], pixels: Sequence[int]) -> dict[str, object]:
        """The readings of the original `sha256` whose regions overlap `box`, a shown part in upright pixels.

        Each names its reader, its text, its confidence or null, its alternatives and its box in upright pixels.
        The list is bounded; `readings_omitted` counts the rest. A damaged block is stated, never read as no readings.
        """
        block = self._block
        if block is None:
            return {"readings": []}
        if block.damaged is not None:
            return {"readings": [], "readings_state": "damaged", "readings_note": block.damaged}
        if sha256 not in self._words:
            self._words[sha256] = server_words_in_text(self._text, block, sha256)
        width, height = pixels
        left, top, w, h = box
        part = (left / width, top / height, w / width, h / height)
        server = block.server(sha256)
        found = [
            *((batch, unit, unit.confidence) for batch, unit in block.current(sha256)),
            *((server, word, word.confidence) for word in self._words[sha256] or ()),
        ]
        overlapping = [item for item in found if _overlaps(item[1].region, part)]
        entries = []
        for batch, unit, confidence in overlapping[:MAX_SHOWN]:
            x, y, rw, rh = unit.region
            entry: dict[str, object] = {
                "id": unit.id, "kind": batch.kind, "engine": batch.engine, "text": unit.text, "confidence": confidence,
                "box": [round(x * width), round(y * height), round(rw * width), round(rh * height)],
            }
            if batch.version is not None:
                entry["engine_version"] = batch.version
            if isinstance(unit, Unit) and unit.alternatives:
                entry["alternatives"] = list(unit.alternatives)
            if isinstance(unit, Unit) and unit.revises is not None:
                entry["revises"] = unit.revises
            entries.append(entry)
        result: dict[str, object] = {"readings": entries}
        if len(overlapping) > MAX_SHOWN:
            result["readings_omitted"] = len(overlapping) - MAX_SHOWN
        return result


def _overlaps(region: Sequence[float], part: Sequence[float]) -> bool:
    x, y, w, h = region
    px, py, pw, ph = part
    return x <= px + pw and px <= x + w and y <= py + ph and py <= y + h


def enrol(vault_root: Path, *, lock_timeout: float) -> None:
    """Record the readings format in the vault's state before the first block is written; a no-op once recorded.

    A managed downgrade then refuses every release that cannot read the block (`service_manager`). Raises
    `StateMigrationOfflineRequired` when the state cannot take it, and `TimeoutError` under contention.
    """
    recorded = state_migration.recorded_descriptor_ids(vault_root) or ()
    if state_migration.MEDIA_READINGS_COMPATIBILITY_ID not in recorded:
        state_migration.record_media_readings_compatibility(vault_root, lock_timeout=lock_timeout)


def carried(rendered: str, original: str) -> str:
    """`rendered`, a new page for the original that `original` described, holding `original`'s block as it stands.

    The block's text and count move unchanged, a damaged block included: a re-render never rewrites readings.
    """
    source = with_newline(original, "\n")
    frontmatter = parse_frontmatter(source)[0]
    count = frontmatter.get(COUNT_FIELD)
    found = _find(source, frontmatter)
    if found is None:
        return rendered
    start, end = found[0]
    raw = source[start:end]
    newline = document_newline(rendered)
    text = with_newline(rendered, "\n")
    heading = text.find("\n" + preserve._EXTRACTED_HEADING)
    text = text[: heading + 1] + raw + text[heading + 1 :] if heading != -1 else text.rstrip("\n") + "\n\n" + raw
    if type(count) is int:
        text = preserve._set_frontmatter_field(text, COUNT_FIELD, str(count))
    return with_newline(text, newline)


def without_block(body: str, frontmatter: Mapping[str, object]) -> str | None:
    """`body` without its readings block, wherever `_find` finds it; None when it holds none."""
    text = with_newline(body, "\n")
    found = _find(text, frontmatter)
    return None if found is None else text[: found[0][0]] + text[found[0][1] :]


#: What a read says when it served a page's text without the readings block.
LEFT_OUT = (
    "This text leaves out the page's readings block, so it carries no version to write the page with. Read the page "
    "with include_raw for the whole page, or view the image for the readings of each part."
)


def served_body(body: str, frontmatter: Mapping[str, object]) -> str | None:
    """`body` as a read serves it to an agent: without its readings block; None when the page holds none.

    Every read that serves a page's text to an agent takes it from here (a read, a fetch, a context, a review's
    context). The block is JSON that stands before the extracted text, so a capped read would otherwise serve the
    block and none of the text. A caller that gets a body says so with `LEFT_OUT`, and serves no content hash or id
    for it: an edit of the whole page made from that body would delete the readings.
    """
    return without_block(body, frontmatter) if on_page_of_original(frontmatter) else None


def attached_region(value: object) -> tuple[float, float, float, float] | None:
    """An attached reading's region as the block stores it, rounded; None unless it lies in the image and each side
    is at least `MIN_SIDE` after rounding, so a stored region always covers something."""
    if not is_region(value):
        return None
    rounded = tuple(round(float(v), _DIGITS) for v in value)  # type: ignore[union-attr]
    if not is_region(rounded) or rounded[2] < MIN_SIDE or rounded[3] < MIN_SIDE:
        return None
    return rounded  # type: ignore[return-value]


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _is_line(value: object, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and len(value.splitlines()) == 1


def _is_count(value: object) -> bool:
    return type(value) is int and value >= 0


def _batches(value: object) -> tuple[Batch, ...]:
    if not isinstance(value, list):
        raise ReadingsDamaged("the block is not a list of batches")
    batches = tuple(_batch(item) for item in value)
    seen: set[str] = set()
    revised: set[str] = set()
    attached: dict[str, Unit] = {}
    if sum(1 for batch in batches if batch.kind == SERVER) > 1:
        raise ReadingsDamaged("the block holds more than one server batch")
    for batch in batches:
        for unit in batch.units:
            if unit.id in seen:
                raise ReadingsDamaged(f"the id {unit.id} repeats")
            seen.add(unit.id)
            if unit.revises is not None:
                target = attached.get(unit.revises)
                if target is None or target.retracted or unit.revises in revised:
                    raise ReadingsDamaged(f"{unit.id} revises {unit.revises}, which is no earlier head of a chain")
                revised.add(unit.revises)
            attached[unit.id] = unit
    return batches


def _batch(value: object) -> Batch:
    if not isinstance(value, dict) or not isinstance(value.get("reader"), dict):
        raise ReadingsDamaged("a batch holds its original, its reader and its readings")
    original, reader = value.get("original"), value["reader"]
    if not isinstance(original, dict) or set(original) != {"sha256", "size"} or not _is_sha256(original["sha256"]) \
            or not _is_count(original["size"]):
        raise ReadingsDamaged("a batch's original is its sha256 and size")
    if not {"engine", "kind"} <= set(reader) <= {"engine", "kind", "version"} \
            or not _is_line(reader["engine"], MAX_ENGINE_CHARS) or reader["kind"] not in KINDS \
            or not (reader.get("version") is None or _is_line(reader["version"], MAX_ENGINE_CHARS)):
        raise ReadingsDamaged("a batch's reader is its engine, its kind and its version if any")
    kind = reader["kind"]
    if kind == SERVER:
        return _server(value, original, reader)
    if not {"original", "reader", "units"} <= set(value) <= {"original", "reader", "units", "digest"}:
        raise ReadingsDamaged("an attached batch holds its original, its reader, its units and its digest if any")
    units, digest = value["units"], value.get("digest")
    if digest is not None and not _is_sha256(digest):
        raise ReadingsDamaged("an attached batch's digest is a SHA-256")
    if not isinstance(units, list) or not units:
        raise ReadingsDamaged("a batch holds at least one unit")
    return Batch(
        original["sha256"], original["size"], reader["engine"], kind, reader.get("version"),
        tuple(_unit(item) for item in units), digest,
    )


def _server(value: dict, original: dict, reader: dict) -> Batch:
    if set(value) != {"original", "reader", "pixels", "text_sha256", "words"}:
        raise ReadingsDamaged("a server batch holds its original, its reader, its pixels, its text's SHA-256 and its words")
    pixels, text_sha256, words = value["pixels"], value["text_sha256"], value["words"]
    if not (isinstance(pixels, list) and len(pixels) == 2 and all(_is_count(p) and p > 0 for p in pixels)):
        raise ReadingsDamaged("a server batch states the image's width and height")
    if not _is_sha256(text_sha256):
        raise ReadingsDamaged("a server batch names the SHA-256 of the text its words were found in")
    if not isinstance(words, list) or not 0 < len(words) <= MAX_SERVER_WORDS:
        raise ReadingsDamaged(f"a server batch holds 1 to {MAX_SERVER_WORDS} words")
    width, height = pixels
    rows = []
    end = 0
    for row in words:
        if not (isinstance(row, list) and len(row) == _ROW and all(_is_count(v) for v in row)):
            raise ReadingsDamaged("a server word is its confidence, its box and its span, as whole numbers")
        confidence, left, top, w, h, start, stop = row
        if confidence > 100 or left + w > width or top + h > height or not end <= start < stop:
            raise ReadingsDamaged("a server word's confidence is 0-100, its box lies in the image, and its span follows the last")
        rows.append(tuple(row))
        end = stop
    return Batch(
        original["sha256"], original["size"], reader["engine"], SERVER, reader.get("version"),
        pixels=(width, height), words=tuple(rows), text_sha256=text_sha256,
    )


def _unit(value: object) -> Unit:
    if not isinstance(value, dict) or not {"id", "region", "text", "confidence"} <= set(value) <= {
        "id", "region", "text", "confidence", "alternatives", "revises", "retracted",
    }:
        raise ReadingsDamaged("a unit holds its id, region, text and confidence")
    unit_id, region, text, confidence = value["id"], value["region"], value["text"], value["confidence"]
    if not isinstance(unit_id, str) or unit_id[:1] != "c" or not unit_id[1:].isdigit() \
            or len(unit_id) > 1 + MAX_ID_DIGITS:
        raise ReadingsDamaged(f"the unit id {unit_id!r} is not an attached reading's id")
    retracted = value.get("retracted", False)
    revises = value.get("revises")
    alternatives = value.get("alternatives", [])
    if not is_region(region) or not isinstance(text, str) or len(text) > MAX_TEXT_CHARS or (not text and not retracted):
        raise ReadingsDamaged(f"{unit_id} needs a region in the image and its text")
    if not (confidence is None or (type(confidence) in (int, float) and 0 <= confidence <= 1)):
        raise ReadingsDamaged(f"{unit_id}'s confidence is in [0, 1], or null when unmeasured")
    if retracted is not False and (retracted is not True or revises is None):
        raise ReadingsDamaged(f"{unit_id} retracts only a reading it revises")
    if revises is not None and not isinstance(revises, str):
        raise ReadingsDamaged(f"{unit_id} revises a unit id")
    if not isinstance(alternatives, list) or len(alternatives) > MAX_ALTERNATIVES or not all(
        isinstance(item, str) and 0 < len(item) <= MAX_TEXT_CHARS for item in alternatives
    ):
        raise ReadingsDamaged(f"{unit_id}'s alternatives are a short list of texts")
    return Unit(
        unit_id, tuple(float(v) for v in region), text, None if confidence is None else float(confidence),  # type: ignore[arg-type]
        tuple(alternatives), revises, retracted,
    )


def is_region(value: object) -> bool:
    """Whether `value` is a box of upright fractions `[x, y, w, h]` inside the image."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return False
    if not all(type(v) in (int, float) and math.isfinite(v) for v in value):
        return False
    x, y, w, h = value
    return x >= 0 and y >= 0 and w >= 0 and h >= 0 and x + w <= 1 + _EDGE and y + h <= 1 + _EDGE

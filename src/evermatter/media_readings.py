"""Readings: the text a reader saved for a region of an original, kept in the original's own Source page.

A reading unit names the bytes it read (`original`), its region as upright fractions `[x, y, w, h]`, its text,
a confidence in [0, 1] or null when the reader measured none, bounded alternatives, and who read it (`reader`:
an engine, which is data, and a kind). Server units are the words of the OCR pass whose text the page searches,
each with its box and where it stands in that text. Client and person units are what a caller attached.

Units only append. A revision is a new unit that `revises` the head of its chain; a retraction is a new unit that
marks the chain `retracted`. Every earlier unit stays readable in the page.

The page holds every unit in one fenced JSON block under `## Readings`, before `## Extracted text`, so an
extraction that rewrites the text keeps the block. The front matter counts the units (`reading_units`), so a block
that a hand edit shortened reads as damaged, never as fewer readings. Search reads the block only through
`searched_body`: each chain's latest unretracted client or person text, which removes the server words whose
boxes lie inside its region. Alternatives, superseded and retracted text, and server units stay unsearched.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import ocr_models, preserve, state_migration
from .ocr_facts import OcrWords
from .readings_schema import MAX_ALTERNATIVES, MAX_ID_DIGITS, MAX_TEXT_CHARS
from .speech_attach_schema import MAX_ENGINE_CHARS
from .vault import document_newline, parse_frontmatter, with_newline

log = logging.getLogger(__name__)

HEADING = "## Readings"
#: The number of units the block holds, in the page's front matter.
COUNT_FIELD = "reading_units"
_OPEN = f"{HEADING}\n\n```json\n"
_CLOSE = "\n```\n"

SERVER = "server"
CLIENT = "client"
PERSON = "person"
# nosemgrep: ep-word-set -- the reader kinds the stored format fixes; code implements each one.
KINDS = (SERVER, CLIENT, PERSON)
#: The kinds a caller attaches; their readings outrank server text in their region.
ATTACHED_KINDS = (CLIENT, PERSON)

#: The client and person units one page keeps, revisions and retractions included, and their encoded size.
MAX_ATTACHED_UNITS = 256
MAX_ATTACHED_BYTES = 256 * 1024
#: The encoded server batch; an OCR pass past it keeps no server readings, and its text counts as text without boxes.
MAX_SERVER_BYTES = 160 * 1024
#: Decimals of a region fraction: under a pixel on a side of 100,000 pixels.
_DIGITS = 5
#: A box edge may pass the image edge by this much after rounding.
_EDGE = 1e-4

# Characters that a page parser reads as structure (a heading, a tag, a link, a sentinel, a fence). The block
# writes them as JSON escapes inside its strings, so no reading's text can end the block or reach a parser.
_ESCAPES = str.maketrans({"#": "\\u0023", "<": "\\u003c", ">": "\\u003e", "`": "\\u0060", "[": "\\u005b", "]": "\\u005d"})


class ReadingsDamaged(ValueError):
    """The page's readings block does not read: its JSON, its shape or its count is wrong."""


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
    #: A server word's place in the page's extracted text; None for a word the text does not hold.
    span: tuple[int, int] | None = None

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
        if self.span is not None:
            value["span"] = list(self.span)
        return value


@dataclass(frozen=True)
class Batch:
    """The units of one write, with the original they read and the reader that made them."""

    sha256: str
    size: int
    engine: str
    kind: str
    version: str | None
    units: tuple[Unit, ...]
    #: The attach call's digest, so that a repeated call changes nothing.
    digest: str | None = None
    #: The upright image's width and height, which a server batch's boxes were measured in.
    pixels: tuple[int, int] | None = None

    def as_json(self) -> dict[str, object]:
        reader: dict[str, object] = {"engine": self.engine, "kind": self.kind}
        if self.version is not None:
            reader["version"] = self.version
        value: dict[str, object] = {"original": {"sha256": self.sha256, "size": self.size}, "reader": reader}
        if self.digest is not None:
            value["digest"] = self.digest
        if self.pixels is not None:
            value["pixels"] = list(self.pixels)
        return value


@dataclass(frozen=True)
class Block:
    batches: tuple[Batch, ...]
    #: Where the block stands in the text it was read from: its heading to the blank line after its fence.
    span: tuple[int, int] | None
    #: Why the block does not read; None when it reads.
    damaged: str | None = None

    def units(self) -> Iterator[tuple[Batch, Unit]]:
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


def read(text: str, frontmatter: Mapping[str, object]) -> Block | None:
    """The readings of a page: `text` is its content or body, `frontmatter` its parsed front matter.

    None when the page declares no readings and holds no block. A block that does not read, or whose count differs
    from the front matter's, comes back damaged with no batches.
    """
    text = with_newline(text, "\n")
    found = _find(text)
    count = frontmatter.get(COUNT_FIELD)
    if found is None and count is None:
        return None
    if found is None:
        return Block((), None, f"the front matter counts readings in `{COUNT_FIELD}` but the page holds no block")
    span, payload = found
    if payload is None:
        return Block((), span, "the readings block has no closing fence")
    try:
        batches = _batches(json.loads(payload))
    except (ValueError, TypeError) as error:
        return Block((), span, f"the readings block does not read: {error}")
    units = sum(len(batch.units) for batch in batches)
    if type(count) is not int or count != units:
        return Block((), span, f"the readings block holds {units} units but `{COUNT_FIELD}` says {count!r}")
    return Block(batches, span)


def _find(text: str) -> tuple[tuple[int, int], str | None] | None:
    """The block's span and its JSON, from the part of `text` before `## Extracted text`; None when there is none."""
    limit = text.find(preserve._EXTRACTED_HEADING)
    head = text if limit == -1 else text[:limit]
    if head.startswith(_OPEN):
        start = 0
    else:
        at = head.find("\n" + _OPEN)
        if at == -1:
            return None
        start = at + 1
    opened = start + len(_OPEN)
    close = head.find(_CLOSE, opened - 1)
    if close == -1:
        return (start, len(head)), None
    end = close + len(_CLOSE)
    if text.startswith("\n", end):
        end += 1
    return (start, end), text[opened:close]


def render(batches: Sequence[Batch]) -> str:
    """The block that holds `batches`: one batch's reader on a line, then each of its units on a line."""
    rendered = [_batch_text(batch) for batch in batches]
    return _OPEN + "[\n" + ",\n".join(rendered) + "\n]" + _CLOSE + "\n"


def _batch_text(batch: Batch) -> str:
    head = _encode(batch.as_json())[:-1]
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
    found = _find(text)
    block = render(batches) if batches else ""
    if found is not None:
        start, end = found[0]
        text = text[:start] + block + text[end:]
    elif block:
        heading = text.find("\n" + preserve._EXTRACTED_HEADING)
        text = text[: heading + 1] + block + text[heading + 1 :] if heading != -1 else text.rstrip("\n") + "\n\n" + block
    if batches:
        text = preserve._set_frontmatter_field(text, COUNT_FIELD, str(sum(len(batch.units) for batch in batches)))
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
    return with_block(content, batches)


def server_batch(text: str, frontmatter: Mapping[str, object], words: OcrWords | None) -> Batch | None:
    """The server readings of the extracted text that `text` holds, from the words of the pass that read it.

    A word stands at its place in the text only when every word the pass kept is found there in order; else no
    word has a place, and no reading can narrow a text it would misplace. None without words, without the
    original's identity on the page, or past the server bound.
    """
    sha256, size = frontmatter.get("binary_sha256"), frontmatter.get("binary_size")
    if words is None or not _is_sha256(sha256) or type(size) is not int or size < 0:
        return None
    kept = [index for index, word in enumerate(words.words) if word.span is not None]
    spans = ocr_models.word_spans(preserve.extracted_text(text), [words.words[i].text for i in kept]) if kept else None
    placed = dict(zip(kept, spans, strict=True)) if spans else {}
    width, height = words.pixels
    units = tuple(
        Unit(
            f"s{index + 1}",
            _fractions(word.box, width, height),
            word.text,
            round(word.confidence / 100, 2),
            span=placed.get(index),
        )
        for index, word in enumerate(words.words)
    )
    batch = Batch(str(sha256), size, words.engine, SERVER, words.version, units, pixels=words.pixels)
    return batch if encoded_size([batch]) <= MAX_SERVER_BYTES else None


def _fractions(box: tuple[int, int, int, int], width: int, height: int) -> tuple[float, float, float, float]:
    left, top, w, h = box
    return (round(left / width, _DIGITS), round(top / height, _DIGITS), round(w / width, _DIGITS), round(h / height, _DIGITS))


def server_words_in_text(text: str, block: Block, sha256: object) -> list[tuple[Unit, int, int]] | None:
    """The server words of the extracted text that `text` holds, each with its offsets in `text`.

    None when the text has no boxes: no server batch for this original, no word with a place, or a word that no
    longer stands at its place, as after a hand edit of the text.
    """
    server = block.server(sha256)
    bounds = preserve.extracted_text_bounds(text)
    if server is None or bounds is None:
        return None
    placed = [(unit, bounds[0] + unit.span[0], bounds[0] + unit.span[1]) for unit in server.units if unit.span]
    if not placed or any(end > bounds[1] or text[start:end] != unit.text for unit, start, end in placed):
        return None
    return placed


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


def searched_body(body: str, frontmatter: Mapping[str, object]) -> str:
    """`body` as search reads it: the block replaced by the current client and person texts, one per line.

    Where the extracted text has word boxes, each current reading removes the server words inside its region and
    no others. A damaged block is withheld whole and changes nothing else. Box tests per page are at most the
    server words times the current readings.
    """
    if COUNT_FIELD not in frontmatter:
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
    for _unit, word_start, word_end in sorted(
        (placed for placed in words or () if any(covered(placed[0].region, unit.region) for _b, unit in heads)),
        key=lambda placed: placed[1], reverse=True,
    ):
        text = text[:word_start] + " " + text[word_end:]
    overlay = "".join(f"{unit.text}\n" for _batch, unit in heads)
    return text[:start] + (f"{overlay}\n" if overlay else "") + text[end:]


#: The readings one shown image lists: the current client and person readings first, then the server words.
MAX_SHOWN = 100


def shown(content: str, sha256: str, box: Sequence[int], pixels: Sequence[int]) -> dict[str, object]:
    """The readings of the original `sha256` whose regions overlap `box`, a shown part in upright pixels.

    Each names its reader, its text, its confidence or null, its alternatives and its box in upright pixels.
    The list is bounded; `readings_omitted` counts the rest. A damaged block is stated, never read as no readings.
    """
    block = read(content, parse_frontmatter(with_newline(content, "\n"))[0])
    if block is None:
        return {"readings": []}
    if block.damaged is not None:
        return {"readings": [], "readings_state": "damaged", "readings_note": block.damaged}
    width, height = pixels
    left, top, w, h = box
    part = (left / width, top / height, w / width, h / height)
    server = block.server(sha256)
    found = [*block.current(sha256), *((server, unit) for unit in (server.units if server else ()))]
    overlapping = [(batch, unit) for batch, unit in found if _overlaps(unit.region, part)]
    entries = []
    for batch, unit in overlapping[:MAX_SHOWN]:
        x, y, rw, rh = unit.region
        entry: dict[str, object] = {
            "id": unit.id, "kind": batch.kind, "engine": batch.engine, "text": unit.text,
            "confidence": unit.confidence,
            "box": [round(x * width), round(y * height), round(rw * width), round(rh * height)],
        }
        if batch.version is not None:
            entry["engine_version"] = batch.version
        if unit.alternatives:
            entry["alternatives"] = list(unit.alternatives)
        if unit.revises is not None:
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
    found = _find(source)
    if found is None:
        return rendered
    start, end = found[0]
    raw = source[start:end]
    newline = document_newline(rendered)
    text = with_newline(rendered, "\n")
    heading = text.find("\n" + preserve._EXTRACTED_HEADING)
    text = text[: heading + 1] + raw + text[heading + 1 :] if heading != -1 else text.rstrip("\n") + "\n\n" + raw
    count = parse_frontmatter(source)[0].get(COUNT_FIELD)
    if type(count) is int:
        text = preserve._set_frontmatter_field(text, COUNT_FIELD, str(count))
    return with_newline(text, newline)


def without_block(body: str) -> str:
    """`body` without its readings block."""
    text = with_newline(body, "\n")
    found = _find(text)
    return body if found is None else text[: found[0][0]] + text[found[0][1] :]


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
            if batch.kind in ATTACHED_KINDS:
                attached[unit.id] = unit
    return batches


def _batch(value: object) -> Batch:
    if not isinstance(value, dict) or not {"original", "reader", "units"} <= set(value) <= {
        "original", "reader", "units", "digest", "pixels",
    }:
        raise ReadingsDamaged("a batch holds its original, its reader and its units")
    original, reader, units = value["original"], value["reader"], value["units"]
    if not isinstance(original, dict) or set(original) != {"sha256", "size"} or not _is_sha256(original["sha256"]) \
            or not _is_count(original["size"]):
        raise ReadingsDamaged("a batch's original is its sha256 and size")
    if not isinstance(reader, dict) or not {"engine", "kind"} <= set(reader) <= {"engine", "kind", "version"} \
            or not _is_line(reader["engine"], MAX_ENGINE_CHARS) or reader["kind"] not in KINDS \
            or not (reader.get("version") is None or _is_line(reader["version"], MAX_ENGINE_CHARS)):
        raise ReadingsDamaged("a batch's reader is its engine, its kind and its version if any")
    kind = reader["kind"]
    digest, pixels = value.get("digest"), value.get("pixels")
    if digest is not None and (kind == SERVER or not _is_sha256(digest)):
        raise ReadingsDamaged("only an attached batch has a digest")
    if pixels is not None and (kind != SERVER or not isinstance(pixels, list) or len(pixels) != 2
                               or not all(_is_count(p) and p > 0 for p in pixels)):
        raise ReadingsDamaged("only a server batch states the image's pixels")
    if not isinstance(units, list) or not units:
        raise ReadingsDamaged("a batch holds at least one unit")
    return Batch(
        original["sha256"], original["size"], reader["engine"], kind, reader.get("version"),
        tuple(_unit(item, kind) for item in units), digest, (pixels[0], pixels[1]) if pixels else None,
    )


def _unit(value: object, kind: str) -> Unit:
    server = kind == SERVER
    optional = {"span"} if server else {"alternatives", "revises", "retracted"}
    if not isinstance(value, dict) or not {"id", "region", "text", "confidence"} <= set(value) <= {
        "id", "region", "text", "confidence", *optional,
    }:
        raise ReadingsDamaged("a unit holds its id, region, text and confidence")
    unit_id, region, text, confidence = value["id"], value["region"], value["text"], value["confidence"]
    if not isinstance(unit_id, str) or unit_id[:1] != ("s" if server else "c") or not unit_id[1:].isdigit() \
            or len(unit_id) > 1 + MAX_ID_DIGITS:
        raise ReadingsDamaged(f"the unit id {unit_id!r} is not an id of its kind")
    retracted = value.get("retracted", False)
    revises = value.get("revises")
    alternatives = value.get("alternatives", [])
    span = value.get("span")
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
    if span is not None and not (isinstance(span, list) and len(span) == 2 and all(_is_count(v) for v in span)
                                 and span[0] < span[1]):
        raise ReadingsDamaged(f"{unit_id}'s span is two offsets")
    return Unit(
        unit_id, tuple(float(v) for v in region), text, None if confidence is None else float(confidence),  # type: ignore[arg-type]
        tuple(alternatives), revises, retracted, (span[0], span[1]) if span else None,
    )


def is_region(value: object) -> bool:
    """Whether `value` is a box of upright fractions `[x, y, w, h]` inside the image."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return False
    if not all(type(v) in (int, float) and math.isfinite(v) for v in value):
        return False
    x, y, w, h = value
    return x >= 0 and y >= 0 and w >= 0 and h >= 0 and x + w <= 1 + _EDGE and y + h <= 1 + _EDGE

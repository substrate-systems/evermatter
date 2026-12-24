"""What image OCR measured and kept out of search for one image.

OCR fills one `OcrFacts` beside the words it indexes. The job runtime carries
confidence and withheld text in its existing mapping. The engine label carries
text availability through both the job result and the sidecar.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

MAX_EXTRACTION_ENGINE_BYTES = 256
#: Server readings an image keeps: a dense printed page has a few hundred words. A pass that reads more keeps
#: none, and its text then counts as text without boxes (`media_readings`).
MAX_SERVER_WORDS = 2000
#: The encoded words of one pass, in the job result and on the page (`media_readings.server_batch`), so that a job
#: result keeps its existing slack beside its two texts. A page row holds no text, so words within it fit the page.
MAX_SERVER_WORD_BYTES = 160 * 1024
#: One OCR word; Tesseract splits text at spaces, so a longer one is no word.
MAX_WORD_CHARS = 256
_ENGINE_CHARS = 64
# The version and boolean tokens belong to the extraction provenance format.
# An old image label starts with tesseract, even with a configured caption basename.
_OCR_TEXT_PREFIX = "ocr-v1:"
# The part of an engine label that says a reading was stopped. An older reader skips it, as it does any part.
_INCOMPLETE_PART = "incomplete"
# An incomplete text opens with one line: these two ends, and between them what was stopped (`incomplete_reason`).
_NOTICE_OPENING = "[This text is incomplete: "
_NOTICE_END = ". To read it again with more time, reprocess the file.]"
_PICTURE_STOPPED = "the reading of this picture was stopped at its time limit or by repeated crashes"
#: What a document's text says in the place of a page that was stopped, before what was read of the page.
PAGE_NOTICE = "[The reading of this page was stopped at its time limit, so some or all of its text is missing.]"
# The pages one notice names; the text says the rest at each page.
_NAMED_PAGES = 20
#: What a search hit's label says about such a file.
INCOMPLETE_LABEL = "text incomplete, reading was stopped"


@dataclass(frozen=True)
class BoxedWord:
    """One word of the pass behind an image's searched text, as OCR read it."""

    text: str
    #: The reader's own confidence, 0-100.
    confidence: float
    #: Left, top, width and height in the pixels of the upright image.
    box: tuple[int, int, int, int]
    #: Where the word stands in the searched text; None for a word withheld under the confidence floor.
    span: tuple[int, int] | None


@dataclass(frozen=True)
class OcrWords:
    """The words, with their boxes, of the OCR pass whose text an image's page searches: its server readings."""

    engine: str
    #: The version the reader states; None when it states none.
    version: str | None
    #: The upright image's width and height in pixels, which every box counts in.
    pixels: tuple[int, int]
    words: tuple[BoxedWord, ...]

    def as_payload(self) -> dict[str, object]:
        return {
            "engine": self.engine, "version": self.version, "pixels": list(self.pixels),
            "words": [[w.text, w.confidence, *w.box, *(w.span or (None, None))] for w in self.words],
        }

    def encoded_bytes(self) -> int:
        return len(json.dumps(self.as_payload(), ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    @classmethod
    def from_payload(cls, value: object) -> OcrWords:
        """Rebuild the words from a job result; anything outside the closed shape or its bounds is a corrupt result."""
        if not isinstance(value, dict) or set(value) != {"engine", "version", "pixels", "words"}:
            raise ValueError("OCR words must be a mapping of the known fields")
        engine, version, pixels, words = value["engine"], value["version"], value["pixels"], value["words"]
        if not _is_text(engine, _ENGINE_CHARS) or not (version is None or _is_text(version, _ENGINE_CHARS)):
            raise ValueError("OCR words need the reader's engine and its version or null")
        if not (isinstance(pixels, list) and len(pixels) == 2 and all(_is_count(p) and p > 0 for p in pixels)):
            raise ValueError("OCR words need the image's width and height")
        if not isinstance(words, list) or len(words) > MAX_SERVER_WORDS:
            raise ValueError("OCR words must be a bounded list")
        parsed = tuple(_word(item, (pixels[0], pixels[1])) for item in words)
        result = cls(engine, version, (pixels[0], pixels[1]), parsed)
        if result.encoded_bytes() > MAX_SERVER_WORD_BYTES:
            raise ValueError("OCR words exceed their byte bound")
        return result


def _is_text(value: object, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and len(value.splitlines()) == 1


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _word(item: object, pixels: tuple[int, int]) -> BoxedWord:
    if not isinstance(item, list) or len(item) != 8:
        raise ValueError("an OCR word is text, confidence, box and span")
    text, confidence, left, top, width, height, start, end = item
    if not _is_text(text, MAX_WORD_CHARS) or text != text.strip():
        raise ValueError("an OCR word is one line of text")
    if isinstance(confidence, bool) or not isinstance(confidence, int | float) or not 0 <= confidence <= 100:
        raise ValueError("an OCR word's confidence is 0-100")
    box = (left, top, width, height)
    if not all(_is_count(v) for v in box) or left + width > pixels[0] or top + height > pixels[1]:
        raise ValueError("an OCR word's box lies in the image")
    if start is None and end is None:
        span = None
    elif _is_count(start) and _is_count(end) and start < end:
        span = (start, end)
    else:
        raise ValueError("an OCR word's span is two offsets, or null when it was withheld")
    return BoxedWord(text, float(confidence), box, span)  # type: ignore[arg-type]


@dataclass(frozen=True)
class OcrFacts:
    #: Mean word confidence of the chosen pass on Tesseract's 0-100 scale; None when no word was read.
    confidence: float | None = None
    #: The words under the confidence floor, in reading order. No search field reads them.
    low_confidence_text: str = ""
    #: Whether OCR retained any text before enrichment. None when unmeasured.
    text_available: bool | None = None
    #: The words of the searched text with their boxes; None when the text has none. The job result carries
    #: them beside this mapping (`media_jobs.extraction_ocr_fields`), which an older runtime reads unchanged.
    words: OcrWords | None = None
    #: A pass was stopped at its limit or left out, so the text is incomplete. The engine label carries it, and
    #: not this mapping, whose closed shape an older runtime checks.
    incomplete: bool = False

    def as_payload(self) -> dict[str, object]:
        return {"confidence": self.confidence, "low_confidence_text": self.low_confidence_text}

    @classmethod
    def from_payload(cls, value: object) -> OcrFacts:
        """Rebuild facts from a job result; a value of the wrong type is a corrupt result."""
        # The older runtime reads the same closed payload schema and verifies its hash.
        if not isinstance(value, dict) or value.keys() - {"confidence", "low_confidence_text"}:
            raise ValueError("OCR facts must be a mapping of the known fields")
        confidence = value.get("confidence")
        if confidence is not None and (
            isinstance(confidence, bool) or not isinstance(confidence, int | float)
        ):
            raise ValueError("OCR fact 'confidence' must be a number")
        text = value.get("low_confidence_text", "")
        if not isinstance(text, str):
            raise ValueError("OCR fact 'low_confidence_text' must be text")
        return cls(confidence=None if confidence is None else float(confidence), low_confidence_text=text)


def _is_image_ocr_engine(engine: str) -> bool:
    return engine.partition("+")[0] == "tesseract"


def incomplete_engine(engine: str) -> str:
    """The engine label of a reading that was stopped before it was whole."""
    return f"{engine}+{_INCOMPLETE_PART}"


def engine_with_ocr_text(engine: str, ocr: OcrFacts | None) -> str:
    """Mark a measured and an incomplete OCR result while keeping the engine within its existing byte limit."""
    if ocr is not None and ocr.incomplete and _is_image_ocr_engine(engine):
        engine = incomplete_engine(engine)
    if ocr is None or ocr.text_available is None or not _is_image_ocr_engine(engine):
        return engine
    marked = f"{_OCR_TEXT_PREFIX}{int(ocr.text_available)}:{engine}"
    return marked if len(marked.encode("utf-8")) <= MAX_EXTRACTION_ENGINE_BYTES else engine


def ocr_text_available(engine: object) -> bool | None:
    """Read the measurement from a released extraction engine label."""
    if not isinstance(engine, str) or not engine.startswith(_OCR_TEXT_PREFIX):
        return None
    measured, _, original = engine.removeprefix(_OCR_TEXT_PREFIX).partition(":")
    if not _is_image_ocr_engine(original):
        return None
    return {"1": True, "0": False}.get(measured)


def ocr_text_incomplete(engine: object) -> bool:
    """Whether an extraction engine label says that the reading of a picture or a page was stopped."""
    if not isinstance(engine, str):
        return False
    original = engine.removeprefix(_OCR_TEXT_PREFIX).partition(":")[2] if engine.startswith(_OCR_TEXT_PREFIX) else engine
    # The label's own format: OCR of a picture starts with Tesseract, and that of a PDF with its page reader.
    ocr = _is_image_ocr_engine(original) or original.startswith("pdfium+")
    return ocr and _INCOMPLETE_PART in original.split("+")


def with_incomplete_notice(text: str, pages: Sequence[int] = ()) -> str:
    """`text` as the page of an incomplete reading holds it: the notice, then the text there is.

    `pages` are the stopped pages of a document; without them the text is a picture's.
    """
    named = ", ".join(map(str, pages[:_NAMED_PAGES]))
    more = f" and {len(pages) - _NAMED_PAGES} more" if len(pages) > _NAMED_PAGES else ""
    stopped = f"the reading of page {named}{more} was stopped at its time limit" if pages else _PICTURE_STOPPED
    notice = f"{_NOTICE_OPENING}{stopped}{_NOTICE_END}"
    return f"{notice}\n\n{text}" if text else notice


def _is_notice(line: str) -> bool:
    return line.startswith(_NOTICE_OPENING) and line.endswith(_NOTICE_END)


def incomplete_reason(extracted: str) -> str | None:
    """What the notice at the start of `extracted` says was stopped, and what reads it again; None without a notice."""
    line = extracted.partition("\n")[0]
    return line.removeprefix(_NOTICE_OPENING).removesuffix("]") if _is_notice(line) else None


def notice_length(extracted: str) -> int:
    """How many characters of a page's extracted text are the notice and the gap after it, not the picture's words."""
    line, _, rest = extracted.partition("\n")
    return len(extracted) - len(rest.lstrip("\n")) if _is_notice(line) else 0


def without_notices(text: str) -> str:
    """`text` as a search reads it: without the lines that say a reading was stopped."""
    if _NOTICE_OPENING not in text and PAGE_NOTICE not in text:
        return text
    return "\n".join(line for line in text.split("\n") if line != PAGE_NOTICE and not _is_notice(line))

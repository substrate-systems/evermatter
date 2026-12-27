"""Script-first OCR over the Tesseract models this deployment installs.

Orientation and script detection (Tesseract OSD) runs first. The image is then read
with the installed script models for the detected script and with each installed
language pack written in that script (`multilingual-recall`, "OCR reads an image
with the installed models for its script"). Nothing here lists a language or a
script: each model's script comes from its own character set, and the installed set
is whatever the deployment put in the tessdata directory.

Each pass has a limit in processor time, and so has the whole picture (`_Budget`). A pass that
reaches it is ended (`ocr_process`), and a reading that lost a pass that way says it is incomplete.

Tesseract runs as a subprocess, so it inherits the media child's data-segment limit.
Its allocation failures reach us only on stderr, and Leptonica can report one with
exit status 0 and partial text, so this module reads stderr on every run.

Reading each model's script means reading every traineddata file (hundreds of MB), so
the result is cached in a small JSON file keyed by the tessdata directory's listing.
The Cloud image writes that file at build time; a personal install writes it on first
use and again whenever its packs change.
"""

from __future__ import annotations

import collections
import contextlib
import csv
import functools
import hashlib
import json
import logging
import os
import struct
import tempfile
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal

from . import ocr_process
from .ocr_facts import JOB_TIME, LARGER_LIMIT, LIMIT

log = logging.getLogger(__name__)

DEFAULT_LANGS_ENV = "EVERMATTER_OCR_DEFAULT_LANGS"
# A personal install may name models (`eng+Latin+Arabic`) that read every image together, once,
# in place of script detection: one combined pass reads mixed-script and photographed pages that
# detection misroutes (`multilingual-recall`, "A personal install can read every picture with one
# configured model list"). Unset, routing by script is unchanged; Cloud ignores it.
ALWAYS_LANGS_ENV = "EVERMATTER_OCR_ALWAYS_LANGS"
INVENTORY_ENV = "EVERMATTER_OCR_INVENTORY"
WORD_FLOOR_ENV = "EVERMATTER_OCR_WORD_CONFIDENCE_FLOOR"
# Tesseract reports a word's confidence on a 0-100 scale. A floor of 70 raised token precision
# by 0.25 (95% CI 0.11 to 0.42) for a recall loss of 0.03 on 16 images with reference
# transcriptions (measured 2026-11-01); 0 keeps every word.
DEFAULT_WORD_FLOOR = 70.0

# traineddata layout (tessdatamanager.h): an int32 entry count, then one int64
# offset per component, -1 when absent. These indexes are TessdataType values.
_LSTM = 17
_LSTM_UNICHARSET = 21
_LEGACY_UNICHARSET = 1
# Unicode script values that belong to no single script (UAX #24); Tesseract's
# unicharset uses the same names.
_NEUTRAL_SCRIPTS = frozenset({"Common", "Inherited"})
# Tesseract names a vertical-text model `<name>_vert` (tessdata naming scheme).
_VERTICAL_SUFFIX = "_vert"
# Page segmentation modes (tesseract --help-psm): 0 = OSD only, 3 = automatic
# layout, 5 = one uniform block of vertical text. Automatic layout misreads
# vertical CJK columns, so vertical models read a page as one vertical block.
_PSM_OSD = "0"
_PSM_AUTO = "3"
_PSM_VERTICAL = "5"
# The tokens Tesseract's libraries print on stderr when an allocation fails (Leptonica
# "malloc fail", std::bad_alloc). Looking for them anywhere in stderr is safe because
# Tesseract echoes only the arguments this module passes: its own temp file names and
# the deployment's tessdata paths, never a tenant's file name.
_ALLOCATOR_TOKENS = ("bad_alloc", "malloc", "calloc", "realloc")

# The limit of one pass over a page in seconds of processor time, whatever its models and its size: a small picture
# can hold as much text as a large one, and a hard script takes long with one model too. It is generous on purpose:
# one that is too late costs waiting time, once, and one that is too early costs text.
_PASS_SECONDS = 1800.0
# Script detection reads no text. Its own limit leaves the short way most of a pass when detection never ends.
_DETECTION_SECONDS = 300.0
# A picture has the time of two full passes, detection included.
_PICTURE_PASSES = 2
# The limit of a call that reads no picture, such as the list of the models.
_LISTING_SECONDS = 60.0


class OcrMemoryExhausted(MemoryError):
    """Tesseract could not allocate memory under the media child's data limit."""


class OcrUnavailable(Exception):
    """No Tesseract binary, or it cannot list its models."""


class OcrFailed(Exception):
    """Tesseract refused the input for a reason other than memory."""


class OcrStopped(OcrFailed):
    """A pass, or the whole picture, reached its limit."""

    def __init__(self, reason: str, *, of_job: bool = False) -> None:
        super().__init__(reason)
        #: The time that the media process gives one job ended, and not the picture's own limit.
        self.of_job = of_job
        #: The reading used the time of a whole pass or more, so another one would only use it again.
        self.used_up = False


@dataclass(frozen=True)
class ReadingStart:
    """What the job says about one reading: how it starts and how much time it has."""

    #: Why to skip the pass with all listed models and read with those of the detected script only: what cut the
    #: earlier readings (`ocr_facts.LIMIT`, `JOB_TIME` or `RESTARTS`). None for the full way.
    short: str | None = None
    #: The limits of this reading are this many times the usual ones. A reading that a person asked for has more.
    factor: int = 1
    #: Where the time for the reading ends, on the monotonic clock; None when nothing outside ends the job.
    until: float | None = None


class _Budget:
    """What one picture has used of its limit, over all its passes and script detection."""

    def __init__(self, start: ReadingStart) -> None:
        self._start = start
        self._one = _PASS_SECONDS * start.factor
        self._spent = 0.0
        #: What stopped a pass, detection included: the job's own time once that ended, else the picture's limit.
        self.stopped: str | None = None

    @property
    def used_up(self) -> bool:
        return self._spent >= self._one

    def run(self, cmd: str, args: list[str], most: float = _PASS_SECONDS) -> ocr_process.Finished:
        left = self._one * _PICTURE_PASSES - self._spent
        try:
            if left <= 0:
                raise OcrStopped("the picture's whole limit is spent")
            result = _run(cmd, args, ocr_process.Limit(min(most * self._start.factor, left), self._start.until))
        except OcrStopped as stop:
            if self.stopped != JOB_TIME:
                self.stopped = JOB_TIME if stop.of_job else LARGER_LIMIT if self._start.factor > 1 else LIMIT
            if isinstance(stop.__cause__, ocr_process.Stopped):
                self._spent += stop.__cause__.processor
            raise
        self._spent += result.processor
        return result


@dataclass(frozen=True)
class Model:
    #: The name Tesseract's `-l` takes, such as `jpn`, `Japanese` or `script/Latin`.
    name: str
    #: The script most of its letters are written in, from its own unicharset.
    script: str | None
    #: A script model reads every language of its script; a language pack, one language.
    is_script_model: bool
    vertical: bool

    @property
    def base(self) -> str:
        return self.name.rsplit("/", 1)[-1]


def _run(cmd: str, args: list[str], limit: ocr_process.Limit | None = None) -> ocr_process.Finished:
    """Run Tesseract on one thread within `limit`; without one, the limit of a call that reads no picture."""
    limit = limit or ocr_process.Limit(_LISTING_SECONDS)
    try:
        result = ocr_process.run([cmd, *args], limit, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    except FileNotFoundError as error:
        raise OcrUnavailable(f"Tesseract binary not found: {cmd}") from error
    except ocr_process.Stopped as stop:
        raise OcrStopped(f"Tesseract was {stop}", of_job=stop.of_job) from stop
    if any(token in result.stderr for token in _ALLOCATOR_TOKENS):
        raise OcrMemoryExhausted(f"Tesseract allocation failed: {result.stderr.strip()[-300:]}")
    if result.returncode != 0:
        raise OcrFailed(f"Tesseract exited {result.returncode}: {result.stderr.strip()[-300:]}")
    return result


def _plurality_script(path: Path) -> tuple[str | None, bool]:
    """Return (the script most of the model's letters use, whether it has an LSTM)."""
    data = path.read_bytes()
    (count,) = struct.unpack_from("<i", data, 0)
    offsets = struct.unpack_from(f"<{count}q", data, 4)
    has_lstm = count > _LSTM and offsets[_LSTM] != -1
    for index in (_LSTM_UNICHARSET, _LEGACY_UNICHARSET):
        if index >= count or offsets[index] == -1:
            continue
        start = offsets[index]
        end = min((offset for offset in offsets if offset > start), default=len(data))
        lines = data[start:end].decode("utf-8", "replace").splitlines()[1:]
        scripts: collections.Counter[str] = collections.Counter()
        for line in lines:
            fields = line.split(" ")
            # `<char> <props> [<metrics>] <script> ...`; metrics hold commas.
            if len(fields) < 3:
                continue
            script = fields[3] if "," in fields[2] and len(fields) > 3 else fields[2]
            # nosemgrep: ep-lexical-intent -- UAX #24 fixes these script values; unicharset data.
            if script not in _NEUTRAL_SCRIPTS:
                scripts[script] += 1
        top = scripts.most_common(1)
        return (top[0][0] if top else None), has_lstm
    return None, has_lstm


def _inventory_path() -> Path:
    configured = (os.environ.get(INVENTORY_ENV) or "").strip()
    return Path(configured) if configured else Path.home() / ".cache" / "exomem" / "ocr-inventory.json"


def _inventory_key(tessdata: Path, names: list[str]) -> str:
    """Name, size and mtime of each listed model: what changes when a pack changes."""
    entries = [str(tessdata)]
    for name in sorted(names):
        try:
            stat = (tessdata / f"{name}.traineddata").stat()
        except OSError:
            entries.append(f"{name} missing")
            continue
        entries.append(f"{name} {stat.st_size} {stat.st_mtime_ns}")
    return hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()


def _cached_models(path: Path, key: str) -> tuple[Model, ...] | None:
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
        if cached.get("key") != key:
            return None
        return tuple(Model(**entry) for entry in cached["models"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def _store_models(path: Path, key: str, models: tuple[Model, ...]) -> None:
    """Best effort: a read-only image or home only costs the next process a re-read."""
    temporary: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=path.parent, prefix=".ocr-inventory-", delete=False
        ) as handle:
            temporary = handle.name
            json.dump({"key": key, "models": [asdict(model) for model in models]}, handle)
        # Model names only, no secret: the Cloud image writes it as root at build time
        # and the cell's own user reads it.
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except OSError as error:
        if temporary is not None:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
        log.debug("OCR inventory cache not written to %s: %s", path, error)


def _listing(cmd: str) -> tuple[Path, list[str]] | None:
    """Tesseract's tessdata directory and model names, or None when it does not name the directory."""
    listing = _run(cmd, ["--list-langs"]).stdout.splitlines()
    if not listing or '"' not in listing[0]:
        return None  # Tesseract 4.x lists languages without their directory
    # The first line is `List of available languages in "<dir>/" (<n>):`.
    return Path(listing[0].split('"')[1]), [name for name in (line.strip() for line in listing[1:]) if name]


def tessdata_dir(cmd: str) -> Path | None:
    listed = _listing(cmd)
    return listed[0] if listed else None


@functools.lru_cache(maxsize=4)
def _inventory(cmd: str) -> tuple[Model, ...] | None:
    """The installed models, or None when this Tesseract cannot name its tessdata."""
    listed = _listing(cmd)
    if listed is None:
        return None
    tessdata, names = listed
    key = _inventory_key(tessdata, names)
    path = _inventory_path()
    cached = _cached_models(path, key)
    if cached is not None:
        return cached
    models: list[Model] = []
    for name in names:
        try:
            script, has_lstm = _plurality_script(tessdata / f"{name}.traineddata")
        except (OSError, struct.error):
            continue
        if not has_lstm:
            continue  # osd and legacy-only packs cannot read in the default LSTM mode
        models.append(
            Model(
                name=name,
                script=script,
                # Tesseract publishes script models under `script/` and names them
                # after their script, capitalised; language packs use lower-case codes.
                is_script_model=name.startswith("script/") or name[:1].isupper(),
                vertical=name.endswith(_VERTICAL_SUFFIX),
            )
        )
    _store_models(path, key, tuple(models))
    return tuple(models)


def installed_models(cmd: str) -> tuple[Model, ...] | None:
    return _inventory(cmd)


def _models_of(models: tuple[Model, ...], detected: str | None) -> list[Model]:
    """The models that read `detected`, as `passes_for` groups them; empty when none is known to."""
    if not detected:
        return []
    own = [m for m in models if m.is_script_model and m.base.startswith(detected)]
    # A name prefix also catches another script's model (`Han` -> `Hangul`); where
    # some models' own letters are the detected script, those are its models.
    own = [m for m in own if m.script == detected] or own
    scripts = {m.script for m in own if m.script} or {detected}
    return own + [m for m in models if not m.is_script_model and m.script in scripts]


def passes_for(models: tuple[Model, ...], detected: str | None) -> list[tuple[str | None, str]]:
    """The (languages, page segmentation mode) passes that read a page of `detected`.

    A script's models are named after it (`Japanese`, `Japanese_vert`; `HanS`,
    `HanT` for Han). Its language packs are the packs whose letters are mostly in
    the script those models read, so kanji-only text that OSD calls Han is read
    with the Japanese packs, and a Latin page never loads them.
    """
    chosen = _models_of(models, detected)
    if not chosen:
        # No script, or none installed for it: the deployment's default packs, or
        # Tesseract's own default when the deployment names none.
        named = set((os.environ.get(DEFAULT_LANGS_ENV) or "").split("+"))
        chosen = [m for m in models if m.name in named]
    if not chosen:
        return [(None, _PSM_AUTO)]
    return _passes(chosen)


def _passes(chosen: Sequence[Model]) -> list[tuple[str | None, str]]:
    plans: list[tuple[str | None, str]] = []
    horizontal = [m.name for m in chosen if not m.vertical]
    vertical = [m.name for m in chosen if m.vertical]
    if horizontal:
        plans.append(("+".join(horizontal), _PSM_AUTO))
    if vertical:
        plans.append(("+".join(vertical), _PSM_VERTICAL))
    return plans


def _detect_script(cmd: str, image: Path, budget: _Budget) -> str | None:
    try:
        result = budget.run(cmd, [str(image), "stdout", "--psm", _PSM_OSD], _DETECTION_SECONDS)
    except OcrFailed:
        return None  # too few characters, or no osd model: detection is inconclusive
    for line in result.stdout.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "Script" and value.strip():
            return value.strip()
    return None


@dataclass(frozen=True)
class OcrWord:
    #: Tesseract's own confidence for the word, 0-100.
    confidence: float
    text: str
    #: The word's box in the pixels of the image Tesseract read: left, top, width, height. None when unread.
    box: tuple[int, int, int, int] | None = None


@dataclass(frozen=True)
class OcrReading:
    """One pass of Tesseract: its own text, and each word it read with its confidence."""

    #: Tesseract's text output, in its own line layout and spacing.
    text: str
    #: Every word of `text` in reading order.
    words: tuple[OcrWord, ...]
    #: The `-l` models of the pass; None for Tesseract's own default.
    models: str | None = None
    #: What stopped a pass of this picture or left it out (`ocr_facts.LIMIT` and the others), so text may be missing.
    incomplete: str | None = None

    @property
    def confidence(self) -> float | None:
        """Mean word confidence; None when Tesseract read no word, so nothing was measured."""
        if not self.words:
            return None
        return sum(word.confidence for word in self.words) / len(self.words)

    def split(self, floor: float) -> tuple[str, str]:
        """`(kept, dropped)`: the text with the words under `floor` removed, and those words alone.

        Each word is removed from Tesseract's own text line, so the words that stay keep the
        spacing Tesseract measured, CJK included. A reading whose words cannot all be placed
        in that text, or a floor of 0, keeps the whole text: nothing is withheld that is not
        proven to be a low-confidence word.
        """
        if floor <= 0 or not self.words:
            return self.text, ""
        spans = self._spans()
        if spans is None:
            log.warning("OCR words do not align with Tesseract's text; keeping the whole text")
            return self.text, ""
        under = [span for word, span in zip(self.words, spans, strict=True) if word.confidence < floor]
        if not under:
            return self.text, ""
        over = [span for word, span in zip(self.words, spans, strict=True) if word.confidence >= floor]
        return _without_spans(self.text, under), _without_spans(self.text, over)

    def _spans(self) -> list[tuple[int, int]] | None:
        """Where each word sits in `text`, in reading order; None unless the words are all of it."""
        found = word_spans(self.text, [word.text for word in self.words])
        if found is None:
            return None
        spans: list[tuple[int, int]] = []
        previous_end = 0
        for start, end in found:
            # A mark right before the word belongs to it, so withholding the word withholds its mark.
            while start > previous_end and not self.text[start - 1].isspace():
                start -= 1
            spans.append((start, end))
            previous_end = end
        return spans


def word_spans(text: str, words: Sequence[str]) -> list[tuple[int, int]] | None:
    """Where each of `words` stands in `text`, the word alone, in reading order; None unless they are all of it.

    `text` is a pass's text, or that text with its withheld words removed, and `words` the words it still holds.
    """
    spans: list[tuple[int, int]] = []
    cursor = 0
    for word in words:
        while cursor < len(text) and _is_gap(text[cursor]):
            cursor += 1
        if not word or not text.startswith(word, cursor):
            return None
        spans.append((cursor, cursor + len(word)))
        cursor += len(word)
    return spans if all(_is_gap(ch) for ch in text[cursor:]) else None


def _is_gap(ch: str) -> bool:
    """Whether `ch` separates words: a space, or a format mark such as the RTL mark that
    Tesseract writes before an Arabic-script word in its text but not in its word list."""
    return ch.isspace() or unicodedata.category(ch) == "Cf"


def _without_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """`text` with the spans removed, each with the spaces after it; a line left empty goes.

    `spans` are ascending and each lies inside one line.
    """
    lines: list[str] = []
    offset = 0
    pending = 0
    for line in text.split("\n"):
        end = offset + len(line)
        pieces: list[str] = []
        cursor = offset
        while pending < len(spans) and spans[pending][0] < end:
            start, stop = spans[pending]
            pending += 1
            pieces.append(text[cursor:start])
            cursor = stop
            while cursor < end and text[cursor] in " \t":
                cursor += 1
        pieces.append(text[cursor:end])
        remaining = "".join(pieces).rstrip()
        if not all(_is_gap(ch) for ch in remaining) or not line.strip():
            lines.append(remaining)
        offset = end + 1
    # A paragraph that lost every line leaves two blank lines side by side.
    collapsed: list[str] = []
    for line in lines:
        if line or (collapsed and collapsed[-1]):
            collapsed.append(line)
    return "\n".join(collapsed).strip()


def word_floor() -> float:
    """The confidence under which a word is withheld from search (`WORD_FLOOR_ENV`)."""
    try:
        return float(os.environ.get(WORD_FLOOR_ENV, DEFAULT_WORD_FLOOR))
    except ValueError:
        return DEFAULT_WORD_FLOOR


def _read(cmd: str, image: Path, lang: str | None, psm: str, workdir: Path, budget: _Budget) -> OcrReading:
    """Read once: Tesseract's text and the confidence of each word in it."""
    base = workdir / f"pass-{psm}"
    # Space only at the gaps Tesseract measured; by default it spaces apart each CJK word.
    args = [str(image), str(base), "--psm", psm, "-c", "preserve_interword_spaces=1"]
    if lang:
        args[2:2] = ["-l", lang]
    budget.run(cmd, [*args, "txt", "tsv"])
    text = base.with_suffix(".txt").read_text(encoding="utf-8", errors="replace").strip()
    words: list[OcrWord] = []
    with base.with_suffix(".tsv").open(encoding="utf-8", errors="replace", newline="") as tsv:
        for row in csv.DictReader(tsv, delimiter="\t", quoting=csv.QUOTE_NONE):
            try:
                confidence = float(row.get("conf") or -1)
            except ValueError:
                continue
            word = (row.get("text") or "").strip()
            if confidence >= 0 and word:
                words.append(OcrWord(confidence, word, _box(row)))
    return OcrReading(text, tuple(words), lang)


def _box(row: dict[str, str]) -> tuple[int, int, int, int] | None:
    """A TSV row's word box (Tesseract's `left`, `top`, `width` and `height` columns), or None when one is unreadable."""
    try:
        box = tuple(int(row[column]) for column in ("left", "top", "width", "height"))
    except (KeyError, TypeError, ValueError):
        return None
    return box if all(value >= 0 for value in box) else None  # type: ignore[return-value]


@functools.lru_cache(maxsize=4)
def version(cmd: str) -> str | None:
    """The version Tesseract states on the first line of `--version` (`tesseract 5.3.0`); None when it states none."""
    try:
        first = _run(cmd, ["--version"]).stdout.strip().splitlines()
    except (OcrFailed, OcrUnavailable):
        return None
    fields = first[0].split() if first else []
    # The first token is the program's own name, a protocol token that the program fixes, not a word a person chose.
    named = len(fields) > 1 and fields[0].lower() == "tesseract"  # nosemgrep: ep-lexical-intent -- protocol token
    return fields[1].removeprefix("v") if named else None


@dataclass(frozen=True)
class AlwaysRead:
    """Whether the configured always-read list applies, resolved against the installed models.

    The one decision both `read_image` and the doctor read, so the doctor never reports a pass
    that OCR is not running.
    """

    #: Why the list does not apply; None when it does.
    ignored: Literal["unset", "cloud", "no-inventory", "none-readable"] | None
    #: Installed, horizontal models that read every picture together, by their `-l` names.
    reading: tuple[str, ...] = ()
    #: Listed names that match no installed model.
    missing: tuple[str, ...] = ()
    #: Installed models the list leaves out, which then read no picture; empty when it does not apply.
    unlisted: tuple[str, ...] = ()


def _listed_names() -> list[str]:
    return [name.strip() for name in (os.environ.get(ALWAYS_LANGS_ENV) or "").split("+") if name.strip()]


def reads_with_a_list() -> bool:
    """Whether this installation has a list of models for its pictures, asked without a look at the installed ones."""
    from .cloud_cell import cloud_mode_enabled

    return bool(_listed_names()) and not cloud_mode_enabled()


def always_read(models: tuple[Model, ...] | None) -> AlwaysRead:
    """Resolve `ALWAYS_LANGS_ENV` against the installed models.

    A listed name matches a model by its `-l` name or its base name, since distribution packages
    install script models as `script/<Name>`. Vertical models are left out: one combined pass reads
    in automatic layout, which misreads vertical columns. The list does not apply when it is unset,
    on a Cloud cell, without an inventory to check it against, or when none of its models can read;
    routing by script then stays.
    """
    from .cloud_cell import cloud_mode_enabled

    named = _listed_names()
    if not named:
        return AlwaysRead("unset")
    if cloud_mode_enabled():
        return AlwaysRead("cloud")
    if models is None:
        return AlwaysRead("no-inventory")
    matched = {n: next((m for m in models if n in (m.name, m.base)), None) for n in named}
    reading = tuple(dict.fromkeys(m.name for m in matched.values() if m is not None and not m.vertical))
    missing = tuple(n for n, m in matched.items() if m is None)
    if not reading:
        return AlwaysRead("none-readable", missing=missing)
    listed = {m.name for m in matched.values() if m is not None}
    return AlwaysRead(None, reading, missing, tuple(m.name for m in models if m.name not in listed))


def _short_passes(
    models: tuple[Model, ...], listed: Sequence[str], detected: str | None
) -> list[tuple[str | None, str]]:
    """The passes of the short way: the listed models of the detected script, else the installed ones of that script.

    The vertical models of the script read beside them, as they do without a list, which never holds one. When no
    installed model's name or letters match the detected script, the first listed model reads the picture.
    """
    # `Hangul` starts with `Han` and is another script's name; `HanS` is a name of `Han`.
    others = {
        m.name for m in models
        if detected and m.base.startswith(detected) and m.script != detected and m.base[len(detected):][:1].islower()
    }
    chosen = _models_of(tuple(m for m in models if m.name not in others), detected)
    horizontal = [m for m in chosen if not m.vertical]
    if not horizontal:
        return [(listed[0], _PSM_AUTO)]
    kept = [m for m in horizontal if m.name in listed] or horizontal
    return _passes([*kept, *(m for m in chosen if m.vertical)])


def _same_pass(plan: tuple[str | None, str], listed: Sequence[str]) -> bool:
    """Whether `plan` reads with exactly the models of the pass with all listed ones, in whatever order."""
    models, layout = plan
    return layout == _PSM_AUTO and models is not None and set(models.split("+")) == set(listed)


@contextlib.contextmanager
def working_folder() -> Iterator[str]:
    """A temporary folder for one picture. One that cannot be removed is logged and never hides how the reading ended."""
    folder = None
    try:
        # A program that outlives its end can hold the files.
        with tempfile.TemporaryDirectory(prefix="exomem-ocr-", ignore_cleanup_errors=True) as folder:
            yield folder
    finally:
        if folder is not None and os.path.lexists(folder):
            log.warning("a working folder of the picture reader could not be removed and may hold a copy of a picture: %s", folder)


def read_image(
    cmd: str, image: Path, *, combined: bool = True, start: ReadingStart | None = None
) -> OcrReading:
    """OCR one image file: detect its script, then read with that script's models.

    A script with vertical models gets a horizontal and a vertical pass, and the
    pass Tesseract is more confident in wins. For a picture (`combined`), a configured
    always-read list replaces detection with one combined pass over its installed models.

    When that combined pass reaches its limit, or `start` leaves it out, the picture is read by its
    script instead and the reading is incomplete, unless that is the same pass again: one that reached
    its limit is not repeated, and one that `start` left out is then whole. A reading that lost another
    pass to a limit is incomplete too. Raises `OcrStopped` when no pass ended within the limits, also when
    a later program failed or could not start.
    """
    start = start or ReadingStart()
    budget = _Budget(start)
    models = installed_models(cmd)
    always = always_read(models).reading if combined else ()  # empty unless the list applies
    readings: list[OcrReading] = []
    stopped: OcrStopped | None = None
    with working_folder() as tmp:
        if always and not start.short:
            try:
                return _read(cmd, image, "+".join(always), _PSM_AUTO, Path(tmp), budget)
            except OcrStopped as stop:
                log.warning("the pass with all listed models was stopped (%s); reading by script instead", stop)
                stopped = stop
        if models is None:
            # Without its tessdata directory the models' scripts cannot be read: one pass in
            # Tesseract's default language, as OCR read before script detection.
            plans: list[tuple[str | None, str]] = [(None, _PSM_AUTO)]
        else:
            try:
                detected = _detect_script(cmd, image, budget)
            except (OcrUnavailable, OSError) as failure:
                if stopped is None:
                    raise
                log.warning("script detection after a stopped pass failed (%s); reading without a script", failure)
                detected = None
            plans = _short_passes(models, always, detected) if always else passes_for(models, detected)
        if always and (stopped is not None or start.short in (LIMIT, JOB_TIME)) and _same_pass(plans[0], always):
            # The short way would repeat the stopped pass. Its vertical pass does not start without that one; where both
            # start and only the vertical one finishes, it is the best reading and is kept as an incomplete one.
            plans = []
        for lang, psm in plans:
            try:
                readings.append(_read(cmd, image, lang, psm, Path(tmp), budget))
            except OcrStopped as stop:
                log.warning("a pass over a picture was stopped (%s)", stop)
                stopped = stop
            except (OcrFailed, OcrUnavailable, OSError) as failure:
                if stopped is None:
                    raise
                log.warning("a pass after a stopped one failed (%s); the reading ends as stopped", failure)
    if not readings:
        end = stopped or OcrStopped(
            "the only pass for this picture reached its limit before", of_job=start.short == JOB_TIME
        )
        end.used_up = budget.used_up
        raise end
    # A pass that read no word has no confidence and ranks as 0.0, as it always did.
    best = max(readings, key=lambda reading: reading.confidence or 0.0)
    cut = budget.stopped
    if always and start.short and not _same_pass((best.models, _PSM_AUTO), always):
        cut = start.short
    return replace(best, incomplete=cut)

"""The second OCR reader: RapidOCR reads a picture again when Tesseract kept little of it.

Image OCR runs Tesseract's always-read pass first. This module then decides whether RapidOCR reads the
picture again (the gate), which text the sidecar keeps (the decision), and runs the reader in one warm
reader process per media child (`ocr_second_reader_process`) with limits that work on every platform.
Everything it measures or chooses lives in the pinned `ocr-second-reader` entry of `media_models.json`;
the setting `EVERMATTER_OCR_SECOND_READER` only turns the reader on, off or narrower. The design is the
OpenSpec change `add-ocr-second-reader`.
"""

from __future__ import annotations

import atexit
import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import math
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from . import embedding_backend, media_models, ocr_models, text_scripts
from .cloud_cell import cloud_mode_enabled

log = logging.getLogger(__name__)

SETTING_ENV = "EVERMATTER_OCR_SECOND_READER"
KIND = "ocr-second-reader"
#: The extra that installs the pinned RapidOCR; named in every message that asks for it.
EXTRA = "ocr-second-reader"
#: A reply line longer than this is malformed. A picture's regions are text and scores, far below it.
MAX_REPLY_BYTES = 4 * 1024 * 1024
_HASH_BLOCK = 8 << 20

Outcome = Literal["replaced", "kept", "stopped"]
# The three label forms are fixed by the extraction engine label contract, not data a customer configures.
_OUTCOME_SUFFIX: dict[str, str] = {"replaced": "", "kept": "-kept", "stopped": "-stopped"}


def load_entry() -> dict[str, Any]:
    """The pinned entry, read from data on every call; it checks its licence sources."""
    return media_models.model_spec(KIND)


# --- The setting ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Setting:
    #: Whether the setting turns the reader on for some script.
    on: bool
    #: The entry's recognisers that the setting enables, in the entry's order.
    names: tuple[str, ...]
    #: Values the setting names that the entry does not ship.
    unshipped: tuple[str, ...] = ()


def _requested(raw: str | None) -> bool:
    """False for an unset or `off` setting. It needs no entry, so a picture on an install with the reader off never loads one."""
    return (raw or "").strip().lower() not in ("", "off")


def parse_setting(raw: str | None, shipped: Iterable[str]) -> Setting:
    """`off` or unset is off, `on` enables every recogniser the entry ships, a list enables those it names."""
    shipped = tuple(shipped)
    value = (raw or "").strip().lower()
    if not _requested(raw):
        return Setting(False, ())
    if value == "on":
        return Setting(bool(shipped), shipped)
    named = tuple(dict.fromkeys(part.strip() for part in value.split(",") if part.strip()))
    names = tuple(name for name in shipped if name in named)
    return Setting(bool(names), names, tuple(name for name in named if name not in shipped))


def configured_setting(entry: Mapping[str, Any], env: Mapping[str, str] | None = None) -> Setting:
    """The setting as set in `env` (the process environment by default), before any Cloud override."""
    values = os.environ if env is None else env
    return parse_setting(values.get(SETTING_ENV), entry["recognisers"])


# --- The version token and the label ---------------------------------------------------------------


def version_token(entry: Mapping[str, Any], scripts: Iterable[str], word_floor: float) -> str:
    """First eight hex digits of a SHA-256 over what decides the second reader's output.

    The inputs are the RapidOCR version, the detector and the enabled recognisers with their model
    SHA-256 values and values, the `decision` group, the enabled scripts and the word floor. The limits
    (timeout, threads) do not change a text, so they stay out. The token is
    computed, never stored, so no copy can fall out of step with the entry.
    """
    names = sorted(scripts)
    material = {
        "rapidocr": entry["rapidocr"],
        "recognisers": {name: entry["recognisers"][name] for name in names},
        "decision": entry["decision"],
        "scripts": names,
        "word_floor": word_floor,
    }
    canonical = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()[:8]


def engine_label(token: str, outcome: Outcome) -> str:
    """The OCR part of the extraction engine label for a picture that the second reader read."""
    return f"tesseract+rapidocr-{token}{_OUTCOME_SUFFIX[outcome]}"


# --- Whether the reader can run -----------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    """Why the second reader, or one recogniser, cannot run, in words that name what to change.

    `start` is the media child's own verdict after a failed process start; the doctor's check starts nothing.
    """

    cause: Literal["extra", "version", "model-file", "artifact", "start", "always-read", "cloud"]
    detail: str


@dataclass(frozen=True)
class Readiness:
    #: The enabled recognisers whose models are in place and verified.
    runnable: tuple[str, ...]
    problems: tuple[Problem, ...] = ()
    #: The reader process's configuration; None when nothing can run.
    init: dict[str, Any] | None = None


#: The modules the reader process imports besides RapidOCR; the extra installs both.
_RUNTIME_MODULES = ("onnxruntime", "cv2")


def _missing_runtime_modules() -> list[str]:
    """The runtime modules that are not installed, found without importing them."""
    return [name for name in _RUNTIME_MODULES if importlib.util.find_spec(name) is None]


def _installed_package() -> tuple[Path, str] | None:
    """The installed RapidOCR package directory and version, found without importing it; None when absent."""
    spec = importlib.util.find_spec("rapidocr")
    if spec is None or not spec.submodule_search_locations:
        return None
    try:
        version = importlib.metadata.version("rapidocr")
    except importlib.metadata.PackageNotFoundError:
        return None
    return Path(next(iter(spec.submodule_search_locations))), version


def _sha256(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while block := handle.read(_HASH_BLOCK):
                digest.update(block)
    except OSError:
        return None
    return digest.hexdigest()


def _file_problem(label: str, path: Path, expected: str) -> Problem | None:
    actual = _sha256(path)
    if actual == expected:
        return None
    return Problem("model-file", f"{label} {path.name} is missing" if actual is None else f"{label} {path.name} differs from the entry's SHA-256")


def _artifact_root(entry: Mapping[str, Any], acquire: bool) -> Path:
    """Where the served artifact is installed; acquires it first when `acquire`, else only reports it."""
    if "artifact" not in entry:
        raise embedding_backend.ModelFilesUnavailable("the entry ships no served artifact")
    model = media_models.ensure_media_model(KIND) if acquire else media_models.cached_media_model(KIND)
    if model is None:
        raise embedding_backend.ModelFilesUnavailable("no copy is in the artifact directory")
    return model.root


def check_runtime(entry: Mapping[str, Any], names: Iterable[str], *, acquire: bool = True) -> Readiness:
    """Check the RapidOCR package, its model files and the Cyrillic artifact for the enabled recognisers.

    A wrong package or wheel model file stops the whole reader, because the detector and the values
    were measured on those bytes. A missing artifact stops only the recognisers that read from it.
    The one thing that may download is the served artifact, through `media_models.ensure_media_model`,
    and only when `acquire` is true; the doctor passes false.
    """
    names = tuple(names)
    pinned = entry["rapidocr"]["version"]
    installed = _installed_package()
    if installed is None:
        return Readiness((), (Problem("extra", f"RapidOCR is not installed; install the `{EXTRA}` extra"),))
    package, version = installed
    if version != pinned:
        return Readiness(
            (), (Problem("version", f"RapidOCR {version} is installed and the entry pins {pinned}; install the `{EXTRA}` extra"),)
        )
    missing = _missing_runtime_modules()
    if missing:
        return Readiness((), (Problem("extra", f"RapidOCR's runtime modules are missing ({', '.join(missing)}); install the `{EXTRA}` extra"),))
    bundled = package / "models"
    detector = entry["rapidocr"]["detector"]
    recognisers = entry["recognisers"]
    wheel_files = [("the detector", bundled / detector["file"], detector["sha256"])] + [
        (f"the {name} recogniser", bundled / recognisers[name]["model"]["file"], recognisers[name]["model"]["sha256"])
        for name in names
        if recognisers[name]["model"]["origin"] == "rapidocr"
    ]
    wheel_problems = [problem for problem in (_file_problem(*file) for file in wheel_files) if problem is not None]
    if wheel_problems:
        return Readiness((), tuple(wheel_problems))
    config: dict[str, Any] = {
        "detector": str(bundled / detector["file"]),
        "side_limit": entry["decision"]["side_limit"],
        "threads": entry["threads"],
        "recognisers": {},
    }
    runnable: list[str] = []
    problems: list[Problem] = []
    artifact: Path | Problem | None = None
    for name in names:
        rec = recognisers[name]
        model, characters = bundled / rec["model"]["file"], None
        if rec["model"]["origin"] == "artifact":
            if artifact is None:
                try:
                    artifact = _artifact_root(entry, acquire)
                except (embedding_backend.ModelFilesUnavailable, OSError, ValueError) as error:
                    artifact = Problem("artifact", f"the served artifact is not installed ({error}); the {name} recogniser does not run")
                    problems.append(artifact)
            if isinstance(artifact, Problem):
                continue
            model, characters = artifact / rec["model"]["file"], artifact / rec["characters"]["file"]
            artifact_problems = [
                problem
                for problem in (
                    _file_problem(f"the {name} recogniser", model, rec["model"]["sha256"]),
                    _file_problem(f"the {name} character list", characters, rec["characters"]["sha256"]),
                )
                if problem is not None
            ]
            if artifact_problems:
                problems.extend(artifact_problems)
                continue
        config["recognisers"][name] = {
            "model": str(model),
            "characters": None if characters is None else str(characters),
            **rec["rapidocr"],
        }
        runnable.append(name)
    return Readiness(tuple(runnable), tuple(problems), config if runnable else None)


# --- The gate and the decision ------------------------------------------------------------------


def kept_share(reading: ocr_models.OcrReading, word_floor: float) -> float | None:
    """The share of Tesseract's words at or above the word floor; None when it read no word."""
    if not reading.words:
        return None
    return sum(word.confidence >= word_floor for word in reading.words) / len(reading.words)


def gate(reading: ocr_models.OcrReading, word_floor: float, entry: Mapping[str, Any], names: Iterable[str]) -> tuple[str, ...]:
    """The enabled recognisers whose threshold is above the kept share; none for a picture with no word."""
    share = kept_share(reading, word_floor)
    if share is None:
        return ()
    return tuple(name for name in names if share < entry["recognisers"][name]["threshold"])


@dataclass(frozen=True)
class Region:
    text: str
    score: float


@dataclass(frozen=True)
class Candidate:
    name: str
    #: The regions at or above the region floor, one per line, in the detector's order.
    text: str
    #: Length-weighted mean score of those regions.
    score: float


def confident_text(regions: Iterable[Region], region_floor: float) -> Candidate | None:
    """The regions at or above `region_floor` as one text and their length-weighted mean score."""
    kept = [(region.text.strip(), region.score) for region in regions if region.score >= region_floor]
    kept = [(text, score) for text, score in kept if text]
    weight = sum(len(text) for text, _ in kept)
    if not weight:
        return None
    return Candidate("", "\n".join(text for text, _ in kept), sum(len(text) * score for text, score in kept) / weight)


def decide(
    reading: ocr_models.OcrReading, regions: Mapping[str, list[Region]], entry: Mapping[str, Any]
) -> Candidate | None:
    """The candidate whose confident text replaces Tesseract's, or None when Tesseract's text stays.

    A candidate must be mostly its recogniser's script, pass the recogniser's guard, and Tesseract's whole
    reading must be mostly that script, mostly a script the entry lets the recogniser replace, or hold no
    letter. The highest score among the candidates that may replace wins. Han counts as Japanese only
    with enough kana, so the entry's script codes are the ISO 15924 codes of `text_scripts`.
    """
    decision = entry["decision"]
    tesseract = text_scripts.main_script(
        text_scripts.with_japanese(text_scripts.letter_counts(reading.text), decision["kana_share"])
    )
    best: Candidate | None = None
    for name, found in regions.items():
        rec = entry["recognisers"][name]
        candidate = confident_text(found, decision["region_floor"])
        if candidate is None:
            continue
        counts = text_scripts.with_japanese(text_scripts.letter_counts(candidate.text), decision["kana_share"])
        if text_scripts.main_script(counts) != rec["script"]:
            continue
        if counts.get(rec["script"], 0) < rec["guard"]["min_letters"] or candidate.score < rec["guard"]["min_score"]:
            continue
        if tesseract is not None and tesseract != rec["script"] and tesseract not in rec["replaceable_scripts"]:
            continue
        if best is None or candidate.score > best.score:
            best = Candidate(name, candidate.text, candidate.score)
    return best


# --- The reader process ---------------------------------------------------------------------------


class ReaderStopped(Exception):
    """A read ended without regions: the timeout passed, the process failed or its reply was malformed."""

    def __init__(self, cause: Literal["timeout", "exit", "malformed", "error"], detail: str = "") -> None:
        super().__init__(f"{cause}: {detail}" if detail else cause)
        self.cause = cause


def _reader_command() -> list[str]:
    return [sys.executable, "-m", "evermatter.ocr_second_reader_process"]


class _Process:
    """One reader process and the thread that moves its reply lines to a queue.

    A thread and a queue give a timeout that works on every platform, where a pipe read has none.
    """

    def __init__(self, command: list[str]) -> None:
        self._process = subprocess.Popen(  # noqa: S603 - fixed interpreter and module, or a test's stand-in
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        threading.Thread(target=self._pump, name="ocr-second-reader-replies", daemon=True).start()

    def _pump(self) -> None:
        stdout = self._process.stdout
        assert stdout is not None
        try:
            while True:
                line = stdout.readline(MAX_REPLY_BYTES + 1)
                self._lines.put(line or None)  # None marks the end of the stream
                if not line or len(line) > MAX_REPLY_BYTES:
                    return
        finally:
            stdout.close()  # only this thread touches the stream, so a kill from another thread never waits on it

    def ask(self, request: Mapping[str, Any], deadline: float) -> dict[str, Any]:
        """Send one request line and return its reply object; any failure kills the process and stops the read."""
        try:
            stdin = self._process.stdin
            assert stdin is not None
            stdin.write(json.dumps(request, separators=(",", ":")).encode("ascii") + b"\n")
            stdin.flush()
            return self._reply(deadline)
        except (BrokenPipeError, OSError) as error:
            self.kill()
            raise ReaderStopped("exit", f"the reader process closed its input: {error}") from error
        except ReaderStopped:
            self.kill()
            raise

    def _reply(self, deadline: float) -> dict[str, Any]:
        try:
            line = self._lines.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            raise ReaderStopped("timeout", "the read passed its timeout") from None
        if line is None:
            raise ReaderStopped("exit", f"the reader process exited with code {self._process.poll()}")
        if len(line) > MAX_REPLY_BYTES or not line.endswith(b"\n"):
            raise ReaderStopped("malformed", "the reply is longer than the limit")
        try:
            reply = json.loads(line)
        except ValueError as error:
            raise ReaderStopped("malformed", "the reply is not JSON") from error
        if not isinstance(reply, dict):
            raise ReaderStopped("malformed", "the reply is not an object")
        if "error" in reply:  # nosemgrep: ep-lexical-intent -- a key of the reader process's own JSON reply protocol
            raise ReaderStopped("error", str(reply["error"])[:300])
        return reply

    def kill(self) -> None:
        if self._process.poll() is None:
            self._process.kill()
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            log.warning("the second reader's process did not exit after a kill")
        self._close_input()

    def _close_input(self) -> None:
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
        except OSError:
            pass  # the process is gone, so there is no buffered request left to flush

    def close(self) -> None:
        """End the process the polite way: closing its input makes it exit; a stuck one is killed."""
        self._close_input()
        try:
            self._process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.kill()


def _checked_regions(reply: Mapping[str, Any], asked: tuple[str, ...]) -> dict[str, list[Region]]:
    """The reply's regions when they are a list of `{text, score}` for each recogniser asked, else a malformed stop."""
    found = reply.get("regions")
    if not isinstance(found, dict) or set(found) != set(asked):
        raise ReaderStopped("malformed", "the reply holds no regions for the recognisers asked")
    checked: dict[str, list[Region]] = {}
    for name, items in found.items():
        if not isinstance(items, list):
            raise ReaderStopped("malformed", f"the {name} regions are not a list")
        regions = []
        for item in items:
            text = item.get("text") if isinstance(item, dict) else None
            score = item.get("score") if isinstance(item, dict) else None
            if not isinstance(text, str) or isinstance(score, bool) or not isinstance(score, int | float) or not math.isfinite(score):
                raise ReaderStopped("malformed", f"a {name} region has no text and score")
            regions.append(Region(text, float(score)))
        checked[name] = regions
    return checked


@dataclass
class _Session:
    """What one media child keeps: the verdict on whether the reader can run, and the warm process."""

    readiness: Readiness | None = None
    checked_at: float = 0.0
    process: _Process | None = None


#: A verdict that holds a problem is asked again after this long, so installing the extra or the artifact,
#: or a failed start, needs no restart of the media child.
_RECHECK_SECONDS = 60.0
_lock = threading.Lock()
_session = _Session()
_atexit_registered = False


class ReaderUnavailable(Exception):
    """The reader process could not start: it did not spawn, load its models in time, or say it was ready."""


def shutdown() -> None:
    """Stop the reader process and forget the verdict; the next gated picture starts afresh."""
    with _lock:
        _shutdown_locked()


def _shutdown_locked() -> None:
    global _session
    if _session.process is not None:
        _session.process.close()
    _session = _Session()


def _readiness_locked(entry: Mapping[str, Any], names: tuple[str, ...]) -> Readiness:
    now = time.monotonic()
    current = _session.readiness
    if current is not None and (not current.problems or now - _session.checked_at < _RECHECK_SECONDS):
        return current
    fresh = check_runtime(entry, names)
    if current is not None and fresh.runnable != current.runnable and _session.process is not None:
        _session.process.close()  # the warm process holds the models of the old set
        _session.process = None
    _session.readiness, _session.checked_at = fresh, now
    return fresh


def _start_locked(entry: Mapping[str, Any], readiness: Readiness, deadline: float) -> None:
    """Start the reader process within its own timeout, separate from a picture's read timeout, and by `deadline`."""
    global _atexit_registered
    assert readiness.init is not None
    process: _Process | None = None
    try:
        process = _Process(_reader_command())
        ready = process.ask(readiness.init, min(deadline, time.monotonic() + entry["start_timeout_seconds"]))
        if ready.get("ready") is not True:
            raise ReaderStopped("malformed", "the start reply does not say the reader is ready")
    except (ReaderStopped, OSError) as error:
        if process is not None:
            process.kill()
        raise ReaderUnavailable(str(error)) from error
    _session.process = process
    if not _atexit_registered:
        atexit.register(shutdown)
        _atexit_registered = True


def _read_locked(
    entry: Mapping[str, Any], readiness: Readiness, image: Path, names: tuple[str, ...], deadline: float
) -> dict[str, list[Region]]:
    if _session.process is None:
        _start_locked(entry, readiness, deadline)
    process = _session.process
    assert process is not None
    try:
        until = min(deadline, time.monotonic() + entry["timeout_seconds"])
        reply = process.ask({"image": str(image), "recognisers": list(names)}, until)
        return _checked_regions(reply, names)
    except ReaderStopped:
        process.kill()
        _session.process = None  # the next gated picture starts a new reader process
        raise


# --- What image OCR calls -----------------------------------------------------------------------


@dataclass(frozen=True)
class SecondRead:
    #: The OCR part of the extraction engine label.
    engine: str
    #: The winner's confident text; None when Tesseract's text stays.
    text: str | None


def read_again(
    reading: ocr_models.OcrReading, image: Path, *, tesseract_cmd: str | None, scene_frame: bool = False,
    deadline: float = math.inf,
) -> SecondRead | None:
    """Read `image` with the second reader when the gate passes, or None when the picture is not gated.

    `reading` is the always-read pass's reading of `image`. None means the picture keeps Tesseract's text and
    the label `tesseract`: the reader is off, on a Cloud cell, cannot run, failed, or the picture is a scene
    frame, one the always-read pass did not read, or one Tesseract read well enough. The second reader only
    adds text, so nothing it raises fails the picture. `deadline`, on the monotonic clock, is where the
    picture's whole limit ends; the reader's own timeouts apply inside it.
    """
    if time.monotonic() >= deadline or scene_frame or not _requested(os.environ.get(SETTING_ENV)) or cloud_mode_enabled():
        return None
    try:
        return _read_again(reading, image, tesseract_cmd, deadline)
    except Exception as error:  # noqa: BLE001 - the picture already holds Tesseract's text; no fault here may fail its job
        log.warning("the second OCR reader failed (%s: %s); the picture keeps Tesseract's text", type(error).__name__, error)
        log.debug("the second OCR reader's failure", exc_info=True)
        return None


def _read_again(
    reading: ocr_models.OcrReading, image: Path, tesseract_cmd: str | None, deadline: float
) -> SecondRead | None:
    entry = load_entry()
    setting = configured_setting(entry)
    word_floor = ocr_models.word_floor()
    selected = gate(reading, word_floor, entry, setting.names)
    if not selected:
        return None
    # A picture that OCR routed by script was not the pass the thresholds were set on.
    if tesseract_cmd is None or ocr_models.always_read(ocr_models.installed_models(tesseract_cmd)).ignored is not None:
        return None
    with _lock:
        readiness = _readiness_locked(entry, setting.names)
        selected = tuple(name for name in selected if name in readiness.runnable)
        if not selected:
            return None
        token = version_token(entry, readiness.runnable, word_floor)
        try:
            regions = _read_locked(entry, readiness, image, selected, deadline)
        except ReaderUnavailable as unavailable:
            # The reader cannot run here, so the label does not name it, and the next check waits for the recheck time.
            log.warning("the second OCR reader did not start (%s); pictures keep Tesseract's text", unavailable)
            _session.readiness = Readiness((), (Problem("start", f"the reader process did not start ({unavailable})"),))
            _session.checked_at = time.monotonic()
            return None
        except ReaderStopped as stop:
            log.warning("the second OCR reader stopped (%s); the picture keeps Tesseract's text", stop)
            return SecondRead(engine_label(token, "stopped"), None)
    winner = decide(reading, regions, entry)
    if winner is None:
        return SecondRead(engine_label(token, "kept"), None)
    return SecondRead(engine_label(token, "replaced"), winner.text)


# --- The doctor ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Diagnosis:
    #: The raw setting value, for the report.
    value: str
    on: bool
    #: The enabled scripts: the entry's recognisers that the setting names.
    scripts: tuple[str, ...]
    unshipped: tuple[str, ...]
    runnable: tuple[str, ...]
    problems: tuple[Problem, ...]


def _always_read_ignored(tesseract_cmd: str) -> str | None:
    """Why the always-read list does not apply, or None when it does."""
    try:
        return ocr_models.always_read(ocr_models.installed_models(tesseract_cmd)).ignored
    except (ocr_models.OcrUnavailable, ocr_models.OcrFailed, OSError, subprocess.SubprocessError):
        return "no-inventory"  # Tesseract could not list its models, so the list cannot be applied


def fetch_models() -> tuple[str, ...] | None:
    """Fetch the served artifact that the enabled recognisers need, for `evermatter warm`; None when nothing is enabled.

    It returns the recognisers that can run and raises `RuntimeError` naming every problem, so warm
    reports a failure instead of a skip. A Cloud cell ignores the setting, so it fetches nothing there.
    """
    entry = load_entry()
    setting = configured_setting(entry)
    if not setting.names or cloud_mode_enabled(os.environ):
        return None
    readiness = check_runtime(entry, setting.names)
    if readiness.problems:
        raise RuntimeError("; ".join(problem.detail for problem in readiness.problems))
    return readiness.runnable


def diagnose(env: Mapping[str, str] | None = None, tesseract_cmd: str | None = None) -> Diagnosis | None:
    """Whether the second reader can run here, and why not; None when the setting is unset or off.

    The check hashes the model files and downloads nothing, so it is for the doctor.
    """
    values = os.environ if env is None else env
    entry = load_entry()
    setting = configured_setting(entry, values)
    if not setting.on and not setting.unshipped:
        return None
    problems: list[Problem] = []
    if cloud_mode_enabled(values):
        problems.append(Problem("cloud", "a Cloud cell ignores the setting"))
    runtime = check_runtime(entry, setting.names, acquire=False) if setting.names else Readiness(())
    problems.extend(runtime.problems)
    ignored = "no-tesseract" if tesseract_cmd is None else _always_read_ignored(tesseract_cmd)
    if ignored is not None:
        problems.append(
            Problem("always-read", f"the always-read list does not apply ({ignored}); set {ocr_models.ALWAYS_LANGS_ENV} to the installed models")
        )
    return Diagnosis((values.get(SETTING_ENV) or "").strip(), setting.on, setting.names, setting.unshipped, runtime.runnable, tuple(problems))

"""The limits of reading one picture: how a pass ends, what the page keeps, and what the next try does.

Processor time is injected (`Clockwork`), so a crowded machine makes these tests slower and never fails them.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from _identity_pdf import make_pdf

from evermatter import (
    commands,
    extract,
    media_jobs,
    media_processing,
    media_worker,
    ocr_facts,
    ocr_models,
    ocr_process,
    ocr_second_reader,
    preserve,
    semantic_segments,
)
from evermatter.find import find
from evermatter.ocr_facts import (
    OcrFacts,
    engine_with_ocr_text,
    ocr_text_available,
    ocr_text_incomplete,
)
from evermatter.vault import parse_frontmatter

posix = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in programs and their signals are POSIX")

# Starts a child of its own, writes both process numbers, then works for ever, as the child does.
_ENDLESS = """
import os, pathlib, subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "while True: pass"])
pathlib.Path(sys.argv[1]).write_text(f"{os.getpid()} {child.pid}")
while True: pass
"""


def _gone(pid: int) -> bool:
    """Whether the process has ended; one that its new parent has not collected yet has ended too."""
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            return True
        time.sleep(0.05)
    return False


class Clockwork(ocr_process._Posix):
    """Real processes whose processor time is `spent(process, look)` instead of what the machine gave them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, spent) -> None:
        self._spent = spent
        self._looks: dict[int, int] = {}
        self.pids: list[int] = []
        monkeypatch.setattr(ocr_process, "_platform", lambda: self)
        monkeypatch.setattr(ocr_process, "_POLL_SECONDS", 0.01)

    def started(self, process, limit) -> None:
        self.pids.append(process.pid)

    def processor_seconds(self, process) -> float | None:
        look = self._looks[process.pid] = self._looks.get(process.pid, 0) + 1
        return self._spent(process, look)


@posix
def test_a_program_that_never_ends_is_ended_at_its_limit_with_its_child(tmp_path: Path) -> None:
    # Real processor time: a crowded machine only takes longer to spend it.
    pids = tmp_path / "pids"

    with pytest.raises(ocr_process.Stopped, match="its limit") as stopped:
        ocr_process.run([sys.executable, "-c", _ENDLESS, str(pids)], ocr_process.Limit(1.0))

    assert stopped.value.processor >= 1.0
    assert all(_gone(int(pid)) for pid in pids.read_text().split())


_WAITS = [sys.executable, "-c", "import time; time.sleep(600)"]


@posix
@pytest.mark.parametrize("measured", [2.0, None], ids=["no growth", "nobody can measure it"])
def test_a_program_that_does_no_work_over_many_looks_is_ended(monkeypatch: pytest.MonkeyPatch, measured) -> None:
    looks: list[int] = []
    clockwork = Clockwork(monkeypatch, lambda _process, look: looks.append(look) or measured)
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 20)

    with pytest.raises(ocr_process.Stopped, match="did no work"):
        ocr_process.run(_WAITS, ocr_process.Limit(1800))

    assert len(looks) == (21 if measured else 20)  # the first look saw work where there was a measure
    assert _gone(clockwork.pids[0])


@posix
def test_a_slow_program_that_works_is_never_ended_early(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    done = tmp_path / "done"

    def spent(_process, look: int) -> float:
        if look == 200:
            done.touch()
        return look // 19 * 0.01  # it gets a slice of the processor only once in 19 looks

    Clockwork(monkeypatch, spent)
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 20)
    program = f"import pathlib, time\nwhile not pathlib.Path({str(done)!r}).exists(): time.sleep(0.01)\nprint('read')"

    finished = ocr_process.run([sys.executable, "-c", program], ocr_process.Limit(60))

    assert (finished.returncode, finished.stdout) == (0, "read\n")


@posix
def test_the_end_of_the_jobs_own_time_ends_a_program_that_works(monkeypatch: pytest.MonkeyPatch) -> None:
    clockwork = Clockwork(monkeypatch, lambda _process, look: look * 0.01)

    with pytest.raises(ocr_process.Stopped, match="the time that its job has"):
        ocr_process.run(_WAITS, ocr_process.Limit(1800, until=time.monotonic()))

    assert _gone(clockwork.pids[0])


@posix
def test_a_stop_of_the_caller_leaves_no_program_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(_process, _look: int) -> float:
        raise KeyboardInterrupt

    clockwork = Clockwork(monkeypatch, interrupted)

    with pytest.raises(KeyboardInterrupt):
        ocr_process.run(_WAITS, ocr_process.Limit(1800))

    assert _gone(clockwork.pids[0])


@posix
@pytest.mark.parametrize(("already", "expected"), [(0, 10), (10, 10), (13, 13)])
def test_a_reading_runs_at_low_priority_and_is_never_lowered_twice(already: int, expected: int) -> None:
    if os.getpriority(os.PRIO_PROCESS, 0):
        pytest.skip("the test process itself runs at a changed priority")
    # The priority is set on the running program, so the program waits for it.
    reading = (
        "import os, time\n"
        "time.sleep(0.3)\n"
        "while os.getpriority(os.PRIO_PROCESS, 0) < 10: time.sleep(0.05)\n"
        "print(os.getpriority(os.PRIO_PROCESS, 0))"
    )
    program = (
        "import sys; from evermatter import ocr_process; "
        f"print(ocr_process.run([sys.executable, '-c', {reading!r}], ocr_process.Limit(20)).stdout.strip())"
    )

    ran = subprocess.run(["nice", "-n", str(already), sys.executable, "-c", program], capture_output=True, text=True, check=True)

    assert int(ran.stdout) == expected


def test_windows_lowers_measures_and_ends_a_reading_its_own_way(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    killed: list[bool] = []

    def times(_handle, _created, _ended, kernel, user) -> int:
        kernel._obj.value, user._obj.value = 15_000_000, 5_000_000  # 1.5 s and 0.5 s
        return 1

    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace(GetProcessTimes=times)), raising=False)
    monkeypatch.setattr(ocr_process.subprocess, "run", lambda command, **_options: calls.append(command))
    process = SimpleNamespace(pid=4321, _handle=7, kill=lambda: killed.append(True))
    windows = ocr_process._Windows()

    assert windows.options() == {"creationflags": 0x00004000}  # BELOW_NORMAL_PRIORITY_CLASS
    assert windows.processor_seconds(process) == 2.0
    windows.end(process)
    assert calls == [["taskkill", "/T", "/F", "/PID", "4321"]]
    assert killed == [True]


def test_the_process_list_of_a_system_without_proc_is_read() -> None:
    table = ocr_process._table_from_ps("  1     0   0:01.50\n 20     1  1:02:03\n 30    20  2-00:00:01\nbroken line\n")

    assert table == {1: (0, 1.5), 20: (1, 3723.0), 30: (20, 172801.0)}
    assert ocr_process._descendants(table, 1) == [20, 30]


# --- One picture ---------------------------------------------------------------------------------

# A Tesseract with a tessdata directory. `modes` names what each pass does: one line `<models> <mode>`, where a
# pass that no line names reads. It logs each call and the thread limit it was given.
_TESSERACT = r'''
import os, pathlib, sys, time
args = sys.argv[1:]
here = pathlib.Path(__file__).parent
if args == ["--list-langs"]:
    print((here / "listing").read_text())
    sys.exit(0)
if args == ["--version"]:
    print("tesseract 5.3.0")
    sys.exit(0)
osd = args[args.index("--psm") + 1] == "0"
models = "osd" if osd else args[args.index("-l") + 1] if "-l" in args else "default"
with open(here / "calls", "a") as calls:
    calls.write(f"{models} {os.environ.get('OMP_THREAD_LIMIT')}" + chr(10))
modes = dict(line.rsplit(" ", 1) for line in (here / "modes").read_text().splitlines())
mode = modes.get(models, "reads")
if mode in ("works", "hangs"):
    time.sleep(600)
while mode == "heavy" and not (here / "looked").exists():
    time.sleep(0.01)
if osd:
    print("Script: Latin")
    sys.exit(0)
base = pathlib.Path(args[1])
tab, newline = chr(9), chr(10)
base.with_suffix(".txt").write_text("harbour lantern" + newline)
header = "level page_num block_num par_num line_num word_num left top width height conf text".split()
rows = [header] + [["5", "1", "1", "1", "1", str(i), str(i * 20), "0", "10", "10", "95", word]
                   for i, word in enumerate(("harbour", "lantern"))]
base.with_suffix(".tsv").write_text(newline.join(tab.join(row) for row in rows) + newline)
'''
_ALL = "eng+script/Latin+Arabic"
_SHORT = "script/Latin+eng"  # the script model first, and only listed models: `est` is installed and not listed
_PAGE = ("eng+est+script/Latin", "script/Latin+eng+est")  # what a scanned page is read with, in either order


class Install:
    """The stand-in Tesseract. Its passes spend injected processor time: `works` and `heavy` much of it."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.command = str(root / "tesseract")
        self.spent = 0.0
        Clockwork(monkeypatch, self._seconds)

    def _seconds(self, process, look: int) -> float:
        args = process.args
        if "--psm" not in args:
            return look * 1e-6  # it lists its models
        models = "osd" if args[args.index("--psm") + 1] == "0" else args[args.index("-l") + 1] if "-l" in args else "default"
        modes = dict(line.rsplit(" ", 1) for line in (self.root / "modes").read_text().splitlines())
        mode = modes.get(models, "reads")
        if mode == "works":
            self.spent += 10
            return look * 10.0
        if mode == "heavy":
            (self.root / "looked").touch()
            return 100 + look * 1e-6
        return 0.0 if mode == "hangs" else look * 1e-6

    def passes(self, *lines: str) -> None:
        (self.root / "modes").write_text("\n".join(lines))
        (self.root / "calls").write_text("")

    @property
    def calls(self) -> list[str]:
        return [line.split(" ")[0] for line in (self.root / "calls").read_text().splitlines()]


def _sized(width: int, height: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big")


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Install:
    from test_extract import _traineddata

    root = tmp_path / "tesseract-install"
    (root / "tessdata" / "script").mkdir(parents=True)
    names = (("eng", "Latin"), ("est", "Latin"), ("script/Latin", "Latin"), ("Arabic", "Arabic"))
    for name, script in names:
        _traineddata(root / "tessdata" / f"{name}.traineddata", script)
    (root / "listing").write_text(
        f'List of available languages in "{root / "tessdata"}/" (4):\n' + "\n".join(name for name, _ in names)
    )
    program = root / "tesseract"
    program.write_text(f"#!{sys.executable}\n{_TESSERACT}")
    program.chmod(0o755)
    monkeypatch.setenv("EVERMATTER_OCR_INVENTORY", str(root / "inventory.json"))
    monkeypatch.setenv("EVERMATTER_TESSERACT_CMD", str(program))
    monkeypatch.setenv(ocr_models.ALWAYS_LANGS_ENV, _ALL.replace("script/", ""))
    monkeypatch.delenv(ocr_models.WORD_FLOOR_ENV, raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    found = Install(root, monkeypatch)
    found.passes()
    return found


@pytest.fixture
def image(tmp_path: Path) -> Path:
    path = tmp_path / "page.png"
    path.write_bytes(_sized(1000, 1000))
    return path


def test_the_limit_of_a_pass_follows_the_pixels_and_the_models_up_to_a_ceiling(tmp_path: Path) -> None:
    def seconds(width: int, height: int, models: int) -> float:
        path = tmp_path / "sized.png"
        path.write_bytes(_sized(width, height))
        return ocr_models._pass_seconds(path, models)

    assert seconds(1000, 1000, 1) == 62
    assert seconds(4000, 3000, 1) == 84
    assert seconds(4000, 3000, 8) == 252
    assert seconds(40000, 30000, 8) == 1800
    unknown = tmp_path / "unknown.png"
    unknown.write_bytes(b"no picture")
    assert ocr_models._pass_seconds(unknown, 1) == 1800


@posix
def test_a_healthy_picture_is_read_once_on_one_thread_and_is_whole(install: Install, image: Path) -> None:
    reading = ocr_models.read_image(install.command, image)

    assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", _ALL, False)
    assert (install.root / "calls").read_text() == f"{_ALL} 1\n"


@posix
@pytest.mark.parametrize("mode", ["works", "hangs"])
def test_a_stopped_pass_with_all_models_gives_way_to_the_models_of_the_script(
    install: Install, image: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 20)
    install.passes(f"{_ALL} {mode}")

    reading = ocr_models.read_image(install.command, image)

    assert install.calls == [_ALL, "osd", _SHORT]
    assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", _SHORT, True)


@posix
def test_the_whole_picture_has_one_limit_over_all_its_passes(install: Install, image: Path) -> None:
    install.passes(f"{_ALL} works", "osd works", f"{_SHORT} works")

    with pytest.raises(ocr_models.OcrStopped):
        ocr_models.read_image(install.command, image)

    # One pass with three models over a megapixel has 66 s. Three endless passes get two of those, not three.
    assert 2 * 66 <= install.spent <= 2 * 66 + 3 * 10


@posix
def test_a_reading_that_a_person_asked_for_has_more_time(install: Install, image: Path) -> None:
    install.passes(f"{_ALL} heavy")  # it needs 100 s, and the usual limit is 66 s

    assert ocr_models.read_image(install.command, image).incomplete
    (install.root / "looked").unlink()
    reading = ocr_models.read_image(install.command, image, start=ocr_models.ReadingStart(factor=4))

    assert (reading.models, reading.incomplete) == (_ALL, False)


@posix
def test_a_finished_pass_is_kept_when_another_is_stopped(install: Install, image: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ocr_models.ALWAYS_LANGS_ENV)
    monkeypatch.setattr(ocr_models, "passes_for", lambda _models, _script: [("eng", "3"), ("Arabic", "5")])
    install.passes("Arabic works")

    reading = ocr_models.read_image(install.command, image)

    assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", "eng", True)


@posix
def test_an_incomplete_picture_gets_no_second_reader(install: Install, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PIL.Image")
    asked: list[bool] = []
    monkeypatch.setattr(ocr_second_reader, "read_again", lambda *_args, **_options: asked.append(True))
    picture = Path(__file__).parent / "fixtures" / "media-samples" / "ocr-eng.png"

    assert not extract.extract_text(picture).ocr.incomplete
    assert asked == [True]
    install.passes(f"{_ALL} works")
    assert extract.extract_text(picture).ocr.incomplete
    assert asked == [True]


# --- A scanned document --------------------------------------------------------------------------

_LAYER = "The second page has a text layer that is read."
_STOPPED_PAGE = "[The reading of this page was stopped at its time limit, so some or all of its text is missing.]"


@posix
@pytest.mark.parametrize(("stopped", "kept"), [(_PAGE, ""), (("osd",), "\nharbour lantern")], ids=["every pass", "detection"])
def test_a_stopped_page_keeps_what_was_read_and_the_document_says_so(
    install: Install, tmp_path: Path, stopped: tuple[str, ...], kept: str
) -> None:
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL.Image")
    pdf = make_pdf(tmp_path / "scan.pdf", ["", _LAYER])
    install.passes(*(f"{models} works" for models in stopped))

    result = extract.extract_text(pdf)

    assert result.text == (
        "[This text is incomplete: the reading of page 1 was stopped at its time limit. "
        "To read it again with more time, reprocess the file.]\n\n"
        f"[page 1]\n{_STOPPED_PAGE}{kept}\n\n[page 2]\n{_LAYER}"
    )
    assert "the reading of page 1 was stopped at its time limit" in result.warnings
    assert result.engine == "pdfium+tesseract+incomplete"
    # Whoever reads the pages back gets the words of the document only.
    assert extract.leading_pages(result.text, 2) == (kept.strip(), _LAYER)


@posix
def test_a_document_of_which_no_page_could_be_read_is_not_an_empty_text(install: Install, tmp_path: Path) -> None:
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL.Image")
    install.passes(*(f"{models} works" for models in _PAGE))

    with pytest.raises(ocr_models.OcrStopped):
        extract.extract_text(make_pdf(tmp_path / "scan.pdf", ["", ""]))


# --- What a person sees --------------------------------------------------------------------------


def _stored(vault: Path, name: str, data: bytes, kind: str) -> tuple[media_jobs.MediaJobStore, media_jobs.MediaJob, Path]:
    stored = preserve.preserve_bytes(vault, scope="Rental", category=kind, filename=name, data=data)
    job = media_jobs.MediaJob(binary_path=vault / stored.path, sidecar_path=vault / stored.sidecar_path, media_type=kind)
    store = media_jobs.MediaJobStore(vault)
    store.enqueue(job)
    return store, job, vault / stored.sidecar_path


def _stored_picture(vault: Path) -> tuple[media_jobs.MediaJobStore, media_jobs.MediaJob, Path]:
    picture = Path(__file__).parent / "fixtures" / "media-samples" / "ocr-eng.png"
    return _stored(vault, "label.png", picture.read_bytes(), "image")


def _publish(vault: Path, store: media_jobs.MediaJobStore) -> None:
    media_worker.MediaWorker(vault, execution_mode="process")._publish_parent_results(store.pending_results())


def _read(vault: Path, store: media_jobs.MediaJobStore) -> None:
    job = store.claim_next()
    assert job is not None
    media_worker.MediaWorker(vault, execution_mode="process")._process(job)
    _publish(vault, store)


@posix
@pytest.mark.parametrize("stopped", [False, True])
def test_the_page_the_status_and_the_search_result_say_that_a_text_is_incomplete(
    vault, install: Install, stopped: bool
) -> None:
    pytest.importorskip("PIL.Image")
    store, job, sidecar = _stored_picture(vault)
    install.passes(*([f"{_ALL} works"] if stopped else []))

    _read(vault, store)

    page = commands.op_read_memory(vault, path=sidecar.relative_to(vault).as_posix())
    reason = (
        "the reading of this picture was stopped at its time limit or by repeated crashes. "
        "To read it again with more time, reprocess the file."
    )
    text = f"[This text is incomplete: {reason}]\n\nharbour lantern" if stopped else "harbour lantern"
    assert preserve.extracted_text(page["body"]) == text
    fields = page["frontmatter"]
    assert fields["extracted_by"] == ("ocr-v1:1:tesseract+incomplete" if stopped else "ocr-v1:1:tesseract")
    assert (fields["processing_state"], fields["processing_next_action"]) == ("completed", reason if stopped else None)
    assert page["ocr_text_available"] is True
    status = media_jobs.tool_status(vault, path=job.binary_path.relative_to(vault).as_posix())
    assert status["processing"].get("incomplete") == (reason if stopped else None)
    # The scene matcher compares pictures by their own words, never by the notice.
    assert semantic_segments._frame_ocr_tokens(sidecar) == {"harbour", "lantern"}

    [hit] = find(vault, query="lantern", mode="keyword")
    assert (hit.label or "").endswith("text incomplete, reading was stopped") is stopped
    for word in ("incomplete", "stopped", "crashes", "reprocess"):
        assert sidecar.relative_to(vault).as_posix() not in [hit.path for hit in find(vault, query=word, mode="keyword")]


@posix
def test_a_document_with_a_stopped_page_says_so_in_its_status_and_its_search_result(vault, install: Install, tmp_path: Path) -> None:
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL.Image")
    store, job, sidecar = _stored(vault, "scan.pdf", make_pdf(tmp_path / "scan.pdf", ["", _LAYER]).read_bytes(), "pdf")
    install.passes(*(f"{models} works" for models in _PAGE))

    _read(vault, store)

    status = media_jobs.tool_status(vault, path=job.binary_path.relative_to(vault).as_posix())
    assert status["processing"]["incomplete"].startswith("the reading of page 1 was stopped at its time limit. To read")
    [hit] = find(vault, query="layer", mode="keyword")
    assert (hit.path, hit.label) == (sidecar.relative_to(vault).as_posix(), "text incomplete, reading was stopped")
    assert hit.path not in [other.path for other in find(vault, query="incomplete", mode="keyword")]


def test_a_note_that_quotes_a_notice_is_still_found_by_it(vault) -> None:
    from evermatter import find_types

    quote = ocr_facts.with_incomplete_notice("harbour")

    assert find_types.searched_media_body(quote, {"type": "note"}) == quote
    assert "incomplete" not in find_types.searched_media_body(quote, {"media_type": "image"})


def test_a_stored_word_box_points_at_its_word_behind_the_notice() -> None:
    from evermatter import media_readings
    from evermatter.ocr_facts import BoxedWord, OcrWords

    words = OcrWords("tesseract", None, (100, 50), (BoxedWord("lantern", 95.0, (1, 2, 3, 4), (0, 7)),))
    text = f"## Extracted text\n\n{ocr_facts.with_incomplete_notice('lantern')}\n"

    batch = media_readings.server_batch(text, {"binary_sha256": "a" * 64, "binary_size": 1}, words)

    assert batch is not None
    [row] = batch.words
    assert preserve.extracted_text(text)[row[5]:row[6]] == "lantern"


def test_an_incomplete_reading_without_a_word_never_says_that_there_is_no_text() -> None:
    facts = OcrFacts(text_available=False, incomplete=True)

    text = extract.ExtractResult("", "image", "tesseract", ocr=facts).sidecar_text

    assert text == ocr_facts.with_incomplete_notice("")
    assert "no text" not in text


@pytest.mark.parametrize("available", [None, True, False])
def test_the_engine_label_carries_the_incomplete_reading(available: bool | None) -> None:
    label = engine_with_ocr_text("tesseract", OcrFacts(text_available=available, incomplete=True))

    assert ocr_text_incomplete(label) and ocr_text_available(label) is available
    assert engine_with_ocr_text(label, OcrFacts()) == label  # the parent renders the label the child sent
    assert ocr_text_incomplete("pdfium+tesseract+incomplete")
    for whole in ("tesseract", "ocr-v1:1:tesseract", "tesseract+rapidocr-0a1b2c3d-stopped", "pdfium+tesseract", None):
        assert not ocr_text_incomplete(whole)


def test_a_notice_names_a_bounded_number_of_pages() -> None:
    text = ocr_facts.with_incomplete_notice("", range(1, 31))

    assert "page 1, 2, " in text and "20 and 10 more was stopped" in text and "21" not in text


# --- The next try --------------------------------------------------------------------------------


@pytest.fixture
def readings(monkeypatch: pytest.MonkeyPatch):
    """Extraction replaced by a list: each reading takes the next behaviour and logs how it had to start."""
    log = SimpleNamespace(starts=[], next=[])

    def extract_text(_path, *, reading_start=None, **_options):
        log.starts.append(reading_start)
        behaviour = log.next.pop(0)
        if callable(behaviour):
            behaviour = behaviour()
        if behaviour == "restart":
            raise SystemExit  # the process ends here: nothing after the reading runs
        if behaviour == "unread":
            raise ocr_models.OcrStopped("the picture's whole limit is spent")
        text, _, partial = behaviour.partition("/")
        return extract.ExtractResult(text, "image", "tesseract", ocr=OcrFacts(text_available=True, incomplete=bool(partial)))

    monkeypatch.setattr(extract, "extract_text", extract_text)
    monkeypatch.setattr(extract, "asr_prewarm_enabled", lambda: False)
    monkeypatch.setattr(extract, "log_diarization_readiness", lambda _vault: None)
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    return log


def _edit(store: media_jobs.MediaJobStore, statement: str, *values: object) -> None:
    conn = store._connect()
    with conn:
        conn.execute(statement, values)
    conn.close()


def _start(vault: Path, store: media_jobs.MediaJobStore, readings, *behaviours) -> tuple[bool, int]:
    """One start of the media process over the waiting jobs: how its last reading had to begin (short, factor)."""
    store.recover_interrupted()
    _edit(store, "UPDATE jobs SET retry_at = NULL")  # the wait before a further try is not the subject
    readings.next[:] = behaviours
    try:
        media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.01)
    except SystemExit:
        pass
    assert readings.next == [], "the job did not run"
    _publish(vault, store)
    return readings.starts[-1].short, readings.starts[-1].factor


def _crash(store: media_jobs.MediaJobStore, release: str) -> str | None:
    _edit(store, "UPDATE jobs SET retry_at = NULL")
    return store.record_crash_stop(store.claim_next(), release=release, stop_limit=3, error="crashed", context="{}")


def _text(sidecar: Path) -> str:
    return preserve.extracted_text(sidecar.read_text(encoding="utf-8"))


def test_two_crashes_of_the_media_process_lead_to_the_short_way(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    for _ in range(2):
        _crash(store, media_worker.__version__)

    assert _start(vault, store, readings, "harbour/partial") == (True, 1)


def test_crashes_under_an_earlier_release_leave_the_full_way(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    for _ in range(2):
        _crash(store, "0.0.1")

    assert _start(vault, store, readings, "harbour") == (False, 1)


def test_the_first_try_after_a_release_that_may_repair_the_crash_takes_the_full_way(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    assert [_crash(store, "0.0.1") for _ in range(3)][-1] == media_jobs.CHILD_CRASHED

    assert store.recover_crash_blocks(media_worker.__version__, stop_limit=3) == 1

    assert _start(vault, store, readings, "harbour") == (False, 1)


def test_restarts_of_the_service_cost_a_picture_nothing(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)

    assert {_start(vault, store, readings, "restart") for _ in range(5)} == {(False, 1)}
    assert _start(vault, store, readings, "harbour") == (False, 1)


def test_a_picture_that_two_tries_could_not_read_waits_for_a_person_whose_retry_has_more_time(vault, readings) -> None:
    store, _job, sidecar = _stored_picture(vault)

    assert _start(vault, store, readings, "unread") == (False, 1)
    assert media_jobs.status(vault)["jobs"][0]["state"] == media_jobs.PENDING
    assert _start(vault, store, readings, "unread") == (True, 1)

    [row] = media_jobs.status(vault)["jobs"]
    assert (row["state"], row["retryable"]) == (media_jobs.BLOCKED, True)
    assert row["error"] == "ReadingStopped: no reading of this file ended within its time limits"
    assert row["next_action"] == (
        "check that the file opens and shows text; to read it with four times the usual time, retry it"
    )
    fields = parse_frontmatter(sidecar.read_text(encoding="utf-8"))[0]
    assert (fields["processing_state"], fields["processing_next_action"]) == ("blocked", row["next_action"])

    assert store.retry() == 1
    assert _start(vault, store, readings, "harbour") == (False, 4)
    assert _text(sidecar) == "harbour"


def test_only_the_try_that_a_person_asked_for_has_more_time(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    for _ in range(2):
        _start(vault, store, readings, "unread")
    assert store.retry() == 1

    # A stop of the media process returns the job by itself.
    _crash(store, media_worker.__version__)
    assert _start(vault, store, readings, "unread") == (False, 1)

    # And a requested reading that reads nothing asks the person again; it has no further try of its own.
    _start(vault, store, readings, "unread")
    assert store.retry() == 1
    assert _start(vault, store, readings, "unread") == (False, 4)
    assert media_jobs.status(vault)["jobs"][0]["state"] == media_jobs.BLOCKED


@pytest.mark.parametrize("again", ["har/partial", "unread"])
def test_a_complete_text_is_never_replaced_by_an_incomplete_one(vault, readings, again: str) -> None:
    store, job, sidecar = _stored_picture(vault)
    _start(vault, store, readings, "harbour lantern")
    media_processing.reprocess_media(vault, job.binary_path)
    before = sidecar.read_bytes()

    assert _start(vault, store, readings, again) == (False, 4)

    assert sidecar.read_bytes() == before
    assert _text(sidecar) == "harbour lantern"
    [row] = media_jobs.status(vault)["jobs"]
    assert row["state"] == media_jobs.BLOCKED
    assert row["error"] == (
        "ReadingStopped: the new reading was stopped at its time limits, so the earlier, complete text stays"
    )
    assert row["next_action"].endswith("reprocess the file again")


def test_a_reprocess_replaces_an_incomplete_text(vault, readings) -> None:
    store, job, sidecar = _stored_picture(vault)
    _start(vault, store, readings, "harbour/partial")
    assert _text(sidecar).startswith("[This text is incomplete: ")

    media_processing.reprocess_media(vault, job.binary_path)
    assert _start(vault, store, readings, "harbour lantern") == (False, 4)

    assert _text(sidecar) == "harbour lantern"
    assert parse_frontmatter(sidecar.read_text(encoding="utf-8"))[0]["processing_next_action"] is None


# Holds the media ledger as another process does while it works in it, until its input closes.
_HOLDER = """
import pathlib, sys
from evermatter import reserved_paths
with (
    reserved_paths._subsystem_authority_scope("media_jobs"),
    reserved_paths._identity_coordination_scope(pathlib.Path(sys.argv[1]), descriptor_ids=("media-jobs-store",)),
):
    print("held", flush=True)
    sys.stdin.read()
"""


def test_a_ledger_that_another_process_holds_never_fails_a_healthy_picture(
    vault, readings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import mutation_lock
    from evermatter.writer_lease import active_manager

    store, _job, sidecar = _stored_picture(vault)
    holders: list[subprocess.Popen[str]] = []
    usual = active_manager()._mutation_timeout_seconds
    refused = mutation_lock.VaultMutationCoordinator._refused

    def read_while_another_takes_the_ledger() -> str:
        holder = subprocess.Popen(
            [sys.executable, "-c", _HOLDER, str(vault)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        holders.append(holder)
        assert holder.stdout is not None and holder.stdout.readline() == "held\n"
        monkeypatch.setattr(active_manager(), "_mutation_timeout_seconds", 0.2)
        return "harbour"

    def refuse_once(coordinator, wait_start):
        error = refused(coordinator, wait_start)
        for holder in holders:
            holder.communicate()  # it lets go, so whatever comes after this refusal finds the ledger free
        monkeypatch.setattr(active_manager(), "_mutation_timeout_seconds", max(usual, 60.0))
        return error

    monkeypatch.setattr(mutation_lock.VaultMutationCoordinator, "_refused", refuse_once)

    _start(vault, store, readings, read_while_another_takes_the_ledger)

    [row] = media_jobs.status(vault)["jobs"]
    assert (row["state"], row["error"]) == (media_jobs.PENDING, None)
    assert _start(vault, store, readings, "harbour") == (False, 1)
    assert _text(sidecar) == "harbour"


@pytest.mark.parametrize("watched", [True, False])
def test_a_pictures_time_ends_before_the_watchdog_that_would_lose_its_text(
    vault, readings, monkeypatch: pytest.MonkeyPatch, watched: bool
) -> None:
    from test_media_worker import _cloud_brakes

    if watched:
        _cloud_brakes(monkeypatch, {"anon": 1 << 30, "pressure": 0.0})
        monkeypatch.setattr(media_worker, "_writer_authority_available", lambda: True)
        monkeypatch.setenv("EVERMATTER_MEDIA_JOB_TIMEOUT_SECONDS", "800")
    _stored_picture(vault)
    readings.next[:] = ["harbour"]
    clock = iter(range(5000, 6000))
    monkeypatch.setattr(media_worker, "_clock", lambda: float(next(clock)))
    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.01)

    [start] = readings.starts
    assert start.until == (5600.0 if watched else None)


# --- Rows of the release before and of this one ----------------------------------------------------


def test_a_row_that_the_release_before_wrote_starts_in_full(vault, readings) -> None:
    store, _job, sidecar = _stored_picture(vault)
    for column in ("readings_unread", "full_reading"):
        _edit(store, f"ALTER TABLE jobs DROP COLUMN {column}")
    media_jobs._CURRENT_SCHEMA.clear()

    later = media_jobs.MediaJobStore(vault)

    assert _start(vault, later, readings, "harbour") == (False, 1)
    assert _text(sidecar) == "harbour"


def test_a_row_that_the_release_before_returned_to_the_queue_starts_in_full(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    for _ in range(2):
        _start(vault, store, readings, "unread")

    # The earlier release knows the state and the reason, and neither of the new columns.
    _edit(store, "UPDATE jobs SET state = 'pending', last_error = NULL, blocked_reason = NULL, blocked_context = NULL")

    assert _start(vault, store, readings, "harbour") == (False, 1)

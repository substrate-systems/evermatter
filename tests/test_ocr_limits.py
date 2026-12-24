"""The limits of reading one picture: how a pass ends, what the picture keeps, and what the next start does."""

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
    media_worker,
    ocr_models,
    ocr_process,
    ocr_second_reader,
    preserve,
    semantic_segments,
)
from evermatter.find import find
from evermatter.ocr_facts import (
    INCOMPLETE_NOTICE,
    OcrFacts,
    engine_with_ocr_text,
    ocr_text_available,
    ocr_text_incomplete,
)
from evermatter.vault import parse_frontmatter

posix = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in programs and their signals are POSIX")

# Starts a child of its own, writes both process numbers, then works or sleeps for ever, as the child does.
_ENDLESS = '''
import os, pathlib, subprocess, sys, time
work = "while True: pass" if sys.argv[1] == "works" else "import time; time.sleep(600)"
child = subprocess.Popen([sys.executable, "-c", work])
pathlib.Path(sys.argv[2]).write_text(f"{os.getpid()} {child.pid}")
exec(work)
'''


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


@posix
@pytest.mark.parametrize(
    ("kind", "limit"),
    [("works", ocr_process.Limit(1.0, 60.0)), ("sleeps", ocr_process.Limit(30.0, 1.5))],
)
def test_a_program_that_never_ends_is_ended_within_its_limit_with_its_child(tmp_path, kind: str, limit) -> None:
    pids = tmp_path / "pids"
    began = time.monotonic()

    with pytest.raises(ocr_process.Stopped):
        ocr_process.run([sys.executable, "-c", _ENDLESS, kind, str(pids)], limit)

    assert time.monotonic() - began < 20
    assert all(_gone(int(pid)) for pid in pids.read_text().split())


@posix
def test_waiting_for_a_busy_machine_does_not_use_up_a_pass() -> None:
    done = ocr_process.run([sys.executable, "-c", "import time; time.sleep(1); print('read')"], ocr_process.Limit(0.7, 30.0))

    assert (done.returncode, done.stdout) == (0, "read\n")


@posix
@pytest.mark.parametrize(("already", "expected"), [(0, 10), (10, 10), (13, 13)])
def test_a_reading_runs_at_low_priority_and_is_never_lowered_twice(already: int, expected: int) -> None:
    base = os.getpriority(os.PRIO_PROCESS, 0)
    if base:
        pytest.skip("the test process itself runs at a changed priority")
    program = (
        "import sys; from evermatter import ocr_process; "
        "print(ocr_process.run([sys.executable, '-c', "
        "'import os, time; time.sleep(0.3); print(os.getpriority(os.PRIO_PROCESS, 0))'], "
        "ocr_process.Limit(20, 20)).stdout.strip())"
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
if mode == "works":
    while True: pass
if mode == "sleeps":
    time.sleep(600)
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


class Install:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.command = str(root / "tesseract")

    def passes(self, *lines: str) -> None:
        (self.root / "modes").write_text("\n".join(lines))
        (self.root / "calls").write_text("")

    @property
    def calls(self) -> list[str]:
        return [line.split(" ")[0] for line in (self.root / "calls").read_text().splitlines()]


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
    monkeypatch.setattr(ocr_models, "_PASS_BASE_SECONDS", 1.0)
    monkeypatch.setattr(ocr_models, "_PASS_CEILING_SECONDS", 1.0)
    monkeypatch.setattr(ocr_models, "_WALL_FACTOR", 2)
    found = Install(root)
    found.passes()
    return found


@pytest.fixture
def image(tmp_path: Path) -> Path:
    path = tmp_path / "page.png"
    path.write_bytes(b"png")
    return path


def test_the_limit_of_a_pass_grows_with_the_picture_up_to_a_ceiling(tmp_path: Path) -> None:
    def seconds(width: int, height: int) -> float:
        path = tmp_path / "sized.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + width.to_bytes(4, "big") + height.to_bytes(4, "big"))
        return ocr_models._pass_seconds(path)

    small, usual, large = seconds(100, 100), seconds(4000, 3000), seconds(40000, 30000)
    assert ocr_models._PASS_BASE_SECONDS < small < usual < large == ocr_models._PASS_CEILING_SECONDS


@posix
def test_a_healthy_picture_is_read_once_on_one_thread_and_is_whole(install: Install, image: Path) -> None:
    reading = ocr_models.read_image(install.command, image)

    assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", _ALL, False)
    assert (install.root / "calls").read_text() == f"{_ALL} 1\n"


@posix
@pytest.mark.parametrize("mode", ["works", "sleeps"])
def test_a_stopped_pass_with_all_models_gives_way_to_the_models_of_the_script(install: Install, image: Path, mode: str) -> None:
    install.passes(f"{_ALL} {mode}")

    reading = ocr_models.read_image(install.command, image)

    assert install.calls == [_ALL, "osd", _SHORT]
    assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", _SHORT, True)


@posix
def test_the_whole_picture_has_one_limit_over_all_its_passes(install: Install, image: Path) -> None:
    install.passes(f"{_ALL} works", "osd works", f"{_SHORT} works")
    began = time.monotonic()

    with pytest.raises(ocr_models.OcrStopped):
        ocr_models.read_image(install.command, image)

    # Two passes of one second use up the picture's two, so the last pass gets next to nothing.
    assert time.monotonic() - began < 10


@posix
def test_a_finished_pass_is_kept_when_another_is_stopped(install: Install, image: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ocr_models.ALWAYS_LANGS_ENV)
    monkeypatch.setattr(ocr_models, "passes_for", lambda _models, _script: [("eng", "3"), ("Arabic", "5")])
    install.passes("Arabic works")

    reading = ocr_models.read_image(install.command, image)

    assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", "eng", True)


@posix
def test_a_reading_is_counted_as_begun_only_when_it_has_run_for_a_while(
    install: Install, image: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    begun: list[int] = []
    start = ocr_models.ReadingStart(begun=lambda: begun.append(1))
    install.passes(f"{_ALL} works")

    ocr_models.read_image(install.command, image, start=start)
    assert begun == []

    monkeypatch.setattr(ocr_models, "_BEGUN_AFTER_SECONDS", 0.3)
    ocr_models.read_image(install.command, image, start=start)
    assert begun == [1]


@posix
@pytest.mark.parametrize("stopped", [("eng+est+script/Latin", "script/Latin+eng+est"), ("osd",)])
def test_a_document_page_that_reaches_the_limit_stays_unread_and_the_document_goes_on(
    install: Install, tmp_path: Path, stopped: tuple[str, ...]
) -> None:
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL.Image")
    pdf = make_pdf(tmp_path / "scan.pdf", ["", "The second page has a text layer that is read."])
    install.passes(*(f"{models} works" for models in stopped))

    result = extract.extract_text(pdf)

    assert result.text == "[page 2]\nThe second page has a text layer that is read."
    assert result.warnings == ["OCR refused scanned page(s) 1; they are not in the text"]


def test_the_second_reader_gets_no_time_past_the_pictures_limit(monkeypatch: pytest.MonkeyPatch, image: Path) -> None:
    monkeypatch.setenv(ocr_second_reader.SETTING_ENV, "on")
    monkeypatch.setattr(ocr_second_reader, "_read_again", lambda *_args: pytest.fail("it read past the limit"))
    asked: list[float] = []
    process = SimpleNamespace(
        ask=lambda _request, deadline: asked.append(deadline) or {"regions": {"cyrillic": []}}, kill=lambda: None
    )
    monkeypatch.setattr(ocr_second_reader, "_session", ocr_second_reader._Session(process=process))
    reading = ocr_models.OcrReading("", ())

    assert ocr_second_reader.read_again(reading, image, tesseract_cmd="t", deadline=time.monotonic()) is None
    soon = time.monotonic() + 3
    ocr_second_reader._read_locked({"timeout_seconds": 46}, ocr_second_reader.Readiness(()), image, ("cyrillic",), soon)
    assert asked == [soon]


# --- What a person sees --------------------------------------------------------------------------


def _stored_picture(vault: Path) -> tuple[media_jobs.MediaJobStore, media_jobs.MediaJob, Path]:
    picture = Path(__file__).parent / "fixtures" / "media-samples" / "ocr-eng.png"
    stored = preserve.preserve_bytes(
        vault, scope="Rental", category="image", filename="label.png", data=picture.read_bytes()
    )
    job = media_jobs.MediaJob(
        binary_path=vault / stored.path, sidecar_path=vault / stored.sidecar_path, media_type="image"
    )
    store = media_jobs.MediaJobStore(vault)
    store.enqueue(job)
    return store, job, vault / stored.sidecar_path


@posix
@pytest.mark.parametrize("stopped", [False, True])
def test_the_page_and_the_search_result_say_that_a_text_is_incomplete(vault, install: Install, stopped: bool) -> None:
    pytest.importorskip("PIL.Image")
    store, _job, sidecar = _stored_picture(vault)
    install.passes(*([f"{_ALL} works"] if stopped else []))
    worker = media_worker.MediaWorker(vault, execution_mode="process")

    worker._process(store.claim_next())
    worker._publish_parent_results(store.pending_results())

    page = commands.op_read_memory(vault, path=sidecar.relative_to(vault).as_posix())
    [hit] = find(vault, query="lantern", mode="keyword")
    expected = (
        "[This text is incomplete. The reading of this picture was stopped at its time limit or by repeated "
        "restarts, so some of its text may be missing.]\n\nharbour lantern"
    )
    assert preserve.extracted_text(page["body"]) == (expected if stopped else "harbour lantern")
    assert page["frontmatter"]["extracted_by"] == ("ocr-v1:1:tesseract+incomplete" if stopped else "ocr-v1:1:tesseract")
    assert page["ocr_text_available"] is True
    assert (hit.label or "").endswith("text incomplete, reading was stopped") is stopped
    # The scene matcher compares pictures by their own words, never by the notice.
    assert semantic_segments._frame_ocr_tokens(sidecar) == {"harbour", "lantern"}


def test_a_stored_word_box_points_at_its_word_behind_the_notice() -> None:
    from evermatter import media_readings
    from evermatter.ocr_facts import BoxedWord, OcrWords

    words = OcrWords("tesseract", None, (100, 50), (BoxedWord("lantern", 95.0, (1, 2, 3, 4), (0, 7)),))
    text = f"## Extracted text\n\n{INCOMPLETE_NOTICE}\n\nlantern\n"

    batch = media_readings.server_batch(text, {"binary_sha256": "a" * 64, "binary_size": 1}, words)

    assert batch is not None
    [row] = batch.words
    assert preserve.extracted_text(text)[row[5]:row[6]] == "lantern"


def test_an_incomplete_reading_without_a_word_never_says_that_there_is_no_text() -> None:
    facts = OcrFacts(text_available=False, incomplete=True)

    assert extract.ExtractResult("", "image", "tesseract", ocr=facts).sidecar_text == INCOMPLETE_NOTICE


@pytest.mark.parametrize("available", [None, True, False])
def test_the_engine_label_carries_the_incomplete_reading(available: bool | None) -> None:
    label = engine_with_ocr_text("tesseract", OcrFacts(text_available=available, incomplete=True))

    assert ocr_text_incomplete(label) and ocr_text_available(label) is available
    assert engine_with_ocr_text(label, OcrFacts()) == label  # the parent renders the label the child sent
    for whole in ("tesseract", "ocr-v1:1:tesseract", "tesseract+rapidocr-0a1b2c3d-stopped", "pdfium+incomplete", None):
        assert not ocr_text_incomplete(whole)


# --- The next start ------------------------------------------------------------------------------


@pytest.fixture
def readings(monkeypatch: pytest.MonkeyPatch):
    """Extraction replaced by a list: each reading takes the next behaviour and logs whether it was a short one."""
    log = SimpleNamespace(short=[], next=[])

    def extract_text(_path, *, reading_start=None, **_options):
        log.short.append(reading_start.short)
        behaviour = log.next.pop(0)
        if behaviour in ("long restart", "long read"):
            reading_start.begun()
        if behaviour.endswith("restart"):
            raise SystemExit  # the process ends here: nothing after the reading runs
        if behaviour == "unread":
            raise ocr_models.OcrStopped("the picture's whole limit is spent")
        return extract.ExtractResult("harbour", "image", "tesseract")

    monkeypatch.setattr(extract, "extract_text", extract_text)
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    return log


def _start(vault: Path, store: media_jobs.MediaJobStore, readings, behaviour: str) -> str | None:
    """One start of the service that claims the picture; None when the start ended during the reading."""
    store.recover_interrupted()
    conn = store._connect()
    with conn:
        conn.execute("UPDATE jobs SET retry_at = NULL")  # the wait before a further try is not the subject
    conn.close()
    job = store.claim_next()
    assert job is not None
    readings.next.append(behaviour)
    try:
        outcome = media_worker.MediaWorker(vault, execution_mode="process")._process(job)
    except SystemExit:
        return None
    if outcome.state == "returned":
        store.return_for_retry(job, outcome.error)
    return outcome.state


def test_the_third_start_of_a_reading_that_never_ended_takes_the_short_way(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)

    for behaviour in ("long restart", "long restart", "read"):
        _start(vault, store, readings, behaviour)

    assert readings.short == [False, False, True]


def test_two_crashes_of_the_media_process_also_lead_to_the_short_way(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    for _ in range(2):
        store.record_crash_stop(store.claim_next(), release="1.0.0", stop_limit=3, error="crashed", context="{}")

    _start(vault, store, readings, "read")

    assert readings.short == [True]


def test_a_restart_in_the_first_seconds_costs_a_picture_nothing(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)

    for _ in range(5):
        assert _start(vault, store, readings, "restart") is None

    assert _start(vault, store, readings, "read") == "handoff"
    assert readings.short == [False] * 6


def test_a_picture_that_two_tries_could_not_read_waits_for_a_person_and_a_retry_starts_it_again(vault, readings) -> None:
    store, _job, sidecar = _stored_picture(vault)

    # A long restart between the tries brings the picture no closer to the block.
    assert _start(vault, store, readings, "long restart") is None
    assert _start(vault, store, readings, "unread") == "returned"
    assert media_jobs.status(vault)["jobs"][0]["state"] == media_jobs.PENDING
    assert _start(vault, store, readings, "unread") == "handoff"
    assert readings.short == [False, False, True]
    media_worker.MediaWorker(vault, execution_mode="process")._publish_parent_results(store.pending_results())

    [row] = media_jobs.status(vault)["jobs"]
    assert (row["state"], row["retryable"]) == (media_jobs.BLOCKED, True)
    assert row["error"] == "PictureNotRead: no reading of this picture ended within its time limits, in two tries"
    assert row["next_action"] == "check that the picture opens and shows text, then retry"
    fields = parse_frontmatter(sidecar.read_text(encoding="utf-8"))[0]
    assert (fields["processing_state"], fields["processing_next_action"]) == ("blocked", row["next_action"])

    assert store.retry() == 1
    assert _start(vault, store, readings, "read") == "handoff"
    assert readings.short[-1] is False

"""The limits of reading one picture: how a pass ends, what the page keeps, and what the next try does.

Processor time is injected (`Clockwork`), so a crowded machine makes these tests slower and never fails them.
"""

from __future__ import annotations

import ctypes
import errno
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from _identity_pdf import make_pdf

from evermatter import (
    artifact_lifecycle,
    clip_index,
    commands,
    embeddings,
    extract,
    face_store,
    media_brakes,
    media_engines,
    media_jobs,
    media_processing,
    media_store,
    media_worker,
    ocr_facts,
    ocr_models,
    ocr_process,
    ocr_second_reader,
    original_pool,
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
def test_a_program_that_does_no_work_over_many_looks_is_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    looks: list[int] = []
    clockwork = Clockwork(monkeypatch, lambda _process, look: looks.append(look) or 2.0)
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 20)

    with pytest.raises(ocr_process.Stopped, match="did no work"):
        ocr_process.run(_WAITS, ocr_process.Limit(1800))

    assert len(looks) == 21  # the first look saw work
    assert _gone(clockwork.pids[0])


@posix
def test_only_the_clock_ends_a_program_that_nothing_measures(monkeypatch: pytest.MonkeyPatch) -> None:
    looks: list[int] = []
    clockwork = Clockwork(monkeypatch, lambda _process, look: looks.append(look))
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 1)
    # A minute passes with each look, however long the machine takes for it.
    monkeypatch.setattr(ocr_process, "time", SimpleNamespace(monotonic=lambda: 60.0 * len(looks)))

    with pytest.raises(ocr_process.Stopped, match="nothing measured its work") as stopped:
        ocr_process.run(_WAITS, ocr_process.Limit(1800))

    assert len(looks) == 4 * 1800 / 60
    assert stopped.value.processor == 1800  # it counts as the whole limit, so a picture ends after two such passes
    assert _gone(clockwork.pids[0])


@posix
@pytest.mark.skipif(not hasattr(signal, "SIGXCPU"), reason="this system has no processor limit signal")
def test_a_program_that_the_kernel_ends_at_its_limit_is_stopped_and_not_failed() -> None:
    program = "import os, signal; os.kill(os.getpid(), signal.SIGXCPU)"

    with pytest.raises(ocr_process.Stopped, match="ended by the kernel at its limit"):
        ocr_process.run([sys.executable, "-c", program], ocr_process.Limit(20))


@posix
def test_an_asked_end_of_the_media_process_ends_its_reading_with_it(tmp_path: Path) -> None:
    pids = tmp_path / "pids"
    program = (
        "import sys; from evermatter import ocr_process; "
        f"ocr_process.run([sys.executable, '-c', {_ENDLESS!r}, {str(pids)!r}], ocr_process.Limit(600))"
    )
    media = subprocess.Popen([sys.executable, "-c", program])
    while not (pids.exists() and len(pids.read_text().split()) == 2):
        assert media.poll() is None
        time.sleep(0.05)

    media.terminate()

    assert media.wait() == -signal.SIGTERM
    assert all(_gone(int(pid)) for pid in pids.read_text().split())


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
# pass that no line names reads. It logs each call, the thread limit it was given and its process number.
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
    calls.write(f"{models} {os.environ.get('OMP_THREAD_LIMIT')} {os.getpid()}" + chr(10))
modes = dict(line.rsplit(" ", 1) for line in (here / "modes").read_text().splitlines())
mode = modes.get(models, "reads")
if mode == "refuses":
    sys.exit("the image cannot be read")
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
    """The stand-in Tesseract. Its passes spend injected processor time: `works` and `heavy` much of it.

    A pass that never ends spends and idles only after it logged its call, however late the machine starts it.
    """

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.command = str(root / "tesseract")
        self.spent = 0.0
        self._counted: dict[int, int] = {}
        Clockwork(monkeypatch, self._seconds)

    def _seconds(self, process, look: int) -> float:
        args = process.args
        if "--psm" not in args:
            return look * 1e-6  # it lists its models
        models = "osd" if args[args.index("--psm") + 1] == "0" else args[args.index("-l") + 1] if "-l" in args else "default"
        modes = dict(line.rsplit(" ", 1) for line in (self.root / "modes").read_text().splitlines())
        mode = modes.get(models, "reads")
        if mode == "heavy":
            (self.root / "looked").touch()
            return 2000 + look * 1e-6
        logged = (self.root / "calls").read_text().splitlines()
        if mode == "reads" or not any(line.endswith(f" {process.pid}") for line in logged):
            return look * 1e-6
        if mode == "hangs":
            return 0.0
        self.spent += 100
        count = self._counted[process.pid] = self._counted.get(process.pid, 0) + 1
        return count * 100.0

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
    found = Install(root, monkeypatch)
    found.passes()
    return found


@pytest.fixture
def image(tmp_path: Path) -> Path:
    path = tmp_path / "page.png"
    path.write_bytes(b"the stand-in does not look at it")
    return path


@posix
def test_a_healthy_picture_is_read_once_on_one_thread_and_is_whole(install: Install, image: Path) -> None:
    reading = ocr_models.read_image(install.command, image)

    assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", _ALL, None)
    assert (install.root / "calls").read_text().startswith(f"{_ALL} 1 ") and install.calls == [_ALL]


@posix
@pytest.mark.parametrize("mode", ["works", "hangs"])
def test_a_stopped_pass_with_all_models_gives_way_to_the_models_of_the_script(
    install: Install, image: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 20)
    install.passes(f"{_ALL} {mode}")

    reading = ocr_models.read_image(install.command, image)

    assert install.calls == [_ALL, "osd", _SHORT]
    assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", _SHORT, "limit")


@posix
def test_the_whole_picture_has_one_limit_over_all_its_passes(install: Install, image: Path) -> None:
    install.passes(f"{_ALL} works", "osd works", "eng works")

    with pytest.raises(ocr_models.OcrStopped) as stopped:
        ocr_models.read_image(install.command, image)

    # One pass has half an hour, and all passes together have two of those: no further try, which would use it again.
    assert 3600 <= install.spent <= 3600 + 3 * 100
    assert stopped.value.used_up


@posix
def test_a_reading_that_only_hung_used_nothing_up(install: Install, image: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 20)
    install.passes(f"{_ALL} hangs", f"{_SHORT} hangs")

    with pytest.raises(ocr_models.OcrStopped) as stopped:
        ocr_models.read_image(install.command, image)

    assert (install.calls, stopped.value.used_up) == ([_ALL, "osd", _SHORT], False)


@posix
def test_a_pass_that_fails_after_a_stopped_one_never_hides_the_stop(
    install: Install, image: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 20)
    install.passes(f"{_ALL} hangs", f"{_SHORT} refuses")

    with pytest.raises(ocr_models.OcrStopped):
        ocr_models.read_image(install.command, image)

    # The next try takes the short way, where nothing was stopped before the refusal.
    with pytest.raises(ocr_models.OcrFailed, match="cannot be read") as refused:
        ocr_models.read_image(install.command, image, start=ocr_models.ReadingStart(ocr_facts.LIMIT))
    assert not isinstance(refused.value, ocr_models.OcrStopped)


@posix
@pytest.mark.parametrize("error", [errno.EAGAIN, errno.ENOENT], ids=["no process", "no program"])
@pytest.mark.parametrize("at", ["osd", _SHORT], ids=["detection", "later pass"])
def test_a_program_that_cannot_start_after_a_stopped_pass_never_hides_the_stop(
    install: Install, image: Path, monkeypatch: pytest.MonkeyPatch, at: str, error: int
) -> None:
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 20)
    install.passes(f"{_ALL} hangs")
    whole = ocr_process.run

    def run(command, *args, **kwargs):
        if at in command or at == "osd" and command[-1] == "0":
            raise OSError(error, "the program cannot start")
        return whole(command, *args, **kwargs)

    monkeypatch.setattr(ocr_process, "run", run)
    if at == "osd":
        # Without a script the first listed model reads the picture, as after any detection without an answer.
        reading = ocr_models.read_image(install.command, image)
        assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", "eng", "limit")
        install.passes(f"{_ALL} hangs", "eng hangs")
    with pytest.raises(ocr_models.OcrStopped):
        ocr_models.read_image(install.command, image)

    # Nothing was stopped before the error on the short way, so it ends the reading as it always did.
    with pytest.raises(ocr_models.OcrUnavailable if error == errno.ENOENT else OSError):
        ocr_models.read_image(install.command, image, start=ocr_models.ReadingStart(ocr_facts.LIMIT))


@posix
def test_working_files_that_cannot_be_removed_never_hide_the_stop(
    install: Install, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("PIL.Image")
    monkeypatch.setattr(ocr_process, "_IDLE_LOOKS", 20)
    install.passes(f"{_ALL} hangs", f"{_SHORT} hangs")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    kept = []

    def held(path, **_options) -> None:
        kept.append(path)
        raise OSError(errno.EBUSY, "a program holds it", path)

    picture = Path(__file__).parent / "fixtures" / "media-samples" / "ocr-eng.png"
    with monkeypatch.context() as files:
        files.setattr(os, "rmdir", held)
        with pytest.raises(ocr_models.OcrStopped):
            extract.extract_text(picture)

    assert len(kept) == 2
    # Each folder can hold a copy of the picture, so the log says once for each that it stayed, and names no picture.
    said = [record.getMessage() for record in caplog.records if "could not be removed" in record.getMessage()]
    assert len(said) == 2 and all(folder in " ".join(said) for folder in kept)
    assert picture.stem not in caplog.text


@posix
def test_the_working_folder_of_a_scanned_page_that_cannot_be_removed_is_logged(
    install: Install, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("PIL.Image")
    from PIL import Image

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(extract, "_render_pdf_page", lambda _page: Image.new("RGB", (8, 8)))
    monkeypatch.setattr(extract, "_ocr_png", lambda *_args, **_kwargs: ocr_models.OcrReading("harbour lantern", ()))

    def held(path, **_options) -> None:
        raise OSError(errno.EBUSY, "a program holds it", path)

    with monkeypatch.context() as files:
        files.setattr(os, "rmdir", held)
        assert extract._ocr_pdf_page(SimpleNamespace(close=lambda: None)) == ("harbour lantern", False)

    assert caplog.text.count("could not be removed") == 1


@posix
def test_a_reading_that_a_person_asked_for_has_more_time(install: Install, image: Path) -> None:
    install.passes(f"{_ALL} heavy")  # it needs 2,000 s, and the usual limit is 1,800 s

    assert ocr_models.read_image(install.command, image).incomplete
    (install.root / "looked").unlink()
    reading = ocr_models.read_image(install.command, image, start=ocr_models.ReadingStart(factor=4))

    assert (reading.models, reading.incomplete) == (_ALL, None)


@posix
@pytest.mark.parametrize("kept", ["3", "5"], ids=["horizontal", "vertical"])
def test_a_finished_pass_is_kept_when_another_is_stopped(
    install: Install, image: Path, monkeypatch: pytest.MonkeyPatch, kept: str
) -> None:
    monkeypatch.delenv(ocr_models.ALWAYS_LANGS_ENV)
    plans = [("eng", kept), ("Arabic", "5" if kept == "3" else "3")]
    monkeypatch.setattr(ocr_models, "passes_for", lambda _models, _script: sorted(plans, key=lambda plan: plan[1]))
    install.passes("Arabic works")

    reading = ocr_models.read_image(install.command, image)

    assert (reading.text, reading.models, reading.incomplete) == ("harbour lantern", "eng", "limit")


@posix
def test_with_one_listed_model_the_short_way_never_repeats_its_pass(
    install: Install, image: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ocr_models.ALWAYS_LANGS_ENV, "eng")
    install.passes("eng works")
    with pytest.raises(ocr_models.OcrStopped):
        ocr_models.read_image(install.command, image)
    assert install.calls == ["eng", "osd"]

    # A restart did not show that the pass is too slow, so it is tried again, and it is the whole reading.
    install.passes()
    reading = ocr_models.read_image(install.command, image, start=ocr_models.ReadingStart(ocr_facts.RESTARTS))
    assert (install.calls, reading.incomplete) == (["osd", "eng"], None)


@posix
def test_the_vertical_models_read_beside_the_listed_ones_and_never_alone(
    install: Install, image: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = tuple(
        ocr_models.Model(name, "Latin" if name == "eng" else "Hiragana", name.startswith("J"), vertical="_vert" in name)
        for name in ("eng", "jpn", "jpn_vert", "Japanese", "Japanese_vert")
    )
    monkeypatch.setattr(ocr_models, "installed_models", lambda _command: models)
    monkeypatch.setattr(ocr_models, "_detect_script", lambda *_args: "Japanese")
    assert ocr_models.passes_for(models, "Japanese")[1] == ("Japanese_vert+jpn_vert", "5")

    monkeypatch.setenv(ocr_models.ALWAYS_LANGS_ENV, "eng+jpn")
    install.passes("eng+jpn works")
    assert ocr_models.read_image(install.command, image).incomplete == "limit"
    assert install.calls == ["eng+jpn", "jpn", "Japanese_vert+jpn_vert"]

    # The pass that was stopped is the horizontal one of the short way, now or in the try before this one.
    monkeypatch.setenv(ocr_models.ALWAYS_LANGS_ENV, "Japanese")
    for start, called in ((None, ["Japanese"]), (ocr_models.ReadingStart(ocr_facts.LIMIT), [])):
        install.passes("Japanese works")
        with pytest.raises(ocr_models.OcrStopped):
            ocr_models.read_image(install.command, image, start=start)
        assert install.calls == called


def test_a_listed_model_of_another_script_never_stands_in_for_an_installed_one_that_reads_the_page() -> None:
    models = tuple(
        ocr_models.Model(name, script, own, vertical=False)
        for name, script, own in (("eng", "Latin", False), ("Hangul", "Hangul", True), ("HanS", "Han", True), ("jpn", "Han", False))
    )

    assert ocr_models._short_passes(models, ("eng", "Hangul"), "Han") == [("HanS+jpn", "3")]
    assert ocr_models._short_passes(models, ("eng", "Hangul", "jpn"), "Han") == [("jpn", "3")]
    assert ocr_models._short_passes(models, ("eng", "Hangul"), "Hangul") == [("Hangul", "3")]
    assert ocr_models._short_passes(models, ("eng", "Hangul"), "Thai") == [("eng", "3")]
    # Detection's own names for Korean and Japanese are neither the name nor the letters of these models.
    assert ocr_models._short_passes(models, ("eng", "Hangul"), "Korean") == [("eng", "3")]
    assert ocr_models._short_passes(models, ("eng", "jpn"), "Japanese") == [("eng", "3")]


@posix
def test_the_short_way_without_a_detected_script_reads_with_the_first_listed_model(install: Install, image: Path) -> None:
    install.passes(f"{_ALL} works", "osd works")

    reading = ocr_models.read_image(install.command, image)

    assert install.calls == [_ALL, "osd", "eng"]
    assert (reading.models, reading.incomplete) == ("eng", "limit")
    assert 1800 + 300 <= install.spent <= 1800 + 300 + 2 * 100  # a detection that never ends leaves time to read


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
_STOPPED_PAGE = "[The reading of this page was stopped before its end, so some or all of its text is missing.]"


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
        "[This text is incomplete: the reading of page 1 was stopped before its end. "
        "To read it again with more time, reprocess the file.]\n\n"
        f"[page 1]\n{_STOPPED_PAGE}{kept}\n\n[page 2]\n{_LAYER}"
    )
    assert "the reading of page 1 was stopped before its end" in result.warnings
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


def test_a_document_whose_every_page_tesseract_refuses_is_not_an_empty_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pypdfium2")

    def refuse(_page) -> tuple[str, bool]:
        raise ocr_models.OcrFailed("Tesseract exited 1")

    monkeypatch.setattr(extract, "_ocr_pdf_page", refuse)

    with pytest.raises(ocr_models.OcrFailed, match="Tesseract exited 1"):
        extract.extract_text(make_pdf(tmp_path / "scan.pdf", ["", ""]))


def test_a_document_that_could_not_be_read_names_what_ended_its_last_stopped_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("pypdfium2")
    ends = [ocr_models.OcrStopped("its limit"), ocr_models.OcrStopped("did no work"), ocr_models.OcrFailed("exited 1")]
    monkeypatch.setattr(extract, "_ocr_pdf_page", lambda _page: (_ for _ in ()).throw(ends.pop(0)))

    with pytest.raises(ocr_models.OcrStopped, match="did no work"):
        extract.extract_text(make_pdf(tmp_path / "scan.pdf", ["", "", ""]))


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
        "the reading of this picture was stopped before its end. "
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
    for word in ("incomplete", "stopped", "limit", "reprocess"):
        assert sidecar.relative_to(vault).as_posix() not in [hit.path for hit in find(vault, query=word, mode="keyword")]


@posix
def test_a_document_with_a_stopped_page_says_so_in_its_status_and_its_search_result(vault, install: Install, tmp_path: Path) -> None:
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL.Image")
    store, job, sidecar = _stored(vault, "scan.pdf", make_pdf(tmp_path / "scan.pdf", ["", _LAYER]).read_bytes(), "pdf")
    install.passes(*(f"{models} works" for models in _PAGE))

    _read(vault, store)

    status = media_jobs.tool_status(vault, path=job.binary_path.relative_to(vault).as_posix())
    assert status["processing"]["incomplete"].startswith("the reading of page 1 was stopped before its end. To read")
    [hit] = find(vault, query="layer", mode="keyword")
    assert (hit.path, hit.label) == (sidecar.relative_to(vault).as_posix(), "text incomplete, reading was stopped")
    assert hit.path not in [other.path for other in find(vault, query="incomplete", mode="keyword")]


def test_a_note_that_quotes_a_notice_is_still_found_by_it(vault) -> None:
    from evermatter import find_types

    quote = ocr_facts.with_incomplete_notice("harbour", ocr_facts.LIMIT)

    assert find_types.searched_media_body(quote, {"type": "note"}) == quote
    assert "incomplete" not in find_types.searched_media_body(quote, {"media_type": "image"})


def test_a_stored_word_box_points_at_its_word_behind_the_notice() -> None:
    from evermatter import media_readings
    from evermatter.ocr_facts import BoxedWord, OcrWords

    words = OcrWords("tesseract", None, (100, 50), (BoxedWord("lantern", 95.0, (1, 2, 3, 4), (0, 7)),))
    text = f"## Extracted text\n\n{ocr_facts.with_incomplete_notice('lantern', ocr_facts.LIMIT)}\n"

    batch = media_readings.server_batch(text, {"binary_sha256": "a" * 64, "binary_size": 1}, words)

    assert batch is not None
    [row] = batch.words
    assert preserve.extracted_text(text)[row[5]:row[6]] == "lantern"


def test_an_incomplete_reading_without_a_word_never_says_that_there_is_no_text() -> None:
    facts = OcrFacts(text_available=False, incomplete=ocr_facts.RESTARTS)

    text = extract.ExtractResult("", "image", "tesseract", ocr=facts).sidecar_text

    assert text == ocr_facts.with_incomplete_notice("", ocr_facts.RESTARTS)
    assert "no text" not in text


_CAUSES = (ocr_facts.LIMIT, ocr_facts.LARGER_LIMIT, ocr_facts.RESTARTS, ocr_facts.JOB_TIME)


@pytest.mark.parametrize("cause", _CAUSES)
def test_a_notice_offers_more_time_only_where_it_was_not_used_and_no_wording_is_searched(cause: str) -> None:
    from evermatter import find_types

    text = ocr_facts.with_incomplete_notice("harbour", cause, listed=True)
    bare = ocr_facts.with_incomplete_notice("harbour", cause)

    spent = cause in (ocr_facts.LARGER_LIMIT, ocr_facts.JOB_TIME)
    assert ("reprocess the file" in text, "smaller or cut picture" in text) == (not spent, spent)
    # Fewer models help only where a list of models read the picture.
    assert ("listed" in text, "listed" in bare) == (cause == ocr_facts.LARGER_LIMIT, False)
    document = ocr_facts.with_incomplete_notice("", ocr_facts.LARGER_LIMIT, [2], listed=True)
    assert "smaller or cut pages" in document and "listed" not in document
    assert find_types.searched_media_body(text, {"media_type": "image"}).strip() == "harbour"


@pytest.mark.parametrize("cause", _CAUSES)
@pytest.mark.parametrize("available", [None, True, False])
def test_the_engine_label_carries_the_incomplete_reading(available: bool | None, cause: str) -> None:
    label = engine_with_ocr_text("tesseract", OcrFacts(text_available=available, incomplete=cause))

    assert ocr_text_incomplete(label) and ocr_text_available(label) is available
    assert engine_with_ocr_text(label, OcrFacts()) == label  # the parent renders the label the child sent
    assert ocr_text_incomplete("pdfium+tesseract+incomplete")
    for whole in ("tesseract", "ocr-v1:1:tesseract", "tesseract+rapidocr-0a1b2c3d-stopped", "pdfium+tesseract", None):
        assert not ocr_text_incomplete(whole)


def test_a_notice_names_a_bounded_number_of_pages() -> None:
    text = ocr_facts.with_incomplete_notice("", ocr_facts.LIMIT, range(1, 31))

    assert "page 1, 2, " in text and "20 and 10 more was stopped" in text and "21" not in text


# --- The next try --------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_previews(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests read the ledger whole, so the job that makes a picture's preview would stand beside each reading."""
    monkeypatch.setattr(media_engines, "preview_generation_enabled", lambda *_args, **_kwargs: False)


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
        if behaviour in ("unread", "used up"):
            stopped = ocr_models.OcrStopped("no pass ended")
            stopped.used_up = behaviour == "used up"
            raise stopped
        if behaviour == "job ends":
            raise ocr_models.OcrStopped("the time of its job is over", of_job=True)
        text, _, cause = behaviour.partition("/")
        return extract.ExtractResult(text, "image", "tesseract", ocr=OcrFacts(text_available=True, incomplete=cause or None))

    monkeypatch.setattr(extract, "extract_text", extract_text)
    # The replaced reading needs no program, so the machine need not have one.
    monkeypatch.setattr(extract, "dependencies_present", lambda _media_type: True)
    monkeypatch.setattr(extract, "asr_prewarm_enabled", lambda: False)
    monkeypatch.setattr(extract, "log_diarization_readiness", lambda _vault, **_options: None)
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    return log


def _edit(store: media_jobs.MediaJobStore, statement: str, *values: object) -> None:
    conn = store._connect()
    with conn:
        conn.execute(statement, values)
    conn.close()


def _start(vault: Path, store: media_jobs.MediaJobStore, readings, *behaviours) -> tuple[str | None, int]:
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


def _crash(store: media_jobs.MediaJobStore, release: str, *, reading: bool = True) -> str | None:
    _edit(store, "UPDATE jobs SET retry_at = NULL")
    job = store.claim_next()
    assert not reading or store.begin_reading(job)
    return store.record_crash_stop(job, release=release, stop_limit=3, error="crashed", context="{}")


def _text(sidecar: Path) -> str:
    return preserve.extracted_text(sidecar.read_text(encoding="utf-8"))


def _row(vault: Path) -> dict:
    [row] = media_jobs.status(vault)["jobs"]
    return row


def test_a_picture_that_restarts_keep_cutting_goes_the_short_way_and_is_never_blocked(vault, readings) -> None:
    store, _job, sidecar = _stored_picture(vault)

    assert "readings_cut" not in _row(vault)
    assert [_start(vault, store, readings, "restart") for _ in range(5)] == [(None, 1)] * 3 + [("restarts", 1)] * 2
    store.recover_interrupted()
    assert (_row(vault)["state"], _row(vault)["readings_cut"]) == (media_jobs.PENDING, 5)

    assert _start(vault, store, readings, "harbour") == ("restarts", 1)
    assert _text(sidecar) == "harbour"


def test_upgrades_that_each_cut_the_reading_lead_to_the_short_way_and_hold_nothing_up(
    vault, readings, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, cut, _sidecar = _stored_picture(vault)
    monkeypatch.setattr(media_worker.MediaWorker, "_supervise", lambda _worker: None)
    starts, first = [], []
    for number in range(8):
        monkeypatch.setattr(media_worker, "__version__", f"99.{number}.0")
        worker = media_worker.MediaWorker(vault, execution_mode="process")
        worker.start()
        worker._thread.join(60)
        starts.append(_start(vault, store, readings, "restart"))
        store.recover_interrupted()
        _store, fresh, _sidecar = _stored(vault, f"other-{number}.png", f"picture {number}".encode(), "image")
        claimed = store.claim_next()
        first.append(claimed.binary_path == fresh.binary_path)
        store.complete(claimed)

    assert starts == [(None, 1)] * 3 + [("restarts", 1)] * 5
    assert first == [True] * 8
    assert store.get_by_binary(cut.binary_path).state == media_jobs.PENDING


def test_the_first_start_of_a_release_writes_nothing_to_an_idle_ledger(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    store.complete(store.claim_next())
    watch = sqlite3.connect(store.path)
    monkeypatch.setattr(media_worker.MediaWorker, "_supervise", lambda _worker: None)

    def written() -> int:
        return watch.execute("PRAGMA data_version").fetchone()[0]

    before = written()
    monkeypatch.setattr(media_worker, "__version__", "99.0.0")
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    worker.start()
    worker._thread.join(60)
    worker._scan_pending_ocr()

    assert written() == before
    watch.close()


def test_a_picture_that_crashes_the_reader_is_read_in_full_until_it_is_blocked_as_before(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)

    assert [_crash(store, media_worker.__version__) for _ in range(2)] == [media_jobs.PENDING] * 2
    assert store.next_pending().short_reading is None
    assert _crash(store, media_worker.__version__) == media_jobs.CHILD_CRASHED

    assert store.recover_crash_blocks("99.0.0", stop_limit=3) == 1
    assert _start(vault, store, readings, "harbour") == (None, 1)


def test_a_reading_that_restarts_cut_waits_behind_the_others(vault, readings) -> None:
    store, first, _sidecar = _stored_picture(vault)
    _start(vault, store, readings, "restart")
    _store, second, _sidecar = _stored(vault, "other.png", b"another picture", "image")
    store.recover_interrupted()

    order = [store.claim_next().binary_path.name for _ in range(2)]

    assert order == [second.binary_path.name, first.binary_path.name]


def test_a_finished_reading_forgets_the_restarts_of_a_row_that_stays(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    _edit(store, "UPDATE jobs SET do_clip = 1, readings_cut = 4")
    readings.next[:] = ["harbour"]
    claimed = store.claim_next()
    media_worker.MediaWorker(vault, execution_mode="process")._run_extraction(claimed)
    _publish(vault, store)

    conn = store._connect()
    assert [tuple(row) for row in conn.execute("SELECT do_ocr, do_clip, readings_cut FROM jobs")] == [(0, 1, 0)]
    conn.close()


def test_the_claim_finds_the_next_reading_in_an_index_without_a_sort(vault) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    asked: list[tuple[str, tuple]] = []
    conn = store._connect()

    class Asked:
        def execute(self, statement: str, parameters=()):
            asked.append((statement, tuple(parameters)))
            return conn.execute(statement, parameters)

    assert media_jobs._next_pending_row(Asked(), max_hydrations=None) is not None
    plans = [
        " / ".join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {statement}", parameters))
        for statement, parameters in asked if "ORDER BY readings_cut, id" in statement
    ]
    conn.close()

    assert plans
    for plan in plans:
        assert "jobs_ordinary_state_cuts_id (state=?)" in plan and "TEMP B-TREE" not in plan, plan


@pytest.mark.parametrize("ended", ["restart", "defer", "crash"])
def test_one_request_buys_one_reading_with_more_time(vault, readings, ended: str) -> None:
    store, job, _sidecar = _stored_picture(vault)
    for _ in range(2):
        _start(vault, store, readings, "unread")
    assert store.retry() == 1

    # A return before the reading starts keeps the right, and so does the first start of a new release.
    assert store.recover_crash_blocks("99.0.0", stop_limit=3) == 0
    store.enqueue(job)
    store.claim_next()
    store.recover_interrupted()
    _crash(store, media_worker.__version__, reading=False)
    _edit(store, "UPDATE jobs SET retry_at = NULL")
    claimed = store.claim_next()
    assert claimed.reading_factor == 4 and store.defer(claimed)

    claimed = store.claim_next()
    assert claimed.reading_factor == 4 and store.begin_reading(claimed)
    if ended == "restart":
        store.recover_interrupted()
    elif ended == "defer":
        store.defer(claimed)
    else:
        store.record_crash_stop(claimed, release="0.0.1", stop_limit=3, error="crashed", context="{}")

    assert _start(vault, store, readings, "harbour") == (None, 1)


def test_a_claim_that_moved_on_notes_no_start(vault) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    first = store.claim_next()
    store.recover_interrupted()
    store.claim_next()

    assert not store.begin_reading(first)


@pytest.mark.parametrize(("reading", "states"), [("used up", [media_jobs.BLOCKED]), ("harbour/limit", [])])
def test_a_picture_that_uses_its_whole_time_is_read_once_whatever_starts_after_it(
    vault, readings, monkeypatch: pytest.MonkeyPatch, reading: str, states: list[str]
) -> None:
    store, job, sidecar = _stored_picture(vault)
    monkeypatch.setattr(media_worker.MediaWorker, "_supervise", lambda _worker: None)

    assert _start(vault, store, readings, reading) == (None, 1)
    page = sidecar.read_text(encoding="utf-8")

    for release in ("99.0.0", "99.0.0", "99.1.0"):
        monkeypatch.setattr(media_worker, "__version__", release)
        worker = media_worker.MediaWorker(vault, execution_mode="process")
        worker.start()
        worker._thread.join(60)
        worker._scan_pending_ocr()
        store.recover_transient_failures()
        store.recover_interrupted()
        store.enqueue(job)
        media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.01)
    assert ([row["state"] for row in media_jobs.status(vault)["jobs"]], len(readings.starts)) == (states, 1)
    assert sidecar.read_text(encoding="utf-8") == page


def test_a_picture_that_reached_its_limit_leaves_the_queue_to_the_next_one(vault, readings) -> None:
    store, stopped, _sidecar = _stored_picture(vault)
    _store, _behind, sidecar = _stored(vault, "other.png", b"another picture", "image")

    _start(vault, store, readings, "used up", "harbour")

    assert _text(sidecar) == "harbour"
    assert [(row["path"], row["state"]) for row in media_jobs.status(vault)["jobs"]] == [
        (stopped.binary_path.relative_to(vault).as_posix(), media_jobs.BLOCKED)
    ]


#: The error and the start of the next step of a file whose reading hung.
_HUNG = (
    "ReadingStopped: the reading of this file stopped working and was ended",
    "check that the file opens and shows text; its reading stopped working before its time was used. To read it again, ",
)


def test_a_requested_reading_that_hangs_is_not_tried_again_and_names_the_hang(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    _start(vault, store, readings, "used up")
    assert _row(vault)["next_action"].endswith("to read it with four times the usual time, retry it")
    assert store.retry() == 1

    assert _start(vault, store, readings, "unread") == (None, 4)

    row = _row(vault)
    assert (row["state"], row["error"], row["next_action"]) == (media_jobs.BLOCKED, _HUNG[0], _HUNG[1] + "retry it")


def test_a_picture_that_two_tries_could_not_read_waits_for_a_person_whose_retry_has_more_time(vault, readings) -> None:
    store, _job, sidecar = _stored_picture(vault)

    assert _start(vault, store, readings, "unread") == (None, 1)
    assert media_jobs.status(vault)["jobs"][0]["state"] == media_jobs.PENDING
    assert _start(vault, store, readings, "unread") == ("limit", 1)

    [row] = media_jobs.status(vault)["jobs"]
    assert (row["state"], row["retryable"]) == (media_jobs.BLOCKED, True)
    assert (row["error"], row["next_action"]) == (_HUNG[0], _HUNG[1] + "retry it")
    fields = parse_frontmatter(sidecar.read_text(encoding="utf-8"))[0]
    assert (fields["processing_state"], fields["processing_next_action"]) == ("blocked", row["next_action"])

    assert store.retry() == 1
    assert _start(vault, store, readings, "harbour") == (None, 4)
    assert _text(sidecar) == "harbour"


@pytest.mark.parametrize("listed", [True, False])
def test_a_requested_reading_that_reads_nothing_asks_the_person_and_offers_no_more_time(
    vault, readings, monkeypatch: pytest.MonkeyPatch, listed: bool
) -> None:
    monkeypatch.setenv(ocr_models.ALWAYS_LANGS_ENV, "eng" if listed else "")
    store, _job, _sidecar = _stored_picture(vault)
    for _ in range(2):
        _start(vault, store, readings, "unread")
    assert store.retry() == 1

    assert _start(vault, store, readings, "used up") == (None, 4)

    row = _row(vault)
    assert (row["state"], row["error"]) == (
        media_jobs.BLOCKED, "ReadingStopped: no reading of this file ended within its time limits"
    )
    assert row["next_action"] == (
        "check that the file opens and shows text. "
        + ("Fewer listed OCR models, or a" if listed else "A") + " smaller or cut picture"
        + ("," if listed else "") + " can be read in less time."
    )


def test_a_picture_that_the_time_for_one_job_ends_is_over_the_budget_of_the_deployment(
    vault, readings, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    monkeypatch.setenv("EVERMATTER_MEDIA_JOB_TIMEOUT_SECONDS", "800")

    assert _start(vault, store, readings, "job ends") == (None, 1)
    assert _start(vault, store, readings, "job ends") == ("job-time", 1)

    row = _row(vault)
    assert (row["state"], row["error"]) == (media_jobs.BLOCKED, media_jobs.OVER_BUDGET_ERROR)
    assert "four times" not in row["next_action"]

    def lifted(_job, recorded: str | None) -> bool:
        return media_brakes.verdict_lifted(recorded, current="", config=media_brakes.settings())

    assert store.recover_memory_verdicts(lifted=lifted, include_memory_blocked=False) == 0
    monkeypatch.setenv("EVERMATTER_MEDIA_JOB_TIMEOUT_SECONDS", "900")
    assert store.recover_memory_verdicts(lifted=lifted, include_memory_blocked=False) == 1
    assert _start(vault, store, readings, "harbour") == (None, 1)


@pytest.mark.parametrize("again", ["har/larger-limit", "unread"])
def test_a_complete_text_is_never_replaced_by_an_incomplete_one(vault, readings, again: str) -> None:
    store, job, sidecar = _stored_picture(vault)
    _start(vault, store, readings, "harbour lantern")
    media_processing.reprocess_media(vault, job.binary_path)
    before = sidecar.read_bytes()

    assert _start(vault, store, readings, again) == (None, 4)

    assert sidecar.read_bytes() == before
    assert _text(sidecar) == "harbour lantern"
    [row] = media_jobs.status(vault)["jobs"]
    assert row["state"] == media_jobs.BLOCKED
    assert row["error"] == (
        "ReadingStopped: the new reading was not complete, so the earlier, complete text stays"
    )
    assert row["next_action"] == (
        _HUNG[1] + "reprocess the file again" if again == "unread"
        else "check that the file opens and shows text. A smaller or cut picture can be read in less time."
    )


@pytest.mark.parametrize(("reading", "error"), [("used up", media_jobs.READING_LIMIT_ERROR), ("unread", _HUNG[0])])
def test_a_document_of_which_no_page_was_read_is_blocked_at_once(vault, readings, reading: str, error: str) -> None:
    store, _job, _sidecar = _stored(vault, "scan.pdf", b"%PDF-1.4", "pdf")

    assert _start(vault, store, readings, reading) == (None, 1)

    row = _row(vault)
    assert (row["state"], row["error"]) == (media_jobs.BLOCKED, error)


def test_a_reprocess_replaces_an_incomplete_text(vault, readings) -> None:
    store, job, sidecar = _stored_picture(vault)
    _start(vault, store, readings, "harbour/limit")
    assert _text(sidecar).startswith("[This text is incomplete: ")

    media_processing.reprocess_media(vault, job.binary_path)
    assert _start(vault, store, readings, "harbour lantern") == (None, 4)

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

    monkeypatch.setattr(media_worker, "_RESULT_WAITS_SECONDS", (0,))

    _start(vault, store, readings, read_while_another_takes_the_ledger)

    assert (_text(sidecar), len(readings.starts)) == ("harbour", 1)


@pytest.mark.parametrize(("kind", "refusal"), [("image", "busy"), ("pdf", "busy"), ("image", "broken")])
def test_a_reading_whose_start_cannot_be_noted_is_read_and_stored(
    vault, readings, monkeypatch: pytest.MonkeyPatch, kind: str, refusal: str
) -> None:
    store, _job, sidecar = _stored_picture(vault) if kind == "image" else _stored(vault, "scan.pdf", b"%PDF-1.4", kind)
    begin = media_jobs.MediaJobStore.begin_reading

    other: list[sqlite3.Connection] = []

    def refused(ledger, job):
        if refusal == "broken":
            raise OSError("no space left on device")
        other.append(sqlite3.connect(ledger.path, isolation_level=None))
        other[0].execute("BEGIN IMMEDIATE")  # another process holds the ledger from here until the reading ends
        with monkeypatch.context() as held:
            held.setitem(media_jobs.MediaJobStore._connect.__kwdefaults__, "timeout", 0.05)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                begin(ledger, job)
            return begin(ledger, job)

    def read() -> str:
        for connection in other:
            connection.close()
        return "harbour"

    monkeypatch.setattr(media_jobs.MediaJobStore, "begin_reading", refused)

    assert _start(vault, store, readings, read) == (None, 1)

    assert (_text(sidecar), len(readings.starts), len(other)) == ("harbour", 1, 1 if refusal == "busy" else 0)


def _busy_from_the_end(store: media_jobs.MediaJobStore, monkeypatch: pytest.MonkeyPatch, ending: str):
    """A reading that ends as `ending` while another process takes the ledger, until one write was refused; and the refusals."""
    holders, refusals, busy = [], [], media_worker._ledger_busy
    monkeypatch.setattr(media_worker, "_RESULT_WAITS_SECONDS", (0,))
    monkeypatch.setitem(media_jobs.MediaJobStore._connect.__kwdefaults__, "timeout", 0.05)

    def let_go(error: BaseException) -> bool:
        refusals.append(str(error))
        while holders:
            holders.pop().close()
        return busy(error)

    def read() -> str:
        holders.append(sqlite3.connect(store.path, isolation_level=None))
        holders[0].execute("BEGIN IMMEDIATE")
        return ending

    monkeypatch.setattr(media_worker, "_ledger_busy", let_go)
    return read, refusals


def _ledger_row(store: media_jobs.MediaJobStore) -> tuple:
    conn = store._connect()
    [row] = conn.execute("SELECT state, blocked_reason, last_error, crash_stops, readings_cut, readings_unread FROM jobs")
    conn.close()
    return tuple(row)


@pytest.mark.parametrize(
    ("ending", "short", "noted", "verdict"),
    [
        ("unread", ocr_facts.LIMIT, 1, (media_jobs.READING_LIMIT, media_jobs.READING_HUNG_ERROR)),
        ("job ends", ocr_facts.JOB_TIME, -1, (media_jobs.OVER_BUDGET, media_jobs.OVER_BUDGET_ERROR)),
    ],
    ids=["hang", "end of the job's time"],
)
def test_each_end_of_a_stopped_reading_waits_for_a_busy_ledger(
    vault, readings, monkeypatch: pytest.MonkeyPatch, ending: str, short: str, noted: int, verdict: tuple[str, str]
) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    read, refusals = _busy_from_the_end(store, monkeypatch, ending)

    assert _start(vault, store, readings, read) == (None, 1)
    state, reason, _error, *counts = _ledger_row(store)
    assert (state, reason, counts) == (media_jobs.PENDING, None, [0, 0, noted])

    assert _start(vault, store, readings, read) == (short, 1)
    blocked = (media_jobs.BLOCKED, *verdict, 0, 0, 0)
    assert _ledger_row(store) == blocked

    store.recover_interrupted()
    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.01)
    assert (_ledger_row(store), len(readings.starts), len(refusals)) == (blocked, 2, 2)


@pytest.mark.parametrize(
    ("ending", "verdict"),
    [
        ("used up", (media_jobs.READING_LIMIT, media_jobs.READING_KEPT_ERROR)),
        ("job ends", (media_jobs.OVER_BUDGET, media_jobs.OVER_BUDGET_ERROR)),
        ("part/limit", (media_jobs.READING_LIMIT, media_jobs.READING_KEPT_ERROR)),
    ],
)
def test_the_verdict_of_a_stopped_reprocess_waits_for_a_busy_ledger(
    vault, readings, monkeypatch: pytest.MonkeyPatch, ending: str, verdict: tuple[str, str]
) -> None:
    store, job, sidecar = _stored_picture(vault)
    _start(vault, store, readings, "harbour")
    media_processing.reprocess_media(vault, job.binary_path)
    read, refusals = _busy_from_the_end(store, monkeypatch, ending)

    _start(vault, store, readings, read)

    kept = (media_jobs.BLOCKED, *verdict, 0, 0, 0)
    assert (_ledger_row(store), len(refusals), _text(sidecar)) == (kept, 1, "harbour")


@pytest.mark.parametrize(
    "failure",
    [media_worker.OpError("MUTATION_BUSY", "another writer holds the vault"), sqlite3.OperationalError("database is locked")],
    ids=["vault held", "index locked"],
)
def test_a_picture_vector_that_cannot_be_written_never_loses_how_the_reading_ended(
    vault, readings, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    _edit(store, "UPDATE jobs SET do_clip = 1")
    monkeypatch.setattr(embeddings, "clip_enabled", lambda: True)
    monkeypatch.setattr(embeddings, "embed_image", lambda _view: [0.0] * 512)
    monkeypatch.setattr(face_store, "active", lambda _vault: False)
    monkeypatch.setattr(clip_index.ClipIndex, "upsert", lambda *_args: (_ for _ in ()).throw(failure))

    _hangs_twice_and_is_blocked(vault, store, readings)


def test_an_offload_that_fails_never_loses_how_the_reading_ended(vault, readings, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    _edit(store, "UPDATE jobs SET do_offload = 1")
    offloads = []

    def refuse(*_args, **_options) -> None:
        offloads.append(1)
        raise media_store.MediaStoreError("MEDIA_ORIGINAL_UNVERIFIED", "the stored copy differs")

    monkeypatch.setattr(media_store, "offload", refuse)

    _hangs_twice_and_is_blocked(vault, store, readings)
    assert len(offloads) == 2


def _hangs_twice_and_is_blocked(vault: Path, store: media_jobs.MediaJobStore, readings, read="unread") -> None:
    assert _start(vault, store, readings, read) == (None, 1)
    state, reason, _error, *counts = _ledger_row(store)
    assert (state, reason, counts) == (media_jobs.PENDING, None, [0, 0, 1])

    assert _start(vault, store, readings, read) == (ocr_facts.LIMIT, 1)
    assert _ledger_row(store) == (media_jobs.BLOCKED, media_jobs.READING_LIMIT, media_jobs.READING_HUNG_ERROR, 0, 0, 0)


def _stored_shared_picture(vault: Path, monkeypatch: pytest.MonkeyPatch):
    """A picture whose bytes are a shared pool object: a pin in the ledger holds it while it is read."""
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(vault)
    store, job, sidecar = _stored_picture(vault)
    assert not job.binary_path.exists()
    return store, sidecar


def test_a_pin_that_a_busy_ledger_keeps_never_loses_how_the_reading_ended(
    vault, readings, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _sidecar = _stored_shared_picture(vault, monkeypatch)
    read, refusals = _busy_from_the_end(store, monkeypatch, "unread")

    _hangs_twice_and_is_blocked(vault, store, readings, read)
    assert len(refusals) == 2


def test_a_pin_that_a_busy_ledger_keeps_never_loses_the_text_of_a_stopped_reading(
    vault, readings, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, sidecar = _stored_shared_picture(vault, monkeypatch)
    read, refusals = _busy_from_the_end(store, monkeypatch, "harbour/limit")

    assert _start(vault, store, readings, read) == (None, 1)
    assert ("harbour" in _text(sidecar), len(refusals)) == (True, 1)


@pytest.mark.parametrize(("kind", "tries"), [("image", 7), ("pdf", 7), ("audio", 1)])
def test_only_the_result_of_a_picture_or_a_document_waits_longer_for_the_ledger(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kind: str, tries: int
) -> None:
    asked, waits = [], []

    def busy(_job, **_result):
        asked.append(1)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(media_worker.time, "sleep", waits.append)
    job = media_jobs.MediaJob(binary_path=tmp_path / "a", sidecar_path=tmp_path / "a.md", media_type=kind)

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        media_worker._write_result(job, busy, kind="extraction")

    assert (len(asked), sum(waits)) == (tries, 63 if tries > 1 else 0)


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
    _edit(store, "DROP INDEX jobs_ordinary_state_cuts_id")
    for column in ("readings_unread", "full_reading", "readings_cut"):
        _edit(store, f"ALTER TABLE jobs DROP COLUMN {column}")
    media_jobs._CURRENT_SCHEMA.clear()
    assert media_jobs.MediaJobStore(vault, create=False).next_pending() is not None  # a read before the columns exist

    later = media_jobs.MediaJobStore(vault)

    assert _start(vault, later, readings, "harbour") == (None, 1)
    assert _text(sidecar) == "harbour"


def test_a_row_that_the_release_before_returned_to_the_queue_starts_in_full(vault, readings) -> None:
    store, _job, _sidecar = _stored_picture(vault)
    for _ in range(2):
        _start(vault, store, readings, "unread")

    # The earlier release knows the state and the reason, and neither of the new columns.
    _edit(store, "UPDATE jobs SET state = 'pending', last_error = NULL, blocked_reason = NULL, blocked_context = NULL")

    assert _start(vault, store, readings, "harbour") == (None, 1)

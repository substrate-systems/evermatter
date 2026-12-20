"""A media read of an evicted original restores it in the background, never inside the request (serve-media-moments D1).

The store is a real filesystem store with real age encryption. Only the decode seams of the video read are stubbed,
as in `test_video_frames`, because these tests are about the original's bytes, not about frames.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_media_store import _configure, _offload, _volume
from test_media_store import selected_store as selected_store

from evermatter import (
    held_fs,
    media_jobs,
    media_restore,
    media_store,
    originals,
    preserve,
    reserved_paths,
    restore_throughput,
    video_frames,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import library_scope

GiB = 1024**3
RESTORE_THREAD = "media-background-restore"


@pytest.fixture(autouse=True)
def fresh_process_state(monkeypatch):
    """Each test starts as a freshly started service: no restore running. Each test's vault has no restore finished."""
    for thread in _restore_threads():
        thread.join(30)
    media_restore._RESTORES.clear()
    # The restore owns custody, not decoding: a read of the restored bytes answers one canned frame.
    monkeypatch.setattr(video_frames, "sample_stream", lambda source, path, **kwargs: video_frames.FramesResult(
        path, 100.0, [video_frames.Frame(1.0, b"\xff\xd8frame")], 1, 0, 8, kwargs.get("max_side")))
    yield
    for thread in _restore_threads():
        thread.join(30)


def _restore_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == RESTORE_THREAD]


def _video(vault: Path, name: str = "clip", size: int = 200_000) -> Path:
    """A filed video whose verified copy is in the store and whose local bytes are evicted."""
    with library_scope():
        captured = preserve.preserve(vault, scope="Test", category=name, filename=f"{name}.mp4", content="v" * size)
    path = vault / captured.path
    _offload(vault, path)
    assert media_store.evict(vault, path)
    assert originals.original_state(vault, path).state == "evicted"
    return path


def _read(vault: Path, path: Path):
    """One `read_media` video read, timed; the answer is the frames or the refusal it raised."""
    started = time.monotonic()
    try:
        answer = video_frames.get_frames(vault, path.relative_to(vault).as_posix())
    except (OpError, video_frames.VideoFramesError) as refusal:
        answer = refusal
    return answer, time.monotonic() - started


def _code(answer) -> str | None:
    return getattr(answer, "code", None)


def _until_not_restoring(vault: Path, path: Path, *, seconds: float = 30.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        answer, _ = _read(vault, path)
        if _code(answer) != media_restore.RESTORING_CODE:
            return answer
        time.sleep(0.05)
    pytest.fail("the restore never finished")


@contextmanager
def _store_reads(monkeypatch, *, held: threading.Event | None = None):
    """Count the store reads; with `held`, each counted read waits until the test sets it."""
    reads: list[str] = []
    actual = media_store.FilesystemStore.open

    @contextmanager
    def counted(self, name, version):
        reads.append(name)
        if held is not None:
            assert held.wait(30)
        with actual(self, name, version) as stream:
            yield stream

    monkeypatch.setattr(media_store.FilesystemStore, "open", counted)
    yield reads


def test_an_evicted_video_answers_restoring_at_once_and_starts_one_restore_for_repeated_reads(
    vault: Path, selected_store, monkeypatch,
):
    """Catches a read that restores inside the request, and repeated reads that each start their own restore."""
    path = _video(vault)
    monkeypatch.setenv("EVERMATTER_VAULT_READ_ONLY", "1")  # Ordinary cache fills still work.
    release = threading.Event()
    with _store_reads(monkeypatch, held=release) as reads:
        try:
            first, seconds = _read(vault, path)
            again, again_seconds = _read(vault, path)
            third, _ = _read(vault, path)
        finally:
            release.set()
        frames = _until_not_restoring(vault, path)

    assert _code(first) == media_restore.RESTORING_CODE and seconds <= 2.0
    assert _code(again) == _code(third) == media_restore.RESTORING_CODE and again_seconds <= 2.0
    answer = first.as_public_dict()
    rel = path.relative_to(vault).as_posix()
    assert answer["retry"] == {"tool": "read_media", "args": {"media": "video", "path": rel}}
    assert f"read_media(media='video', path='{rel}')" in answer["remediation"]
    assert len(reads) == 1
    assert isinstance(frames, video_frames.FramesResult) and frames.frames
    assert originals.original_state(vault, path).state == "cached"


def test_a_read_that_finds_no_file_while_the_restore_places_it_reads_the_restored_file(
    vault: Path, selected_store, monkeypatch,
):
    """Catches a read that sees no file at the path, then sees the restored file cached, and says it does not exist."""
    path = _video(vault)
    rel = path.relative_to(vault).as_posix()
    at_swap, swap, swapped = threading.Event(), threading.Event(), threading.Event()
    install = held_fs.install_temporary

    def held_install(*args, **kwargs):
        # The restore waits at the swap until a read has looked at the empty path.
        if threading.current_thread().name == RESTORE_THREAD:
            at_swap.set()
            assert swap.wait(30)
        try:
            return install(*args, **kwargs)
        finally:
            swapped.set()

    monkeypatch.setattr(held_fs, "install_temporary", held_install)
    first, _ = _read(vault, path)
    assert _code(first) == media_restore.RESTORING_CODE and at_swap.wait(30)
    resolve = reserved_paths.resolve_physical_relative

    def resolve_then_swap(root, value):
        # The read's look at the original's path finds nothing; the restore places the file right after.
        try:
            return resolve(root, value)
        except reserved_paths.ReservedPathLeafError as error:
            if error.code == "MISSING" and value == rel and not swap.is_set():
                swap.set()
                assert swapped.wait(30)
            raise

    monkeypatch.setattr(reserved_paths, "resolve_physical_relative", resolve_then_swap)
    answer, _ = _read(vault, path)

    assert swap.is_set()
    assert isinstance(answer, video_frames.FramesResult), answer


def test_a_read_at_the_instant_the_restored_name_appears_reads_the_restored_file(
    vault: Path, selected_store, monkeypatch,
):
    """Catches a restore that publishes the original under a second name first: every read in that instant refuses
    the two-named file and answers that the path does not exist."""
    path = _video(vault)
    with held_fs.acquire(vault).require() as filesystem:
        backend = type(filesystem)
    appeared, resume = threading.Event(), threading.Event()

    def held_after(name: str):
        actual = getattr(backend, name)

        def change_name(self, source, parent, leaf, *args, **kwargs):
            result = actual(self, source, parent, leaf, *args, **kwargs)
            # The restore waits right after the original's name appears, however the backend makes it appear.
            if threading.current_thread().name == RESTORE_THREAD and leaf == path.name and not appeared.is_set():
                appeared.set()
                assert resume.wait(30)
            return result

        monkeypatch.setattr(backend, name, change_name)

    held_after("link")
    held_after("rename")
    first, _ = _read(vault, path)
    assert _code(first) == media_restore.RESTORING_CODE and appeared.wait(30)
    try:
        answer, _ = _read(vault, path)
    finally:
        resume.set()

    assert isinstance(answer, video_frames.FramesResult), answer
    assert isinstance(_until_not_restoring(vault, path), video_frames.FramesResult)


def test_the_first_restore_on_a_vault_estimates_unknown_and_a_later_one_from_recent_throughput(
    vault: Path, selected_store, monkeypatch,
):
    """Catches an estimate that reads 0 or invents a number before any restore on this vault has finished."""
    first_video, second_video = _video(vault, "first"), _video(vault, "second", size=300_000)
    release = threading.Event()
    with _store_reads(monkeypatch, held=release):
        try:
            first, _ = _read(vault, first_video)
        finally:
            release.set()
        _until_not_restoring(vault, first_video)
    for thread in _restore_threads():
        thread.join(30)
    held = threading.Event()
    with _store_reads(monkeypatch, held=held):
        try:
            second, _ = _read(vault, second_video)
            repeated, _ = _read(vault, second_video)
        finally:
            held.set()

    assert first.as_public_dict()["estimated_seconds"] == "unknown"
    assert first.as_public_dict()["remaining_bytes"] == 200_000
    for answer in (second, repeated):
        public = answer.as_public_dict()
        assert public["remaining_bytes"] == 300_000
        assert isinstance(public["estimated_seconds"], int) and public["estimated_seconds"] >= 1


def test_the_first_restore_after_a_restart_estimates_from_the_restores_that_finished_before_it(
    vault: Path, selected_store,
):
    """Catches a first read after a restart that says `unknown` although restores finished before the restart."""
    finished, next_video = _video(vault, "finished"), _video(vault, "next", size=300_000)
    _read(vault, finished)
    assert isinstance(_until_not_restoring(vault, finished), video_frames.FramesResult)
    for thread in _restore_threads():
        thread.join(30)
    # A new process stands for the restarted service: it shares the vault and its state, never this one's memory.
    started = subprocess.run(
        [sys.executable, "-c", (
            "import sys; from pathlib import Path; from evermatter import media_restore; "
            "a = media_restore._Restore(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])).answer(); "
            "print(a.estimate_seconds, a.estimate_basis, sep='|')"
        ), str(vault), str(next_video), "300000"],
        capture_output=True, text=True, timeout=120, check=False,
    )

    assert started.returncode == 0, started.stderr
    seconds, basis = started.stdout.strip().splitlines()[-1].split("|")
    assert int(seconds) >= 1 and basis == media_restore.BASIS_RECENT_RESTORES


def _hold_the_only_slot(vault: Path, monkeypatch, selected_store, release: threading.Event):
    """Evict a second original and start its inline hydration, held at its store read, with one slot configured."""
    from concurrent.futures import ThreadPoolExecutor

    other = _video(vault, "other")
    _configure(selected_store, vault, max_hydrations=1)
    entered = threading.Event()
    actual = media_store.FilesystemStore.open
    other_object = originals.original_state(vault, other).reference.object

    @contextmanager
    def held_for_other(self, name, version):
        if name == other_object:
            entered.set()
            assert release.wait(60)
        with actual(self, name, version) as stream:
            yield stream

    monkeypatch.setattr(media_store.FilesystemStore, "open", held_for_other)

    def read_other():
        with media_store.open_original(vault, other) as source:
            return source.stream.read()

    pool = ThreadPoolExecutor(max_workers=1)
    pending = pool.submit(read_other)
    assert entered.wait(30)
    return pool, pending, other


def test_a_busy_slot_is_waited_for_within_the_restore_wait_and_the_reads_never_see_store_busy(
    vault: Path, selected_store, monkeypatch,
):
    """Catches a restore that gives up on a busy slot at once, or a read answered `MEDIA_STORE_BUSY` meanwhile.

    Also catches a waiting estimate that leaves out the bytes the slot's holder is restoring ahead of this one.
    """
    path = _video(vault)
    # Restores finished before, at 1,000 bytes a second: slow enough that the bytes ahead show in whole seconds.
    restore_throughput.record(vault, 10_000, 10.0)
    release = threading.Event()
    pool, pending, other = _hold_the_only_slot(vault, monkeypatch, selected_store, release)
    try:
        waiting = [_read(vault, path)[0] for _ in range(3)]
        # The restore meets the held slot only after its own setup, which takes seconds on a loaded machine.
        deadline = time.monotonic() + 30
        later, _ = _read(vault, path)
        while (_code(later) == media_restore.RESTORING_CODE and time.monotonic() < deadline
               and later.as_public_dict()["estimate_basis"] != media_restore.BASIS_BYTES_AHEAD):
            time.sleep(0.05)
            later, _ = _read(vault, path)
    finally:
        release.set()
        pending.result(30)
        pool.shutdown()
    frames = _until_not_restoring(vault, path)

    assert [_code(answer) for answer in (*waiting, later)] == [media_restore.RESTORING_CODE] * 4
    public = later.as_public_dict()
    ahead = originals.original_state(vault, other).binary_size + originals.original_state(vault, path).binary_size
    assert public["estimate_basis"] == "bytes ahead and recent restores"
    assert public["estimated_seconds"] == -(-ahead // 1_000)
    assert isinstance(public["waited_seconds"], int) and public["waited_seconds"] >= 0
    assert "another waiting restore may take that slot first" in public["message"]
    assert isinstance(frames, video_frames.FramesResult)
    assert originals.original_state(vault, path).state == "cached"


def test_a_slot_that_stays_busy_past_the_restore_wait_answers_restore_expired(vault: Path, selected_store, monkeypatch):
    """Catches a restore that waits forever for a slot, or whose end the next read never hears of."""
    monkeypatch.setenv("EVERMATTER_MEDIA_RESTORE_WAIT_SECONDS", "1")
    path = _video(vault)
    release = threading.Event()
    pool, pending, _other = _hold_the_only_slot(vault, monkeypatch, selected_store, release)
    try:
        started, _ = _read(vault, path)
        for thread in _restore_threads():
            thread.join(30)
        expired, _ = _read(vault, path)
        restarted, _ = _read(vault, path)
    finally:
        release.set()
        pending.result(30)
        pool.shutdown()

    assert _code(started) == media_restore.RESTORING_CODE
    assert _code(expired) == media_restore.RESTORE_EXPIRED_CODE
    # The expiry is answered once; the read after it starts the restore again.
    assert _code(restarted) == media_restore.RESTORING_CODE


def _floors(selected_store, vault: Path) -> None:
    """An upload floor above the hard floor, and a small-save size that every test original exceeds."""
    _configure(selected_store, vault, upload_floor_bytes=8 * GiB, small_save_floor_bytes=2 * GiB, small_save_bytes=0)


@pytest.mark.parametrize("cause", ["unmounted", "no_limits", "too_large", "no_room"])
def test_a_restore_that_cannot_run_is_refused_at_once_and_starts_nothing(
    vault: Path, selected_store, monkeypatch, cause,
):
    """Catches a read that answers `MEDIA_RESTORING` for a restore that can never finish, and so asks for a retry
    that cannot help, or that reads the store before refusing."""
    path = _video(vault)
    expected = {"unmounted": "MEDIA_STORE_UNAVAILABLE", "no_limits": "MEDIA_STORE_UNAVAILABLE",
                "too_large": media_store.HYDRATION_TOO_LARGE_CODE, "no_room": "MEDIA_SPACE_BUSY"}[cause]
    if cause == "unmounted":
        root = Path(selected_store[0]["root"])
        root.rename(root.with_name("unmounted"))
    elif cause == "no_limits":
        _configure(selected_store, vault, max_temporary_bytes=None, max_hydrations=None)
    elif cause == "too_large":
        _configure(selected_store, vault, max_temporary_bytes=100_000)  # the original holds 200,000 bytes
    else:
        _floors(selected_store, vault)
        # Room above the hard floor, short of the upload floor that a hydration of this size meets.
        monkeypatch.setattr(shutil, "disk_usage", _volume(1 << 42, (1 << 42) - 4 * GiB))

    with _store_reads(monkeypatch) as reads:
        answer, seconds = _read(vault, path)

    assert _code(answer) == expected and seconds <= 2.0
    assert _restore_threads() == [] and reads == []
    assert originals.original_state(vault, path).state == "evicted"
    if cause == "no_room":
        public = answer.as_public_dict()
        assert public["floor_bytes"] == 8 * GiB and public["free_bytes"] == 4 * GiB


def test_a_space_refusal_during_the_restore_answers_the_next_read_with_space_busy(
    vault: Path, selected_store, monkeypatch,
):
    """Catches a restore that turns a full volume into a busy slot, so the reader waits on a retry that never helps."""
    path = _video(vault)
    _floors(selected_store, vault)
    full = threading.Event()
    roomy, short = _volume(1 << 42, 0), _volume(1 << 42, (1 << 42) - 4 * GiB)
    monkeypatch.setattr(shutil, "disk_usage", lambda where: (short if full.is_set() else roomy)(where))
    actual = media_store.FilesystemStore.open

    @contextmanager
    def filling(self, name, version):
        full.set()  # Another writer fills the volume once the restore has started.
        with actual(self, name, version) as stream:
            yield stream

    monkeypatch.setattr(media_store.FilesystemStore, "open", filling)

    started, _ = _read(vault, path)
    refused = _until_not_restoring(vault, path)
    full.clear()
    monkeypatch.setattr(media_store.FilesystemStore, "open", actual)
    restarted, _ = _read(vault, path)
    frames = _until_not_restoring(vault, path)

    assert _code(started) == media_restore.RESTORING_CODE
    assert _code(refused) == "MEDIA_SPACE_BUSY"
    assert refused.as_public_dict()["floor_bytes"] == 8 * GiB
    assert _code(restarted) == media_restore.RESTORING_CODE
    assert isinstance(frames, video_frames.FramesResult)


def test_a_restored_original_stays_through_an_eviction_pass_within_the_idle_window(
    vault: Path, selected_store, monkeypatch,
):
    """Catches a restore that records no owner read, so the next eviction pass removes it before the caller retries."""
    path = _video(vault)
    unread = _video(vault, "unread")
    assert _code(_read(vault, path)[0]) == media_restore.RESTORING_CODE
    for thread in _restore_threads():
        thread.join(30)
    # The control: an original restored with no owner read is the one a pass under pressure takes.
    assert media_store.hydrate_evicted(vault, unread)
    _configure(selected_store, vault, minimum_idle_seconds=3600)
    monkeypatch.setattr(shutil, "disk_usage", _volume(1_000_000, 700_000, path, unread))

    media_store.evict_to_target(vault)

    assert originals.original_state(vault, unread).state == "evicted"
    assert originals.original_state(vault, path).state == "cached"
    assert isinstance(_read(vault, path)[0], video_frames.FramesResult)


def test_callers_that_pass_a_deadline_without_background_restore_still_restore_inline(
    vault: Path, selected_store,
):
    """Catches a deadline taken to mean "restore in the background", which would break preview jobs and downloads."""
    preview, download = _video(vault, "preview"), _video(vault, "download")
    deadline = time.monotonic() + 60

    # A preview job's open: a deadline and strict custody.
    with media_store.open_original(vault, preview, deadline=deadline, strict_custody=True) as source:
        previewed = source.stream.read()
    # A download's hold, which reads its bytes through the held handle.
    with media_store.hold_original(vault, download.relative_to(vault).as_posix(),
                                   recorded_sha256=lambda version: None, deadline=deadline) as held:
        assert held is not None

    assert previewed == b"v" * 200_000
    assert originals.original_state(vault, preview).state == "cached"
    assert originals.original_state(vault, download).state == "cached"
    assert _restore_threads() == [] and media_restore._RESTORES == {}


def test_the_restore_needs_no_media_worker_and_no_job(vault: Path, selected_store, monkeypatch):
    """Catches a restore queued as a job or behind the media worker, which never runs with extraction disabled
    and waits behind a long transcription."""
    from evermatter.media_worker_child import _VaultLock

    path = _video(vault)
    monkeypatch.setenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", "1")
    ledger = media_jobs.MediaJobStore(vault)
    with sqlite3.connect(ledger.path) as connection:
        jobs_before = connection.execute("SELECT id, state FROM jobs ORDER BY id").fetchall()
    worker = _VaultLock(media_jobs.worker_lock_path(vault))
    assert worker.acquire()  # A media worker busy with a long job holds this lock throughout.
    try:
        started, _ = _read(vault, path)
        frames = _until_not_restoring(vault, path)
    finally:
        worker.release()

    assert _code(started) == media_restore.RESTORING_CODE
    assert isinstance(frames, video_frames.FramesResult)
    with sqlite3.connect(ledger.path) as connection:
        assert connection.execute("SELECT id, state FROM jobs ORDER BY id").fetchall() == jobs_before


def test_a_failed_restore_answers_its_own_code_once(vault: Path, selected_store, monkeypatch):
    """Catches a failed restore whose reader keeps hearing `MEDIA_RESTORING`, or never hears why it ended."""
    path = _video(vault)
    actual = media_store.FilesystemStore.open
    gone = threading.Event()

    @contextmanager
    def store_lost(self, name, version):
        if gone.is_set():
            raise media_store.MediaStoreError("MEDIA_STORE_UNAVAILABLE", "the store went away during the restore")
        with actual(self, name, version) as stream:
            yield stream

    gone.set()
    monkeypatch.setattr(media_store.FilesystemStore, "open", store_lost)
    started, _ = _read(vault, path)
    failed = _until_not_restoring(vault, path)
    gone.clear()
    retried, _ = _read(vault, path)

    assert _code(started) == media_restore.RESTORING_CODE
    assert _code(failed) == "MEDIA_STORE_UNAVAILABLE"
    assert _code(retried) == media_restore.RESTORING_CODE
    assert isinstance(_until_not_restoring(vault, path), video_frames.FramesResult)



def test_an_evicted_recording_answers_restoring_to_the_audio_read(vault: Path, selected_store, monkeypatch):
    """Catches an audio read that restores inside the request, or whose retry call drops the range or the kind."""
    from evermatter import audio_read

    with library_scope():
        captured = preserve.preserve(vault, scope="Test", category="talk", filename="talk.flac", content="a" * 200_000)
    path = vault / captured.path
    _offload(vault, path)
    assert media_store.evict(vault, path)
    rel = path.relative_to(vault).as_posix()
    release = threading.Event()
    with _store_reads(monkeypatch, held=release) as reads:
        started = time.monotonic()
        try:
            with pytest.raises(OpError) as first:
                audio_read.read_audio(vault, rel, start_sec=600.0, end_sec=630.0)
            seconds = time.monotonic() - started
            with pytest.raises(OpError) as again:
                audio_read.read_audio(vault, rel, start_sec=600.0, end_sec=630.0)
        finally:
            release.set()
    for thread in _restore_threads():
        thread.join(30)

    assert first.value.code == again.value.code == media_restore.RESTORING_CODE and seconds <= 2.0
    answer = first.value.as_public_dict()
    assert answer["retry"] == {"tool": "read_media", "args": {
        "media": "audio", "path": rel, "start_sec": 600.0, "end_sec": 630.0}}
    assert answer["message"].startswith("The recording is being restored")
    assert "read_media(media='audio', path=" in answer["remediation"] and "start_sec=600.0" in answer["remediation"]
    assert len(reads) == 1
    assert originals.original_state(vault, path).state == "cached"


def test_a_running_restore_estimates_from_its_own_rate_and_says_so(vault: Path, monkeypatch) -> None:
    """Catches a retry that repeats the recent-restores estimate after the transfer itself has shown its real rate."""
    clock = [100.0]
    monkeypatch.setattr(media_restore.time, "monotonic", lambda: clock[0])
    restore = media_restore._Restore(vault, vault / "clip.mp4", 10_000)
    restore._advance(1_000)  # The first chunk starts the clock; its bytes are not timed.
    restore._advance(1_000)
    clock[0] += 0.5
    early = restore.answer()
    clock[0] += 1.5  # 1,000 timed bytes in 2 s: 500 bytes a second.
    running = restore.answer()

    assert early.estimate_basis != "this restore"
    assert (running.remaining_bytes, running.estimate_seconds, running.estimate_basis) == (8_000, 16, "this restore")
    assert media_restore.retry_answer(running, what="video", arguments={"media": "video"}).as_public_dict()[
        "estimate_basis"] == "this restore"


def test_the_restoring_answer_names_the_call_the_serving_surface_lists() -> None:
    """Catches a retry that names `read_media` on a public surface, which lists no tool of that name."""
    from evermatter import capabilities

    public = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public"
    )
    with capabilities.active_surface(public):
        answer = media_restore.retry_answer(media_restore.MediaRestoring(10, None), what="recording",
                                            arguments={"media": "audio", "path": "Archive/a.flac", "start_sec": 3.0})

    public_answer = answer.as_public_dict()
    assert "inspect_memory(operation='media.audio'" in public_answer["remediation"]
    assert public_answer["retry"] == {"tool": "inspect_memory", "args": {
        "operation": "media.audio", "arguments": {"path": "Archive/a.flac", "start_sec": 3.0}}}

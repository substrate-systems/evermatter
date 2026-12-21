"""A video's scene frames on a real media worker: bounded batches, rebuilds and owner re-detection.

OpenSpec change keep-every-slide-change, D5 and D6. Detection, the exact frame read and the picture
model are the seams a test sets; the worker, the frame commits, the trash and the job store are real.
"""

from __future__ import annotations

import gc
import io
import math
import os
import threading
import time
import weakref
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest
from test_media_store import _offload
from test_media_store import selected_store as selected_store  # noqa: F401 - the fixture, by name
from test_speech_attach_door import _call, _session
from test_speech_attach_door import build as build  # noqa: F401 - the fixture, by name

from evermatter import (
    backfill,
    commands,
    deferred_index,
    delete_file,
    embeddings,
    extract,
    graph_sync,
    media_jobs,
    media_worker,
    memory_refs,
    move_file,
    preserve,
    scene_frames,
    source_custody,
    trash_metadata,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.embeddings import Scene, SceneDetection
from evermatter.governance import store as governance_store

Image = pytest.importorskip("PIL.Image")

COMMIT = "background_media_scene_frame_commit"
REMOVE = "background_media_scene_frame_remove"
TRASH = "background_media_scene_frame_trash"


class _FakeClip:
    def encode(self, images, **_kwargs) -> np.ndarray:
        return np.ones((len(images), embeddings.CLIP_DIM), dtype=np.float32)


class _Video:
    """One preserved video whose scenes a test sets.

    Detection finds a scene at each of `times`. An exact read lands on the time it asks for, except
    for a time in `misses`, which lands 5 s later as a raw container time would, and a time in
    `unreadable`, whose decode fails.
    """

    def __init__(
        self, vault: Path, monkeypatch: pytest.MonkeyPatch, *, data: bytes = b"talk-v1", pending: bool = False,
        filename: str = "talk.mp4",
    ) -> None:
        """`pending` stores an upload whose page waits for its transcript; otherwise the page holds one."""
        monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
        monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_FRAMES", "1")
        self.vault = vault
        saved = (
            preserve.preserve_stream(
                vault, scope="Rental", category="video", filename=filename, stream=io.BytesIO(data), media_pending=True
            )
            if pending
            else preserve.preserve_bytes(vault, scope="Rental", category="video", filename=filename, data=data, text="talk")
        )
        self.rel = saved.path
        self.path = vault / saved.path
        self.sidecar = vault / saved.sidecar_path
        self.times: list[float] = []
        self.misses: set[float] = set()
        self.unreadable: set[float] = set()
        self.detections = 0
        self.decode_sizes: list[int] = []
        self.alive_at_decode: list[int] = []
        self._decoded: list[weakref.ref] = []
        #: A deeper pass's view: the video's length, each boundary's score, and a hook run before each decode.
        self.length: float | None = None
        self.scores: dict[float, float] = {}
        self.on_decode = None
        monkeypatch.setattr(embeddings, "get_clip_model", lambda: _FakeClip())
        monkeypatch.setattr(embeddings, "detect_video_scenes", self._detect)
        monkeypatch.setattr(embeddings, "detect_range_scenes", self._detect_range)
        monkeypatch.setattr(embeddings, "_decode_frames_at", self._decode)

    def _detect(self, path, *, capacity=None) -> SceneDetection:
        self.detections += 1
        return SceneDetection(path, [Scene(t, t, t, 0.0) for t in self.times])

    def _detect_range(self, _path, start: float, end: float):
        """A deeper pass's detection: each of `times` in the range is a boundary, and a keyframe lies every 2 s."""
        self.detections += 1
        scenes = [Scene(t, t, t, self.scores.get(t, 1.0)) for t in self.times if start <= t <= end]
        keyframes = {2.0 * i for i in range(int(start // 2), int(end // 2) + 1)} | {scene.rep_ts for scene in scenes}
        return scenes, sorted(t for t in keyframes if start <= t <= end), self.length

    def _decode(self, _path, ts_list, *, exact=False, landed_out=None, **_kwargs) -> list[object]:
        if self.on_decode is not None:
            self.on_decode()
        gc.collect()
        self.alive_at_decode.append(sum(ref() is not None for ref in self._decoded))
        self.decode_sizes.append(len(ts_list))
        images = []
        for t in ts_list:
            if t in self.unreadable:
                images.append(None)
                if landed_out is not None:
                    landed_out.append(None)
                continue
            image = Image.new("RGB", (32, 18), (int(t) % 251, 40, 80))
            self._decoded.append(weakref.ref(image))
            images.append(image)
            if landed_out is not None:
                landed_out.append(t + 5.0 if t in self.misses else t)
        return images

    def process(self, worker: media_worker.MediaWorker | None = None) -> media_worker.MediaWorker:
        worker = worker or media_worker.MediaWorker(self.vault, execution_mode="inline")
        worker._process(
            media_worker._Job(
                binary_path=self.path, sidecar_path=self.sidecar, media_type="video", do_ocr=False, do_clip=True
            )
        )
        return worker

    def frames(self) -> list[scene_frames.StoredFrame]:
        return scene_frames.stored_frames(self.vault, self.path)

    def frame_ms(self) -> list[int]:
        return [frame.ms for frame in self.frames()]

    def vector_ms(self) -> list[int]:
        return sorted(scene_frames.frame_timestamp_ms(t) for t in embeddings.ClipIndex(self.vault).frame_timestamps(self.rel))

    def trashed(self) -> list[str]:
        trash = self.vault / "Knowledge Base" / "_trash"
        if not trash.is_dir():
            return []
        return sorted(p.name for p in trash.rglob("*scene-*") if not p.name.endswith(trash_metadata.METADATA_SUFFIX))

    def unmark(self) -> None:
        """Make every stored frame a frame written before the clock marker."""
        for frame in self.frames():
            text = frame.sidecar.read_text(encoding="utf-8")
            frame.sidecar.write_text(text.replace(f"frame_clock: {scene_frames.FRAME_CLOCK}\n", ""), encoding="utf-8")

    def unhash(self) -> None:
        """Make every stored frame a frame written before frames recorded the video hash."""
        for frame in self.frames():
            text = frame.sidecar.read_text(encoding="utf-8")
            assert frame.parent_sha256 is not None
            frame.sidecar.write_text(text.replace(frame.parent_sha256, ""), encoding="utf-8")

    def link_from_note(self, *frames: scene_frames.StoredFrame) -> None:
        note = self.vault / "Knowledge Base" / "Notes" / "Insights" / "slide-ref.md"
        links = ", ".join(f"[[{frame.jpg.relative_to(self.vault).as_posix()}]]" for frame in frames)
        note.write_text(
            "---\ntype: insight\ncreated: 2026-05-23\nupdated: 2026-05-23\ntags: []\n---\n"
            f"# Slide\n\nThe chart is in {links}.\n",
            encoding="utf-8",
        )

    def redetect(self, **window: float) -> dict:
        """Ask for a re-detection, or with `start_sec` and `end_sec` a deeper pass."""
        return commands.op_process_media(self.vault, path=self.rel, operation="redetect-scenes", **window)

    def scene_status(self) -> dict | None:
        return media_jobs.tool_status(self.vault, path=self.rel).get("scene_frames")


class _Holds:
    """The real writer lease, recording each background hold: its operation and the frames on disk as it opens.

    With `save_during`, a foreground save starts waiting for the boundary while the first hold of that
    operation is open, and records itself when it gets in.
    """

    def __init__(self, video: _Video, *, save_during: str | None = None) -> None:
        self.real = writer_lease.get_manager()
        self.video = video
        self.opened: list[tuple[str, int]] = []
        self.saver: threading.Thread | None = None
        self._save = save_during

    def __getattr__(self, name: str):
        return getattr(self.real, name)

    @contextmanager
    def mutation_guard(self, vault, **metadata):
        operation = str(metadata.get("operation"))
        with self.real.mutation_guard(vault, **metadata):
            self.opened.append((operation, len(self.video.frames())))
            if operation == self._save and self.saver is None:
                self.saver = threading.Thread(target=self._foreground_save, args=(vault,))
                self.saver.start()
                coordinator = self.real._mutation_coordinator_for(vault)  # noqa: SLF001
                deadline = time.monotonic() + 15.0
                while coordinator.waiter_count() == 0 and time.monotonic() < deadline:
                    time.sleep(0.001)
                assert coordinator.waiter_count() > 0
            yield

    def _foreground_save(self, vault) -> None:
        with self.real.mutation_guard(vault, operation="foreground_save"):
            self.opened.append(("foreground_save", len(self.video.frames())))

    def of(self, operation: str) -> list[int]:
        return [on_disk for opened, on_disk in self.opened if opened == operation]


@pytest.fixture
def holds(monkeypatch: pytest.MonkeyPatch):
    def install(video: _Video, **options) -> _Holds:
        recorder = _Holds(video, **options)
        monkeypatch.setattr(media_worker, "get_manager", lambda: recorder)
        return recorder

    return install


def _slides(count: int) -> list[float]:
    return [10.0 * i for i in range(count)]


def _scan_queues(video: _Video, monkeypatch: pytest.MonkeyPatch, mode: str = "inline") -> bool:
    """Whether a worker's startup scan queues a job for the video."""
    scan = media_worker.MediaWorker(video.vault, execution_mode=mode)
    queued: list[Path] = []
    monkeypatch.setattr(scan, "enqueue", lambda **job: queued.append(job["binary_path"]))
    scan._scan_unindexed_images()
    return video.path in queued


# ---------------- D5: bounded batches ----------------


def test_a_long_video_decodes_one_batch_at_a_time_and_commits_in_three_holds(vault, monkeypatch, holds) -> None:
    """Catches a worker that decodes every frame before encoding (all 120 pictures in memory) or commits
    the whole set in one hold, which blocks every foreground save for the length of the commit."""
    monkeypatch.setenv("EVERMATTER_MAX_VIDEO_KEYFRAMES", "120")
    video = _Video(vault, monkeypatch)
    video.times = _slides(120)
    recorder = holds(video, save_during=COMMIT)
    samples = _prepared_batches(monkeypatch)

    video.process()
    recorder.saver.join(15.0)

    assert video.frame_ms() == [10_000 * i for i in range(120)]
    assert video.vector_ms() == video.frame_ms()
    assert max(video.decode_sizes) <= embeddings.SCENE_DECODE_BATCH
    assert max(video.alive_at_decode) == 0  # each batch's pictures are gone before the next decode
    # Each batch opens its own hold after the one before has committed, and a save that waited
    # during the first hold gets the boundary before the second.
    assert [op for op, _ in recorder.opened if op in {COMMIT, "foreground_save"}] == [
        COMMIT, "foreground_save", COMMIT, COMMIT
    ]
    assert recorder.of(COMMIT) == [0, 40, 80]
    # Outside exact-v4 a batch carries no picture samples: they would have to match the whole set.
    assert samples == [(40, None)] * 3


def _prepared_batches(monkeypatch: pytest.MonkeyPatch, *, refuse: bool = False) -> list[tuple[int, int | None]]:
    """Record each prepared frame batch as (frames, picture samples); `refuse` stops at preparation."""
    calls: list[tuple[int, int | None]] = []
    real = scene_frames.prepare_scene_frames

    def prepare(root, path, scenes, *, parent_clip_samples=None, **kwargs):
        calls.append((len(scenes), None if parent_clip_samples is None else len(parent_clip_samples)))
        return None if refuse else real(root, path, scenes, parent_clip_samples=parent_clip_samples, **kwargs)

    monkeypatch.setattr(scene_frames, "prepare_scene_frames", prepare)
    return calls


def test_an_exact_v4_vault_prepares_the_whole_set_in_one_batch_with_its_picture_samples(vault, monkeypatch) -> None:
    """Catches batching on exact-v4, where each batch's picture samples would have to match the whole
    frame set and the catalog would refuse every batch."""
    monkeypatch.setenv("EVERMATTER_MAX_VIDEO_KEYFRAMES", "120")
    video = _Video(vault, monkeypatch)
    video.times = _slides(50)
    monkeypatch.setattr(scene_frames, "picture_sample_capacity", lambda _root: 60)
    # This vault has no exact-v4 catalog to publish into, so the batch stops after preparation.
    samples = _prepared_batches(monkeypatch, refuse=True)

    video.process()

    assert samples == [(50, 50)]


def test_a_failed_later_batch_keeps_the_earlier_frames_and_a_rerun_completes_the_set(vault, monkeypatch) -> None:
    """Catches a commit that clears the frames of the current bytes before writing, or that counts a
    partial set as done, so the missing slides never get frames."""
    monkeypatch.setenv("EVERMATTER_MAX_VIDEO_KEYFRAMES", "120")
    video = _Video(vault, monkeypatch)
    video.times = _slides(120)
    real_write = scene_frames.batch_atomic_write
    calls = {"n": 0}

    def fail_second(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(scene_frames, "batch_atomic_write", fail_second)
    video.process()
    assert video.frame_ms() == [10_000 * i for i in range(40)]
    assert len(video.vector_ms()) == 120
    assert not scene_frames.is_complete(
        embeddings.ClipIndex(vault).frame_timestamps(video.rel), scene_frames.frame_set(vault, video.path)
    )

    first = {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()}
    detections = video.detections
    video.process()

    assert video.frame_ms() == [10_000 * i for i in range(120)]
    assert video.detections == detections  # completed at the stored vector times, not detected again
    assert all(video.frames()[i].sidecar.read_text(encoding="utf-8") == first[name] for i, name in enumerate(first))


def test_a_frame_the_owner_moved_away_is_not_written_again_and_no_frame_is_removed(vault, monkeypatch) -> None:
    """Catches a completion that gives a moved frame's old name to a new frame, which takes the moved
    page's old links, or that removes the video's other frames when the commit skips one."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(3)
    video.process()
    moved = video.frames()[1]
    pages = {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames() if frame != moved}
    memory_refs.ReferenceIndex(vault).rebuild_all()
    destination = vault / "Knowledge Base" / "Evidence" / "Rental" / "kept"
    destination.mkdir(parents=True)
    move_file.move_file(
        vault,
        old_path=moved.sidecar.relative_to(vault).as_posix(),
        new_path=(destination / moved.sidecar.name).relative_to(vault).as_posix(),
        update_wikilinks=False,
    )

    video.process()

    assert {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()} == pages
    assert (destination / moved.sidecar.name).is_file()
    assert video.vector_ms() == [0, 10_000, 20_000]


def test_a_changed_video_clears_its_old_frames_in_bounded_holds_before_the_first_new_batch(
    vault, monkeypatch, holds
) -> None:
    """Catches a replacement that removes all 120 old frames in one hold, or writes new frames beside
    the old ones, so hits attach pictures of bytes the video no longer has."""
    monkeypatch.setenv("EVERMATTER_MAX_VIDEO_KEYFRAMES", "120")
    video = _Video(vault, monkeypatch)
    video.times = _slides(120)
    video.process()
    old = {frame.parent_sha256 for frame in video.frames()}

    video.path.write_bytes(b"talk-v2, re-encoded")
    video.times = [5.0 + t for t in _slides(120)]
    recorder = holds(video)
    video.process()

    assert recorder.of(REMOVE) == [120, 80, 40]
    assert recorder.of(COMMIT) == [0, 40, 80]
    assert video.frame_ms() == [5_000 + 10_000 * i for i in range(120)]
    assert {frame.parent_sha256 for frame in video.frames()}.isdisjoint(old)


def test_lost_picture_vectors_are_rebuilt_at_the_stored_frame_times_without_detecting(vault, monkeypatch) -> None:
    """Catches a startup scan that detects a framed video again: a changed setting would then add,
    shift or drop slides the owner already has, without asking."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(6)
    video.process()
    pages = {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()}
    embeddings.ClipIndex(vault).delete(video.rel)
    video.times = _slides(9)  # a setting changed since

    video.process()

    assert video.detections == 1
    assert video.vector_ms() == [10_000 * i for i in range(6)]
    assert {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()} == pages


def test_a_rebuild_stores_no_vector_for_a_time_it_cannot_read_and_records_the_verdict(vault, monkeypatch) -> None:
    """Catches a rebuild that stores the neighbouring keyframe's vector under a stored time, so a
    search hit opens a frame that shows another slide."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(4)
    video.process()
    pages = {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()}
    embeddings.ClipIndex(vault).delete(video.rel)
    video.misses = {20.0}
    video.unreadable = {30.0}

    video.process()

    assert video.vector_ms() == [0, 10_000]
    assert {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()} == pages
    assert video.scene_status() == {"needs_redetection": True, "redetection": None}


def test_the_scan_leaves_a_video_with_a_verdict_until_its_bytes_change_or_the_owner_redetects(
    vault, monkeypatch
) -> None:
    """Catches a startup scan that queues the same failing rebuild at every start, and a verdict that
    outlives new bytes or the owner's re-detection."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()
    embeddings.ClipIndex(vault).delete(video.rel)
    video.misses = {0.0, 10.0}
    video.process()
    assert video.vector_ms() == []

    def scanned(mode: str) -> bool:
        return _scan_queues(video, monkeypatch, mode)

    assert not scanned("inline") and not scanned("process")

    page = video.sidecar.read_text(encoding="utf-8")
    video.sidecar.write_text(page.replace("binary_sha256: ", "binary_sha256: 0"), encoding="utf-8")
    assert scanned("inline")  # the page names other bytes now
    video.sidecar.write_text(page, encoding="utf-8")
    assert not scanned("inline")

    video.redetect()
    assert scanned("inline") and scanned("process")
    video.misses = set()  # the owner's re-detection now lands where the frames are
    video.process()
    assert video.scene_status()["needs_redetection"] is False
    # Frames that match but lost vectors are not `unchanged`: the vectors come back, nothing is added.
    assert video.vector_ms() == [0, 10_000]
    assert video.scene_status()["last_redetection"] == {
        "outcome": "done", "kept": 2, "added": 0, "trashed": 0, "linked": []
    }


def test_new_bytes_end_the_verdict_of_a_video_whose_frames_name_no_hash(vault, monkeypatch) -> None:
    """Catches a verdict that outlives new bytes when the stored frames predate the video hash: such frames
    always count as current, so no detection clears it and the video stays "needs re-detection"."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0]
    video.process()
    video.unhash()
    embeddings.ClipIndex(vault).delete(video.rel)
    video.misses = {10.0}
    video.process()
    assert video.scene_status()["needs_redetection"] is True

    old = scene_frames.recorded_video_sha256(vault, video.sidecar)
    video.path.write_bytes(b"talk-v2")
    page = video.sidecar.read_text(encoding="utf-8")
    video.sidecar.write_text(page.replace(old, scene_frames.video_sha256(vault, video.path)), encoding="utf-8")
    video.misses = set()
    embeddings.ClipIndex(vault).delete(video.rel)
    video.process()

    assert video.scene_status()["needs_redetection"] is False
    assert video.vector_ms() == [0, 10_000]


# ---------------- D5: old frame sets and partial sets ----------------


def test_an_old_frame_set_without_video_hashes_is_kept_by_jobs_and_backfill(vault, monkeypatch) -> None:
    """Catches a job that reads a frame without a hash as a frame of other bytes and deletes the
    owner's slides on a touch, a move, a restart or a lost index, and a re-detection that trashes more
    than the unmatched, unlinked frames."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(3)
    video.process()
    video.unhash()
    pages = {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()}
    embeddings.ClipIndex(vault).upsert_frames(
        video.rel, [(t, np.ones(embeddings.CLIP_DIM, dtype=np.float32)) for t in _slides(4)], 1.0
    )

    video.process()  # a job for a touched file
    backfill.backfill_media(vault, do_ocr=False, log_fn=lambda *_: None)
    video.path.write_bytes(b"talk-v2")  # a replacement upload: no frame can tell
    video.process()
    embeddings.ClipIndex(vault).delete(video.rel)  # a lost picture index: the startup scan queues the video
    scan = media_worker.MediaWorker(vault, execution_mode="inline")
    scan._scan_unindexed_images()
    queued = []
    while not scan._q.empty():
        job = scan._q.get_nowait()
        if job.binary_path == video.path:
            queued.append(job)
    assert len(queued) == 1
    scan._process(queued[0])

    assert video.frame_ms() == [0, 10_000, 20_000, 30_000]
    assert video.vector_ms() == video.frame_ms()
    kept = {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()}
    assert {name: kept[name] for name in pages} == pages

    # The owner's re-detection trashes only the frames no scene matches that no page links to.
    linked = video.frames()[2]
    video.link_from_note(linked)
    video.times = [0.0, 10.0, 40.0]
    video.redetect()
    video.process()

    assert video.frame_ms() == [0, 10_000, 20_000, 40_000]
    assert [name for name in video.trashed() if name.endswith(".jpg")] == [
        name for name in video.trashed() if "t30000ms" in name and name.endswith(".jpg")
    ]
    report = video.scene_status()["last_redetection"]
    assert (report["kept"], report["added"], report["trashed"], report["linked"]) == (2, 1, 1, [linked.jpg.name])


def test_backfill_completes_a_partial_set_at_the_vector_times_and_a_second_run_changes_nothing(
    vault, monkeypatch
) -> None:
    """Catches a backfill that detects again with today's settings, which renames, drops or shifts
    the stored slides instead of completing them."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(5)
    video.process()
    for frame in video.frames()[2:]:
        frame.jpg.unlink()
        frame.sidecar.unlink()
    first = {frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()}
    vectors = video.vector_ms()
    video.times = _slides(8)  # a detection setting changed

    stats = backfill.backfill_media(vault, do_ocr=False, log_fn=lambda *_: None)
    again = backfill.backfill_media(vault, do_ocr=False, log_fn=lambda *_: None)

    assert stats.scene_frames_written == 3 and again.scene_frames_written == 0
    assert video.frame_ms() == vectors == [10_000 * i for i in range(5)]
    assert video.detections == 1
    assert {name: page for name, page in first.items()} == {
        frame.jpg.name: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()[:2]
    }


@pytest.mark.parametrize("writer", ["job", "backfill"])
def test_a_frame_whose_picture_is_missing_keeps_its_page_and_asks_for_redetection(vault, monkeypatch, writer) -> None:
    """Catches routine work that writes a second frame beside a page whose JPEG is missing, decodes the video on
    every run, or trashes that page (an Evidence page the owner may have edited, which no restore puts back), and
    a `status` that hides the loss."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0]
    video.process()
    lost = next(frame for frame in video.frames() if frame.ms == 10_000)
    lost.jpg.unlink()
    decodes = len(video.decode_sizes)

    if writer == "job":
        video.process()
    else:
        stats = [backfill.backfill_media(vault, do_ocr=False, log_fn=lambda *_: None) for _ in range(2)]
        assert [run.scene_frames_written for run in stats] == [0, 0]

    assert len(video.decode_sizes) == decodes  # the set is complete, so no run decodes the video again
    assert video.frame_ms() == [0, 10_000, 20_000]
    assert lost.sidecar.is_file() and video.trashed() == []
    status = video.scene_status()
    assert status["needs_redetection"] is True
    assert status["frames_without_picture"] == {"count": 1, "names": [lost.jpg.name]}


@pytest.mark.parametrize("writer", ["job", "backfill", "redetection"])
def test_an_evicted_frame_still_holds_its_picture(vault, monkeypatch, selected_store, writer) -> None:
    """Catches a frame whose JPEG the media store evicted read as lost: a re-detection replaces and trashes a
    frame that matches, and `status` asks the owner to repair a frame that is fine."""
    from evermatter import media_store

    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0]
    video.process()
    evicted = next(frame for frame in video.frames() if frame.ms == 10_000)
    _offload(vault, evicted.jpg)
    assert media_store.evict(vault, evicted.jpg) and not evicted.jpg.exists()

    if writer == "job":
        video.process()
    elif writer == "backfill":
        backfill.backfill_media(vault, do_ocr=False, log_fn=lambda *_: None)
    else:
        video.redetect()
        video.process()

    assert video.frame_ms() == [0, 10_000, 20_000]
    assert evicted.sidecar.is_file() and video.trashed() == []
    status = video.scene_status() or {}
    assert "frames_without_picture" not in status
    if writer == "redetection":
        assert status["last_redetection"]["added"] == 0 and status["last_redetection"]["trashed"] == 0


def test_a_frame_whose_picture_state_cannot_be_read_counts_as_held(vault, monkeypatch) -> None:
    """Catches a failed read of a JPEG's state taken as a lost picture: `status` asks for a destructive
    re-detection of frames it only could not check."""
    from evermatter import originals

    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0]
    video.process()
    next(frame for frame in video.frames() if frame.ms == 10_000).jpg.unlink()

    def unreadable(*_args, **_kwargs):
        raise OSError("the store binding could not be read")

    monkeypatch.setattr(originals, "original_state", unreadable)

    assert all(frame.picture for frame in video.frames())
    assert "frames_without_picture" not in (video.scene_status() or {})


# ---------------- D6: owner re-detection ----------------


def test_redetection_keeps_matching_frames_adds_new_slides_and_trashes_the_rest(vault, monkeypatch) -> None:
    """Catches a re-detection that rewrites every frame (owner edits lost, OCR run again) or leaves
    the frames of slides the new detection no longer keeps."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0, 30.0]
    video.process()
    kept = {frame.ms: (frame.jpg.name, frame.sidecar.read_text(encoding="utf-8")) for frame in video.frames()}

    video.times = [0.0, 5.0, 10.0, 15.0, 30.0]
    queued = video.redetect()
    assert queued["state"] == media_jobs.PENDING and queued["job_id"] is not None
    assert video.scene_status()["redetection"] == "queued"
    video.process()

    assert video.frame_ms() == [0, 5_000, 10_000, 15_000, 30_000]
    for ms in (0, 10_000, 30_000):
        frame = next(f for f in video.frames() if f.ms == ms)
        assert (frame.jpg.name, frame.sidecar.read_text(encoding="utf-8")) == kept[ms]
    assert video.trashed() and all("t20000ms" in name for name in video.trashed())
    assert video.scene_status() == {
        "needs_redetection": False,
        "redetection": "finished",
        "last_redetection": {"outcome": "done", "kept": 3, "added": 2, "trashed": 1, "linked": []},
    }


def test_redetection_of_an_unchanged_video_writes_nothing(vault, monkeypatch) -> None:
    """Catches a re-detection that re-encodes and rewrites a video whose frames already match."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(3)
    video.process()
    before = {p: p.stat().st_mtime_ns for p in video.path.parent.rglob("*")}
    decoded = len(video.decode_sizes)

    video.redetect()
    video.process()

    assert {p: p.stat().st_mtime_ns for p in video.path.parent.rglob("*")} == before
    assert len(video.decode_sizes) == decoded
    assert video.scene_status()["last_redetection"]["outcome"] == "unchanged"


def test_redetection_replaces_frames_without_the_clock_marker_under_higher_indices(vault, monkeypatch) -> None:
    """Catches a re-detection that trusts a frame stored before the clock fix, which may hold a
    neighbouring slide's picture and text, or that reuses its name for the new frame."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(3)
    video.process()
    video.unmark()
    old = video.frames()
    video.link_from_note(old[1])

    video.redetect()
    video.process()

    frames = video.frames()
    new = [frame for frame in frames if frame.marked]
    assert [frame.index for frame in new] == [3, 4, 5]
    assert [frame.ms for frame in new] == [0, 10_000, 20_000]
    # The linked old frame stays beside its replacement; the others go to the trash.
    assert [frame.jpg.name for frame in frames if not frame.marked] == [old[1].jpg.name]
    assert len(video.trashed()) == 4  # two frames, each a JPEG and its page
    report = video.scene_status()["last_redetection"]
    assert report["linked"] == [old[1].jpg.name] and report["added"] == 3 and report["trashed"] == 2
    # A hit at the shared time attaches the new frame.
    nearest = scene_frames.nearest_frame(vault, video.rel, 10.0)
    assert nearest is not None and nearest[0].endswith(new[1].jpg.name)
    # Lost vectors come back once per time, though two frames share one.
    embeddings.ClipIndex(vault).delete(video.rel)
    video.process()
    assert video.vector_ms() == [0, 10_000, 20_000]


def test_a_failed_redetection_batch_trashes_nothing_and_reports_the_failure(vault, monkeypatch) -> None:
    """Catches a re-detection that trashes unmatched frames after its adds failed, leaving slides
    with no frame at all."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0]
    video.process()
    video.times = [20.0, 30.0]
    monkeypatch.setattr(scene_frames, "batch_atomic_write", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))

    video.redetect()
    video.process()

    assert video.frame_ms() == [0, 10_000]
    assert video.trashed() == []
    status = video.scene_status()
    assert status["redetection"] == "failed" and status["last_redetection"]["reason"]


def test_a_failed_redetection_still_reports_that_the_frames_need_it(vault, monkeypatch) -> None:
    """Catches a failed re-detection that ends the verdict: `status` stops telling the owner that stored
    frames are not in the video, though no frame changed."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0]
    video.process()
    embeddings.ClipIndex(vault).delete(video.rel)
    video.misses = {10.0}  # the rebuild reads 10 s at 15 s, so a stored frame is not in the video
    video.process()
    assert video.scene_status()["needs_redetection"] is True
    video.misses = set()
    video.times = [0.0, 20.0]
    monkeypatch.setattr(scene_frames, "batch_atomic_write", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))

    video.redetect()
    video.process()

    status = video.scene_status()
    assert status["redetection"] == "failed"
    assert status["needs_redetection"] is True
    assert video.frame_ms() == [0, 10_000]


def test_a_redetection_that_cannot_read_the_video_fails_with_its_reason_until_asked_again(vault, monkeypatch) -> None:
    """Catches a request that no job can finish: `status` reports it queued forever and every start queues it again."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()
    video.times = []  # no picture of the video decodes any more
    monkeypatch.setattr(embeddings, "_sample_video_keyframes", lambda *_args, **_kwargs: [])

    video.redetect()
    video.process()

    status = video.scene_status()
    assert status["redetection"] == "failed" and status["last_redetection"]["reason"]
    assert video.frame_ms() == [0, 10_000]
    assert not _scan_queues(video, monkeypatch, "inline") and not _scan_queues(video, monkeypatch, "process")
    video.redetect()
    assert video.scene_status()["redetection"] == "queued"


def test_a_frame_the_vault_will_not_trash_stays_and_the_others_still_move(vault, monkeypatch) -> None:
    """Catches a trash refusal that stops the job with an error: the other unmatched frames stay, and the
    request waits forever with no reason."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0]
    video.process()
    held = next(frame for frame in video.frames() if frame.ms == 10_000)
    refused = {held.jpg.relative_to(vault).as_posix(), held.sidecar.relative_to(vault).as_posix()}
    real = source_custody.erase_refusal_at
    monkeypatch.setattr(
        source_custody, "erase_refusal_at",
        lambda root, rel: ("SOURCE_HELD", "the source is held") if rel in refused else real(root, rel),
    )
    video.times = [0.0]

    video.redetect()
    video.process()

    assert video.frame_ms() == [0, 10_000]
    status = video.scene_status()
    assert status["redetection"] == "failed" and status["last_redetection"]["reason"]
    assert status["last_redetection"]["stayed"] == [held.jpg.name]
    assert status["last_redetection"]["trashed"] == 1


@pytest.mark.parametrize("media_store_configured", [False, True])
def test_redetection_replaces_a_frame_whose_picture_is_gone(vault, monkeypatch, request, media_store_configured) -> None:
    """Catches a frame page without its JPEG counted as a match: the slide keeps no picture, and the job
    reports the video unchanged. With a media store, catches a trash step that refuses the page because the
    store cannot fetch a JPEG that was never stored."""
    if media_store_configured:
        request.getfixturevalue("selected_store")
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0]
    video.process()
    lost = next(frame for frame in video.frames() if frame.ms == 10_000)
    lost.jpg.unlink()

    video.redetect()
    video.process()

    assert video.frame_ms() == [0, 10_000, 20_000]
    assert all(frame.jpg.is_file() for frame in video.frames())
    assert [name for name in video.trashed() if name.endswith(lost.sidecar.name)]
    assert video.scene_status()["last_redetection"]["added"] == 1


def test_a_lost_frame_whose_time_no_longer_decodes_stops_asking_for_redetection(vault, monkeypatch) -> None:
    """Catches a flag that never clears: no run can give that frame a picture, yet `status` asks for the same
    full decode again after each one."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0]
    video.process()
    lost = next(frame for frame in video.frames() if frame.ms == 10_000)
    lost.jpg.unlink()
    video.unreadable = {10.0}

    video.redetect()
    video.process()

    status = video.scene_status()
    assert status["redetection"] == "finished"
    assert status["last_redetection"]["unrepaired"] == [lost.jpg.name]
    assert status["needs_redetection"] is False and lost.sidecar.is_file()


def test_a_frame_offloaded_to_a_store_this_process_cannot_see_is_not_reported_lost(
    vault, monkeypatch, selected_store
) -> None:
    """Catches an offloaded JPEG read as lost where the media store's setting is absent: `status` says the picture
    is gone, and a re-detection at unchanged settings replaces a frame that matches."""
    from evermatter import media_store

    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0]
    video.process()
    frame = next(frame for frame in video.frames() if frame.ms == 10_000)
    _offload(vault, frame.jpg)
    assert media_store.evict(vault, frame.jpg)
    monkeypatch.delenv("EVERMATTER_MEDIA_STORE_CONFIG")

    assert "frames_without_picture" not in (video.scene_status() or {})
    video.redetect()
    video.process()

    assert video.frame_ms() == [0, 10_000, 20_000]
    assert frame.sidecar.is_file() and video.trashed() == []


def test_linked_frames_without_a_picture_stop_asking_for_redetection_once_one_finished(vault, monkeypatch) -> None:
    """Catches a flag that never clears: re-detection keeps a frame that a page links to, so `status` asks for
    the same full decode again after each run. More frames than `status` names must clear it too."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(media_jobs._LOST_FRAME_NAMES + 2)
    video.process()
    lost = video.frames()
    for frame in lost:
        frame.jpg.unlink()
    video.link_from_note(*lost)
    assert video.scene_status()["needs_redetection"] is True

    video.redetect()
    video.process()

    status = video.scene_status()
    assert status["redetection"] == "finished"
    assert status["needs_redetection"] is False
    assert status["frames_without_picture"]["count"] == len(lost)


@pytest.mark.parametrize("media_store_configured", [False, True])
def test_a_trashed_frame_keeps_its_page_beside_its_picture(vault, monkeypatch, request, media_store_configured) -> None:
    """Catches a trash step that files one frame's page and JPEG under different names, so the page in the
    trash describes a picture that is not there. Beside a media store, catches one that moves the JPEG of a frame
    that was never offloaded and then refuses its page."""
    if media_store_configured:
        request.getfixturevalue("selected_store")
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0]
    video.process()
    video.times = [0.0]

    video.redetect()
    video.process()

    trashed = video.trashed()
    pictures = [name for name in trashed if name.endswith(".jpg")]
    assert len(pictures) == 2
    assert sorted(f"{name}.md" for name in pictures) == sorted(name for name in trashed if name.endswith(".jpg.md"))


def test_a_save_during_the_trash_step_waits_for_one_frame_at_most(vault, monkeypatch, holds) -> None:
    """Catches a trash step that moves many frames in one hold: each move reads every page's links, so a
    save waiting behind the hold runs past its deadline and fails as busy."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(3)
    video.process()
    video.unmark()  # each frame gets a replacement, so all three old frames go to the trash
    recorder = holds(video, save_during=TRASH)

    video.redetect()
    video.process()
    recorder.saver.join(15.0)

    assert recorder.of(TRASH) == [6, 5, 4]  # one frame per hold
    assert [op for op, _ in recorder.opened if op in {TRASH, "foreground_save"}] == [
        TRASH, "foreground_save", TRASH, TRASH
    ]
    assert video.scene_status()["last_redetection"]["trashed"] == 3


def test_trashing_frames_past_the_graph_debt_limit_never_waits_for_a_whole_graph_rebuild(vault, monkeypatch, holds) -> None:
    """Catches a long re-detection whose queued graph work outgrows the debt record: each later frame then
    joined a rebuild of the whole graph inside its hold, and every foreground save waited for it."""
    monkeypatch.setattr(deferred_index, "MAX_GRAPH_DEBT_GENERATIONS", 4)
    video = _Video(vault, monkeypatch)
    video.times = _slides(4)
    worker = video.process()
    video.times = [t + 4.0 for t in _slides(4)]
    video.redetect()
    recorder = holds(video)
    waits: list[float | None] = []
    real = graph_sync.wait_for_registered

    def wait(vault_root, timeout=None, **kwargs):
        if recorder.opened[-1:] and recorder.opened[-1][0] == TRASH:
            waits.append(timeout)
        return real(vault_root, 0.0, **kwargs)

    monkeypatch.setattr(graph_sync, "wait_for_registered", wait)

    video.process(worker)

    assert video.frame_ms() == [4_000, 14_000, 24_000, 34_000]
    assert len(video.trashed()) == 8
    assert waits and set(waits) == {0.0}  # a rebuild was due, and no trash hold waited for it


def test_trashing_an_evicted_frame_fetches_its_picture_before_the_hold(
    vault, monkeypatch, selected_store, holds
) -> None:
    """Catches a trash step that fetches an evicted JPEG from the media store inside its hold: a slow store
    then keeps a foreground save waiting past its deadline."""
    from evermatter import media_store

    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0]
    video.process()
    evicted = next(frame for frame in video.frames() if frame.ms == 10_000)
    _offload(vault, evicted.jpg)
    assert media_store.evict(vault, evicted.jpg) and not evicted.jpg.exists()
    recorder = holds(video)
    on_disk: list[bool] = []
    guard = recorder.mutation_guard

    @contextmanager
    def noting(vault, **metadata):
        with guard(vault, **metadata):
            if metadata.get("operation") == TRASH:
                on_disk.append(evicted.jpg.exists())
            yield

    monkeypatch.setattr(recorder, "mutation_guard", noting)

    video.times = [0.0, 20.0]
    video.redetect()
    video.process()

    assert on_disk == [True]
    assert video.frame_ms() == [0, 20_000]
    assert video.scene_status()["last_redetection"]["trashed"] == 1


@pytest.mark.parametrize("speech", ["done", "failed"])
def test_an_agent_that_asks_for_redetection_reads_a_sentence_naming_the_video(build, vault, monkeypatch, speech) -> None:
    """Catches a reply that hands the agent the raw job record, sync fields included, with no outcome to repeat,
    or that hides the failed transcription that the re-detection's job runs again."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()
    if speech == "failed":
        store = media_jobs.MediaJobStore(vault)
        store.enqueue(media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True))
        claimed = store.claim_next()
        assert claimed is not None
        store.mark(claimed, media_jobs.FAILED, "the speech engine failed")

    async def ask(client):
        return await _call(
            client, "manage_memory", {"operation": "media.redetect_scenes", "arguments": {"path": video.rel}}
        )

    reply = _session(build(), ask)

    rerun = "; the transcription that had stopped runs again too" if speech == "failed" else ""
    assert reply["user_summary"].startswith(f"Queued scene re-detection -> {video.rel}{rerun}")
    assert "graph_sync" not in reply
    assert video.scene_status()["redetection"] == "queued"


def test_an_agent_that_asks_for_a_deeper_pass_reads_its_cost_then_the_job_it_waits_for(build, vault, monkeypatch) -> None:
    """Catches a reply that leads with the plain re-detection sentence, so the agent relays no cost or wait, or
    that reads as queued when the video's job already runs a pass."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 60.0]
    video.process()

    async def ask_twice(client):
        arguments = {"path": video.rel, "start_sec": 20, "end_sec": 80}
        call = {"operation": "media.redetect_scenes", "arguments": arguments}
        return [await _call(client, "manage_memory", call) for _ in range(2)]

    first, again = _session(build(), ask_twice)

    assert first["user_summary"].startswith(f"Queued a deeper pass over 0:20 to 1:20 of {video.path.name}, expected to start ")
    assert "It adds at most" in first["user_summary"]
    assert again["user_summary"].startswith("Job ") and "nothing was queued" in again["user_summary"]
    assert video.scene_status()["deeper_pass"]["step"] == "queued"


def test_a_deleted_video_takes_its_waiting_request_with_it(vault, monkeypatch) -> None:
    """Catches a request kept for a video that left its path: no job can run it, so `status` counts it queued forever."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_FRAMES", "1")
    rel = "Knowledge Base/Notes/Insights/clip.mp4"
    (vault / rel).write_bytes(b"clip-bytes")
    commands.op_process_media(vault, path=rel, operation="process")
    commands.op_process_media(vault, path=rel, operation="redetect-scenes")
    assert media_jobs.tool_status(vault)["scene_frames"]["redetection_queued_count"] == 1

    delete_file.delete_file(vault, path=rel, confirm=True)

    assert media_jobs.tool_status(vault).get("scene_frames") is None


def test_a_busy_boundary_keeps_the_frames_and_the_request_until_a_later_run(vault, monkeypatch) -> None:
    """Catches a re-detection that reports done, or drops its request, when it could not take the
    boundary, so the unmatched frames are never trashed."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0]
    video.process()
    video.times = [0.0, 20.0]
    video.redetect()
    worker = media_worker.MediaWorker(vault, execution_mode="inline")
    retries = []
    monkeypatch.setattr(media_worker.threading, "Timer", lambda delay, fn: retries.append(fn) or _NoTimer())

    with monkeypatch.context() as busy:
        busy.setattr(worker, "_holding_boundary", lambda _operation, _unit: media_worker._BUSY)
        video.process(worker)

    assert video.frame_ms() == [0, 10_000]
    assert video.scene_status()["redetection"] == "queued"
    assert retries  # the inline worker tries again later
    video.process(worker)
    assert video.frame_ms() == [0, 20_000]
    assert video.scene_status()["last_redetection"]["outcome"] == "done"


def test_a_request_made_while_a_redetection_runs_queues_nothing_and_names_its_job(vault, monkeypatch) -> None:
    """Catches a request made while the video's re-detection runs that the agent reads as queued, though one
    request row holds one run, or that ends the running request (D15 replaces D6's second run)."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0, 20.0]
    video.process()
    video.times = [0.0, 10.0]
    first = video.redetect()
    monkeypatch.setattr(extract, "asr_prewarm_enabled", lambda: False)
    monkeypatch.setattr(extract, "log_diarization_readiness", lambda _vault, **_kwargs: None)
    asked_again: list[dict] = []

    def detect_while_the_owner_asks_again(path, *, capacity=None):
        if not asked_again:
            asked_again.append(video.redetect())
        return video._detect(path, capacity=capacity)

    monkeypatch.setattr(embeddings, "detect_video_scenes", detect_while_the_owner_asks_again)
    worker = media_worker.MediaWorker(vault, execution_mode="inline")
    worker.start()
    try:
        worker.enqueue(binary_path=video.path, sidecar_path=video.sidecar, media_type="video", do_ocr=False, do_clip=True)
        worker.join(timeout=30)
    finally:
        worker.stop()

    [again] = asked_again
    assert again["scene_reply"]["queued"] is False and again["scene_reply"]["job_id"] == first["job_id"]
    assert video.frame_ms() == [0, 10_000]
    assert video.scene_status()["redetection"] == "finished"


@pytest.mark.parametrize("claim", ["completes", "fails"])
def test_a_request_made_while_a_job_with_more_stages_runs_is_run_after_it(vault, monkeypatch, claim) -> None:
    """Catches the settlement of a job that also has a speech stage ending, or failing, the job that a request
    made during it merged into: `status` reports the owner's second re-detection queued, and no job runs it."""
    video = _Video(vault, monkeypatch, pending=claim == "fails")
    if claim == "completes":
        video.times = [0.0, 10.0, 20.0]
        video.process()
    video.times = [0.0, 10.0]
    monkeypatch.setattr(extract, "asr_prewarm_enabled", lambda: False)
    monkeypatch.setattr(extract, "log_diarization_readiness", lambda _vault, **_kwargs: None)
    asked_again: list[dict] = []

    def transcribe(*_args, **_kwargs):
        if claim == "fails" and not asked_again:
            asked_again.append(video.redetect())
            raise RuntimeError("the decoder stopped")
        return extract.ExtractResult(text="[0:00] talk", media_type="video", engine="faster-whisper:test+timed")

    def detect(path, *, capacity=None):
        if claim == "completes" and not asked_again:
            asked_again.append(video.redetect())
        return video._detect(path, capacity=capacity)

    monkeypatch.setattr(extract, "extract_text", transcribe)
    monkeypatch.setattr(embeddings, "detect_video_scenes", detect)
    store = media_jobs.MediaJobStore(vault)
    if claim == "completes":
        # The page already holds its transcript, so the speech stage ends at once and the claim runs the re-detection.
        store.enqueue(media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True))
        video.redetect()
    else:
        # An upload's job: the owner asks while its speech runs, and the speech fails once.
        store.enqueue(media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True, do_clip=True))
    parent = media_worker.MediaWorker(vault, execution_mode="process")

    for _ in range(3):  # a child claims and settles; the parent publishes what the child handed it
        assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1) == 0
        parent._drain_parent_results()

    assert asked_again
    assert video.frame_ms() == [0, 10_000]
    assert video.scene_status()["redetection"] == "finished"


def test_a_request_whose_job_keeps_failing_waits_with_its_reason_after_one_more_run(vault, monkeypatch) -> None:
    """Catches a waiting request that returns its failed job to the queue after each failure, so a speech stage
    that always fails runs in a loop, or that never runs it again, or that shows "queued" once no job will run it."""
    video = _Video(vault, monkeypatch, pending=True)
    video.times = [0.0, 10.0]
    monkeypatch.setattr(extract, "asr_prewarm_enabled", lambda: False)
    monkeypatch.setattr(extract, "log_diarization_readiness", lambda _vault, **_kwargs: None)
    speech_runs: list[str] = []

    def transcribe(*_args, **_kwargs):
        if not speech_runs:
            video.redetect()
        speech_runs.append("ran")
        raise RuntimeError("the decoder stopped")

    monkeypatch.setattr(extract, "extract_text", transcribe)
    media_jobs.MediaJobStore(vault).enqueue(media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True, do_clip=True))
    parent = media_worker.MediaWorker(vault, execution_mode="process")

    for _ in range(4):
        assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1) == 0
        parent._drain_parent_results()

    assert len(speech_runs) == 2
    status = video.scene_status()
    assert status["redetection"] == "waiting"
    assert status["redetection_wait"]["job_state"] == "failed"
    assert "the decoder stopped" in status["redetection_wait"]["error"]


def _batch_write_error(video: _Video) -> vault_module.BatchWriteError:
    """The error of a batch whose rollback did not finish, which leaves the row for reconciliation."""
    target = video.sidecar.relative_to(video.vault).as_posix()
    return vault_module.BatchWriteError(
        "BATCH_ROLLBACK_INCOMPLETE", vault_module.BatchTargetSummary(1, (target,), 0), committed=False
    )


# The step that `status` names for each failed row that `retry` leaves.
_LEFT_BY_RETRY = [("reprocess", "reprocess the file again"), ("batch write", "reconcile")]


@pytest.mark.parametrize("argument", ["path", "paths"])
@pytest.mark.parametrize(("left", "step"), _LEFT_BY_RETRY)
def test_a_request_on_a_job_that_retry_leaves_says_it_waits_and_the_step_that_clears_it(
    build, vault, monkeypatch, left, step, argument
) -> None:
    """Catches a request merged into a failed row that `retry` leaves and no worker claims: the reply, for one
    path or a batch, says "Queued" or that it failed, and `status` reports the re-detection queued for good."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()
    store = media_jobs.MediaJobStore(vault)
    speech = media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True)
    if left == "reprocess":
        store.request_extraction(speech, None, None, reprocess=True)
        error = "RuntimeError: the decoder stopped"
    else:
        store.enqueue(speech)
        error = f"BatchWriteError: {_batch_write_error(video)}"
    claimed = store.claim_next()
    assert claimed is not None
    store.mark(claimed, media_jobs.FAILED, error)

    target = video.rel if argument == "path" else [video.rel]

    async def ask(client):
        return await _call(
            client, "manage_memory", {"operation": "media.redetect_scenes", "arguments": {argument: target}}
        )

    reply = _session(build(), ask)

    assert reply["user_summary"].startswith(f"Scene re-detection waits -> {video.rel}: ")
    assert step in reply["user_summary"]
    status = video.scene_status()
    assert status["redetection"] == "waiting"
    assert step in status["redetection_wait"]["next_action"]
    assert media_jobs.tool_status(vault)["scene_frames"]["redetection_waiting_count"] == 1


@pytest.mark.parametrize("stopped", [1, 2])
def test_a_batch_reply_counts_only_the_videos_that_a_job_will_run_as_queued(build, vault, monkeypatch, stopped) -> None:
    """Catches a batch reply that says "Queued" for videos whose request waits on a stopped job, in the sentence
    or in the rows, so the owner believes the work runs."""
    videos = [
        _Video(vault, monkeypatch, data=name.encode(), filename=name) for name in ("first.mp4", "second.mp4")
    ]
    store = media_jobs.MediaJobStore(vault)
    for video in videos[:stopped]:
        store.request_extraction(
            media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True), None, None, reprocess=True
        )
        claimed = store.claim_next()
        assert claimed is not None
        store.mark(claimed, media_jobs.FAILED, "RuntimeError: the decoder stopped\n  at frame 12")

    async def ask(client):
        return await _call(client, "manage_memory", {
            "operation": "media.redetect_scenes", "arguments": {"paths": [video.rel for video in videos]}})

    reply = _session(build(), ask)

    summary = reply["user_summary"]
    if stopped == 2:
        assert summary.startswith(f"Scene re-detection waits for 2 files -> {videos[0].rel} and 1 more; their rows")
    else:
        assert summary.startswith(f"Queued scene re-detection for 1 of 2 files -> {videos[1].rel}; 1 waits")
    assert "at frame 12" not in str(reply)
    outcomes = [row["outcome"] for row in reply["media_results"]]
    assert outcomes == ["waiting"] * stopped + ["queued"] * (2 - stopped)


@pytest.mark.parametrize(("left", "step"), _LEFT_BY_RETRY)
def test_a_request_whose_job_stops_where_retry_leaves_it_waits_with_the_step_that_clears_it(
    vault, monkeypatch, left, step
) -> None:
    """Catches the settlement of a request's job that stops as a row `retry` leaves: no worker claims it,
    so `status` reports the re-detection queued for good, or the job runs again in a loop."""
    video = _Video(vault, monkeypatch, pending=left == "batch write")
    video.times = [0.0, 10.0]
    if left == "reprocess":
        video.process()
    monkeypatch.setattr(extract, "asr_prewarm_enabled", lambda: False)
    monkeypatch.setattr(extract, "log_diarization_readiness", lambda _vault, **_kwargs: None)
    asked: list[dict] = []

    def transcribe(*_args, **_kwargs):
        if not asked:
            asked.append(video.redetect())  # the owner asks while the speech stage runs
        if left == "reprocess":
            raise RuntimeError("the decoder stopped")
        raise _batch_write_error(video)

    monkeypatch.setattr(extract, "extract_text", transcribe)
    store = media_jobs.MediaJobStore(vault)
    speech = media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True, do_clip=left == "batch write")
    if left == "reprocess":
        store.request_extraction(speech, None, None, reprocess=True)
    else:
        store.enqueue(speech)
    parent = media_worker.MediaWorker(vault, execution_mode="process")

    for _ in range(3):
        assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1) == 0
        parent._drain_parent_results()

    assert len(asked) == 1
    status = video.scene_status()
    assert status["redetection"] == "waiting"
    assert step in status["redetection_wait"]["next_action"]


@pytest.mark.parametrize("ended", ["failed", "blocked"])
def test_a_request_on_a_video_whose_job_ended_returns_its_job_to_the_queue(vault, monkeypatch, ended) -> None:
    """Catches a request merged into a failed or blocked job, which no worker claims: `status` reports the
    re-detection queued forever."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()
    store = media_jobs.MediaJobStore(vault)
    store.enqueue(media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True, do_clip=False))
    speech = store.claim_next()
    assert speech is not None
    store.mark(speech, ended, "the speech engine failed", blocked_reason="runtime_unavailable" if ended == "blocked" else None)

    reply = video.redetect()

    assert reply["state"] == "pending"
    claimed = store.claim_next()
    assert claimed is not None and claimed.do_clip


def test_a_start_returns_the_failed_job_of_a_waiting_request_to_the_queue(vault, monkeypatch) -> None:
    """Catches the startup scan merging a waiting request into the failed job of a claim that a stopped worker
    never settled further: no worker claims it, so the re-detection stays queued after every restart."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()
    store = media_jobs.MediaJobStore(vault)
    store.enqueue(media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True))
    speech = store.claim_next()
    assert speech is not None
    video.redetect()  # its picture stage merges into the running speech job
    store.mark(speech, media_jobs.FAILED, "the speech engine failed")

    media_worker.MediaWorker(vault, execution_mode="process")._scan_unindexed_images()

    claimed = store.claim_next()
    assert claimed is not None and claimed.do_clip


def _leave_request_on(video: _Video, row: str) -> None:
    """Make a re-detection request whose video's job row is `row`, as the request's own job leaves it."""
    store = media_jobs.MediaJobStore(video.vault)
    speech = media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=True)
    if row == "stopped reprocess":
        store.request_extraction(speech, None, None, reprocess=True)
    elif row == "batch write":
        store.enqueue(speech)
    if row == "pending without the picture stage":
        # The claim's picture stage read the video before the owner asked, and speech was asked for meanwhile:
        # the claim ends pending with speech only, and its settlement queues the picture stage again.
        store.enqueue(media_jobs.MediaJob(video.path, video.sidecar, "video", do_ocr=False, do_clip=True))
        pictures = store.claim_next()
        video.redetect()
        store.enqueue(speech)
        store.complete(pictures)
        return
    video.redetect()
    if row == "pending":
        return
    claimed = store.claim_next()
    assert claimed is not None and claimed.do_clip
    if row == "failed" or row == "stopped reprocess":
        store.mark(claimed, media_jobs.FAILED, "RuntimeError: the decoder stopped")
    elif row == "batch write":
        store.mark(claimed, media_jobs.FAILED, f"BatchWriteError: {_batch_write_error(video)}")
    elif row == "child_crashed":
        store.record_crash_stop(claimed, release="test", stop_limit=1, error="the media process crashed", context="SIGSEGV")
    elif row == "over_budget":
        store.record_timeout_stop(claimed, stop_limit=1, context="the job timeout")
    elif row == "memory_blocked":
        store.record_memory_stop(claimed, kind="pressure", stop_limit=1, context="memory pressure")


@pytest.mark.parametrize(
    ("row", "redetection"),
    [
        ("pending", "queued"),
        ("running", "queued"),
        ("pending without the picture stage", "queued"),
        ("memory_blocked", "queued"),
        ("failed", "waiting"),
        ("child_crashed", "waiting"),
        ("over_budget", "waiting"),
        ("stopped reprocess", "waiting"),
        ("batch write", "waiting"),
    ],
)
def test_status_says_a_request_is_queued_only_while_a_worker_will_run_it(vault, monkeypatch, row, redetection) -> None:
    """Catches `status` reporting a re-detection queued on a job row that no worker claims, or waiting without
    the row's own reason and step, or a vault summary that counts it apart from what each video says."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()

    _leave_request_on(video, row)

    status = video.scene_status()
    assert status["redetection"] == redetection
    summary = media_jobs.tool_status(vault)["scene_frames"]
    assert summary["redetection_queued_count"] == (redetection == "queued")
    assert summary["redetection_waiting_count"] == (redetection == "waiting")
    if redetection == "waiting":
        job = next(job for job in media_jobs.tool_status(vault, path=video.rel)["jobs"] if job["media_type"] == "video")
        assert status["redetection_wait"] == {
            "job_state": job["state"], "error": job["error"], "next_action": job["next_action"]
        }
    else:
        assert "redetection_wait" not in status


def test_a_request_whose_job_row_is_gone_waits_until_asked_again(vault, monkeypatch) -> None:
    """Catches a request that no job row carries reported queued, so the owner waits on work that nothing runs."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()
    video.redetect()
    store = media_jobs.MediaJobStore(vault)
    claimed = store.claim_next()
    store.complete(claimed)  # a claim that ends without the scene work, as a busy one does, keeps the request

    status = video.scene_status()

    assert status["redetection"] == "waiting"
    assert status["redetection_wait"] == {"job_state": None, "error": None, "next_action": "ask for re-detection again"}


def test_a_start_leaves_a_job_that_crashed_its_process_blocked(vault, monkeypatch) -> None:
    """Catches the startup scan returning a waiting request's crash-blocked job to the queue: each start then
    gives the file that kills the media process another process, and the crash count never stops it."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()
    _leave_request_on(video, "child_crashed")

    media_worker.MediaWorker(vault, execution_mode="process")._scan_unindexed_images()

    job = next(job for job in media_jobs.tool_status(vault, path=video.rel)["jobs"] if job["media_type"] == "video")
    assert job["state"] == "blocked"
    assert video.scene_status()["redetection"] == "waiting"


def test_redetection_refuses_while_the_governance_store_cannot_be_read(vault, monkeypatch) -> None:
    """Catches the refusal for an exact-v4 catalog given while the store only cannot be read, which tells
    the agent that this vault can never replace frames."""
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()

    def contended(_root):
        raise governance_store.GovernanceStoreContended()

    monkeypatch.setattr(governance_store, "authorization_session_schema_version", contended)

    with pytest.raises(OpError) as refused:
        video.redetect()

    assert refused.value.code == "GOVERNANCE_STORE_UNREADABLE"
    assert video.scene_status() is None


class _NoTimer:
    daemon = True

    def start(self) -> None:
        return None


def test_an_interrupted_redetection_keeps_its_added_frames_and_finishes_on_the_next_run(vault, monkeypatch) -> None:
    """Catches a restarted job that starts over, or trashes before every detected time has a frame."""
    monkeypatch.setenv("EVERMATTER_MAX_VIDEO_KEYFRAMES", "120")
    video = _Video(vault, monkeypatch)
    video.times = [1.0, 2.0]
    video.process()
    video.times = _slides(60)
    video.redetect()
    real_write = scene_frames.batch_atomic_write
    calls = {"n": 0}

    def stop_after_first(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt  # the service stops mid-job
        return real_write(*args, **kwargs)

    monkeypatch.setattr(scene_frames, "batch_atomic_write", stop_after_first)
    with pytest.raises(KeyboardInterrupt):
        video.process()
    assert len(video.frames()) == 42 and video.trashed() == []
    assert video.scene_status()["redetection"] == "queued"

    monkeypatch.setattr(scene_frames, "batch_atomic_write", real_write)
    video.process()

    assert video.frame_ms() == [10_000 * i for i in range(60)]
    assert len(video.trashed()) == 4
    assert video.scene_status()["last_redetection"]["added"] == 20


def test_redetection_finishes_a_stopped_replacement_and_reports_it(vault, monkeypatch) -> None:
    """Catches a re-detection that leaves frames of earlier bytes beside the new ones."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 10.0]
    video.process()
    video.path.write_bytes(b"talk-v2")

    video.redetect()
    video.process()

    assert video.frame_ms() == [0, 10_000]
    assert {frame.parent_sha256 for frame in video.frames()} == {scene_frames.video_sha256(vault, video.path)}
    report = video.scene_status()["last_redetection"]
    assert report["replaced"] is True and report["added"] == 2 and report["trashed"] == 0


def test_redetection_of_a_video_without_frames_detects_and_writes_them(vault, monkeypatch) -> None:
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)

    video.redetect()
    video.process()

    assert video.frame_ms() == [0, 10_000]
    assert video.scene_status()["last_redetection"]["added"] == 2


@pytest.mark.parametrize(
    ("setting", "code"),
    [
        ({"EVERMATTER_VIDEO_SCENE_FRAMES": "0"}, "SCENE_FRAMES_OFF"),
        ({"EVERMATTER_DISABLE_CLIP": "1"}, "PICTURE_SEARCH_OFF"),
    ],
)
def test_redetection_refuses_and_queues_nothing_when_its_step_is_off(vault, monkeypatch, setting, code) -> None:
    video = _Video(vault, monkeypatch)
    for name, value in setting.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(OpError) as refused:
        video.redetect()

    assert refused.value.code == code
    assert video.scene_status() is None
    assert media_jobs.MediaJobStore(vault).get_by_binary(video.path, media_type="video") is None


def test_redetection_refuses_on_an_exact_v4_vault(vault, monkeypatch) -> None:
    video = _Video(vault, monkeypatch)
    video.times = _slides(2)
    video.process()
    monkeypatch.setattr(scene_frames, "picture_sample_capacity", lambda _root, **_options: 40)

    with pytest.raises(OpError) as refused:
        video.redetect()

    assert refused.value.code == "SCENE_REDETECTION_UNSUPPORTED"
    with pytest.raises(OpError) as refused_pass:
        video.redetect(start_sec=0, end_sec=10)
    assert refused_pass.value.code == "SCENE_REDETECTION_UNSUPPORTED"
    assert video.frame_ms() == [0, 10_000]
    assert video.scene_status() is None


# ---------------- D15: the deeper pass ----------------


def _longest_stretch(ms: list[int], start: int, end: int) -> int:
    points = [start, *(t for t in ms if start < t < end), end]
    return max(b - a for a, b in zip(points, points[1:], strict=False))


def test_a_deeper_pass_adds_frames_only_at_new_times_in_its_range_and_keeps_every_stored_frame(
    vault, monkeypatch
) -> None:
    """Catches a pass that rewrites or trashes stored frames, adds frames outside its range, leaves a stretch
    longer than its gap, or decodes and encodes times that already have a frame."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 60.0, 120.0]
    video.process()
    kept = {frame.ms: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames()}
    video.times = [0.0, 30.0, 45.0, 60.0, 120.0]
    decoded = sum(video.decode_sizes)

    video.redetect(start_sec=20, end_sec=80)
    video.process()

    ms = video.frame_ms()
    added = sorted(set(ms) - set(kept))
    assert {30_000, 45_000} <= set(added) and all(20_000 <= t <= 80_000 for t in added)
    assert _longest_stretch(ms, 20_000, 80_000) <= 10_000
    assert {frame.ms: frame.sidecar.read_text(encoding="utf-8") for frame in video.frames() if frame.ms in kept} == kept
    assert not video.trashed()
    assert sum(video.decode_sizes) - decoded == len(added)
    assert video.vector_ms() == ms
    report = video.scene_status()["last_redetection"]
    assert (report["outcome"], report["added"], report["left_out"], report["trashed"]) == ("done", len(added), 0, 0)

    # A later pass over a wider range reads only the times it adds.
    decoded = sum(video.decode_sizes)
    video.redetect(start_sec=20, end_sec=100)
    video.process()
    more = sorted(set(video.frame_ms()) - set(ms))
    assert more and all(80_000 <= t <= 100_000 for t in more)
    assert sum(video.decode_sizes) - decoded == len(more)


def test_a_later_redetection_trashes_the_unlinked_frames_of_a_pass_and_keeps_a_linked_one(vault, monkeypatch) -> None:
    """Catches pass frames that a re-detection at the install's settings never trashes, or trashes though a note links them."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 60.0]
    video.process()
    video.times = [0.0, 20.0, 40.0, 60.0]
    video.redetect(start_sec=0, end_sec=60, max_gap_secs=600)
    video.process()
    linked = next(frame for frame in video.frames() if frame.ms == 20_000)
    video.link_from_note(linked)

    video.times = [0.0, 60.0]
    video.redetect()
    video.process()

    assert video.frame_ms() == [0, 20_000, 60_000]
    assert video.scene_status()["last_redetection"]["linked"] == [linked.jpg.name]


def test_the_ceiling_keeps_the_strongest_boundaries_and_status_counts_the_frames_left_out(vault, monkeypatch) -> None:
    """Catches a pass that grows a video past the install's ceiling, or that keeps the first boundaries in time
    over the strongest ones."""
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_MAX_FRAMES", "40")
    video = _Video(vault, monkeypatch)
    video.times = _slides(38)
    video.process()
    video.times = [*_slides(38), 400.0, 410.0, 420.0, 430.0]
    video.scores = {400.0: 0.2, 410.0: 0.9, 420.0: 0.5, 430.0: 0.8}

    reply = video.redetect(start_sec=400, end_sec=430, max_gap_secs=600)["scene_reply"]
    video.process()

    assert (reply["most_frames_added"], reply["ceiling"]) == (2, 40)
    assert len(video.frame_ms()) == 40 and video.frame_ms()[-2:] == [410_000, 430_000]
    assert video.scene_status()["last_redetection"]["left_out"] == 2


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"start_sec": 10}, "DEEPER_PASS_RANGE_REQUIRED"),
        ({"end_sec": 10}, "DEEPER_PASS_RANGE_REQUIRED"),
        ({"start_sec": 30, "end_sec": 30}, "DEEPER_PASS_RANGE_INVALID"),
        ({"start_sec": -1, "end_sec": 30}, "DEEPER_PASS_RANGE_INVALID"),
        ({"start_sec": 0, "end_sec": 30, "max_gap_secs": 3}, "DEEPER_PASS_GAP_INVALID"),
        ({"start_sec": 0, "end_sec": 30, "max_gap_secs": 601}, "DEEPER_PASS_GAP_INVALID"),
        ({"start_sec": 0, "end_sec": 30, "paths": True}, "DEEPER_PASS_ONE_VIDEO"),
        ({"start_sec": 0, "end_sec": 30, "operation": "process"}, "DEEPER_PASS_NOT_APPLICABLE"),
    ],
)
def test_a_deeper_pass_refuses_a_request_it_cannot_run_and_queues_nothing(vault, monkeypatch, fields, code) -> None:
    video = _Video(vault, monkeypatch)
    fields = dict(fields)
    operation = fields.pop("operation", "redetect-scenes")
    where = {"paths": [video.rel]} if fields.pop("paths", False) else {"path": video.rel}

    with pytest.raises(OpError) as refused:
        commands.op_process_media(vault, operation=operation, **where, **fields)

    assert refused.value.code == code
    assert video.scene_status() is None
    assert media_jobs.MediaJobStore(vault).get_by_binary(video.path, media_type="video") is None


def test_a_request_made_while_a_pass_is_queued_records_nothing_and_names_the_pass(vault, monkeypatch) -> None:
    """Catches a second request that replaces the queued pass's range, so the agent's first pass never runs."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 60.0]
    video.process()
    first = video.redetect(start_sec=20, end_sec=80)
    state = media_jobs.MediaJobStore(vault).scene_state(video.rel)

    for again in (video.redetect(), video.redetect(start_sec=100, end_sec=200)):
        reply = again["scene_reply"]
        assert (reply["queued"], reply["kind"], reply["job_id"]) == (False, "deeper pass", first["job_id"])
        assert reply["range"] == {"start_sec": 20.0, "end_sec": 80.0, "max_gap_secs": 10.0}
    assert media_jobs.MediaJobStore(vault).scene_state(video.rel) == state


def test_a_pass_that_the_stored_frames_already_meet_queues_nothing(vault, monkeypatch) -> None:
    """Catches a repeated pass that reads the whole range again for nothing, or one with a finer gap that is
    turned away as met."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 60.0]
    video.length = 90.0
    video.process()
    video.redetect(start_sec=0, end_sec=90)
    video.process()
    report = video.scene_status()["last_redetection"]

    met = video.redetect(start_sec=10, end_sec=500)  # an end past the video reads as its end

    assert met["job_id"] is None and met["scene_reply"]["queued"] is False
    assert met["scene_reply"]["frames_in_video"] == len(video.frame_ms())
    assert video.scene_status()["last_redetection"] == report
    assert video.redetect(start_sec=10, end_sec=80, max_gap_secs=5)["scene_reply"]["queued"] is True


def test_a_queued_pass_replies_with_its_cost_and_its_wait_before_it_runs(vault, monkeypatch) -> None:
    """Catches a reply that hides the pass's cost, states a wait it cannot know, or promises frames per batch
    where they land only at the job's end."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0, 60.0]
    video.process()
    sizes = [frame.jpg.stat().st_size for frame in video.frames()]
    other = _Video(vault, monkeypatch, data=b"other", filename="other.mp4")
    media_jobs.MediaJobStore(vault).enqueue(media_jobs.MediaJob(other.path, other.sidecar, "video", do_clip=True))

    reply = video.redetect(start_sec=20, end_sec=80)["scene_reply"]

    most = math.ceil(60 / embeddings.SCENE_MIN_SECS) + math.ceil(60 / 10)
    assert reply["summary"].startswith(
        f"Queued a deeper pass over 0:20 to 1:20 of {video.path.name}, expected to start after 1 job(s) ahead of it; "
        "the wait is unknown."
    )
    assert reply["expected_start"] == "unknown" and reply["jobs_ahead"] == 1
    assert (reply["frames_in_range"], reply["frames_in_video"], reply["longest_stretch_without_frame_secs"]) == (1, 2, 40.0)
    assert reply["most_frames_added"] == most
    assert reply["estimated_bytes"] == round(most * (sum(sizes) / len(sizes) + 2048))
    assert reply["frames_appear"] == "per_batch"


def test_status_reports_a_running_pass_and_its_frames_land_batch_by_batch(vault, monkeypatch) -> None:
    """Catches a pass that holds every frame until its end, so a long pass shows nothing while it runs, or a
    `status` that reports no step, no counts or no bound."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0]
    video.process()
    video.times = _slides(91)
    reply = video.redetect(start_sec=0, end_sec=900, max_gap_secs=600)["scene_reply"]
    folder = scene_frames.frames_dir_for(video.path).relative_to(vault).as_posix()
    reads = len(video.decode_sizes)
    seen: list[tuple[int, dict]] = []

    def look() -> None:
        if len(video.decode_sizes) - reads == 40 // embeddings.SCENE_DECODE_BATCH:  # the first read of batch 2
            listed = commands.op_list_directory(vault, folder)["entries"]
            seen.append((sum(entry["name"].endswith(".jpg") for entry in listed), video.scene_status()["deeper_pass"]))

    video.on_decode = look
    video.process()

    [(jpegs, running)] = seen
    assert jpegs == 41
    assert (running["step"], running["frames_encoded"], running["frames_committed"]) == ("adding_frames", 40, 40)
    assert running["most_frames_added"] == reply["most_frames_added"] and running["frames_appear"] == "per_batch"
    assert running["seconds_so_far"] >= 0
    finished = video.scene_status()
    assert "deeper_pass" not in finished and finished["last_redetection"]["added"] == 90
    assert finished["last_redetection"]["seconds"] >= 0


def test_a_pass_stopped_between_a_batchs_rows_and_its_frames_fills_them_on_the_next_run(vault, monkeypatch) -> None:
    """Catches picture rows left without their frames after a busy boundary stopped a pass, so a picture match
    points at a frame that never lands."""
    video = _Video(vault, monkeypatch)
    video.times = [0.0]
    video.process()
    video.times = _slides(91)
    video.redetect(start_sec=0, end_sec=900, max_gap_secs=600)
    worker = media_worker.MediaWorker(vault, execution_mode="inline")
    monkeypatch.setattr(media_worker.threading, "Timer", lambda delay, fn: _NoTimer())
    real = worker._holding_boundary
    commits: list[str] = []

    def second_commit_busy(operation, unit):
        if operation == COMMIT:
            commits.append(operation)
            if len(commits) == 2:
                return media_worker._BUSY
        return real(operation, unit)

    with monkeypatch.context() as busy:
        busy.setattr(worker, "_holding_boundary", second_commit_busy)
        video.process(worker)

    assert (len(video.frame_ms()), len(video.vector_ms())) == (41, 81)
    assert video.scene_status()["redetection"] == "queued"
    video.process(worker)
    assert video.frame_ms() == video.vector_ms() and len(video.frame_ms()) == 91
    assert video.scene_status()["redetection"] == "finished"

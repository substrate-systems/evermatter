"""The media child serves no store, so in a store-mode vault the serving process commits what the child hands it.

A child that claims an offload, or finishes a video's scene frames, in a vault whose commits run only on
the store thread used to crash with `StoreNotServed` and mark the job failed, claim after claim.
The vault, the importer, the store thread and the job ledger are real; `serve_through` is the door that
the running service gives the store thread, and a child is a process where that door is absent.
"""

from __future__ import annotations

import dataclasses

import numpy as np
import pytest
import test_media_store as media_store_suite
import test_vault_store_importer as importer_suite
from test_scene_frames import _FakeImg, _scene
from test_vault_store_media import PICTURE, PICTURE_BYTES, serve_through
from test_vault_store_projector import NOTES

from evermatter import (
    embeddings,
    media_bindings,
    media_engines,
    media_jobs,
    media_processing,
    media_store,
    media_worker,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.vault_store import importer

vault = importer_suite.vault
stored = importer_suite.stored
coordinator_url = importer_suite.coordinator_url
selected_store = media_store_suite.selected_store
StoreThread = importer_suite.StoreThread

VIDEO = f"{NOTES}/scenes.mp4"


@pytest.fixture
def store_thread(stored, monkeypatch):
    thread = StoreThread(stored)
    serve_through(monkeypatch, thread)
    yield thread
    thread.close()


def as_the_child(monkeypatch):
    """This process stops serving the store, as the media child never does."""
    monkeypatch.setattr(runtime, "_server", lambda _root: None)


def _claimed_video(stored, store_thread, monkeypatch):
    """A video whose CLIP stage is claimed, with one sampled scene, in a store-mode vault."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_FRAMES", "1")
    settling = importer.Importer(stored, run=store_thread.run)
    (stored / VIDEO).write_bytes(b"video")
    settling.import_paths([VIDEO])
    jobs = media_jobs.MediaJobStore(stored)
    jobs.retire_ocr(stored / VIDEO, "video")
    jobs.enqueue(media_jobs.MediaJob(stored / VIDEO, stored / f"{VIDEO}.md", "video", do_ocr=False, do_clip=True))
    video = jobs.claim_next()
    assert video is not None and video.do_clip
    scene = _scene(12.0)

    def embed(_path, *, on_batch=None, **_):
        batch = [(scene, _FakeImg())]
        kept = on_batch(batch) if on_batch is not None else [image for _scene, image in batch]
        return [(scene.rep_ts, np.ones(embeddings.CLIP_DIM, dtype=np.float32))], [(scene, kept[0])]

    monkeypatch.setattr(embeddings, "embed_video_scenes", embed)
    return jobs, video


def test_a_child_that_serves_no_store_leaves_an_offload_to_the_serving_process(
    stored, selected_store, store_thread, monkeypatch
):
    """Catches an offload that the child runs itself in a store-mode vault: it raises StoreNotServed,
    the job fails, and the scan arms it again for the same crash."""
    settling = importer.Importer(stored, run=store_thread.run)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    settling.import_paths([PICTURE])
    assert media_bindings.recover(stored)
    jobs = media_jobs.MediaJobStore(stored)
    # The row that a scan queues for an original that is still on the volume.
    jobs.enqueue(
        media_jobs.MediaJob(
            stored / PICTURE, stored / f"{PICTURE}.md", media_jobs.OFFLOAD_MEDIA_TYPE, do_ocr=False, do_offload=True
        )
    )
    offload = jobs.claim_next()
    assert offload is not None and offload.do_offload
    worker = media_worker.MediaWorker(stored, execution_mode="process")

    with monkeypatch.context() as child:
        as_the_child(child)
        outcome = worker._process(offload)

    assert outcome.state == media_worker._HANDOFF
    assert media_store.original_state(stored, PICTURE).state == "local"
    [recorded] = jobs.pending_results(handoff=True)
    assert recorded.kind == "offload" and jobs.get(offload.id).state == media_jobs.RUNNING

    worker._drain_parent_results()
    worker._handoff_thread.join(60)

    assert media_store.original_state(stored, PICTURE).state == "cached"
    assert media_store.cache_matches(stored, stored / PICTURE)
    assert jobs.pending_result_count() == 0
    assert jobs.get_by_binary(stored / PICTURE, media_type=media_jobs.OFFLOAD_MEDIA_TYPE) is None


def test_a_transient_coordination_error_returns_a_handed_off_offload_without_spending_an_attempt(
    stored, selected_store, store_thread, monkeypatch
):
    """Catches a serving process that fails an offload on a busy writer, which the child defers: the job
    ends failed and spends an attempt toward nothing that a person would choose."""
    settling = importer.Importer(stored, run=store_thread.run)
    (stored / PICTURE).write_bytes(PICTURE_BYTES)
    settling.import_paths([PICTURE])
    assert media_bindings.recover(stored)
    jobs = media_jobs.MediaJobStore(stored)
    jobs.enqueue(
        media_jobs.MediaJob(
            stored / PICTURE, stored / f"{PICTURE}.md", media_jobs.OFFLOAD_MEDIA_TYPE, do_ocr=False, do_offload=True
        )
    )
    offload = jobs.claim_next()
    worker = media_worker.MediaWorker(stored, execution_mode="process")
    with monkeypatch.context() as child:
        as_the_child(child)
        worker._process(offload)

    def busy(*_args, **_kwargs):
        raise OpError("MUTATION_LOCK_UNAVAILABLE", "another writer holds the vault")

    monkeypatch.setattr(media_store, "offload", busy)
    worker._drain_parent_results()
    worker._handoff_thread.join(60)

    waiting = jobs.get(offload.id)
    assert waiting.state == media_jobs.PENDING and waiting.attempts == 0
    assert jobs.pending_result_count() == 0


def test_a_child_that_serves_no_store_leaves_a_videos_scene_frames_to_the_serving_process(
    stored, store_thread, monkeypatch
):
    """Catches scene frames that the child commits itself in a store-mode vault: it raises StoreNotServed
    after the CLIP vectors are stored, so the video never gets its frames and the job fails."""
    jobs, video = _claimed_video(stored, store_thread, monkeypatch)
    worker = media_worker.MediaWorker(stored, execution_mode="process")

    with monkeypatch.context() as child:
        as_the_child(child)
        outcome = worker._process(video)

    assert outcome.state == media_worker._HANDOFF
    assert not list((stored / VIDEO).parent.glob("scenes.mp4.frames/*"))
    [recorded] = jobs.pending_results(handoff=True)
    assert recorded.kind == "scene_frames"

    worker._drain_parent_results()
    worker._handoff_thread.join(60)

    assert len(list((stored / VIDEO).parent.glob("scenes.mp4.frames/*.jpg"))) == 1
    assert jobs.pending_result_count() == 0
    assert jobs.get(video.id) is None or not jobs.get(video.id).do_clip


def test_scene_frames_wait_for_the_next_pass_while_the_vault_boundary_stays_busy(
    stored, store_thread, monkeypatch
):
    """Catches a busy boundary that ends the hand-off with no frames: the result is finalized, the video's
    vectors exist, and no scan queues the frames again."""
    jobs, video = _claimed_video(stored, store_thread, monkeypatch)
    worker = media_worker.MediaWorker(stored, execution_mode="process")
    with monkeypatch.context() as child:
        as_the_child(child)
        worker._process(video)

    with monkeypatch.context() as busy:
        busy.setattr(worker, "_holding_boundary", lambda _operation, _unit: media_worker._BUSY)
        worker._drain_parent_results()
        worker._handoff_thread.join(60)

    assert jobs.pending_result_count() == 1
    assert not list((stored / VIDEO).parent.glob("scenes.mp4.frames/*.jpg"))

    worker._drain_parent_results()
    worker._handoff_thread.join(60)

    assert len(list((stored / VIDEO).parent.glob("scenes.mp4.frames/*.jpg"))) == 1
    assert jobs.pending_result_count() == 0


class _FakeClip:
    def encode(self, images, **_kwargs) -> np.ndarray:
        return np.ones((len(images), embeddings.CLIP_DIM), dtype=np.float32)


def _exact_reads(_path, times, *, landed_out=None, **_kwargs):
    if landed_out is not None:
        landed_out.extend(times)
    return [_FakeImg() for _ in times]


def test_a_child_hands_a_deeper_pass_to_the_serving_process_which_ends_the_request(stored, store_thread, monkeypatch):
    """Catches a pass in a store-mode vault whose reply promises frames per batch that only the serving process
    commits at the end, or whose frames land while `status` still reports the pass queued."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    monkeypatch.setenv("EVERMATTER_VIDEO_SCENE_FRAMES", "1")
    (stored / VIDEO).write_bytes(b"video")
    importer.Importer(stored, run=store_thread.run).import_paths([VIDEO])
    jobs = media_jobs.MediaJobStore(stored)
    jobs.retire_ocr(stored / VIDEO, "video")
    times = [12.0, 30.0]
    monkeypatch.setattr(embeddings, "detect_range_scenes", lambda _path, _start, _end: ([_scene(t) for t in times], times, 60.0))
    monkeypatch.setattr(embeddings, "_decode_frames_at", _exact_reads)
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: _FakeClip())

    queued = media_processing.redetect_scenes(stored, stored / VIDEO, window=media_jobs.SceneWindow(0, 40_000, 600_000))

    assert queued.scene_reply["frames_appear"] == "at_job_end" and "when the job ends" in queued.scene_reply["summary"]
    video = jobs.claim_next()
    assert video is not None and video.do_clip
    worker = media_worker.MediaWorker(stored, execution_mode="process")
    with monkeypatch.context() as child:
        as_the_child(child)
        assert worker._process(video).state == media_worker._HANDOFF
    frames = (stored / VIDEO).parent / "scenes.mp4.frames"
    assert not list(frames.glob("*.jpg"))
    running = media_jobs.tool_status(stored, path=VIDEO)["scene_frames"]["deeper_pass"]
    assert (running["frames_encoded"], running["frames_committed"], running["frames_appear"]) == (2, 0, "at_job_end")

    worker._drain_parent_results()
    worker._handoff_thread.join(60)

    assert len(list(frames.glob("*.jpg"))) == 2
    status = media_jobs.tool_status(stored, path=VIDEO)["scene_frames"]
    assert status["redetection"] == "finished" and status["last_redetection"]["added"] == 2


def test_a_child_keeps_a_videos_stale_extraction_outcome_and_records_no_frames(stored, store_thread, monkeypatch):
    """Catches scene frames handed to the parent in a claim whose extraction went stale: the hand-off ends
    the claim, so the stale outcome is lost and the stage that it left is never run again."""
    jobs, video = _claimed_video(stored, store_thread, monkeypatch)
    worker = media_worker.MediaWorker(stored, execution_mode="process")
    monkeypatch.setattr(media_engines, "stage_enabled", lambda _kind: True)
    monkeypatch.setattr(worker, "_run_extraction", lambda _job: media_worker._ProcessOutcome(media_worker._STALE, "stale"))

    with monkeypatch.context() as child:
        as_the_child(child)
        outcome = worker._process_original(dataclasses.replace(video, do_ocr=True))

    assert outcome.state == media_worker._STALE
    assert jobs.pending_results(handoff=True) == []


def test_a_child_runs_an_images_clip_stage_after_a_stale_extraction(stored, monkeypatch):
    """Catches a store-mode child that skips an image's CLIP stage after a stale extraction: the claim then
    completes and clears a stage that never ran. Only a video's scene frames wait for the serving process."""
    worker = media_worker.MediaWorker(stored, execution_mode="process")
    clip_runs = []
    monkeypatch.setattr(media_engines, "stage_enabled", lambda _kind: True)
    monkeypatch.setattr(worker, "_run_extraction", lambda _job: media_worker._ProcessOutcome(media_worker._STALE, "stale"))
    monkeypatch.setattr(worker, "_run_clip", lambda job, **_: clip_runs.append(job) or False)
    image = media_worker._Job(
        binary_path=stored / PICTURE, sidecar_path=stored / f"{PICTURE}.md", media_type="image", do_ocr=True, do_clip=True
    )

    with monkeypatch.context() as child:
        as_the_child(child)
        outcome = worker._process_original(image)

    assert clip_runs == [image]
    assert outcome.state == media_worker._STALE

"""The media child serves no store, so in a store-mode vault the serving process commits what the child hands it.

A child that claims an offload, or finishes a video's scene frames, in a vault whose commits run only on
the store thread used to crash with `StoreNotServed` and mark the job failed, claim after claim.
The vault, the importer, the store thread and the job ledger are real; `serve_through` is the door that
the running service gives the store thread, and a child is a process where that door is absent.
"""

from __future__ import annotations

import numpy as np
import pytest
import test_media_store as media_store_suite
import test_vault_store_importer as importer_suite
from test_scene_frames import _FakeImg, _scene
from test_vault_store_media import PICTURE, PICTURE_BYTES, serve_through
from test_vault_store_projector import NOTES

from exomem import embeddings, media_bindings, media_jobs, media_store, media_worker
from exomem.collection_store import runtime
from exomem.vault_store import importer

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


def test_a_child_that_serves_no_store_leaves_a_videos_scene_frames_to_the_serving_process(
    stored, store_thread, monkeypatch
):
    """Catches scene frames that the child commits itself in a store-mode vault: it raises StoreNotServed
    after the CLIP vectors are stored, so the video never gets its frames and the job fails."""
    monkeypatch.delenv("EXOMEM_DISABLE_CLIP", raising=False)
    monkeypatch.setenv("EXOMEM_VIDEO_SCENE_FRAMES", "1")
    settling = importer.Importer(stored, run=store_thread.run)
    (stored / VIDEO).write_bytes(b"video")
    settling.import_paths([VIDEO])
    jobs = media_jobs.MediaJobStore(stored)
    jobs.retire_ocr(stored / VIDEO, "video")
    jobs.enqueue(media_jobs.MediaJob(stored / VIDEO, stored / f"{VIDEO}.md", "video", do_ocr=False, do_clip=True))
    video = jobs.claim_next()
    assert video is not None and video.do_clip
    scene = _scene(12.0)
    monkeypatch.setattr(
        embeddings,
        "embed_video_scenes",
        lambda _path: (
            [(scene.rep_ts, np.ones(embeddings.CLIP_DIM, dtype=np.float32))],
            [(scene, _FakeImg())],
        ),
    )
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

"""Query routing and lifecycle; the release workflow proves real model outputs."""

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest

from evermatter import (
    accel,
    clip_query,
    embeddings,
    find_candidates,
    model_reaper,
    readiness,
    runtime_resources,
)


@pytest.fixture(autouse=True)
def isolated_clip_models(monkeypatch):
    monkeypatch.setattr(embeddings, "_CLIP_MODEL", None)
    monkeypatch.setattr(embeddings, "_CLIP_QUERY_MODEL", None)
    readiness.reset()
    yield
    readiness.reset()


def test_multilingual_query_uses_the_query_tower_on_a_torch_install(monkeypatch):
    monkeypatch.setenv("EVERMATTER_EMBED_BACKEND", "torch")
    queries = []
    query_vector = np.zeros(embeddings.CLIP_DIM, dtype=np.float32)
    query_vector[0] = 1

    class QueryEncoder:
        def encode(self, texts):
            queries.extend(texts)
            return np.asarray([query_vector])

    monkeypatch.setattr(clip_query, "OnnxClipQueryEncoder", QueryEncoder)
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: pytest.fail("query loaded the image tower"))

    np.testing.assert_array_equal(embeddings.embed_clip_text("a red bicycle"), query_vector)
    assert queries == ["a red bicycle"]


def test_missing_query_runtime_preserves_the_unavailable_image_lane(monkeypatch):
    def missing_runtime():
        raise ModuleNotFoundError("query runtime is not installed", name="onnxruntime")

    monkeypatch.setattr(clip_query, "OnnxClipQueryEncoder", missing_runtime)

    with pytest.raises(embeddings.ClipUnavailable, match="query encoder unavailable"):
        embeddings.embed_clip_text("a red bicycle")
    assert embeddings.CLIP_GUARD.inflight() == 0


def test_missing_query_artifact_preserves_the_unavailable_image_lane(monkeypatch):
    def missing_artifact():
        raise embeddings.embedding_backend.ModelFilesUnavailable("pinned artifact unavailable")

    monkeypatch.setattr(clip_query, "OnnxClipQueryEncoder", missing_artifact)

    with pytest.raises(embeddings.ClipUnavailable, match="pinned artifact unavailable"):
        embeddings.embed_clip_text("a red bicycle")
    assert embeddings.CLIP_GUARD.inflight() == 0


def test_query_only_reaping_waits_for_encodes_and_never_loads_torch(monkeypatch):
    constructions = []

    class QueryEncoder:
        def __init__(self):
            constructions.append(self)

        def encode(self, texts):
            return np.ones((len(texts), embeddings.CLIP_DIM), dtype=np.float32)

    monkeypatch.setattr(clip_query, "OnnxClipQueryEncoder", QueryEncoder)
    monkeypatch.setattr(accel, "empty_cache", lambda: pytest.fail("query-only unload touched Torch"))
    embeddings.embed_clip_text("a red bicycle")
    slot = next(slot for slot in model_reaper.default_slots() if slot.name == "clip")
    assert slot.is_loaded()

    with embeddings.CLIP_GUARD.active():
        assert not slot.unload()
    assert slot.is_loaded()
    assert slot.unload()
    assert not slot.is_loaded()

    embeddings.embed_clip_text("a blue bicycle")
    assert len(constructions) == 2


def test_a_page_search_image_query_does_not_wait_for_a_bulk_batch_on_the_shared_turn(monkeypatch, tmp_path):
    """Page search encoded its image query on the shared turn, so it waited out every bulk batch first."""
    gate = runtime_resources.ModelAdmissionGate(2)
    monkeypatch.setattr(runtime_resources, "_process_gate", lambda: gate)
    monkeypatch.setattr(embeddings, "_QUERY_TURN_GATE", None)
    monkeypatch.setattr(embeddings, "clip_enabled", lambda: True)
    monkeypatch.setattr(embeddings, "get_clip_index", lambda _root: SimpleNamespace(has_vectors=lambda: True))
    monkeypatch.setattr(clip_query.OnnxClipQueryEncoder, "__init__", lambda self: None)
    monkeypatch.setattr(clip_query.OnnxClipQueryEncoder, "encode",
                        lambda self, texts: np.ones((len(texts), embeddings.CLIP_DIM), dtype=np.float32))
    # Warm-up preloads the query tower; a cold load still takes the shared turn by design.
    monkeypatch.setattr(embeddings, "_CLIP_QUERY_MODEL", clip_query.OnnxClipQueryEncoder())
    holding, release = threading.Event(), threading.Event()

    def bulk_batch():
        with gate.admission(), gate.execution():
            holding.set()
            assert release.wait(10)

    with ThreadPoolExecutor(max_workers=2) as pool:
        batch = pool.submit(bulk_batch)
        assert holding.wait(5)
        try:
            prepared = pool.submit(find_candidates._prepare_clip_query, tmp_path, "harbour at dusk").result(timeout=5)
        finally:
            release.set()
        batch.result()
    assert prepared.error is None and prepared.vector is not None, prepared


def test_a_page_search_image_query_is_refused_while_every_process_admission_is_held(monkeypatch):
    """The query lane orders turns only; an image query still counts against the process bound on model work."""
    gate = runtime_resources.ModelAdmissionGate(1)
    monkeypatch.setattr(runtime_resources, "_process_gate", lambda: gate)
    monkeypatch.setattr(embeddings, "_QUERY_TURN_GATE", None)
    monkeypatch.setattr(clip_query.OnnxClipQueryEncoder, "__init__", lambda self: None)
    monkeypatch.setattr(clip_query.OnnxClipQueryEncoder, "encode",
                        lambda self, texts: np.ones((len(texts), embeddings.CLIP_DIM), dtype=np.float32))
    monkeypatch.setattr(embeddings, "_CLIP_QUERY_MODEL", clip_query.OnnxClipQueryEncoder())
    holding, release = threading.Event(), threading.Event()

    def bulk_encode():
        with gate.admission():
            holding.set()
            assert release.wait(10)

    def image_query():
        with embeddings.query_turn():
            return embeddings.embed_clip_text("harbour at dusk")

    with ThreadPoolExecutor(max_workers=2) as pool:
        bulk = pool.submit(bulk_encode)
        assert holding.wait(5)
        try:
            with pytest.raises(runtime_resources.ModelBusyError):
                pool.submit(image_query).result(timeout=5)
        finally:
            release.set()
        bulk.result()


def test_low_memory_skips_picture_search_and_keeps_saves_and_text_search(vault, monkeypatch):
    from evermatter import commands, preserve

    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)
    monkeypatch.setattr(runtime_resources, "cgroup_memory_headroom", lambda **_: 32 * 1024**2)
    allocations = []

    def allocate():
        allocations.append(True)
        raise MemoryError

    monkeypatch.setattr(clip_query, "OnnxClipQueryEncoder", allocate)
    marker = "picture-notice-sentinel"
    monkeypatch.setattr(commands, "_SEARCH_NOTICE_PICTURES_SKIPPED", marker, raising=False)

    picture = preserve.preserve_bytes(
        vault, scope="Rental", category="photos", filename="lantern.png",
        data=b"picture bytes", text="Lantern on a pier",
    )
    vector = np.zeros(embeddings.CLIP_DIM, dtype=np.float32)
    vector[0] = 1
    embeddings.get_clip_index(vault).upsert(picture.path, vector, 1.0)

    options = dict(result_level="page", graph=False, rerank=False, explain=True)
    commands.op_ask_memory(vault, query="brass sextant", **options)
    assert allocations == [], "a search attempted the model allocation despite low headroom"
    assert embeddings._CLIP_QUERY_MODEL is None

    text = preserve.preserve_bytes(
        vault, scope="Rental", category="photos", filename="survey.png",
        data=b"other picture bytes", text="The brass sextant was calibrated on the pier.",
    )
    reply = commands.op_ask_memory(vault, query="brass sextant", detail="full", **options)
    assert text.sidecar_path in [hit["path"] for hit in reply["hits"]]
    assert "clip" in reply["degraded"]
    assert reply["retrieval_profile"]["lanes"]["clip"]["reason"] == "insufficient_memory"
    assert marker in reply["notice"]
    assert allocations == []


@pytest.mark.parametrize(("shared", "free_mib", "loads"), [
    ("0", 250, False), ("0", 320, True), ("1", 100, False), ("1", 200, True),
])
def test_the_encoder_loads_where_its_private_memory_fits(tmp_path, monkeypatch, shared, free_mib, loads) -> None:
    """Defect: the check counted the mapped weights and the file cache as used, and refused picture search on a
    machine where it works. The weights' own cache then kept it refused after an unload."""
    group = tmp_path / "service"
    group.mkdir()
    cap, cache = 1200 * 1024**2, 600 * 1024**2
    (group / "memory.max").write_text(str(cap))
    (group / "memory.current").write_text(str(cap - free_mib * 1024**2))
    (group / "memory.stat").write_text(f"active_file {cache}\ninactive_file 0\n")
    (tmp_path / "cgroup").write_text("0::/service\n")
    monkeypatch.setattr(runtime_resources, "_PROC_CGROUP", tmp_path / "cgroup")
    monkeypatch.setattr(runtime_resources, "_CGROUP_ROOT", tmp_path)
    monkeypatch.setattr(runtime_resources, "available_memory", lambda: 40 * 1024**3)
    monkeypatch.setenv(runtime_resources.ONNX_SHARE_WEIGHTS_ENV, shared)
    encoder = object()
    monkeypatch.setattr(clip_query, "OnnxClipQueryEncoder", lambda: encoder)
    monkeypatch.setattr(embeddings, "_CLIP_QUERY_MODEL", None)
    # A full cache leaves room for the load, because the kernel drops it.
    assert embeddings.get_clip_query_model() is encoder

    monkeypatch.setattr(embeddings, "_CLIP_QUERY_MODEL", None)
    (group / "memory.stat").write_text("active_file 0\ninactive_file 0\n")
    if loads:
        assert embeddings.get_clip_query_model() is encoder
    else:
        with pytest.raises(MemoryError):
            embeddings.get_clip_query_model()


def test_a_picture_search_that_still_warms_does_not_say_that_the_rest_warms() -> None:
    from evermatter import commands

    assert commands._search_notice({"warming": {"components": ["clip"]}}) is None
    both = {"warming": {"components": ["clip", "embeddings"]}}
    assert commands._search_notice(both) == commands._SEARCH_NOTICE_WARMING

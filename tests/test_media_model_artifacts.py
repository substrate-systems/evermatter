"""New media artifacts fetch complete pins and never build on a serving host."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from exomem import embedding_backend as backend


def test_cold_media_artifact_fetches_the_declared_graph_weights_and_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv(backend.ARTIFACT_DIR_ENV, str(tmp_path / "build"))
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    served = backend.ServedArtifact(
        revision="pinned-revision", source=(), quantization="fp32", file_format=backend.ONNX_EXTERNAL_DATA,
        files=("onnx/encoder.onnx", "onnx/encoder.data", "vocab.json"),
    )
    source = backend.artifact_dir("example/speech", served)
    (source / "onnx").mkdir(parents=True)
    (source / "onnx/encoder.onnx").write_bytes(b"graph")
    (source / "onnx/encoder.data").write_bytes(b"weights")
    (source / "vocab.json").write_text('{"token":1}')
    digest = backend.artifact_sha256(source, served.files)
    served = replace(served, digest=digest)
    publication = tmp_path / "publication"
    asset = backend.write_artifact_asset("example/speech", served, publication)
    import hashlib

    served = replace(served, asset_digest=hashlib.sha256(asset.read_bytes()).hexdigest())
    monkeypatch.setenv(backend.ARTIFACT_DIR_ENV, str(tmp_path / "host"))
    monkeypatch.setenv(backend.ARTIFACT_URL_ENV, publication.as_uri())
    monkeypatch.setattr(backend, "_build_artifact", lambda *_: pytest.fail("media built on the serving host"))

    graph, installed_digest = backend.ensure_artifact("example/speech", served)

    installed = backend.artifact_dir("example/speech", served)
    assert graph == str(installed / "onnx/encoder.onnx")
    assert installed_digest == digest[:16]
    assert (installed / "onnx/encoder.data").read_bytes() == b"weights"
    assert json.loads((installed / "vocab.json").read_text()) == {"token": 1}


def test_rewritten_cache_manifest_cannot_admit_other_bytes_for_a_media_pin(tmp_path, monkeypatch):
    monkeypatch.setenv(backend.ARTIFACT_DIR_ENV, str(tmp_path))
    monkeypatch.setattr(backend, "_ACQUIRE_FAILED", {})
    served = backend.ServedArtifact(
        revision="pinned-revision", source=(), quantization="fp32", file_format=backend.ONNX_EXTERNAL_DATA,
        digest="a" * 64,
    )
    root = backend.artifact_dir("example/query", served)
    root.mkdir(parents=True)
    (root / "model.onnx").write_bytes(b"other graph")
    (root / "model.onnx.data").write_bytes(b"other weights")
    digest = backend.artifact_sha256(root)
    (root / "artifact.json").write_text(json.dumps({
        "model": "example/query", "revision": served.revision, "quantization": served.quantization,
        "file_format": served.file_format, "digest": digest[:16],
    }))
    monkeypatch.setattr(backend, "_build_artifact", lambda *_: pytest.fail("missing pin triggered a host build"))

    with pytest.raises(backend.ModelFilesUnavailable, match="pinned published artifact"):
        backend.ensure_artifact("example/query", served)


def test_a_face_model_entry_that_drops_its_licence_sources_is_refused():
    """A model swap that loses its licence evidence must fail where the manifest is read and built."""
    import copy
    from importlib.resources import files

    from exomem import media_models

    shipped = json.loads(files("exomem").joinpath("media_models.json").read_text(encoding="utf-8"))
    entry = copy.deepcopy(shipped["face-embed"])
    media_models.check_entry("face-embed", entry)
    del entry["source"]["license_sources"]

    with pytest.raises(ValueError, match="names no licence source"):
        media_models.check_entry("face-embed", entry)


def test_an_unpublished_second_reader_pin_still_matches_the_build_script_that_made_it():
    """The build script's own SHA-256 lands in the artifact's source.json, so any edit of the script changes the digest."""
    from exomem import media_models

    entry = media_models.model_spec("ocr-second-reader")
    if entry["artifact"]["asset_digest"] is not None:
        pytest.skip("published: the asset's digest vouches for its bytes, and a later edit of the script drifts nothing")
    script = Path(__file__).resolve().parents[1] / entry["recipe"]["script"]

    assert hashlib.sha256(script.read_bytes()).hexdigest() == entry["recipe"]["script_sha256"], (
        f"{entry['recipe']['script']} changed after the ocr-second-reader pin was built: rebuild the artifact "
        "from the pinned sources, then pin the new artifact.digest and recipe.script_sha256 in media_models.json"
    )

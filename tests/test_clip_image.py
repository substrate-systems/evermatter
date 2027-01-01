"""Image-tower lane choice and the recorded vector space; real outputs are proved by the image gate."""

import contextlib

import numpy as np
import pytest

from evermatter import clip_image, clip_index, embeddings, image_codecs


@pytest.fixture(autouse=True)
def onnx_image_lane(monkeypatch):
    monkeypatch.setenv("EVERMATTER_EMBED_BACKEND", "onnx")
    monkeypatch.setattr(embeddings, "_CLIP_MODEL", None)
    yield


class _Decoded:
    def __init__(self):
        self.mode = "P"

    def convert(self, mode):
        converted = _Decoded()
        converted.mode = mode
        return converted


def _photo(tmp_path, monkeypatch):
    path = tmp_path / "photo.png"
    path.write_bytes(b"decoded by the stub below")
    monkeypatch.setattr(image_codecs, "open_image", lambda _path: contextlib.nullcontext(_Decoded()))
    return path


#: Stored vectors predate the space record; they came from clip-ViT-B-32 at fp32.
LEGACY = {"space": "openai/clip-vit-base-patch32", "width": "512", "precision": "fp32"}


def _unit(index):
    vector = np.zeros(embeddings.CLIP_DIM, dtype=np.float32)
    vector[index] = 1
    return vector


def test_a_torch_free_lane_encodes_images_with_the_onnx_tower(monkeypatch, tmp_path):
    seen = []

    class Tower:
        def encode(self, image, **_kwargs):
            seen.append(image.mode)
            return _unit(2)

    monkeypatch.setattr(clip_image, "OnnxClipImageEncoder", Tower)

    np.testing.assert_array_equal(embeddings.embed_image(_photo(tmp_path, monkeypatch)), _unit(2))
    assert seen == ["RGB"]


def test_a_missing_image_artifact_reports_the_image_lane_unavailable(monkeypatch, tmp_path):
    def missing():
        raise embeddings.embedding_backend.ModelFilesUnavailable("pinned artifact unavailable")

    monkeypatch.setattr(clip_image, "OnnxClipImageEncoder", missing)

    with pytest.raises(embeddings.ClipUnavailable, match="image encoder unavailable"):
        embeddings.embed_image(_photo(tmp_path, monkeypatch))
    assert embeddings.CLIP_GUARD.inflight() == 0


def test_the_first_image_write_records_its_space_and_writer(vault):
    index = clip_index.ClipIndex(vault, encoder_space=embeddings.clip_encoder_space)
    index.upsert("Knowledge Base/Evidence/a.png", _unit(0), 1.0)

    recorded = index.space()
    assert {key: recorded[key] for key in clip_index.SPACE_KEYS} == LEGACY
    assert recorded[f"artifact:{embeddings.clip_encoder_space()['artifact']}"] == "written"


def test_a_sidecar_without_a_record_reads_as_the_legacy_space(vault):
    clip_index.ClipIndex(vault).upsert("Knowledge Base/Evidence/a.png", _unit(0), 1.0)

    assert clip_index.ClipIndex(vault).space() == LEGACY


def test_an_encoder_in_another_space_cannot_write_into_the_sidecar(vault):
    clip_index.ClipIndex(vault).upsert("Knowledge Base/Evidence/a.png", _unit(0), 1.0)

    def other_space():
        return {**embeddings.clip_encoder_space(), "space": "another/image-model"}

    other = clip_index.ClipIndex(vault, encoder_space=other_space)
    with pytest.raises(clip_index.ClipSpaceMismatch):
        other.upsert("Knowledge Base/Evidence/b.png", _unit(1), 1.0)
    paths, _, _ = clip_index.ClipIndex(vault).all_vectors()
    assert paths == ["Knowledge Base/Evidence/a.png"]


def test_rgb_input_reaches_resize_without_full_resolution_copies(tmp_path, monkeypatch):
    from types import SimpleNamespace

    Image = pytest.importorskip("PIL.Image")
    encoder = clip_image.OnnxClipImageEncoder.__new__(clip_image.OnnxClipImageEncoder)
    encoder._size = encoder._crop = 8
    encoder._resample = Image.Resampling.BICUBIC
    encoder._mean = np.zeros((3, 1, 1), dtype=np.float32)
    encoder._std = np.ones((3, 1, 1), dtype=np.float32)
    encoder._input_name, encoder._output_name = "pixels", "vector"

    def infer(_outputs, inputs):
        np.testing.assert_array_equal(inputs["pixels"], np.ones((1, 3, 8, 8), dtype=np.float32))
        return [_unit(3)[None]]

    encoder._session = SimpleNamespace(run=infer)
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: encoder)
    path = tmp_path / "rgb.png"
    with Image.new("RGB", (20, 12), "white") as image:
        image.save(path)
    original_convert = Image.Image.convert
    copies = []

    def convert(image, mode=None, *args, **kwargs):
        if image.mode == mode == "RGB":
            copies.append(image.size)
        return original_convert(image, mode, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "convert", convert)
    np.testing.assert_array_equal(embeddings.embed_image(path), _unit(3))
    assert copies == []

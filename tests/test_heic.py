"""HEIC reaches both image consumers through the maintained pixel decoder."""

import json
import sys
import types
from pathlib import Path

import numpy as np
import pytest

from evermatter import embeddings, extract
from evermatter.ocr_models import OcrReading

SAMPLES = Path(__file__).parent / "fixtures" / "media-samples"


def test_real_heic_decodes_at_ocr_and_image_embedding_boundaries(monkeypatch):
    pytest.importorskip("pi_heif")
    from PIL import Image

    from evermatter import image_codecs

    source = SAMPLES / "ocr-eng.heic"
    with image_codecs.open_image(source) as image:
        assert image.format == "HEIF"
        image.load()
        size = image.size
    phrase = json.loads((SAMPLES / "expected.json").read_text())[source.name]
    ocr_calls = []

    def ocr(decoded):
        with Image.open(decoded) as image:
            image.load()
            assert image.format == "PNG"
            assert image.size == size
            assert image.getextrema()[0][0] < image.getextrema()[0][1]
        ocr_calls.append(True)
        return OcrReading(phrase, ())

    class Encoder:
        def encode(self, image, **_kwargs):
            assert image.mode == "RGB"
            assert image.size == size
            return np.ones(embeddings.CLIP_DIM, dtype=np.float32)

    monkeypatch.setattr(extract, "_ocr_png", ocr)
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: Encoder())
    assert phrase in extract.extract_text(source).text
    assert embeddings.embed_image(source).shape == (embeddings.CLIP_DIM,)
    assert ocr_calls == [True]


def test_missing_heic_decoder_is_actionable_for_both_consumers(monkeypatch):
    monkeypatch.setitem(sys.modules, "pi_heif", None)
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: pytest.fail("decoder absence must precede model load"))
    source = SAMPLES / "ocr-eng.heic"
    with pytest.raises(extract.ExtractionUnavailable, match="image-codecs"):
        extract.extract_text(source)
    with pytest.raises(embeddings.ClipUnavailable, match="image-codecs"):
        embeddings.embed_image(source)


def _heif_library(monkeypatch, version: str) -> None:
    """A decoder package of the given libheif version, which fails the test if anything registers it."""
    module = types.ModuleType("pi_heif")
    module.libheif_version = lambda: version
    module.register_heif_opener = lambda **_options: pytest.fail("the withheld decoder was registered")
    monkeypatch.setitem(sys.modules, "pi_heif", module)


@pytest.mark.parametrize("version", ["1.23.0", "1.23.6", "unreadable"])
@pytest.mark.parametrize("suffix", [".heic", ".HEIF"])
def test_a_cloud_cell_never_decodes_heic_with_an_older_libheif(monkeypatch, tmp_path, version, suffix):
    """Failure caught: one of the readers (text, picture search, dates, faces) still opens the file."""
    from evermatter import capture_metadata, face_scan, image_codecs

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    _heif_library(monkeypatch, version)
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: pytest.fail("the refusal must precede the model load"))
    source = tmp_path / f"photo{suffix}"
    source.write_bytes((SAMPLES / "ocr-eng.heic").read_bytes())
    for read, refused in (
        (image_codecs.open_image, ImportError),
        (extract.extract_text, extract.ExtractionUnavailable),
        (embeddings.embed_image, embeddings.ClipUnavailable),
        (lambda path: face_scan.image_faces(None, path), ImportError),
    ):
        with pytest.raises(refused, match="does not open HEIC photos"):
            read(source)
    assert not capture_metadata.available("image", source)
    assert capture_metadata.read(source, "image") is None


def test_the_heic_hold_ends_with_a_current_libheif_and_never_applies_elsewhere(monkeypatch):
    from evermatter import image_codecs

    _heif_library(monkeypatch, "1.23.0")
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL", raising=False)
    monkeypatch.delenv("EVERMATTER_HOSTED_CELL", raising=False)
    assert image_codecs.withheld_decoder(".heic") is None  # a person's own server
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    assert image_codecs.withheld_decoder(".jpg") is None
    for current in ("1.23.7", "1.24.0"):
        _heif_library(monkeypatch, current)
        assert image_codecs.withheld_decoder(".heic") is None

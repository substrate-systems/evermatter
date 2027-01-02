"""HEIC reaches each picture reader through one decoder, waits for a newer libheif, and is read once that is there."""

import hashlib
import io
import json
import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
from test_face_scan import WIDTH, face_rows, turn_faces_on
from test_shared_originals import _pooled_capture

from evermatter import (
    backfill,
    capture_match,
    capture_metadata,
    embeddings,
    extract,
    face_models,
    face_scan,
    held_fs,
    image_codecs,
    media_jobs,
    media_previews,
    media_processing,
    media_worker,
    preserve,
)
from evermatter.ocr_models import OcrReading

pytestmark = pytest.mark.frame_codecs

SAMPLES = Path(__file__).parent / "fixtures" / "media-samples"
HEIC = SAMPLES / "ocr-eng.heic"
OLD, CURRENT = "1.23.6", "1.23.7"
#: What a picture file can be called, whatever it holds.
NAMES = ["photo.heic", "photo.HEIF", "photo.jpg", "photo.png", "photo"]


def test_real_heic_decodes_at_ocr_and_image_embedding_boundaries(monkeypatch, libheif):
    from PIL import Image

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
    monkeypatch.setitem(sys.modules, "pillow_heif", None)
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: pytest.fail("decoder absence must precede model load"))
    source = SAMPLES / "ocr-eng.heic"
    with pytest.raises(extract.ExtractionUnavailable, match="image-codecs"):
        extract.extract_text(source)
    with pytest.raises(embeddings.ClipUnavailable, match="image-codecs"):
        embeddings.embed_image(source)


def _absent(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "pillow_heif", None)


def _does_not_load(monkeypatch) -> None:
    """What pillow-heif does when its native part cannot load: the package imports, and each use raises."""
    import pillow_heif

    def broken():
        raise ImportError("cannot open shared object file", name="_pillow_heif")

    monkeypatch.setattr(pillow_heif, "libheif_version", broken)


@pytest.mark.parametrize(("decoder", "cell", "answer"), [
    (_absent, None, "install evermatter\\[image-codecs\\]"),
    (_absent, "EVERMATTER_CLOUD_CELL", "cannot read photos of this type yet"),
    (_does_not_load, None, "cannot read photos of this type yet"),
    (_does_not_load, "EVERMATTER_CLOUD_CELL", "cannot read photos of this type yet"),
])
def test_only_a_missing_extra_that_a_person_can_install_is_named(monkeypatch, tmp_path, decoder, cell, answer):
    """Failure caught: an owner who can install the extra is told to wait, or a server whose decoder is broken to install it."""
    for name in ("EVERMATTER_CLOUD_CELL", "EVERMATTER_HOSTED_CELL"):
        monkeypatch.delenv(name, raising=False)
    if cell:
        monkeypatch.setenv(cell, "1")
    decoder(monkeypatch)
    waits = "yet" in answer
    monkeypatch.setitem(sys.modules, "PIL", None)  # the answer needs no Pillow
    for name in ("photo.heic", "photo.jpg"):
        source = tmp_path / name
        source.write_bytes(HEIC.read_bytes())
        with pytest.raises(ImportError, match=answer) as refused:
            image_codecs.open_image(source)
        assert isinstance(refused.value, image_codecs.DecoderWithheld) is waits
        assert image_codecs.withheld_decoder(source) is waits
    assert image_codecs.decodes_heif() is False


def _expect_no_heif_decode(monkeypatch) -> None:
    """Fail when a HEIF picture is decoded, whether or not an earlier picture registered the opener."""
    import pillow_heif

    def reached(*_args, **_kwargs):
        pytest.fail("a HEIF picture was decoded")

    monkeypatch.setattr(pillow_heif, "register_heif_opener", reached)
    monkeypatch.setattr("pillow_heif.as_plugin.HeifFile", reached)


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("version", ["1.23.0", "1.23.6", "1.9", "unreadable", ""])
@pytest.mark.parametrize("name", NAMES)
def test_every_reader_waits_for_a_newer_libheif(monkeypatch, tmp_path, libheif, name, version, registered):
    """Failure caught: a reader, another file name, an earlier .heic or another thread does not wait."""
    from PIL import Image

    if registered:
        image_codecs.open_image(HEIC).close()
        assert "HEIF" in Image.OPEN
    libheif(version)
    _expect_no_heif_decode(monkeypatch)
    monkeypatch.setattr(embeddings, "get_clip_model", lambda: pytest.fail("the wait must be known before the model loads"))
    source = tmp_path / name
    source.write_bytes(HEIC.read_bytes())
    readers = (
        (image_codecs.open_image, image_codecs.DecoderWithheld),
        (lambda path: image_codecs.open_image(io.BytesIO(path.read_bytes()), suffix=""), image_codecs.DecoderWithheld),
        (lambda path: extract.extract_text(path, media_type="image"), extract.ExtractionUnavailable),
        (embeddings.embed_image, embeddings.ClipUnavailable),
        (lambda path: face_scan.image_faces(None, path), image_codecs.DecoderWithheld),
        (lambda path: capture_match.fingerprint(capture_match.Location(path, path.suffix)), image_codecs.DecoderWithheld),
    )
    with ThreadPoolExecutor(1) as other_thread:
        for read, refused in readers:
            for call in (lambda read=read: read(source), lambda read=read: other_thread.submit(read, source).result()):
                with pytest.raises(refused, match="cannot read photos of this type yet"):
                    call()
    assert not capture_metadata.available("image", source)
    assert capture_metadata.read(source, "image") is None


def test_the_installed_libheif_is_one_that_evermatter_decodes_with(libheif):
    """Failure caught: the extra installs a package whose library is too old, so every HEIC photo of that install waits."""
    assert image_codecs.heif_decoder_current()


def test_a_heic_photo_opens_as_the_photo_and_never_as_its_embedded_thumbnail(monkeypatch, libheif):
    import pillow_heif

    register, calls = pillow_heif.register_heif_opener, []
    monkeypatch.setattr(pillow_heif, "register_heif_opener", lambda **options: (calls.append(options), register(**options)))
    image_codecs.open_image(HEIC).close()
    assert calls == [{"decode_threads": 1, "thumbnails": False}]


@pytest.mark.parametrize("version", [CURRENT, "1.24.0", "2.0"])
@pytest.mark.parametrize("name", NAMES)
def test_a_current_libheif_reads_heif_bytes_under_every_name(tmp_path, libheif, name, version):
    libheif(version)
    source = tmp_path / name
    source.write_bytes(HEIC.read_bytes())
    with image_codecs.open_image(source) as image:
        image.load()
        assert image.format == "HEIF"
    assert capture_metadata.available("image", source)


def _picture(kind: str) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (64, 48), (30, 90, 160)).save(out, "AVIF" if kind.startswith("AVIF") else kind)
    data = out.getvalue()
    if kind == "AVIF-mif1":  # an AVIF file may lead with the generic brand that HEIC files also use
        assert data[8:12] == b"avif" and b"avif" in data[16:int.from_bytes(data[:4])]
        data = data[:8] + b"mif1" + data[12:]
    return data


@pytest.mark.parametrize("version", [OLD, CURRENT])
@pytest.mark.parametrize("kind", ["JPEG", "AVIF", "AVIF-mif1"])
@pytest.mark.parametrize("name", ["photo.heic", "photo.avif", "photo.jpg"])
def test_a_jpeg_and_an_avif_are_read_by_their_bytes_under_every_name(monkeypatch, tmp_path, libheif, name, kind, version):
    """Failure caught: the wait of HEIC pictures also holds back a JPEG that a phone named .heic, or an AVIF."""
    data = _picture(kind.removesuffix("-mif1") if kind == "JPEG" else kind)
    libheif(version)
    _expect_no_heif_decode(monkeypatch)
    source = tmp_path / name
    source.write_bytes(data)
    with image_codecs.open_image(source) as image:
        image.load()
        assert (image.format, image.size) == (kind.partition("-")[0], (64, 48))
    assert capture_metadata.available("image", source)


def _save(vault: Path, name: str = "IMG_1.heic", *, text: str | None = None, data: bytes | None = None):
    return preserve.preserve_stream(
        vault, scope="Rental", category="photos", filename=name, stream=io.BytesIO(data or HEIC.read_bytes()),
        text=text, media_pending=text is None,
    )


@pytest.fixture
def reading(monkeypatch):
    """OCR, picture search and faces switched on, each with its model replaced; the decoding stays real."""
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)

    class Tower:
        def encode(self, _image, **_kwargs):
            return np.eye(1, embeddings.CLIP_DIM, dtype=np.float32)[0]

    monkeypatch.setattr(embeddings, "get_clip_model", Tower)
    monkeypatch.setattr(extract, "_ocr_png", lambda *_args, **_kwargs: OcrReading("Words in the photo", ()))
    monkeypatch.setattr(media_worker.media_engines, "stage_available", lambda _kind: True)

    class OneFace:
        def faces(self, _picture):
            return [face_models.Face((10.0, 10.0, 50.0, 50.0), 0.99, np.eye(1, WIDTH, dtype=np.float32)[0])]

    monkeypatch.setattr(face_models, "load", OneFace)

    # The sample states no capture facts, so they are added to what the real decoder returned.
    decode = image_codecs.open_image

    def dated(*args, **kwargs):
        image = decode(*args, **kwargs)
        exif = image.getexif()
        exif.get_ifd(0x8769)[0x9003] = "2024:06:01 14:03:22"
        exif.get_ifd(0x8825).update({1: "N", 2: (60.0, 10.0, 30.0), 3: "E", 4: (24.0, 56.0, 15.0)})
        return image

    monkeypatch.setattr(image_codecs, "open_image", dated)


def _start(vault: Path) -> int:
    """What a service start does for waiting media, until no work is left; the number of runs that took.

    A job's text is published before its next run indexes the picture, so a full reading takes two.
    """
    store = media_jobs.MediaJobStore(vault)
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    worker._converge_engines(store.engine_waits())
    worker.scan_pending()
    ran = 0
    while store.counts()[media_jobs.PENDING]:
        ran += 1
        assert media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.05) == 0
        worker._drain_parent_results()
    face_scan.start_backfill(vault)
    if (runner := face_scan._RUNNERS.get(vault.resolve())) is not None:
        runner.thread.join(60)
    return ran


@pytest.mark.parametrize("name", ["IMG_1.heic", "IMG_1.jpg"])
def test_a_waiting_photo_is_read_by_the_first_start_with_a_newer_library(vault, monkeypatch, libheif, reading, name):
    """Failure caught: text, date, place, picture search or faces of a waiting photo never return, or each start tries again."""
    turn_faces_on(vault)
    libheif(OLD)
    saved = _save(vault, name)
    page = vault / saved.sidecar_path
    media_processing.reconcile_media(vault, vault / saved.path)
    assert _start(vault) == 1

    [shown] = media_jobs.status(vault)["jobs"]
    assert (shown["state"], shown["error"], shown["next_action"]) == (
        media_jobs.PENDING, None, media_jobs.DECODER_WAIT_ACTION,
    )
    assert "the photo is saved" in shown["next_action"] and "install" not in shown["next_action"]
    assert media_jobs.status(vault)["decoder_waiting_count"] == 1
    waiting = page.read_text(encoding="utf-8")
    assert "processing_state: pending" in waiting and media_jobs.DECODER_WAIT_ACTION in waiting
    assert "capture_date" not in waiting and "capture_time" not in waiting
    assert (vault / saved.path).read_bytes() == HEIC.read_bytes()

    with monkeypatch.context() as closed:
        closed.setattr(image_codecs, "open_image", lambda *_a, **_k: pytest.fail("a later start tried the photo again"))
        assert [_start(vault), _start(vault)] == [0, 0]
    [job] = media_jobs.MediaJobStore(vault).engine_waits()
    assert job.attempts == 1

    libheif(CURRENT)
    assert _start(vault) == 2
    read = page.read_text(encoding="utf-8")
    assert "processing_state: completed" in read and "Words in the photo" in read
    assert "2024-06-01T14:03:22" in read and "capture_lat: 60.175" in read
    assert embeddings.get_clip_index(vault).has(saved.path)
    assert [row[0] for row in face_rows(vault)] == [saved.path]
    assert _start(vault) == 0


def test_a_photo_saved_with_its_text_waits_for_picture_search_and_faces(vault, monkeypatch, libheif, reading):
    """Failure caught: a start queues a job for each photo that has text but no vector, although none can be read."""
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "documents,ocr,speech,frames")  # a start also makes the photo's preview
    turn_faces_on(vault)
    libheif(OLD)
    saved = _save(vault, text="A photo.")
    with monkeypatch.context() as closed:
        closed.setattr(image_codecs, "open_image", lambda *_a, **_k: pytest.fail("a start tried the photo"))
        assert [_start(vault), _start(vault)] == [0, 0]
    assert not embeddings.get_clip_index(vault).has(saved.path)

    libheif(CURRENT)
    assert _start(vault) == 1
    assert embeddings.get_clip_index(vault).has(saved.path)
    assert [row[0] for row in face_rows(vault)] == [saved.path]


def test_faces_of_an_already_indexed_photo_wait_for_the_newer_library(vault, monkeypatch, libheif, reading):
    """Failure caught: a photo that picture search holds is recorded as scanned for faces without being read."""
    saved = _save(vault, text="A photo.")
    assert _start(vault) == 1
    assert embeddings.get_clip_index(vault).has(saved.path)

    libheif(OLD)
    turn_faces_on(vault)
    assert _start(vault) == 0
    assert face_rows(vault) == []

    libheif(CURRENT)
    _start(vault)
    assert [row[0] for row in face_rows(vault)] == [saved.path]


def test_one_waiting_photo_does_not_end_a_backfill_for_the_other_pictures(vault, libheif, reading):
    """Failure caught: the first photo that waits switches text and picture search off for the rest, or counts as done."""
    libheif(OLD)
    waiting = _save(vault, "a-first.heic")
    others = [_save(vault, name, data=_picture(kind)) for name, kind in (("b-second.jpg", "JPEG"), ("c-third.avif", "AVIF"))]

    stats = backfill.backfill_media(vault, log_fn=lambda _line: None)

    index = embeddings.get_clip_index(vault)
    assert (stats.waiting, stats.extracted, stats.clip_indexed, stats.extract_failed) == (1, 2, 2, 0)
    assert not index.has(waiting.path)
    assert "extracted_by: pending" in (vault / waiting.sidecar_path).read_text(encoding="utf-8")
    for other in others:
        assert index.has(other.path)
        assert "Words in the photo" in (vault / other.sidecar_path).read_text(encoding="utf-8")


def test_a_waiting_photo_returns_with_the_newer_library_although_its_engine_is_missing(vault, monkeypatch, libheif, reading):
    """Failure caught: the photo keeps saying that an update reads it, while what is missing now is the text engine."""
    libheif(OLD)
    _save(vault)
    assert _start(vault) == 1
    store = media_jobs.MediaJobStore(vault)
    assert [job.blocked_reason for job in store.engine_waits()] == [media_jobs.DECODER_WITHHELD]

    libheif(CURRENT)
    monkeypatch.setattr(media_worker.media_engines, "stage_available", lambda _kind: False)
    media_worker.MediaWorker(vault, execution_mode="process")._converge_engines(store.engine_waits())

    assert store.engine_waits() == [] and store.counts()[media_jobs.PENDING] == 1


def test_a_shared_original_waits_by_its_bytes_and_not_by_its_name(vault, tmp_path, monkeypatch, libheif, reading):
    """Failure caught: a HEIC photo named .jpg ends the backfill for the rest, or a JPEG named .heic is held back."""
    libheif(OLD)
    files = {"a-first.jpg": HEIC.read_bytes(), "b-second.heic": _picture("JPEG"), "c-third.jpg": _picture("PNG")}
    pages = {name: _pooled_capture(vault, tmp_path, monkeypatch, name, data).artifact_path for name, data in files.items()}
    assert not any((vault / page).exists() for page in pages.values())
    assert {name: media_processing.picture_waits(vault, vault / page) for name, page in pages.items()} == {
        "a-first.jpg": True, "b-second.heic": False, "c-third.jpg": False,
    }

    stats = backfill.backfill_media(vault, log_fn=lambda _line: None)

    index = embeddings.get_clip_index(vault)
    assert (stats.waiting, stats.extracted, stats.clip_indexed) == (1, 2, 2)
    assert {name: index.has(page) for name, page in pages.items()} == {
        "a-first.jpg": False, "b-second.heic": True, "c-third.jpg": True,
    }


def test_one_unreadable_shared_original_does_not_end_the_face_pass(vault, tmp_path, monkeypatch, libheif, reading):
    """Failure caught: the look at whether a picture waits raises, and no picture after it is ever scanned for faces."""
    pages = {}
    for name, colour in (("a-first.jpg", b"1"), ("b-second.jpg", b"2")):
        data = _picture("JPEG") + colour  # bytes after the picture make each file its own original
        pages[name] = _pooled_capture(vault, tmp_path, monkeypatch, name, data).artifact_path
    backfill.backfill_media(vault, log_fn=lambda _line: None)
    index = embeddings.get_clip_index(vault)
    assert all(index.has(page) for page in pages.values())
    broken = media_processing.held_path(vault, vault / pages["a-first.jpg"])
    os.link(broken, tmp_path / "second-name")
    with pytest.raises(held_fs.HeldFsError):
        media_processing.held_path(vault, vault / pages["a-first.jpg"])

    libheif(OLD)
    turn_faces_on(vault)
    face_scan.start_backfill(vault)
    face_scan._RUNNERS[vault.resolve()].thread.join(60)

    assert [row[0] for row in face_rows(vault)] == [pages["b-second.jpg"]]


@pytest.mark.parametrize("asked", ["is_file", "held_path"])
@pytest.mark.parametrize("error", [PermissionError, held_fs.HeldFsError, sqlite3.DatabaseError])
def test_a_picture_that_cannot_be_looked_up_is_judged_by_its_name(tmp_path, monkeypatch, libheif, asked, error):
    """Failure caught: a closed folder, a damaged shared original or a damaged store ends a pass over all pictures."""
    def fails(*_args):
        raise error("cannot be read")

    libheif(OLD)
    monkeypatch.setattr(*((Path, "is_file") if asked == "is_file" else (media_processing, "held_path")), fails)
    assert media_processing.picture_waits(tmp_path, tmp_path / "photo.heic")
    assert not media_processing.picture_waits(tmp_path, tmp_path / "photo.jpg")


def test_a_photo_whose_main_brand_is_heic_is_heif_although_it_lists_avif(tmp_path, libheif):
    """Failure caught: the photo is given to the AVIF reader, which cannot read it with any library."""
    data = HEIC.read_bytes()
    size = int.from_bytes(data[:4])
    assert data[8:12] == b"heic" and size > 20
    source = tmp_path / "photo.heic"
    source.write_bytes(data[:size - 4] + b"avif" + data[size:])
    with image_codecs.open_image(source) as image:
        assert image.size[0] > 0
    libheif(OLD)
    with pytest.raises(image_codecs.DecoderWithheld):
        image_codecs.open_image(source)


@pytest.mark.parametrize("name", ["IMG_1.heic", "IMG_1.jpg"])
def test_a_refused_preview_is_made_by_the_first_start_with_a_newer_library(vault, monkeypatch, libheif, name):
    """Failure caught: the preview of a waiting photo ends as unavailable, which nothing takes up again."""
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "previews")
    made = []

    def decode(stream, *_args):  # the codec child is another process, which the answer of `libheif` does not reach
        with image_codecs.open_image(stream, suffix="") as image:
            out = io.BytesIO()
            image.convert("RGB").save(out, "JPEG")
        made.append(name)
        return out.getvalue()

    monkeypatch.setattr(media_previews, "_decode", decode)
    libheif(OLD)
    saved = _save(vault, name, text="A photo.")
    digest = hashlib.sha256(HEIC.read_bytes()).hexdigest()
    media_processing.reconcile_all_media(vault)
    assert _start(vault) == 1
    for _again in range(2):
        media_processing.reconcile_all_media(vault)
        assert _start(vault) == 0
    assert media_previews.read(vault, saved.path, digest) is None and made == []

    libheif(CURRENT)
    media_processing.reconcile_all_media(vault)
    assert _start(vault) == 1
    assert media_previews.read(vault, saved.path, digest).startswith(b"\xff\xd8") and made == [name]
    media_processing.reconcile_all_media(vault)
    assert _start(vault) == 0


@pytest.mark.parametrize("version", [OLD, CURRENT])
def test_the_image_gate_expects_the_refusal_until_the_library_is_current(tmp_path, monkeypatch, capsys, libheif, version):
    """Failure caught: the Cloud build fails on the HEIC sample, or passes one that should have waited."""
    import runpy

    libheif(version)
    phrase = json.loads((SAMPLES / "expected.json").read_text())[HEIC.name]
    (tmp_path / HEIC.name).write_bytes(HEIC.read_bytes())
    (tmp_path / "expected.json").write_text(json.dumps({HEIC.name: phrase}))
    monkeypatch.setattr(extract, "_ocr_png", lambda *_args, **_kwargs: OcrReading(phrase, ()))
    gate = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "check-media-samples.py"))["main"]

    gate(tmp_path, {"ocr"})

    said = capsys.readouterr()
    assert f"{'ok' if version == CURRENT else 'waits'} {HEIC.name}" in said.out
    assert f"FAIL {HEIC.name}" not in said.err

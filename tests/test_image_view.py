"""An agent can look at a preserved photo, and a person gets a short download link for it."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import tempfile
from fractions import Fraction
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from _public_call import public_call
from test_upload_endpoint import _ASGIClient

from evermatter import commands, download_links, server, server_transfer

# Runs in CI's frame-codecs step, the job that installs the pixel decoders.
pytestmark = [pytest.mark.frame_codecs, pytest.mark.usefixtures("lineage_read_time")]
pytest.importorskip("PIL")


def _photo(
    width: int, height: int, *, orientation: int | None = None, taken: str | None = None, comment: bytes = b"",
) -> bytes:
    from PIL import Image

    image = Image.new("RGB", (width, height), (200, 30, 30))
    # A dark left half lets the test see which way the returned image is turned.
    image.paste((10, 10, 10), (0, 0, width // 2, height))
    exif = Image.Exif()
    if orientation is not None:
        exif[0x0112] = orientation
    if taken is not None:
        exif.get_ifd(0x8769)[0x9003] = taken
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=90, exif=exif, comment=comment)
    return out.getvalue()


@pytest.fixture
def served(vault, monkeypatch, tmp_path):
    return _serve(monkeypatch, tmp_path)


def _serve(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    async def inline_threadpool(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(server_transfer, "run_in_threadpool", inline_threadpool)
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "transport-secret")
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", "private-authority")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://archive.example")
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    # This test process stands in for the HTTP worker that answers /download.
    monkeypatch.setattr(download_links, "_serving", True)
    mcp = server.build_server(require_auth=False)
    return mcp, _ASGIClient(mcp.http_app())


def _upload(client, name: str, data: bytes, content_type: str) -> str:
    stored = client.post(
        "/upload",
        files={"file": (name, data, content_type)},
        data={"scope": "Progress", "category": "Photos"},
        headers={"authorization": "Bearer transport-secret"},
    )
    assert stored.status_code == 201, stored.text
    return stored.json()["path"]


def _call(mcp, operation: dict):
    from evermatter.governance.principal import owner_principal, request_scope

    with request_scope(owner_principal(surface="mcp")):
        return asyncio.run(mcp.call_tool(*public_call("read_media", {"operation": operation}), run_middleware=True))


def _save_panel(vault, source_schema, tmp_path, monkeypatch, data, claim, *, title="Panel"):
    from evermatter import client_artifacts

    path = tmp_path / "panel.png"
    path.write_bytes(data)
    monkeypatch.setattr(client_artifacts, "stage_artifact", lambda *a, **kw: client_artifacts.StagedArtifact(
        "panel", path, len(data), hashlib.sha256(data).hexdigest(), "image/png", "panel.png",
    ))
    result = commands.op_capture_source(
        vault, source_schema, title=title, source_kind="session", derivative=claim,
        files=[{"download_url": "https://example.invalid/panel", "file_id": "panel"}],
    )
    [stored] = result["files"]
    assert stored["outcome"] != "failed", stored
    assert (vault / stored["stored_path"]).read_bytes() == data
    assert "verdict" not in json.dumps(result)
    return stored


def _panel(vault, path, left):
    shown = commands.op_read_media(
        vault, media="image", path=path, max_side="original", region=[left, 0, 0.5, 1],
    )
    [view] = shown.structured_content["images"]
    return base64.b64decode(shown.content[1].data), view["derivative"]


@pytest.mark.usefixtures("owner_scope")
def test_identical_crops_keep_two_recipes_and_a_retry_keeps_the_first_filing(
    vault, source_schema, tmp_path, monkeypatch,
):
    """Two boxes of a flat image encode to the same PNG. A file-only lookup loses the second citation."""
    from evermatter import preserve, source_imports, transcript_links
    from evermatter import vault as pages
    from evermatter.governance import egress

    original = _flat_png(80, 40)
    parent = preserve.preserve(
        vault, scope="Test", category="photo", filename="panel.png", content_stream=io.BytesIO(original), text="Two panels.",
    )
    data, left = _panel(vault, parent.path, 0)
    other, right = _panel(vault, parent.path, 0.5)
    assert data == other

    def save(claim, **kwargs):
        return _save_panel(vault, source_schema, tmp_path, monkeypatch, data, claim, **kwargs)

    plain, first, second = save(None), save(left), save(right)
    assert len({plain["page"], first["page"], second["page"]}) == 3
    # A revoked parent cannot earn a fresh citation, even with cached proof. A retry keeps its old filing.
    allowed = egress.release_allows_download
    monkeypatch.setattr(egress, "release_allows_download", lambda root, path, **kw:
                        path != parent.path and allowed(root, path, **kw))
    assert save(left)["page"] == first["page"]
    denied = save(left, title="Another filing")
    assert (vault / parent.path).read_bytes() == original
    receipts = [json.loads(p.read_bytes()) for p in source_imports.receipt_root(vault).glob("*.json")]
    assert {r["page"] for r in receipts} == {first["page"], second["page"], denied["page"]}
    for receipt in receipts:
        claim = receipt["derivative"]
        fields = pages.parse_frontmatter((vault / receipt["page"]).read_text())[0]
        assert "derivative" not in fields
        if receipt["page"] == denied["page"]:
            assert claim == {**left, "verdict": "declared"} and not fields.get("sources")
        else:
            assert claim["verdict"] == "verified" and claim["decoder"]
            assert fields["sources"] == [transcript_links.link_to(parent.sidecar_path)]


@pytest.mark.usefixtures("owner_scope")
def test_a_parent_citation_cannot_reveal_which_encoding_matched(vault, source_schema, tmp_path, monkeypatch):
    from evermatter import preserve, source_imports, transcript_links
    from evermatter import vault as pages

    parent = preserve.preserve(
        vault, scope="Test", category="photo", filename="sample.png", content_stream=io.BytesIO(_flat_png(80, 40)),
        text="Two panels.",
    )
    data, claim = _panel(vault, parent.path, 0)
    for payload in (data, _noise_png(40, 40)):
        result = _save_panel(vault, source_schema, tmp_path, monkeypatch, payload, claim)
        fields = pages.parse_frontmatter((vault / result["page"]).read_text())[0]
        assert fields["sources"] == [transcript_links.link_to(parent.sidecar_path)]
    records = [json.loads(p.read_bytes()) for p in source_imports.receipt_root(vault).glob("*.json")]
    assert {r["derivative"]["verdict"] for r in records} == {"verified", "declared"}


@pytest.mark.usefixtures("owner_scope")
@pytest.mark.parametrize("reason", ["changed", "missing", "timeout"])
def test_unavailable_parent_keeps_the_file_without_confirming_a_claim(
    vault, source_schema, tmp_path, monkeypatch, reason,
):
    from evermatter import artifact_recovery, preserve, source_imports
    from evermatter import vault as pages

    parent = preserve.preserve(
        vault, scope="Test", category="photo", filename="sample.png", content_stream=io.BytesIO(_flat_png(80, 40)),
        text="Two panels.",
    )
    data, claim = _panel(vault, parent.path, 0)
    if reason == "changed":
        (vault / parent.path).write_bytes(_noise_png(80, 40))
    elif reason == "missing":
        (vault / parent.path).unlink()
    else:
        # Only the optional parent read times out. The new file still has its whole save budget.
        stage = artifact_recovery.stage

        def delayed(root, path, *args, **kwargs):
            if path == parent.path:
                raise TimeoutError
            return stage(root, path, *args, **kwargs)

        monkeypatch.setattr(artifact_recovery, "stage", delayed)
    result = _save_panel(vault, source_schema, tmp_path, monkeypatch, data, claim)
    [receipt] = source_imports.receipt_root(vault).glob("*.json")
    assert json.loads(receipt.read_bytes())["derivative"] == {**claim, "verdict": "declared"}
    assert not pages.parse_frontmatter((vault / result["page"]).read_text())[0].get("sources")


@pytest.mark.usefixtures("owner_scope")
@pytest.mark.parametrize(("rebind", "interrupt"), [(False, False), (True, False), (False, True)],
                         ids=["revoked", "rebound", "recovered"])
def test_parent_changes_during_publication(vault, source_schema, tmp_path, monkeypatch, rebind, interrupt):
    from evermatter import preserve, source_imports
    from evermatter import vault as pages
    from evermatter.governance import egress

    class Interrupted(BaseException):
        pass

    original = _flat_png(80, 40)
    expected_parent = _noise_png(80, 40) if rebind else original
    parent = preserve.preserve(
        vault, scope="Test", category="photo", filename="panels.png", content_stream=io.BytesIO(original),
        text="Two panels.",
    )
    data, claim = _panel(vault, parent.path, 0)
    changed = False
    allowed = egress.release_allows_download
    after = pages._after_batch_destination_published

    def release(root, path, **kwargs):
        return (rebind or not changed or path != parent.path) and allowed(root, path, **kwargs)

    def change_after_receipt(path):
        nonlocal changed
        after(path)
        if not changed and path.parent == source_imports.receipt_root(vault):
            assert json.loads(path.read_bytes())["derivative"]["verdict"] == "verified"
            changed = True
            if rebind:
                (vault / parent.path).write_bytes(expected_parent)
            if interrupt:
                raise Interrupted

    monkeypatch.setattr(egress, "release_allows_download", release)
    monkeypatch.setattr(pages, "_after_batch_destination_published", change_after_receipt)
    if interrupt:
        with pytest.raises(Interrupted):
            _save_panel(vault, source_schema, tmp_path, monkeypatch, data, claim)

    saved = _save_panel(vault, source_schema, tmp_path, monkeypatch, data, claim)
    assert changed
    [receipt_path] = source_imports.receipt_root(vault).glob("*.json")
    receipt = json.loads(receipt_path.read_bytes())
    assert receipt["page"] == saved["page"]
    assert receipt["derivative"] == {**claim, "verdict": "declared"}
    assert not pages.parse_frontmatter((vault / saved["page"]).read_text())[0].get("sources")
    assert (vault / parent.path).read_bytes() == expected_parent


def test_agent_sees_a_preserved_photo_upright_and_downscaled(served, vault):
    """The incident: an agent found the photo's record but could not look at the photo."""
    from PIL import Image

    mcp, client = served
    # Stored landscape, shot in portrait: EXIF orientation 6 turns it a quarter turn.
    original = _photo(3000, 2000, orientation=6, taken="2021:06:15 09:30:00")
    path = _upload(client, "IMG_0001.jpg", original, "image/jpeg")

    result = _call(mcp, {"kind": "image", "path": path})

    meta = result.structured_content
    assert meta["outcome"].startswith("Showing 1 image below")
    [shown] = meta["images"]
    assert shown["path"] == path
    assert shown["file_name"] == "IMG_0001.jpg"
    assert shown["taken_at"] == "2021-06-15T09:30:00"
    assert shown["original_pixels"] == [2000, 3000]
    assert max(shown["shown_pixels"]) == 1568
    [text, image_block] = result.content
    assert json.loads(text.text) == meta
    assert image_block.type == "image" and image_block.mime_type == "image/jpeg"
    seen = Image.open(io.BytesIO(base64.b64decode(image_block.data)))
    assert seen.size == tuple(shown["shown_pixels"])
    assert seen.size[0] < seen.size[1], "a portrait photo must reach the model upright"
    # The stored original is untouched.
    assert hashlib.sha256((vault / path).read_bytes()).hexdigest() == hashlib.sha256(original).hexdigest()


def test_agent_compares_photos_in_one_call(served):
    mcp, client = served
    before = _upload(client, "before.jpg", _photo(800, 600), "image/jpeg")
    after = _upload(client, "after.jpg", _photo(640, 480), "image/jpeg")

    result = _call(mcp, {"kind": "image", "paths": [before, after], "max_side": 256})

    images = result.structured_content["images"]
    assert [item["file_name"] for item in images] == ["before.jpg", "after.jpg"]
    assert [item["shown_pixels"] for item in images] == [[256, 192], [256, 192]]
    # The JPEG decodes at a reduced scale; the reported original is still the stored size.
    assert [item["original_pixels"] for item in images] == [[800, 600], [640, 480]]
    assert [block.type for block in result.content] == ["text", "image", "image"]


SAMPLES = Path(__file__).parent / "fixtures" / "media-samples"


def test_agent_sees_a_camera_raw_photo_upright_at_its_sensor_size(served, vault):
    """Defect: a preserved DNG answers IMAGE_FORMAT_UNSUPPORTED, so the agent cannot look at it."""
    from PIL import Image

    mcp, client = served
    # A phone raw shot in portrait: the sensor rows are stored turned, with orientation 6.
    original = (SAMPLES / "ocr-eng.dng").read_bytes()
    path = _upload(client, "PXL_0001.dng", original, "image/x-adobe-dng")

    result = _call(mcp, {"kind": "image", "path": path})

    [shown] = result.structured_content["images"]
    assert shown["original_pixels"] == [1068, 280]
    assert shown["shown_pixels"] == [1068, 280]
    seen = Image.open(io.BytesIO(base64.b64decode(result.content[1].data)))
    assert seen.size == (1068, 280), "the raw must reach the model upright"
    assert hashlib.sha256((vault / path).read_bytes()).hexdigest() == hashlib.sha256(original).hexdigest()


def _dng(width: int, height: int, tags: dict | None = None, *, pixels: bytes = b"") -> bytes:
    """A DNG directory declaring a 16-bit sensor image of `width` x `height`, then `pixels`."""
    from PIL.TiffImagePlugin import ImageFileDirectory_v2

    # TIFF field types for the tags Pillow does not know: SHORT, BYTE and RATIONAL.
    types = {33421: 3, 33422: 1, 50706: 1, 50718: 5, 50829: 3}
    directory = ImageFileDirectory_v2()
    fields = {
        254: 0, 256: width, 257: height, 258: 16, 259: 1, 262: 32803, 277: 1, 278: height,
        273: 4096, 279: max(len(pixels), 2), 33421: (2, 2), 33422: b"\x00\x01\x01\x02",
        50706: b"\x01\x04\x00\x00", 50717: 4095, **(tags or {}),
    }
    for tag, value in fields.items():
        if value is None:  # the caller removes a default field
            continue
        if tag in types:
            directory.tagtype[tag] = types[tag]
        directory[tag] = value
    out = io.BytesIO()
    out.write(b"II*\x00\x08\x00\x00\x00")
    directory.save(out)
    return out.getvalue().ljust(4096, b"\x00") + pixels


@pytest.mark.parametrize(
    "declared",
    [
        pytest.param(_dng(60000, 60000), id="declared-huge"),
        # DefaultScale stretches a 4 MP sensor image tenfold on output.
        pytest.param(_dng(4000, 1000, {50718: (Fraction(10), Fraction(1))}), id="stretched"),
        # ActiveArea shows 32 x 32 pixels of an 8000 x 8000 sensor buffer that is still unpacked.
        pytest.param(_dng(8000, 8000, {50829: (0, 0, 32, 32)}), id="small-active-area"),
    ],
)
def test_a_camera_raw_that_would_decode_too_large_is_refused_before_it_is_demosaiced(served, monkeypatch, declared):
    """Defect: a small hostile DNG demosaics gigabytes in the serving process before any size check."""
    from evermatter import image_view

    mcp, client = served
    monkeypatch.setattr(image_view, "MAX_DECODE_PIXELS", 10_000_000)
    path = _upload(client, "PXL_0002.dng", declared, "image/x-adobe-dng")

    refused = json.dumps(_call(mcp, {"kind": "image", "path": path}).structured_content)

    assert "IMAGE_TOO_LARGE" in refused


def test_bytes_that_are_not_a_dng_never_reach_the_raw_decoder(served):
    """Defect: LibRaw decodes any file of a known sensor-dump length, so noise named .dng is shown and indexed."""
    mcp, client = served
    path = _upload(client, "PXL_0004.dng", bytes(range(256)) * 3072, "image/x-adobe-dng")

    refused = json.dumps(_call(mcp, {"kind": "image", "path": path}).structured_content)

    assert "IMAGE_UNDECODABLE" in refused


def test_a_jpeg_saved_under_a_raw_extension_is_shown(served):
    """Defect: phone exports name their JPEG rendering .dng, and every such photo failed as 'not a DNG'."""
    from PIL import Image

    mcp, client = served
    rendered = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 40, 40)).save(rendered, "JPEG")
    path = _upload(client, "PXL_0006.dng", rendered.getvalue(), "image/x-adobe-dng")

    result = _call(mcp, {"kind": "image", "path": path})

    [shown] = result.structured_content["images"]
    assert shown["original_pixels"] == [40, 30]


def test_a_monochrome_camera_raw_is_shown_in_greyscale(served):
    """Defect: a one-channel raw crashes the decoder instead of reaching the model."""
    mcp, client = served
    # LinearRaw, one sample per pixel. LibRaw reads past the declared strip, so the file is padded.
    mono = _dng(64, 64, {262: 34892, 33421: None, 33422: None}, pixels=b"\x00\x08" * 64 * 64 + bytes(65536))
    path = _upload(client, "PXL_0005.dng", mono, "image/x-adobe-dng")

    result = _call(mcp, {"kind": "image", "path": path})

    [shown] = result.structured_content["images"]
    assert shown["original_pixels"] == [64, 64]


def test_a_camera_raw_with_a_malformed_date_is_shown_without_one(served):
    """Defect: a bad EXIF date in a raw throws away a decode that succeeded, where a JPEG loses only the date."""
    mcp, client = served
    dated = _dng(64, 64, {262: 34892, 33421: None, 33422: None, 306: "99999999:1:1 0:0:0"},
                 pixels=b"\x00\x08" * 64 * 64 + bytes(65536))
    path = _upload(client, "PXL_0006.dng", dated, "image/x-adobe-dng")

    [shown] = _call(mcp, {"kind": "image", "path": path}).structured_content["images"]

    assert shown["taken_at"] is None


def test_a_raw_the_decoder_runs_out_of_memory_on_names_the_download(served, monkeypatch):
    """Defect: decoder memory exhaustion surfaces as an unhandled error that names nothing to change."""
    from evermatter import image_codecs

    mcp, client = served
    path = _upload(client, "PXL_0007.dng", (SAMPLES / "ocr-eng.dng").read_bytes(), "image/x-adobe-dng")

    def exhausted(*_args, **_kwargs):
        raise MemoryError("camera raw decoding ran out of memory")

    monkeypatch.setattr(image_codecs, "_open_raw", exhausted)

    refused = json.dumps(_call(mcp, {"kind": "image", "path": path}).structured_content)

    assert "IMAGE_TOO_LARGE" in refused
    assert "download_files(pages=" in refused


def test_a_damaged_camera_raw_is_named_undecodable(served):
    mcp, client = served
    path = _upload(client, "PXL_0003.dng", b"II*\x00" + b"\x00" * 64, "image/x-adobe-dng")

    refused = json.dumps(_call(mcp, {"kind": "image", "path": path}).structured_content)

    assert "IMAGE_UNDECODABLE" in refused


def test_a_format_without_a_decoder_names_the_download_instead(served):
    mcp, client = served
    path = _upload(client, "cover.psd", b"8BPS" + b"\x00" * 64, "image/vnd.adobe.photoshop")

    refused = json.dumps(_call(mcp, {"kind": "image", "path": path}).structured_content)

    assert "IMAGE_FORMAT_UNSUPPORTED" in refused
    assert "download_files(pages=" in refused


def test_download_link_is_short_and_serves_the_exact_original(served, vault):
    """The incident: a 2,116-character link was copied wrong and the download failed."""
    from evermatter.governance.principal import owner_principal, request_scope

    mcp, client = served
    original = _photo(1200, 900)
    path = _upload(client, "progress.jpg", original, "image/jpeg")
    with request_scope(owner_principal(surface="mcp")):
        handoff = commands.op_transfer_artifact(vault, operation="download", artifact=path)

    assert handoff["preferred_delivery"] == "https"
    url = handoff["deliveries"]["https"]["url"]
    grant = parse_qs(urlsplit(url).query)["grant"][0]
    assert len(grant) == 22, url
    downloaded = client.get(url)
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == original

    stale = client.get(url.replace(grant, ("A" if grant[0] != "A" else "B") + grant[1:]))
    assert stale.status_code == 404
    assert stale.json()["code"] == "DOWNLOAD_LINK_EXPIRED"


@pytest.mark.parametrize("name", ["IMG_0004.heic", "IMG_0004.jpg"])
def test_a_photo_that_waits_for_a_newer_library_says_so_and_downloads_exactly(served, vault, libheif, name):
    """Defect: the view calls a saved iPhone photo damaged, or asks for an extra that would not help."""
    from evermatter.governance.principal import owner_principal, request_scope

    mcp, client = served
    original = (SAMPLES / "ocr-eng.heic").read_bytes()
    libheif("1.23.6")
    path = _upload(client, name, original, "image/heic")
    assert (vault / path).read_bytes() == original

    refused = json.dumps(_call(mcp, {"kind": "image", "path": path}).structured_content)
    assert "IMAGE_TYPE_NOT_SHOWN_YET" in refused
    said, diagnostics = refused.split("Diagnostics:", 1)
    assert "he photo is saved, but this version of Evermatter cannot show photos of this type yet." in said
    assert "libheif" not in said and "install" not in said
    assert "needs libheif 1.23.7 or newer" in diagnostics
    with request_scope(owner_principal(surface="mcp")):
        handoff = commands.op_transfer_artifact(vault, operation="download", artifact=path)
    assert client.get(handoff["deliveries"]["https"]["url"]).content == original

    libheif("1.23.7")
    [shown] = _call(mcp, {"kind": "image", "path": path}).structured_content["images"]
    assert shown["path"] == path


def test_a_full_signed_grant_still_downloads_from_a_process_without_short_links(served, vault, monkeypatch):
    """Links minted before this change, or by a stdio process, carry the whole grant."""
    from evermatter.governance.principal import owner_principal, request_scope

    _mcp, client = served
    original = _photo(400, 300)
    path = _upload(client, "IMG_0003.jpg", original, "image/jpeg")
    monkeypatch.setattr(download_links, "_serving", False)
    with request_scope(owner_principal(surface="mcp")):
        handoff = commands.op_transfer_artifact(vault, operation="download", artifact=path)

    url = handoff["deliveries"]["https"]["url"]
    assert len(parse_qs(urlsplit(url).query)["grant"][0]) > 500
    downloaded = client.get(url)
    assert downloaded.status_code == 200, downloaded.text
    assert downloaded.content == original


def test_parallel_views_past_the_slots_answer_busy_not_missing(served, vault, monkeypatch):
    """An agent that opens several pictures at once must learn to retry or batch, not that they are gone."""
    import threading

    from evermatter import artifact_recovery
    from evermatter.governance.principal import owner_principal, request_scope

    _mcp, client = served
    path = _upload(client, "IMG_0005.jpg", _photo(400, 300), "image/jpeg")
    monkeypatch.setattr(artifact_recovery, "_SLOTS", threading.BoundedSemaphore(1))
    artifact_recovery._SLOTS.acquire()  # another view holds the only slot

    with request_scope(owner_principal()), pytest.raises(ValueError, match="ORIGINAL_BUSY.*paths"):
        commands.op_read_media(vault, media="image", path=path)


def test_a_caller_below_full_disclosure_cannot_see_the_image(served, vault):
    """The image read must refuse wherever the original download refuses."""
    from test_governance_egress import _external, _reset_governance_caches, write_rule, write_scope

    from evermatter.governance.principal import request_scope

    _mcp, client = served
    path = _upload(client, "IMG_0004.jpg", _photo(400, 300), "image/jpeg")
    write_scope(vault, paths=path.removeprefix("Knowledge Base/"))
    write_rule(vault, ceiling=5)
    _reset_governance_caches()

    with request_scope(_external()), pytest.raises(ValueError, match="ORIGINAL_UNAVAILABLE"):
        commands.op_read_media(vault, media="image", path=path)

    write_rule(vault, ceiling=6)
    _reset_governance_caches()
    with request_scope(_external()):
        shown = commands.op_read_media(vault, media="image", path=path)
    assert shown.structured_content["images"][0]["file_name"] == "IMG_0004.jpg"


def test_content_that_is_not_an_image_format_never_reaches_another_decoder(served):
    """A .jpg holding PostScript must not start Ghostscript in the serving process."""
    mcp, client = served
    postscript = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 100 100\nshowpage\n"
    path = _upload(client, "IMG_0005.jpg", postscript, "image/jpeg")

    refused = json.dumps(_call(mcp, {"kind": "image", "path": path}).structured_content)

    assert "IMAGE_UNDECODABLE" in refused


def test_an_image_too_large_to_decode_names_the_download(served, monkeypatch):
    """A small file can declare a huge canvas; it is refused before any pixel is decoded."""
    from PIL import Image, ImageFile

    mcp, client = served
    out = io.BytesIO()
    Image.new("L", (9000, 6000)).save(out, format="PNG")
    path = _upload(client, "IMG_0006.png", out.getvalue(), "image/png")
    decoded = []
    load = ImageFile.ImageFile.load
    monkeypatch.setattr(ImageFile.ImageFile, "load", lambda image: decoded.append(image.size) or load(image))

    refused = json.dumps(_call(mcp, {"kind": "image", "path": path}).structured_content)

    assert "IMAGE_TOO_LARGE" in refused
    assert (9000, 6000) not in decoded, "the canvas was decoded before the size check"
    assert "download_files(pages=" in refused
    # A PNG decodes at full size whatever is asked, so a smaller request would fail the same way.
    assert "smaller max_side" not in refused


def test_a_black_and_white_scan_keeps_its_thin_lines_when_downscaled(served):
    """Bilevel scans shrink by nearest neighbour unless converted first, dropping strokes."""
    from PIL import Image, ImageDraw

    mcp, client = served
    scan = Image.new("1", (3136, 400), 1)
    draw = ImageDraw.Draw(scan)
    for x in range(0, 3136, 2):
        draw.line([(x, 0), (x, 399)], fill=0)
    out = io.BytesIO()
    scan.save(out, format="PNG")
    path = _upload(client, "IMG_0007.png", out.getvalue(), "image/png")

    result = _call(mcp, {"kind": "image", "path": path})

    seen = Image.open(io.BytesIO(base64.b64decode(result.content[1].data))).convert("L")
    # Half the columns are black, so the shrunk image is mid grey, not blank white.
    assert 64 < sum(seen.getdata()) / (seen.size[0] * seen.size[1]) < 192


def _gradient(width: int, height: int, *, orientation: int | None = None) -> bytes:
    """A PNG whose every pixel's colour says where it is, so a cut or turn from the wrong place differs."""
    from PIL import Image

    image = Image.new("RGB", (width, height))
    image.putdata([(x * 2 % 256, y * 3 % 256, (x + y) % 256) for y in range(height) for x in range(width)])
    exif = Image.Exif()
    if orientation is not None:
        exif[0x0112] = orientation
    out = io.BytesIO()
    image.save(out, format="PNG", exif=exif)
    return out.getvalue()


def _upright(data: bytes):
    from PIL import Image, ImageOps

    return ImageOps.exif_transpose(Image.open(io.BytesIO(data)))


def test_an_original_scale_view_is_the_exact_decoded_pixels(served):
    """A model reading fine detail must get the decoded pixels themselves, and be told what they are of."""
    from PIL import Image

    mcp, client = served
    original = _gradient(300, 200, orientation=6)
    path = _upload(client, "IMG_0010.png", original, "image/png")

    result = _call(mcp, {"kind": "image", "path": path, "max_side": "original"})

    [shown] = result.structured_content["images"]
    assert result.content[1].mime_type == "image/png"
    seen = Image.open(io.BytesIO(base64.b64decode(result.content[1].data)))
    assert seen.tobytes() == _upright(original).tobytes()
    assert shown["original_sha256"] == hashlib.sha256(original).hexdigest()
    assert shown["source_box"] == [0, 0, 200, 300] and shown["scale"] == 1.0 and shown["lossy"] is False
    assert shown["encoder"].startswith("Pillow") and shown["decoder"].startswith("Pillow")


def test_an_original_scale_view_larger_than_a_tile_is_refused_with_the_tile_calls(served):
    """An original-scale view is never shrunk: the agent learns which exact tiles cover it."""
    mcp, client = served
    path = _upload(client, "IMG_0016.jpg", _photo(3000, 2000, orientation=6), "image/jpeg")

    result = _call(mcp, {"kind": "image", "path": path, "max_side": "original"})

    error = result.structured_content["error"]
    assert error["code"] == "IMAGE_NEEDS_TILES" and "never shrunk" in error["message"]
    # The first listed call starts at the top-left tile, spelled however the serving surface writes a call.
    assert "'tile': [[0, 0]" in error["message"] or "tile=[[0, 0]" in error["message"]
    # Each listed call names its grid, and the refusal warns, as a tile reply does, that tiling it all takes calls.
    assert "tile_side" in error["message"] and "more than one call's" in error["message"]
    assert all(block.type == "text" for block in result.content)


def test_a_quarter_turn_shows_the_upright_image_turned_clockwise(served):
    """An agent turns a sideways scan to read it; a turn the wrong way reads as a mirror of the text."""
    from PIL import Image

    mcp, client = served
    original = _gradient(120, 80, orientation=8)
    path = _upload(client, "IMG_0017.png", original, "image/png")

    result = _call(mcp, {"kind": "image", "path": path, "max_side": "original", "rotate": 90})

    [shown] = result.structured_content["images"]
    seen = Image.open(io.BytesIO(base64.b64decode(result.content[1].data)))
    assert seen.tobytes() == _upright(original).transpose(Image.Transpose.ROTATE_270).tobytes()
    assert shown["rotation"] == 90 and shown["shown_pixels"] == [120, 80]


def _png16(width: int, height: int, *, channels: int) -> bytes:
    """A 16-bit PNG written by hand: Pillow cannot write 16-bit colour."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    colour = {1: 0, 3: 2}[channels]
    rows = b"".join(
        b"\x00" + b"".join(struct.pack(">H", (x * 257 + y * 3 + c) % 65536) for x in range(width) for c in range(channels))
        for y in range(height)
    )
    header = struct.pack(">IIBBBBB", width, height, 16, colour, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def _tiff_big_endian(scan, held: io.BytesIO) -> None:
    """A one-strip TIFF in Motorola order, as many scanners write 16-bit grey."""
    import struct

    width, height = scan.size
    little = scan.tobytes()
    pixels = bytearray(len(little))
    pixels[0::2], pixels[1::2] = little[1::2], little[0::2]
    tags = ((256, width), (257, height), (258, 16), (259, 1), (262, 1), (273, 8), (277, 1), (278, height), (279, len(pixels)))
    held.write(struct.pack(">2sHI", b"MM", 42, 8 + len(pixels)) + pixels + struct.pack(">H", len(tags)))
    for tag, value in tags:
        held.write(struct.pack(">HHII", tag, 4, 1, value))
    held.write(struct.pack(">I", 0))


def test_a_view_that_drops_bit_depth_says_it_is_lossy(served):
    """A 16-bit colour scan decodes to 8 bits; a view that called itself exact would mislead a measurement."""
    from PIL import Image

    mcp, client = served
    colour = _upload(client, "SCAN_0001.png", _png16(40, 30, channels=3), "image/png")
    grey = _upload(client, "SCAN_0002.png", _png16(40, 30, channels=1), "image/png")

    [reduced] = _call(mcp, {"kind": "image", "path": colour, "max_side": "original"}).structured_content["images"]
    kept = _call(mcp, {"kind": "image", "path": grey, "max_side": "original"})

    assert reduced["lossy"] is True and "16-bit samples decoded to 8 bits" in reduced["lossy_reason"]
    assert kept.structured_content["images"][0]["lossy"] is False
    seen = Image.open(io.BytesIO(base64.b64decode(kept.content[1].data)))
    assert seen.mode == "I;16" and seen.tobytes() == Image.open(io.BytesIO(_png16(40, 30, channels=1))).tobytes()


@pytest.mark.parametrize(("suffix", "stored"), [(".png", "I;16"), (".tif", "I;16B")])
def test_a_large_16_bit_grey_scan_shows_scaled_down_with_its_greys(suffix, stored):
    """Catches a scan that Pillow refuses to shrink, and one whose greys the shrink spoils."""
    from PIL import Image

    from evermatter import image_view

    scan = Image.linear_gradient("L").resize((2000, 1600)).convert("I").point(lambda value: value * 256).convert("I;16")
    held = io.BytesIO()
    if suffix == ".png":
        scan.save(held, "PNG")
    else:
        _tiff_big_endian(scan, held)
    assert Image.open(held).mode == stored

    shown = Image.open(io.BytesIO(image_view.render_preview(held, suffix, max_side=400, inline_bytes=200_000)))

    assert shown.size == (400, 320)
    greys = [shown.convert("L").getpixel((200, y)) for y in (32, 160, 288)]
    assert all(abs(grey - expected) <= 3 for grey, expected in zip(greys, (26, 128, 230), strict=True)), greys


def test_an_unknown_client_takes_the_default_rows_limits(served):
    """A client no row names must get tiles that no documented provider resamples."""
    from evermatter import image_client_limits

    mcp, client = served
    path = _upload(client, "IMG_0018.jpg", _photo(900, 600), "image/jpeg")

    [shown] = _call(mcp, {"kind": "image", "path": path}).structured_content["images"]

    default = image_client_limits.for_client("an-unlisted-client")
    assert default.name == image_client_limits.DEFAULT_CLASS
    assert shown["tile_grid"]["side"] == default.tile_side == min(row.tile_side for row in image_client_limits.rows())


def test_the_default_size_comes_from_the_setting(served, monkeypatch):
    """The size a call gets by default is the deployment's setting, so a better model needs no release."""
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_MAX_SIDE", "640")
    mcp, client = served
    path = _upload(client, "IMG_0011.jpg", _photo(3000, 2000), "image/jpeg")

    [shown] = _call(mcp, {"kind": "image", "path": path}).structured_content["images"]

    assert max(shown["shown_pixels"]) == 640


def test_a_region_shows_its_detail_at_full_resolution(served):
    """A crop must come from the full-resolution decode, not from an already shrunk image."""
    from PIL import Image

    mcp, client = served
    # The left half is dark: the top-left quarter of this photo is all dark.
    path = _upload(client, "IMG_0012.jpg", _photo(4000, 3000), "image/jpeg")

    result = _call(mcp, {"kind": "image", "path": path, "region": [0, 0, 0.25, 0.25], "max_side": 1000})

    [shown] = result.structured_content["images"]
    # The region is 1000 x 750 stored pixels, so a 1000 px view keeps every one of them.
    assert shown["shown_pixels"] == [1000, 750]
    seen = Image.open(io.BytesIO(base64.b64decode(result.content[1].data))).convert("L")
    assert sum(seen.getdata()) / (seen.size[0] * seen.size[1]) < 40


def test_a_region_outside_the_image_is_refused_with_what_to_change(served):
    mcp, client = served
    path = _upload(client, "IMG_0013.jpg", _photo(800, 600), "image/jpeg")

    refused = json.dumps(_call(mcp, {"kind": "image", "path": path, "region": [0.5, 0, 0.6, 1]}).structured_content)

    assert "IMAGE_REGION_INVALID" in refused
    assert "x + width" in refused


def _noise(width: int, height: int) -> bytes:
    """A photo JPEG compresses badly, like a real one, so its size can pass an inline limit."""
    import random

    from PIL import Image

    rng = random.Random(3)
    image = Image.frombytes("RGB", (width, height), bytes(rng.getrandbits(8) for _ in range(width * height * 3)))
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=95)
    return out.getvalue()


def test_a_view_over_the_clients_image_limit_is_shrunk_and_links_the_original(served, monkeypatch):
    """A client that rejects a large inline image still gets a view, and the original's link for its own crop.

    The client's limit applies to the base64 an image block carries, a third larger than the JPEG: a
    view whose JPEG fits but whose base64 does not must still be shrunk.
    """
    mcp, client = served
    path = _upload(client, "IMG_0014.jpg", _noise(600, 400), "image/jpeg")
    full = _call(mcp, {"kind": "image", "path": path, "max_side": 600})
    sent = len(full.content[1].data)
    limit = sent - 1000
    assert limit > len(base64.b64decode(full.content[1].data)), "the JPEG alone must fit the limit"
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_INLINE_MAX_BYTES", str(limit))

    result = _call(mcp, {"kind": "image", "path": path, "max_side": 600})

    [shown] = result.structured_content["images"]
    assert shown["shrunk_to_fit"] is True and max(shown["shown_pixels"]) < 600
    assert len(result.content[1].data) <= limit
    assert shown["original_link"].startswith("https://archive.example/download?grant=")
    assert 0 < shown["original_link_valid_for_seconds"] <= 900


def test_a_view_longer_than_the_clients_pixel_limit_is_shrunk_and_links_the_original(served, monkeypatch):
    """A client rejects an image past its pixel limit however few bytes it has."""
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_INLINE_MAX_SIDE", "300")
    mcp, client = served
    path = _upload(client, "IMG_0015.jpg", _photo(800, 600), "image/jpeg")

    [shown] = _call(mcp, {"kind": "image", "path": path, "max_side": 800}).structured_content["images"]

    assert shown["shown_pixels"] == [300, 225] and shown["shrunk_to_fit"] is True
    assert shown["original_link"].startswith("https://archive.example/download?grant=")


def test_a_call_that_runs_out_of_request_time_returns_what_it_showed(served, monkeypatch):
    """Past the request's time, a call keeps the images it has and names the rest, never fails whole."""
    from evermatter import request_budget

    mcp, client = served
    paths = [_upload(client, f"IMG_003{n}.jpg", _photo(400, 300), "image/jpeg") for n in range(3)]
    monkeypatch.setattr(request_budget, "can_afford", lambda reserve: False)

    meta = _call(mcp, {"kind": "image", "paths": paths}).structured_content

    assert [item["path"] for item in meta["images"]] == paths[:1]
    assert meta["not_shown"] == paths[1:]
    assert "2 more ran out of request time" in meta["outcome"]


def test_images_past_the_calls_byte_limit_are_listed_not_dropped(served, monkeypatch):
    """No count cap: a call shows what fits and names the rest, so nothing goes missing unseen."""
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_MAX_CALL_BYTES", "1")
    mcp, client = served
    paths = [_upload(client, f"IMG_002{n}.jpg", _photo(400, 300), "image/jpeg") for n in range(3)]

    meta = _call(mcp, {"kind": "image", "paths": paths}).structured_content

    assert [item["path"] for item in meta["images"]] == paths[:1]
    assert meta["not_shown"] == paths[1:]
    assert "2 more did not fit" in meta["outcome"]


def test_an_agent_follows_a_picture_search_hit_to_the_picture(served):
    """The 2026-11-29 incident: an agent found the photos by search but never learned how to show one."""
    from evermatter.governance.principal import owner_principal, request_scope

    mcp, client = served
    path = _upload(client, "harbour-sunset.jpg", _photo(800, 600), "image/jpeg")

    async def follow():
        found = await mcp.call_tool(
            "search_memory", {"query": "harbour sunset", "file_types": ["image"]}, run_middleware=True,
        )
        move = found.structured_content["result"]["next_action"]
        return move, await mcp.call_tool(move["tool"], move["args"], run_middleware=True)

    with request_scope(owner_principal(surface="mcp")):
        move, shown = asyncio.run(follow())

    assert move["state"] == "media_view"
    assert "download_files" in move["say"]
    assert shown.structured_content["images"][0]["path"] == path
    assert shown.content[-1].type == "image"


def test_a_cloud_cell_move_names_only_the_calls_it_serves(monkeypatch):
    """A Cloud cell withholds the image kind and, without the upload bridge, downloads.

    A move that named either would invite a call that fails.
    """
    from evermatter import capabilities, read_next_action
    from evermatter.public_surface import public_surface

    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "frames")  # the cell serves video frames, not image decoding
    served = commands.product_commands_for("mcp", cloud=True)
    cell = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product-cloud", tier2_enabled=True, tool_shape="public",
        product_commands=public_surface().listed_names(served), contributing_commands=served,
    )
    photo = {"path": "Photos/a.jpg.md", "media_type": "image", "media_file": "Photos/a.jpg"}
    clip = {"path": "Clips/b.mp4.md", "media_type": "video", "media_file": "Clips/b.mp4"}

    with capabilities.active_surface(cell):
        assert read_next_action.move({"hits": [photo]}, search=True) is None
        move = read_next_action.move({"hits": [photo, clip]}, search=True)

    assert move["args"] == {"operation": "media.video", "arguments": {"path": "Clips/b.mp4"}}
    assert "image" not in move["say"] and "download" not in move["say"]

    # A default cell runs no frame engine and serves no media view at all.
    monkeypatch.delenv("EVERMATTER_MEDIA_ENGINES")
    served = commands.product_commands_for("mcp", cloud=True)
    default_cell = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product-cloud", tier2_enabled=True, tool_shape="public",
        product_commands=public_surface().listed_names(served), contributing_commands=served,
    )
    with capabilities.active_surface(default_cell):
        assert read_next_action.move({"hits": [photo, clip]}, search=True) is None


def test_a_region_of_an_original_the_whole_view_refuses_shows_at_the_original_resolution(served, monkeypatch):
    """Defect: a region of a 50 MP original at the original size was refused on the whole image's pixel count."""
    from evermatter import image_view

    mcp, client = served
    # A 6 MP photo stands for the 50 MP original: past the whole-image ceiling, inside the region budget.
    monkeypatch.setattr(image_view, "MAX_DECODE_PIXELS", 5_000_000)
    path = _upload(client, "IMG_0030.jpg", _photo(3000, 2000), "image/jpeg")

    whole = _call(mcp, {"kind": "image", "path": path, "max_side": 3000})
    region = _call(mcp, {"kind": "image", "path": path, "region": [0.5, 0.5, 0.25, 0.25], "max_side": "original"})

    assert "IMAGE_TOO_LARGE" in json.dumps(whole.structured_content)
    [shown] = region.structured_content["images"]
    assert shown["original_pixels"] == [3000, 2000]
    assert shown["shown_pixels"] == [750, 500] and shown["source_box"] == [1500, 1000, 750, 500]


@pytest.mark.parametrize("orientation", range(1, 9))
def test_a_region_is_the_same_pixels_whichever_way_the_photo_is_stored(orientation):
    """Defect risk: cutting the region out before turning the photo must still pick the region the person sees."""
    from PIL import Image, ImageOps

    from evermatter import image_view

    # Every pixel's colour says where it is, so a region cut from the wrong place differs.
    source = Image.new("RGB", (60, 40))
    source.putdata([(x * 4, y * 6, (x + y) * 2) for y in range(40) for x in range(60)])
    exif = Image.Exif()
    exif[0x0112] = orientation
    stored = io.BytesIO()
    source.save(stored, format="PNG", exif=exif)
    region = image_view.Region(x=0.1, y=0.2, width=0.5, height=0.3)

    [part] = image_view._render(io.BytesIO(stored.getvalue()), ".png", _original_scale(region)).parts

    upright = ImageOps.exif_transpose(Image.open(io.BytesIO(stored.getvalue())))
    width, height = upright.size
    left, top = round(region.x * width), round(region.y * height)
    expected = upright.crop((
        left, top, round((region.x + region.width) * width), round((region.y + region.height) * height),
    ))
    assert Image.open(io.BytesIO(part.data)).tobytes() == expected.tobytes()


def _original_scale(region=None):
    from evermatter import image_view

    return image_view.ViewRequest(
        side=None, region=region, inline_bytes=10**9, inline_side=8000, call_bytes=10**9, tile_side=8000,
    )


def test_a_region_too_large_for_the_memory_budget_is_refused_with_the_smaller_read_that_works(monkeypatch):
    """Defect: a region near the decode ceiling ran the decode child out of memory and was told to download."""
    from PIL import Image

    from evermatter import image_view

    stored = io.BytesIO(_photo(600, 400))
    # A budget of 2 MB cannot hold the cut of the whole image, but it can hold a quarter of it.
    monkeypatch.setattr(image_view, "_BUDGET_BYTES", 2_000_000)
    whole = image_view.Region(x=0, y=0, width=1, height=1)
    quarter = image_view.Region(x=0, y=0, width=0.5, height=0.5)

    with pytest.raises(image_view._TooLarge) as refused:
        image_view._render(io.BytesIO(stored.getvalue()), ".jpg", _original_scale(whole))
    [shown] = image_view._render(io.BytesIO(stored.getvalue()), ".jpg", _original_scale(quarter)).parts

    assert refused.value.smaller_helps
    assert shown.pixels == (300, 200)
    assert Image.open(io.BytesIO(shown.data)).size == (300, 200)


@pytest.mark.parametrize("orientation", range(2, 9))
def test_a_tiff_that_the_decoder_turns_upright_is_not_turned_again_for_a_region(orientation):
    """Defect: Pillow turns a TIFF upright as it loads it, so a region cut that turned it again showed another area."""
    from PIL import Image, ImageOps

    from evermatter import image_view

    source = Image.new("RGB", (60, 40))
    source.putdata([(x * 4, y * 6, (x + y) * 2) for y in range(40) for x in range(60)])
    exif = Image.Exif()
    exif[0x0112] = orientation
    stored = io.BytesIO()
    source.save(stored, format="TIFF", exif=exif)
    region = image_view.Region(x=0.1, y=0.2, width=0.5, height=0.3)

    [part] = image_view._render(io.BytesIO(stored.getvalue()), ".tif", _original_scale(region)).parts

    upright = ImageOps.exif_transpose(Image.open(io.BytesIO(stored.getvalue())))
    width, height = upright.size
    left, top = round(region.x * width), round(region.y * height)
    expected = upright.crop((
        left, top, round((region.x + region.width) * width), round((region.y + region.height) * height),
    ))
    assert Image.open(io.BytesIO(part.data)).tobytes() == expected.tobytes()


def test_the_view_memory_budget_is_the_decode_childs():
    """The budget copies a constant that the Cloud cell sizes its pod from; a drift would let a view outgrow its child."""
    from evermatter import image_view, media_brakes

    assert image_view._BUDGET_MIB == media_brakes.IMAGES_VMDATA_MIB


def _noise_png(width: int, height: int, *, orientation: int | None = None) -> bytes:
    """Incompressible pixels: their PNG is as large as a tile can be, so the byte limits bind."""
    import random

    from PIL import Image

    image = Image.frombytes("RGB", (width, height), random.Random(7).randbytes(width * height * 3))
    exif = Image.Exif()
    if orientation is not None:
        exif[0x0112] = orientation
    out = io.BytesIO()
    image.save(out, format="PNG", exif=exif)
    return out.getvalue()


def _flat_png(width: int, height: int) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height), (90, 140, 200)).save(out, format="PNG")
    return out.getvalue()


@pytest.mark.parametrize("engines", ["images", ""])
def test_read_instructions_says_what_image_views_do_here_or_why_none_are_served(vault, monkeypatch, tmp_path, engines):
    """An agent that cannot find tiles or turns tells the person the feature does not exist; one on a cell that
    shows no images must learn why, not that `media.image` was never an operation."""
    from evermatter.governance.principal import owner_principal, request_scope

    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", "image-test")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_TOKEN", "x" * 40)
    monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", engines)
    mcp, _client = _serve(monkeypatch, tmp_path)

    with request_scope(owner_principal(surface="mcp")):
        answer = asyncio.run(mcp.call_tool("read_instructions", {"topic": "media.image"}, run_middleware=True))
    contract = answer.structured_content["contract"]

    if engines:
        assert contract["served"] is True
        assert contract["views"]["rotate"] == [90, 180, 270] and "tile" in contract["views"]
        # No client name on this call: the default row sizes its images, and its source is named.
        assert contract["client_class"]["name"] == "default"
        assert contract["client_class"]["source"]["url"].startswith("https://")
        assert "set_by_setting" not in contract["client_class"]
        # A value a setting replaced is not credited to the row's documentation.
        monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_MAX_CALL_BYTES", "600000")
        with request_scope(owner_principal(surface="mcp")):
            answer = asyncio.run(mcp.call_tool("read_instructions", {"topic": "media.image"}, run_middleware=True))
        overridden = answer.structured_content["contract"]["client_class"]
        assert overridden["call_bytes"] == 600000 and overridden["set_by_setting"] == ["call_bytes"]
        assert "call_bytes" not in overridden["source"]["covers"]
    else:
        assert contract == {"served": False, "reason": contract["reason"]}
        assert "image-view engine" in contract["reason"]
        # The other withheld media operations answer the same way, from the same table.
        for topic, engine in (("media.video", "video-frames engine"), ("media.preview", "previews engine")):
            with request_scope(owner_principal(surface="mcp")):
                other = asyncio.run(mcp.call_tool("read_instructions", {"topic": topic}, run_middleware=True))
            assert other.structured_content["contract"]["served"] is False
            assert engine in other.structured_content["contract"]["reason"]


@pytest.fixture(params=["personal", "cloud"])
def tiling(request, vault, monkeypatch, tmp_path):
    """The served MCP client on a personal install, or on a Cloud cell that decodes in the bounded child."""
    if request.param == "cloud":
        monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
        monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", "image-test")
        monkeypatch.setenv("EVERMATTER_CLOUD_CELL_TOKEN", "x" * 40)
        monkeypatch.setenv("EVERMATTER_MEDIA_ENGINES", "images")
    # Small limits stand in for a client's: a few noise tiles fill a call.
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_INLINE_MAX_BYTES", "200000")
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_MAX_CALL_BYTES", "600000")
    mcp, _client = _serve(monkeypatch, tmp_path)
    return request.param, mcp


@pytest.mark.parametrize("kind", ["noise", "flat"])
def test_every_tile_of_a_generated_image_reassembles_its_upright_decode(tiling, vault, kind):
    """The change's proof: tiles are the original's decoded pixels, bounded per image and per call, and a
    call that stops early names the rest. A tile that resampled, shifted or dropped a pixel fails here."""
    from PIL import Image

    from evermatter import preserve

    path_kind, mcp = tiling
    original = _noise_png(1000, 700, orientation=6) if kind == "noise" else _flat_png(1000, 700)
    path = preserve.preserve(
        vault, scope="Test", category="photo", filename=f"{kind}.png", content_stream=io.BytesIO(original),
        text="A generated image.",
    ).path
    upright = _upright(original)
    [first] = _call(mcp, {"kind": "image", "path": path}).structured_content["images"]
    grid = first["tile_grid"]
    wanted = [[col, row] for row in range(grid["rows"]) for col in range(grid["columns"])]
    canvas = Image.new(upright.mode, upright.size)
    replies = []
    while wanted:
        result = _call(mcp, {"kind": "image", "path": path, "tile": wanted, "tile_side": grid["side"]})
        meta = result.structured_content
        assert meta.get("images"), meta
        assert meta["tile_grid"] == grid
        replies.append(meta)
        for entry, block in zip(meta["images"], result.content[1:], strict=True):
            assert block.mime_type == "image/png" and entry["wire_bytes"] == len(block.data) <= 200000
            assert entry["lossy"] is False and entry["scale"] == 1.0
            assert entry["original_sha256"] == hashlib.sha256(original).hexdigest()
            left, top, _width, _height = entry["source_box"]
            canvas.paste(Image.open(io.BytesIO(base64.b64decode(block.data))), (left, top))
        assert sum(entry["wire_bytes"] for entry in meta["images"]) <= 600000 or len(meta["images"]) == 1
        wanted = [left_out["tile"] for left_out in meta.get("tiles_not_shown", [])]

    assert canvas.tobytes() == upright.tobytes(), path_kind
    # The grid's worst case is past one call whatever the pixels, so every reply names the whole-original link.
    assert replies[0]["original_link"].startswith("https://archive.example/download?grant=")
    assert "original_link" in replies[0]["whole_original"]
    if kind == "flat":
        assert len(replies) == 1, "flat tiles are measured, so one call holds them all"
    else:
        assert len(replies) > 1
        [stopped, *bounded] = replies[0]["tiles_not_shown"]
        assert "measured_wire_bytes" in stopped and all("bound_wire_bytes" in item for item in bounded)
        assert "did not fit in this call" in replies[0]["outcome"]
        assert "tile_side" in replies[0]["next_call"]


def test_a_tile_call_counts_in_the_grid_it_names(tiling, vault):
    """A tile pair names a box only within its grid: after a limit change the same pair must not show another box."""
    from evermatter import preserve

    _path_kind, mcp = tiling
    path = preserve.preserve(
        vault, scope="Test", category="photo", filename="grid.png", content_stream=io.BytesIO(_noise_png(1000, 700)),
        text="A generated image.",
    ).path
    [first] = _call(mcp, {"kind": "image", "path": path}).structured_content["images"]
    side = first["tile_grid"]["side"]

    # A smaller grid's tiles always fit one image, so its pairs keep their boxes.
    [smaller] = _call(mcp, {"kind": "image", "path": path, "tile": [[1, 0]], "tile_side": side // 2}).structured_content["images"]
    assert smaller["source_box"] == [side // 2, 0, side // 2, side // 2]

    # A larger grid's tile could outgrow one image now: refused with the grid to count in instead.
    error = _call(mcp, {"kind": "image", "path": path, "tile": [[0, 0]], "tile_side": side + 1}).structured_content["error"]
    assert error["code"] == "IMAGE_TILE_INVALID" and f"tile_side {side}" in error["message"]


@pytest.mark.parametrize("image_format", ["TIFF", "GIF"])
def test_a_view_of_one_page_of_a_file_of_several_says_it_is_not_the_whole_file(served, image_format):
    """A multi-page scan or an animation shows only its first image; calling that exact would hide the rest."""
    from PIL import Image

    mcp, client = served
    pages = [Image.new("RGB", (40, 30), colour) for colour in ((200, 30, 30), (30, 200, 30), (30, 30, 200))]
    out = io.BytesIO()
    pages[0].save(out, format=image_format, save_all=True, append_images=pages[1:])
    suffix, content_type = {"TIFF": (".tif", "image/tiff"), "GIF": (".gif", "image/gif")}[image_format]
    path = _upload(client, f"SCAN_0003{suffix}", out.getvalue(), content_type)

    [shown] = _call(mcp, {"kind": "image", "path": path, "max_side": "original"}).structured_content["images"]

    assert shown["lossy"] is True and "the file holds 3 images; only the first is shown" in shown["lossy_reason"]


def _as_client(mcp, client_name: str, calls: list[tuple[str, dict]]) -> list:
    """Each call's result over a connection whose MCP handshake names `client_name`, as that client's would."""
    from fastmcp import Client
    from mcp.types import Implementation

    async def run():
        async with Client(mcp, client_info=Implementation(name=client_name, version="1.0")) as client:
            return [await client.call_tool(name, arguments, raise_on_error=False) for name, arguments in calls]

    return asyncio.run(run())


def _read(operation: dict) -> tuple[str, dict]:
    return public_call("read_media", {"operation": operation})


def test_claude_code_takes_its_own_measured_row_not_the_claude_one(served, monkeypatch):
    """Claude Code drops a reply past its stdio line limit and re-encodes a large PNG as JPEG; the claude.ai
    row would size its tiles past both. Its row is measured, and only within the measured values is the
    client said to pass images unchanged."""
    mcp, _client = served
    topic = ("read_instructions", {"topic": "media.image"})

    [code, claude] = [_as_client(mcp, name, [topic])[0].structured_content["contract"]["client_class"]
                      for name in ("claude-code", "claude-ai")]

    assert code["name"] == "claude-code" and code["passes_unchanged"] is True
    assert "Claude Code" in code["source"]["measured"]
    assert claude["name"] == "claude" and claude["passes_unchanged"] is False
    assert code["call_bytes"] < claude["call_bytes"] and code["inline_bytes"] < claude["inline_bytes"]
    # A deployment that raises a limit above the measured one may not claim the measurement for it.
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_INLINE_MAX_BYTES", str(code["inline_bytes"] + 1))
    raised = _as_client(mcp, "claude-code", [topic])[0].structured_content["contract"]["client_class"]
    assert raised["passes_unchanged"] is False


def test_every_tile_call_for_claude_code_fits_its_measured_limits(served, vault):
    """The incident: a noise original's tile call for Claude Code passed its stdio line limit and dropped the
    connection, and its tiles arrived re-encoded as JPEG. Following the refusal's first listed call, then each
    next_call, every reply line stays under the line limit and every tile under the re-encoding threshold."""
    import ast

    from evermatter import preserve

    # Round bounds under the client's checked ceilings (the claude-code row's source.measured). The oracle is not
    # read from the row, so that a row raised past the check fails here.
    line_limit = 16_000_000  # a message line this long can drop the stdio connection
    reencoded_above = 500_000  # decoded bytes of one image above which the client may re-encode it
    mcp, _client = served
    path = preserve.preserve(
        vault, scope="Test", category="photo", filename="wall.png", content_stream=io.BytesIO(_noise_png(2600, 2000)),
        text="A generated image.",
    ).path

    [refused] = _as_client(mcp, "claude-code", [_read({"kind": "image", "path": path, "max_side": "original"})])
    message = refused.structured_content["error"]["message"]
    assert refused.structured_content["error"]["code"] == "IMAGE_NEEDS_TILES"
    # The first listed call, read from the refusal as an agent reads it.
    start = message.index("[[")
    wanted = ast.literal_eval(message[start:message.index("]]", start) + 2])
    side = int(message.split("larger than one tile of ")[1].split(" px")[0])
    seen, grid = [], None
    while wanted:
        [result] = _as_client(mcp, "claude-code", [_read(
            {"kind": "image", "path": path, "tile": wanted, "tile_side": side},
        )])
        meta = result.structured_content
        grid = meta["tile_grid"]
        assert json.loads(result.content[0].text)["store"] == meta["store"]
        line = json.dumps({
            "content": [block.model_dump(mode="json", by_alias=True, exclude_none=True) for block in result.content],
            "structuredContent": meta,
        }, ensure_ascii=False).encode()
        assert len(line) < line_limit
        for entry, block in zip(meta["images"], result.content[1:], strict=True):
            assert block.mime_type == "image/png" and len(base64.b64decode(block.data)) <= reencoded_above
            seen.append(entry["tile"])
        assert "is measured, over stdio, to pass an image within these limits to the model unchanged" in meta["note"]
        if not meta.get("tiles_not_shown"):
            if len(seen) < grid["columns"] * grid["rows"]:
                # The refusal's first listed call is done; the agent asks for the rest of the grid at once.
                wanted = [[col, row] for row in range(grid["rows"]) for col in range(grid["columns"])
                          if [col, row] not in seen]
                continue
            break
        wanted = [item["tile"] for item in meta["tiles_not_shown"]]

    assert sorted(map(tuple, seen)) == sorted((c, r) for r in range(grid["rows"]) for c in range(grid["columns"]))


def test_the_longest_matching_prefix_picks_the_row_whatever_the_file_order(monkeypatch):
    """`claude` is a prefix of `claude-code`: with the shorter row listed first, a first-match lookup would size
    Claude Code's images by the claude.ai row."""
    from evermatter import image_client_limits

    claude_first = tuple(sorted(image_client_limits.rows(), key=lambda row: row.name != "claude"))
    monkeypatch.setattr(image_client_limits, "rows", lambda: claude_first)

    assert claude_first[0].name == "claude"
    assert image_client_limits.for_client("claude-code").name == "claude-code"
    assert image_client_limits.for_client("Claude-Code-Desktop").name == "claude-code"
    assert image_client_limits.for_client("claude-ai").name == "claude"


def test_readings_in_a_call_s_entries_leave_tiles_out_so_the_whole_reply_stays_within_the_ceiling():
    """The incident class: a call full of tiles stayed under `call_bytes` by its images alone, but every tile entry
    carried the page's readings, sent twice (as text and as structured content), and the reply passed the client's
    ceiling and dropped its connection."""
    from types import SimpleNamespace

    from evermatter import commands, image_view, record_page

    call_bytes = 8_000_000
    tiles = [(column, 0) for column in range(5)]
    items = [
        SimpleNamespace(data=b"x" * 1_000_000, path="p.png", part=SimpleNamespace(tile=tile, box=(0, 0, 1, 1)))
        for tile in tiles
    ]
    # Quotes and backslashes weigh more in the text block, which holds the entry's JSON as an escaped string.
    entries = [{"tile": list(tile), "readings": ['"\\ü' * 150_000]} for tile in tiles]
    result = image_view.Shown(items, [], "time", (image_view.SkippedTile((9, 9), (0, 0, 1, 1), 5, False),))

    fitted, kept = commands._fit_reply_text(result, entries, call_bytes)  # noqa: SLF001 - the reply fit has no other door

    assert 1 <= len(kept) < len(tiles) and len(fitted.images) == len(kept)
    # The reply as the client receives it: the text block and the structured content, serialized together.
    sent = json.dumps({
        "content": [{"type": "text", "text": json.dumps({"images": kept}, ensure_ascii=False)}],
        "structuredContent": {"images": kept},
    }, ensure_ascii=False).encode()
    assert sum(image_view.wire_bytes(item.data) for item in fitted.images) + len(sent) < call_bytes
    # The left-out tiles come back in request order, before the one that was already left out.
    assert [skipped.tile for skipped in fitted.tiles_not_shown] == tiles[len(kept):] + [(9, 9)]
    assert fitted.not_shown_reason == "size_and_time"
    # Empty readings must not displace a tile when the images fit exactly in what the wrapper leaves.
    bare = [{"tile": list(tile), "readings": []} for tile in tiles[:3]]
    exact = sum(image_view.wire_bytes(item.data) for item in items[:3]) + record_page.wrapper_reserve()
    whole, same = commands._fit_reply_text(image_view.Shown(items[:3], []), bare, exact)  # noqa: SLF001
    assert len(whole.images) == 3 and same == bare

    # A third image fits before the two copies of the serving vault are counted.
    tight = sum(image_view.wire_bytes(item.data) for item in whole.images) + 32
    fitted, kept = commands._fit_reply_text(whole, bare, tight)
    assert len(fitted.images) == len(kept) == 2


@pytest.mark.parametrize("tile", [[0, 0], [1.5, 0], [[1.5, 0]]])
def test_a_malformed_tile_is_told_the_tile_form_not_a_bare_type_error(served, tile):
    """An agent that sent a flat pair or a fractional tile read only "Input should be a valid list" and gave up."""
    mcp, _client = served

    error = _call(mcp, {"kind": "image", "path": "Photos/any.png", "tile": tile}).structured_content["error"]

    assert "[column, row] pairs of whole numbers" in error["message"] and "tile_grid" in error["message"]


def test_a_refusal_mints_its_link_after_it_frees_the_decode_slot(tiling, vault, monkeypatch):
    """On a Cloud cell the link stages the original; made while the decode slot was held, it made every other image
    read on the cell wait behind that staging."""
    from evermatter import image_view, preserve

    _path_kind, mcp = tiling
    path = preserve.preserve(
        vault, scope="Test", category="photo", filename="slot.png", content_stream=io.BytesIO(_noise_png(1000, 700)),
        text="A generated image.",
    ).path
    held_while_linking: list[bool] = []
    real = image_view.original_link
    monkeypatch.setattr(
        image_view, "original_link",
        lambda *args, **kwargs: (held_while_linking.append(image_view._DECODE.locked()), real(*args, **kwargs))[1],  # noqa: SLF001 - the slot is the subject
    )

    refused = _call(mcp, {"kind": "image", "path": path, "max_side": "original"}).structured_content["error"]

    assert refused["code"] == "IMAGE_NEEDS_TILES"
    assert held_while_linking == [False]


def test_an_original_scale_refusal_past_one_call_offers_the_link_a_tile_reply_offers(tiling, vault):
    """The first refusal of a large original sent the agent to tiles or a download only; the tile reply for the
    same original carried the link for the person. Both now give it, and both say what is and is not measured."""
    from evermatter import preserve

    _path_kind, mcp = tiling
    path = preserve.preserve(
        vault, scope="Test", category="photo", filename="link.png", content_stream=io.BytesIO(_noise_png(1000, 700)),
        text="A generated image.",
    ).path

    refused = _call(mcp, {"kind": "image", "path": path, "max_side": "original"}).structured_content["error"]
    [first] = _call(mcp, {"kind": "image", "path": path}).structured_content["images"]
    reply = _call(mcp, {"kind": "image", "path": path, "tile": [[0, 0]], "tile_side": first["tile_grid"]["side"]})

    assert refused["code"] == "IMAGE_NEEDS_TILES"
    assert "https://archive.example/download?grant=" in refused["message"]
    assert "valid for" in refused["message"]
    assert reply.structured_content["original_link"].startswith("https://archive.example/download?grant=")
    assert 0 < reply.structured_content["original_link_valid_for_seconds"] <= 900
    # No row measures this client: the reply may not promise the model sees the PNG as sent.
    note = reply.structured_content["note"]
    assert "lossless PNG" in note and "may re-encode" in note and "download_files(pages=" in note


def _lossless_jpeg(width: int, height: int) -> bytes:
    """A gray gradient as a lossless JPEG (SOF3, predictor 1), which Pillow reads and cannot write."""

    def segment(marker: int, body: bytes) -> bytes:
        return bytes([0xFF, marker]) + (len(body) + 2).to_bytes(2, "big") + body

    def gray(x: int, y: int) -> int:
        return (x // 9 + y // 11) % 256

    bits = []
    for y in range(height):
        for x in range(width):
            before = gray(x - 1, y) if x else gray(0, y - 1) if y else 128
            step = gray(x, y) - before
            size = abs(step).bit_length()
            # Each size has a four-bit code; a negative step is stored as its one's complement.
            bits.append(f"{size:04b}" + (f"{step if step > 0 else step + (1 << size) - 1:0{size}b}" if size else ""))
    stream = "".join(bits)
    stream += "1" * (-len(stream) % 8)
    scan = int(stream, 2).to_bytes(len(stream) // 8, "big").replace(b"\xff", b"\xff\x00")
    frame = bytes([8]) + height.to_bytes(2, "big") + width.to_bytes(2, "big") + bytes([1, 1, 0x11, 0])
    codes = bytes([0, 0, 0, 0, 9] + [0] * 12 + list(range(9)))
    return (b"\xff\xd8" + segment(0xC3, frame) + segment(0xC4, codes) + segment(0xDA, bytes([1, 1, 0, 1, 0, 0]))
            + scan + b"\xff\xd9")


@pytest.mark.parametrize("kind", [".avif", ".bmp", ".gif", ".heic", ".jpg", ".png", ".tif", ".webp", "lossless.jpg"])
def test_every_picture_type_is_read_at_a_reduced_size(tmp_path, libheif, kind):
    """The two readers that ask for a smaller decode give the whole picture, or say that they cannot read it."""
    from PIL import Image

    from evermatter import capture_match, image_view

    path = tmp_path / f"picture{Path(kind).suffix or kind}"
    if kind == ".heic":
        path.write_bytes((Path(__file__).parent / "fixtures/media-samples/ocr-eng.heic").read_bytes())
    elif kind == "lossless.jpg":
        path.write_bytes(_lossless_jpeg(800, 600))
    else:
        Image.linear_gradient("L").resize((800, 600)).convert("RGB").save(path)
    whole = image_view.Region(0.0, 0.0, 1.0, 1.0)
    large = 50_000_000

    def view(region):
        request = image_view.ViewRequest(
            side=100, region=region, inline_bytes=large, inline_side=4000, call_bytes=large, tile_side=1000)
        done = image_view._render(io.BytesIO(path.read_bytes()), path.suffix, request)
        [part] = done.parts
        return done.original, part.pixels

    def match():
        gray = capture_match._upright_gray(capture_match.Location(path, path.suffix))
        gray.load()
        return gray.size

    outcomes = []
    for read in (lambda: view(None), lambda: view(whole), match):
        try:
            outcomes.append(read())
        except OSError:  # Pillow's own answer for a picture that it does not decode
            assert kind == "lossless.jpg"
    if kind not in {"lossless.jpg", ".heic"}:
        assert [outcome[0] for outcome in outcomes[:2]] == [(800, 600)] * 2
        assert [max(outcome[1]) for outcome in outcomes[:2]] == [100, 100]
        assert outcomes[2][0] * 3 == outcomes[2][1] * 4
    assert kind == "lossless.jpg" or len(outcomes) == 3

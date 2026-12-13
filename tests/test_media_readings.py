"""Readings: text that the server's OCR, a client or a person read in regions of an image.

The image, its Source page, the job runtime, the commits and search are real. Only Tesseract is a
script, which writes the text and the word boxes that real Tesseract writes for a small label.
"""

from __future__ import annotations

import hashlib
import io
import os
import sys
from pathlib import Path

import pytest

from evermatter import (
    commands,
    extract,
    media_jobs,
    media_processing,
    media_readings,
    media_worker,
    ocr_models,
    preserve,
    prior_extraction,
    state_migration,
    vault_portability,
)
from evermatter.cli_ops import OpError
from evermatter.find import find
from evermatter.ocr_facts import OcrFacts
from evermatter.vault import parse_frontmatter

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake Tesseract is a POSIX script")

# A 200 x 60 label: "harbour lanturn was repaired" on one line, a smudge read as "blorft" under it.
# Each row is the word, its confidence and its box (left, top, width, height) in the image's pixels.
_TESSERACT = '''
import pathlib, sys
args = sys.argv[1:]
if args == ["--version"]:
    print("tesseract 5.3.4-example")
    sys.exit(0)
if args == ["--list-langs"]:
    print("List of available languages (2):\\neng\\nosd")
    sys.exit(0)
if "--psm" in args and args[args.index("--psm") + 1] == "0":
    sys.exit(1)
base = pathlib.Path(args[1])
tab, newline = chr(9), chr(10)
base.with_suffix(".txt").write_text("harbour lanturn was repaired" + newline + "blorft" + newline)
header = "level page_num block_num par_num line_num word_num left top width height conf text".split()
words = (("harbour", "96.1", 10, 20, 50, 20), ("lanturn", "88.0", 70, 20, 50, 20), ("was", "90.0", 130, 20, 20, 20),
         ("repaired", "91.0", 155, 20, 40, 20), ("blorft", "11.5", 10, 45, 30, 10))
rows = [header] + [
    ["5", "1", "1", "1", "1", str(i + 1), str(left), str(top), str(width), str(height), conf, text]
    for i, (text, conf, left, top, width, height) in enumerate(words)
]
base.with_suffix(".tsv").write_text(newline.join(tab.join(row) for row in rows) + newline)
'''
#: The region of "lanturn" as fractions of the label, with a margin: left, top, width, height.
MISREAD = [0.33, 0.25, 0.3, 0.5]


@pytest.fixture(autouse=True)
def _runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "tesseract"
    script.write_text(f"#!{sys.executable}\n" + _TESSERACT)
    script.chmod(0o755)
    monkeypatch.setenv("EVERMATTER_TESSERACT_CMD", str(script))
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-state"))
    monkeypatch.delenv(ocr_models.WORD_FLOOR_ENV, raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    ocr_models.version.cache_clear()


def _label() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (200, 60), "white").save(out, format="PNG")
    return out.getvalue()


def _run_to_idle(vault: Path, worker: media_worker.MediaWorker) -> None:
    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1)
    worker._drain_parent_results()


def _read_label(vault: Path) -> tuple[str, Path, bytes]:
    """The label preserved and read by the job runtime; returns its path, its Source page and its bytes."""
    pytest.importorskip("PIL.Image")
    data = _label()
    stub = preserve.preserve_bytes(vault, scope="Harbour", category="image", filename="label.png", data=data)
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    media_processing.reconcile_media(vault, vault / stub.path, explicit=False)
    _run_to_idle(vault, worker)
    return stub.path, vault / stub.sidecar_path, data


def _attach(vault: Path, path: str, data: bytes, **fields) -> dict:
    call = {
        "binary_sha256": hashlib.sha256(data).hexdigest(), "binary_size": len(data),
        "engine": "example-vision-model", "reader": "client", **fields,
    }
    return commands.op_process_media(vault, path=path, operation="attach-readings", **call)


def _found(vault: Path, word: str) -> list[str]:
    return [hit.path for hit in find(vault, query=word, mode="keyword")]


def _block(page: Path) -> media_readings.Block:
    content = page.read_text(encoding="utf-8")
    block = media_readings.read(content, parse_frontmatter(content)[0])
    assert block is not None and block.damaged is None
    return block


def test_a_clients_reading_replaces_the_misread_word_in_search_and_a_revision_and_retraction_keep_history(
    vault: Path,
) -> None:
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    [server] = _block(page).batches
    assert (server.kind, server.engine, server.version) == ("server", "tesseract", "5.3.4-example")
    assert [(unit.text, unit.confidence) for unit in server.units][:2] == [("harbour", 0.96), ("lanturn", 0.88)]
    assert _found(vault, "lanturn") == [sidecar]

    read = _attach(vault, path, data, readings=[
        {"region": MISREAD, "text": "lantern", "confidence": 0.93, "alternatives": ["lanterns"]},
    ])

    assert read["outcome"] == "saved" and read["base_text_narrowed"] is True
    assert read["readings"] == [{"id": "c1", "text": "lantern", "base_words_replaced": 1}]
    assert _found(vault, "lanturn") == [] and _found(vault, "lantern") == [sidecar]
    assert _found(vault, "lanterns") == [], "an alternative is kept, not searched"
    assert _found(vault, "harbour") == [sidecar], "a word outside the region stays searchable"

    revised = _attach(vault, path, data, reader="person", engine="owner", readings=[
        {"region": MISREAD, "text": "beacon", "revises": "c1"},
    ])
    assert revised["readings"] == [{"id": "c2", "revises": "c1", "text": "beacon", "base_words_replaced": 1}]
    assert _found(vault, "beacon") == [sidecar] and _found(vault, "lantern") == []

    retracted = _attach(vault, path, data, reader="person", engine="owner", retract=["c2"])
    assert retracted["readings"] == [{"id": "c3", "revises": "c2", "retracted": True}]
    assert _found(vault, "beacon") == [] and _found(vault, "lanturn") == [sidecar], "the OCR's word is back"

    shown = commands.op_read_memory(vault, path=sidecar, include_raw=True)
    held = media_readings.read(shown["content"], shown["frontmatter"])
    assert held is not None and [unit.id for _batch, unit in held.units() if unit.id[0] == "c"] == ["c1", "c2", "c3"]
    attached = {unit.id: (batch.engine, batch.kind, unit.text, unit.alternatives) for batch, unit in held.units()}
    assert attached["c1"] == ("example-vision-model", "client", "lantern", ("lanterns",))
    assert attached["c2"] == ("owner", "person", "beacon", ())
    assert shown["frontmatter"][media_readings.COUNT_FIELD] == len(server.units) + 3


def test_readings_stay_current_after_a_reprocess_and_the_old_server_words_stay_with_the_old_text(
    vault: Path,
) -> None:
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])
    worker = media_worker.MediaWorker(vault, execution_mode="process")

    assert commands.op_process_media(vault, path=path, operation="reprocess")["requeued"] == 1
    _run_to_idle(vault, worker)

    now = page.read_text(encoding="utf-8")
    assert media_jobs.status(vault)["jobs"] == []
    (link,) = prior_extraction.links_of(now)
    prior = (vault / f"{link}.md").read_text(encoding="utf-8")
    [old_server] = media_readings.read(prior, parse_frontmatter(prior)[0]).batches
    assert old_server.kind == "server" and "lanturn" in [unit.text for unit in old_server.units]
    kinds = [batch.kind for batch in _block(page).batches]
    assert kinds == ["client", "server"], "the reading stays on the Source; the new pass has its own words"
    assert _found(vault, "lantern") == [sidecar]
    # The prior page is superseded history of the earlier pass, searched as it was before readings existed.
    assert _found(vault, "lanturn") == [link + ".md"], "the reading still narrows the new pass's text"


def test_an_exported_vault_restores_its_readings_and_searches_only_their_current_text(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from test_vault_portability import _context

    path, page, data = _read_label(vault)
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])
    _attach(vault, path, data, reader="person", engine="owner", readings=[
        {"region": MISREAD, "text": "beacon", "revises": "c1"},
    ])
    exported = vault_portability.export_quiesced_vault(vault, tmp_path / "exports", context=_context())
    target = tmp_path / "restored"

    vault_portability.prepare_restore(exported.archive_path, target, context=_context(lifecycle_state="restore-staging"))

    restored = target / page.relative_to(vault)
    assert restored.read_bytes() == page.read_bytes()
    sidecar = page.relative_to(vault).as_posix()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(target))
    assert _found(target, "beacon") == [sidecar]
    assert _found(target, "lantern") == [] and _found(target, "lanturn") == []


def test_a_reading_on_text_without_word_boxes_is_added_beside_it_and_the_reply_says_so(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A second reader's text, or one from before this release, has no word boxes.
    monkeypatch.setattr(extract, "extract_text", lambda *_a, **_k: extract.ExtractResult(
        text="harbour lanturn was repaired", media_type="image", engine="example-second-reader",
        ocr=OcrFacts(confidence=90.0, low_confidence_text="", text_available=True),
    ))
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()

    read = _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])

    assert read["base_text_narrowed"] is False and "no word boxes" in read["note"]
    assert read["readings"] == [{"id": "c1", "text": "lantern", "base_words_replaced": None}]
    assert _found(vault, "lantern") == [sidecar] and _found(vault, "lanturn") == [sidecar]


def test_a_repeat_writes_nothing_and_a_stale_or_foreign_target_is_refused_with_what_to_do(vault: Path) -> None:
    path, page, data = _read_label(vault)
    first = _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])
    written = page.read_bytes()

    again = _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])

    assert again["outcome"] == "unchanged" and again["readings"] == first["readings"]
    assert page.read_bytes() == written
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "beacon", "revises": "c1"}])
    with pytest.raises(OpError) as stale:
        _attach(vault, path, data, readings=[{"region": MISREAD, "text": "glintwick", "revises": "c1"}])
    assert stale.value.code == "READING_STALE" and "c2" in stale.value.message
    with pytest.raises(OpError) as server_word:
        _attach(vault, path, data, readings=[{"region": MISREAD, "text": "glintwick", "revises": "s2"}])
    assert server_word.value.code == "READING_NOT_REVISABLE"
    with pytest.raises(OpError) as other_bytes:
        _attach(vault, path, data + b"x", readings=[{"region": MISREAD, "text": "glintwick"}])
    assert other_bytes.value.code == "ATTACH_BINARY_MISMATCH"
    with pytest.raises(OpError) as outside:
        _attach(vault, path, data, readings=[{"region": [0.9, 0.0, 0.2, 0.5], "text": "glintwick"}])
    assert outside.value.code == "READING_REGION_INVALID"
    assert _found(vault, "glintwick") == []


def test_a_block_that_a_hand_edit_broke_leaves_search_and_refuses_an_attach_until_restored(vault: Path) -> None:
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])
    content = page.read_text(encoding="utf-8")
    page.write_text(content.replace('"text":"lantern"', '"text":"lantern","note":"checked"'), encoding="utf-8")

    with pytest.raises(OpError) as damaged:
        _attach(vault, path, data, readings=[{"region": MISREAD, "text": "beacon"}])

    assert damaged.value.code == "READINGS_DAMAGED"
    assert _found(vault, "lantern") == [], "a block that does not read is withheld, never half read"
    assert _found(vault, "lanturn") == [sidecar], "the text it no longer narrows is searched whole"
    assert "beacon" not in page.read_text(encoding="utf-8")


def test_the_first_reading_records_its_format_so_an_older_runtime_refuses_the_vault(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a downgrade that serves the vault and searches retracted readings as page text."""
    path, _page, data = _read_label(vault)
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])
    capable = state_migration.supported_state_compatibility_ids()
    older = tuple(item for item in capable if item != state_migration.MEDIA_READINGS_COMPATIBILITY_ID)
    monkeypatch.setattr(state_migration, "supported_state_compatibility_ids", lambda: older)

    with pytest.raises(state_migration.StateMigrationOfflineRequired, match="compatible runtime"):
        state_migration.require_vault_state_ready(vault)


def test_a_download_that_raced_an_attach_gets_the_original_on_retry(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager

    from test_upload_endpoint import _client

    from evermatter import media_store, reserved_paths
    from evermatter.governance.principal import owner_principal, request_scope

    client = _client(vault, monkeypatch, EVERMATTER_JWT_SIGNING_KEY="private-authority",
                     EVERMATTER_BASE_URL="https://archive.example")
    path, page, data = _read_label(vault)
    with request_scope(owner_principal(surface="mcp")):
        handoff = commands.op_transfer_artifact(vault, operation="download", artifact=path)
    url = handoff["deliveries"]["https"]["url"]
    attached = []

    def racing(hold):
        @contextmanager
        def held(*args, **kwargs):
            with hold(*args, **kwargs) as file:
                if not attached:
                    attached.append(_attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}]))
                yield file

        return held

    monkeypatch.setattr(reserved_paths, "hold_generic_file", racing(reserved_paths.hold_generic_file))
    monkeypatch.setattr(media_store, "hold_original", racing(media_store.hold_original))

    raced = client.get(url)
    retried = client.get(url)

    assert attached and attached[0]["outcome"] == "saved"
    # The download read the page before the attach changed it, so it is refused rather than served unchecked.
    assert raced.status_code == 404 and raced.content != data
    assert retried.status_code == 200 and retried.content == data
    assert "lantern" in page.read_text(encoding="utf-8")


@pytest.mark.frame_codecs
def test_an_agent_attaches_a_reading_through_the_door_and_sees_it_on_the_part_of_the_image_it_covers(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from _public_call import public_call
    from test_image_view import _call, _serve, _upload

    from evermatter.governance.principal import owner_principal, request_scope

    pytest.importorskip("PIL.Image")
    mcp, client = _serve(monkeypatch, tmp_path)
    data = _label()
    path = _upload(client, "label.png", data, "image/png")
    arguments = {
        "path": path, "binary_sha256": hashlib.sha256(data).hexdigest(), "binary_size": len(data),
        "engine": "example-vision-model", "reader": "client",
        "readings": [{"region": MISREAD, "text": "lantern", "confidence": 0.93, "alternatives": ["lanterns"]}],
    }
    with request_scope(owner_principal(surface="mcp")):
        attached = asyncio.run(mcp.call_tool(
            *public_call("manage_memory", {"operation": "media.attach_readings", "arguments": arguments}),
            run_middleware=True,
        )).structured_content

    whole = _call(mcp, {"kind": "image", "path": path}).structured_content
    left = _call(mcp, {"kind": "image", "path": path, "region": [0, 0, 0.3, 1]}).structured_content

    assert attached["outcome"] == "saved" and attached["readings"][0]["id"] == "c1", attached
    [image] = whole["images"]
    [reading] = [entry for entry in image["readings"] if entry["kind"] == "client"]
    assert reading == {
        "id": "c1", "kind": "client", "engine": "example-vision-model", "text": "lantern", "confidence": 0.93,
        "box": [66, 15, 60, 30], "alternatives": ["lanterns"],
    }
    assert [entry for entry in left["images"][0]["readings"] if entry["kind"] == "client"] == []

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
    attention,
    commands,
    extract,
    media_jobs,
    media_processing,
    media_readings,
    media_worker,
    ocr_models,
    preserve,
    prior_extraction,
    review_context,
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


def _server_words(page: Path) -> list[media_readings.Word]:
    """The server words as a view or search reads them: their text comes from the page's extracted text."""
    content = page.read_text(encoding="utf-8")
    block = _block(page)
    [server] = [batch for batch in block.batches if batch.kind == "server"]
    return media_readings.server_words_in_text(content, block, server.sha256) or []


def test_a_clients_reading_replaces_the_misread_word_in_search_and_a_revision_and_retraction_keep_history(
    vault: Path,
) -> None:
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    [server] = _block(page).batches
    assert (server.kind, server.engine, server.version) == ("server", "tesseract", "5.3.4-example")
    assert [(word.text, word.confidence) for word in _server_words(page)][:2] == [("harbour", 0.96), ("lanturn", 0.88)]
    assert _found(vault, "lanturn") == [sidecar]

    read = _attach(vault, path, data, readings=[
        {"region": MISREAD, "text": "lantern", "confidence": 0.93, "alternatives": ["lanterns"]},
    ])

    assert read["outcome"] == "saved" and read["base_text_narrowed"] is True
    assert read["readings"] == [{"id": "c1", "state": "current", "text": "lantern", "base_words_replaced": 1}]
    assert _found(vault, "lanturn") == [] and _found(vault, "lantern") == [sidecar]
    assert _found(vault, "lanterns") == [], "an alternative is kept, not searched"
    assert _found(vault, "harbour") == [sidecar], "a word outside the region stays searchable"

    revised = _attach(vault, path, data, reader="person", engine="owner", readings=[
        {"region": MISREAD, "text": "beacon", "revises": "c1"},
    ])
    assert revised["readings"] == [
        {"id": "c2", "revises": "c1", "state": "current", "text": "beacon", "base_words_replaced": 1},
    ]
    assert _found(vault, "beacon") == [sidecar] and _found(vault, "lantern") == []

    retracted = _attach(vault, path, data, reader="person", engine="owner", retract=["c2"])
    assert retracted["readings"] == [{"id": "c3", "revises": "c2", "retracted": True}]
    assert _found(vault, "beacon") == [] and _found(vault, "lanturn") == [sidecar], "the OCR's word is back"

    shown = commands.op_read_memory(vault, path=sidecar, include_raw=True)
    held = media_readings.read(shown["content"], shown["frontmatter"])
    assert held is not None and [unit.id for _batch, unit in held.units()] == ["c1", "c2", "c3"]
    attached = {unit.id: (batch.engine, batch.kind, unit.text, unit.alternatives) for batch, unit in held.units()}
    assert attached["c1"] == ("example-vision-model", "client", "lantern", ("lanterns",))
    assert attached["c2"] == ("owner", "person", "beacon", ())
    assert shown["frontmatter"][media_readings.COUNT_FIELD] == len(server.words) + 3


def test_attaching_a_withdrawn_or_revised_reading_again_saves_it_and_search_finds_it(vault: Path) -> None:
    """Catches a repeat check that answers 'unchanged' for a reading that is no longer searched."""
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    lantern = [{"region": MISREAD, "text": "lantern"}]
    _attach(vault, path, data, readings=lantern)
    _attach(vault, path, data, reader="person", engine="owner", retract=["c1"])

    restored = _attach(vault, path, data, readings=lantern)

    assert restored["outcome"] == "saved" and restored["current_readings"] == 1
    assert restored["readings"] == [{"id": "c3", "state": "current", "text": "lantern", "base_words_replaced": 1}]
    assert _found(vault, "lantern") == [sidecar]
    _attach(vault, path, data, reader="person", engine="owner", readings=[
        {"region": MISREAD, "text": "beacon", "revises": "c3"},
    ])
    assert _attach(vault, path, data, readings=lantern)["readings"][0] == {
        "id": "c5", "state": "current", "text": "lantern", "base_words_replaced": 1,
    }
    assert _found(vault, "lantern") == [sidecar] and _found(vault, "beacon") == [sidecar]
    again = _attach(vault, path, data, readings=lantern)
    assert again["outcome"] == "unchanged" and again["readings"][0]["id"] == "c5"


def test_a_plain_read_of_the_source_page_holds_the_text_and_the_page_stores_no_server_word_twice(vault: Path) -> None:
    """Catches a read that puts the readings block ahead of the text, and server words stored as text again."""
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])
    content = page.read_text(encoding="utf-8")

    plain = commands.op_read_memory(vault, path=sidecar)
    whole = commands.op_read_memory(vault, path=sidecar, include_raw=True)

    assert media_readings.HEADING not in plain["body"] and "harbour lanturn was repaired" in plain["body"]
    assert "include_raw" in plain["readings_note"] and "content_hash" not in plain
    assert media_readings.HEADING in whole["content"]
    # Each server word is a row of numbers: its text is the extracted text's, stored once.
    start, end = _block(page).span
    assert not any(word in content[start:end] for word in ("harbour", "lanturn", "repaired"))


def test_every_read_that_serves_the_page_text_serves_the_text_without_the_readings(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a fetch, context or review read whose capped text is the readings JSON and none of the image's text."""
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern", "alternatives": ["lanterns"]}])
    # No review queue flags an image's Source page here, so the review item names it directly.
    item = attention.AttentionItem(
        path=sidecar, score=1.0, severity="low", categories=["orphan"], reasons=[], proposed_fix="Link the image.",
        ref="evermatter://review/0123456789abcdef01234567",
    )
    monkeypatch.setattr(attention, "item_by_ref", lambda *_args, **_kwargs: item)

    fetched = commands.op_fetch(vault, id=sidecar, max_chars=500)
    context = commands.op_connect_memory(vault, operation="context", path=sidecar, max_body_chars=500)
    reviewed = review_context.assemble(vault, ref=item.ref, max_body_chars=500)["target"]
    plain = commands.op_read_memory(vault, path=sidecar, include_history=True)
    whole = commands.op_read_memory(vault, path=sidecar, include_raw=True)

    [document] = [entry for entry in context["documents"] if entry["path"] == sidecar]
    served = {
        "fetch": (fetched["text"], fetched["metadata"].get("readings_note")),
        "context": (document["body"], document.get("readings_note")),
        "review": (reviewed["body"], reviewed.get("readings_note")),
        "read": (plain["body"], plain.get("readings_note")),
    }
    for surface, (text, note) in served.items():
        assert "harbour lanturn was repaired" in text and "lanterns" not in text, surface
        assert media_readings.HEADING not in text and note and "include_raw" in note, surface
    assert "content_hash" not in reviewed and "content_hash" not in plain and "id" not in plain
    assert "revision_history" in plain, "leaving the block out keeps the page's history"
    assert media_readings.HEADING in whole["content"] and "lanterns" in whole["content"]


def test_extracted_text_that_looks_like_a_block_stays_text_and_a_reading_goes_in_its_own_place(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a scanned page of Markdown whose own `## Readings` fence is withheld from reads and search."""
    scanned = "harbour lanturn was repaired\n\n## Readings\n\n```json\n[\"glintwick\"]\n```\n\nsigned by the keeper"
    monkeypatch.setattr(extract, "extract_text", lambda *_a, **_k: extract.ExtractResult(
        text=scanned, media_type="image", engine="example-second-reader",
        ocr=OcrFacts(confidence=90.0, low_confidence_text="", text_available=True),
    ))
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    assert _found(vault, "glintwick") == [sidecar]
    assert "glintwick" in commands.op_fetch(vault, id=sidecar)["text"]

    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])

    content = page.read_text(encoding="utf-8")
    start, end = _block(page).span
    assert end <= content.index("## Extracted text") < content.index("glintwick")
    assert _found(vault, "glintwick") == [sidecar] and _found(vault, "lantern") == [sidecar]
    assert "glintwick" in commands.op_read_memory(vault, path=sidecar)["body"]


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
    old = media_readings.read(prior, parse_frontmatter(prior)[0])
    [old_server] = old.batches
    assert old_server.kind == "server"
    assert "lanturn" in [word.text for word in media_readings.server_words_in_text(prior, old, old_server.sha256) or ()]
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
    assert read["readings"] == [{"id": "c1", "state": "current", "text": "lantern", "base_words_replaced": None}]
    assert _found(vault, "lantern") == [sidecar] and _found(vault, "lanturn") == [sidecar]


def test_a_refused_attach_records_no_format(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches an attach that records the readings format before it knows the call is valid."""
    monkeypatch.setattr(extract, "extract_text", lambda *_a, **_k: extract.ExtractResult(
        text="harbour lanturn was repaired", media_type="image", engine="example-second-reader",
        ocr=OcrFacts(confidence=90.0, low_confidence_text="", text_available=True),
    ))
    path, _page, data = _read_label(vault)

    with pytest.raises(OpError) as unknown:
        _attach(vault, path, data, retract=["c9"])

    assert unknown.value.code == "READING_UNKNOWN"
    recorded = state_migration.recorded_descriptor_ids(vault) or ()
    assert state_migration.MEDIA_READINGS_COMPATIBILITY_ID not in recorded


def test_when_the_state_cannot_record_the_format_the_text_lands_without_readings_and_an_attach_asks_for_a_retry(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches an extraction that writes a readings block that an older release could not refuse."""
    def busy(*_args, **_kwargs):
        raise TimeoutError("the state lock is held")

    monkeypatch.setattr(state_migration, "record_media_readings_compatibility", busy)
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    content = page.read_text(encoding="utf-8")

    assert media_readings.HEADING not in content and media_readings.COUNT_FIELD not in parse_frontmatter(content)[0]
    assert state_migration.MEDIA_READINGS_COMPATIBILITY_ID not in (state_migration.recorded_descriptor_ids(vault) or ())
    assert _found(vault, "lanturn") == [sidecar]
    with pytest.raises(OpError) as busy_state:
        _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])
    assert busy_state.value.code == "READINGS_STATE_BUSY" and "call again" in busy_state.value.message


def test_server_words_past_the_bound_or_that_a_job_result_cannot_carry_leave_the_text_without_boxes(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches one odd word box costing an image its text, and server words stored past their bound."""
    script = tmp_path / "tesseract"
    # Tesseract reports a box that runs past the image's right edge.
    script.write_text(script.read_text().replace('("repaired", "91.0", 155, 20, 40, 20)', '("repaired", "91.0", 155, 20, 60, 20)'))
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()

    assert "harbour lanturn was repaired" in page.read_text(encoding="utf-8")
    assert _found(vault, "lanturn") == [sidecar]
    assert media_readings.HEADING not in page.read_text(encoding="utf-8")
    monkeypatch.setattr(media_readings, "MAX_SERVER_WORD_BYTES", 64)
    script.write_text(script.read_text().replace('("repaired", "91.0", 155, 20, 60, 20)', '("repaired", "91.0", 155, 20, 40, 20)'))
    assert commands.op_process_media(vault, path=path, operation="reprocess")["requeued"] == 1
    _run_to_idle(vault, media_worker.MediaWorker(vault, execution_mode="process"))

    read = _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])
    assert read["base_text_narrowed"] is False and sidecar in _found(vault, "lanturn")


def test_a_reading_that_holds_markup_is_searched_as_plain_words(vault: Path) -> None:
    """Catches a reading's text forming a comment, a link, a fence or a heading in the searched body."""
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    text = "glintwick <!-- exomem-origin [[Elsewhere]]\n# Heading\n```"

    _attach(vault, path, data, readings=[{"region": MISREAD, "text": text}])

    content = page.read_text(encoding="utf-8")
    frontmatter, body, _ = parse_frontmatter(content)
    searched = media_readings.searched_body(body, frontmatter)
    page_alone = media_readings.without_block(body, frontmatter)
    assert "glintwick" in searched and "Elsewhere" in searched
    # The page's own comments and headings stay; the reading adds none.
    assert all(searched.count(mark) == page_alone.count(mark) for mark in ("<!--", "[[", "```", "\n#"))
    assert _found(vault, "glintwick") == [sidecar] and _found(vault, "harbour") == [sidecar]


def test_a_full_image_says_whether_fewer_readings_fit_or_none_can(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a READINGS_FULL refusal that names no way forward."""
    monkeypatch.setattr(media_readings, "MAX_ATTACHED_UNITS", 2)
    path, page, data = _read_label(vault)
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern"}])

    with pytest.raises(OpError) as too_many:
        _attach(vault, path, data, readings=[{"region": MISREAD, "text": "beacon"}, {"region": MISREAD, "text": "flare"}])
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "beacon"}])
    written = page.read_bytes()
    with pytest.raises(OpError) as at_bound:
        _attach(vault, path, data, readings=[{"region": MISREAD, "text": "flare"}])

    assert too_many.value.code == "READINGS_FULL" and "Send fewer readings" in too_many.value.message
    assert at_bound.value.code == "READINGS_FULL" and "no more readings fit" in at_bound.value.message
    assert page.read_bytes() == written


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
    with pytest.raises(OpError) as too_thin:
        _attach(vault, path, data, readings=[{"region": [0.3, 0.2, 0.000004, 0.5], "text": "glintwick"}])
    assert too_thin.value.code == "READING_REGION_INVALID" and "0.00001" in too_thin.value.message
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


def test_a_block_without_its_count_or_below_the_text_is_withheld_from_search_and_left_as_it_is(vault: Path) -> None:
    """Catches search reading a raw block, retracted text and alternatives included, once its count or place is lost."""
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    _attach(vault, path, data, readings=[{"region": MISREAD, "text": "lantern", "alternatives": ["lanterns"]}])
    _attach(vault, path, data, reader="person", engine="owner", retract=["c1"])
    content = page.read_text(encoding="utf-8")
    block = _block(page)
    start, end = block.span
    uncounted = content.replace(f"{media_readings.COUNT_FIELD}: ", "former_count: ")
    heading = "## Extracted text"
    moved = content[:start] + content[end:]
    moved = moved.replace(heading, heading + "\n\n" + content[start:end].rstrip("\n"), 1)

    for edited in (uncounted, moved):
        page.write_text(edited, encoding="utf-8")
        assert _found(vault, "lantern") == [] and _found(vault, "lanterns") == []
        assert _found(vault, "lanturn") == [sidecar], "the text it no longer narrows is searched whole"
        with pytest.raises(OpError) as damaged:
            _attach(vault, path, data, readings=[{"region": MISREAD, "text": "beacon"}])
        assert damaged.value.code == "READINGS_DAMAGED"
        assert page.read_text(encoding="utf-8") == edited


def test_a_server_word_that_a_hand_edit_points_past_the_extracted_text_damages_the_block(vault: Path) -> None:
    """Catches a hand-edited row, under a valid text hash, that would cut the notes after the text out of search."""
    path, page, data = _read_label(vault)
    sidecar = page.relative_to(vault).as_posix()
    content = page.read_text(encoding="utf-8")
    [server] = _block(page).batches
    last = server.words[-1]
    row = "[" + ",".join(str(value) for value in last) + "]"
    assert content.count(row) == 1
    page.write_text(content.replace(row, row[: row.rindex(",") + 1] + f"{last[6] + 40}]"), encoding="utf-8")

    edited = page.read_text(encoding="utf-8")
    block = media_readings.read(edited, parse_frontmatter(edited)[0])
    assert block is not None and block.damaged is not None and "past the extracted text" in block.damaged
    with pytest.raises(OpError) as damaged:
        _attach(vault, path, data, readings=[{"region": [0.7, 0.25, 0.3, 0.5], "text": "restored"}])
    assert damaged.value.code == "READINGS_DAMAGED"
    assert _found(vault, "repaired") == [sidecar]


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
def test_a_view_that_leaves_readings_out_says_that_a_smaller_part_shows_them(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A count of readings alone leaves the reader with no way to see them."""
    _path, page, data = _read_label(vault)
    readings = media_readings.PageReadings(page.read_text(encoding="utf-8"))
    sha256, pixels = hashlib.sha256(data).hexdigest(), (1000, 1000)
    words = readings.shown(sha256, (0, 0, 1000, 1000), pixels)
    assert len(words["readings"]) > 1 and "readings_note" not in words
    monkeypatch.setattr(media_readings, "MAX_SHOWN", 1)

    whole = readings.shown(sha256, (0, 0, 1000, 1000), pixels)
    last = words["readings"][-1]
    x, y, width, height = last["box"]
    part = readings.shown(sha256, (x + width // 2, y + height // 2, 1, 1), pixels)

    assert whole["readings_omitted"] == len(words["readings"]) - 1 and "smaller part" in whole["readings_note"]
    assert part == {"readings": [last]}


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

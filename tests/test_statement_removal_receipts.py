"""Receipts, pointer-write records and review decisions lose the words; what they prove stays or is named as lost."""
# ruff: noqa: F811 - a test names the imported fixture that it asks for

from __future__ import annotations

import datetime as dt
import json

import pytest
from statement_removal_memory import (  # noqa: F401 - pytest finds fixtures by name
    INSIGHTS,
    SENTENCE,
    WORDS,
    coordinator_url,
    memory,
    served,
    stored,
    vault,
    writer,
)
from statement_scan import holds, is_done

from evermatter import (
    audit,
    memory_refs,
    pointer_write,
    private_state,
    relation_review,
    reserved_paths,
    set_frontmatter_field,
    source_corrections,
    source_imports,
    upload_sessions,
)
from evermatter import vault as vault_module
from evermatter.statement_removal import (
    kept_places,
    pages,
    pointer_records,
    receipts,
    review_reasons,
)
from evermatter.statement_removal import memory as stored_memory
from evermatter.statement_removal.report import LOST_POINTER_UNDO

SOURCES = "Knowledge Base/Sources/Sessions"
CUT, GONE = "removed on request", "removed-on-request"
OLD_ID, NEW_ID = "0f6d1c1e-52a7-4f39-9a35-1c2d3e4f5a6b", "7d0f6c5a-1111-4222-8333-444455556666"
REVIEWED = {"relation_disposition": "reviewed_none"}
TODAY = dt.date(2026, 7, 16)
REVIEWS = "Knowledge Base/_Schema/relation-reviews"


def _run(cleaner, memory, progress=None, words=(WORDS,)):
    outcomes = cleaner.clean(memory.root, pages.Wordings(words), progress or pages.Progress())
    assert not holds(repr(outcomes).encode(), words)
    memory.settle()
    return outcomes


def _put_owned(memory, owner: str, rel: str, text: str) -> None:
    with reserved_paths._subsystem_authority_scope(owner):
        memory.put(rel, text)


def _owned_text(memory, owner: str, rel: str) -> str:
    with reserved_paths._subsystem_authority_scope(owner):
        return memory.text(rel)


def _source(identity: str, body: str, title: str = "Harbour talk") -> str:
    return f"---\ntype: source\nexomem_id: {identity}\n---\n\n# {title}\n\n{body}\n"


# Corrections and imports.


def _correction(memory, reason: str, path: str) -> tuple[str, dict]:
    old = memory_refs.memory_ref(OLD_ID)
    entry = {
        "version": 1, "old_ref": old, "new_ref": memory_refs.memory_ref(NEW_ID), "new_path": path,
        "expected_hash": "a" * 64, "reason": reason, "timestamp": "2026-07-03T10:00:00+00:00",
    }
    rel = source_corrections._receipt_path(memory.root, old).relative_to(memory.root).as_posix()
    _put_owned(memory, "source_corrections", rel, source_corrections.receipt_text(entry))
    return rel, entry


def test_a_correction_receipt_loses_its_reason_and_still_leads_to_the_new_source(memory):
    old, new = f"{SOURCES}/talk.md", f"{SOURCES}/{WORDS} talk.md"
    memory.put(old, _source(OLD_ID, "The keel held."))
    memory.put(new, _source(NEW_ID, f"The keel holds. {SENTENCE}").replace("---\n\n", f"supersedes: {memory_refs.memory_ref(OLD_ID)}\n---\n\n", 1))
    rel, entry = _correction(memory, f"{WORDS}, not weekly", new)
    progress = pages.Progress()
    memory.remove(*memory.cuts(new), progress=progress)

    assert is_done(_run(receipts, memory, progress))

    text = _owned_text(memory, "source_corrections", rel)
    now = f"{SOURCES}/talk-2.md" if memory.there(f"{SOURCES}/talk-2.md") else json.loads(text)["new_path"]
    assert memory.there(now) and now != new
    assert text == source_corrections.receipt_text({**entry, "reason": CUT, "new_path": now})
    current = source_corrections.resolve_current(memory.root, old)
    assert (current.selected_path, current.selected_ref) == (now, entry["new_ref"])
    assert source_corrections.unanswered_receipts(memory.root) == []


def test_a_receipt_about_a_similar_name_keeps_every_byte(memory):
    rel, _entry = _correction(memory, "John Smithson was right; Miranda swims daily.", f"{SOURCES}/John Smithson.md")
    before = _owned_text(memory, "source_corrections", rel)

    _run(receipts, memory, words=("John Smith", WORDS))

    assert _owned_text(memory, "source_corrections", rel) == before


def _import(memory, **changed: object) -> tuple[str, source_imports.Receipt]:
    receipt = source_imports.Receipt(**{
        "key": "b" * 64, "input_digest": "c" * 64, "original_sha256": "d" * 64, "page": f"{SOURCES}/{WORDS}.md",
        "source_hash": "e" * 64, "ref": memory_refs.memory_ref(NEW_ID), "artifact": f"{SOURCES}/{WORDS}.pdf",
        "protected": False, **changed,
    })
    rel = (source_imports.receipt_root(memory.root) / f"{receipt.key}.json").relative_to(memory.root).as_posix()
    _put_owned(memory, source_imports.OWNER, rel, receipt.serialized())
    return rel, receipt


def test_an_import_receipt_loses_its_paths_and_keeps_its_links_and_the_proof_of_its_upload(memory):
    rel, before = _import(memory, derivative={"path": f"{SOURCES}/{WORDS} 2.png", "sha256": "f" * 64})
    witness = upload_sessions._witness_path(
        private_state.store(memory.root, upload_sessions.SOURCE_STORE_DIRNAME), "source-one")
    witness.write_text(json.dumps({"receipt_sha256": vault_module.content_hash(before.serialized())}), "utf-8")
    other = witness.with_name("source-two.commit")
    other.write_text(json.dumps({"receipt_sha256": "0" * 64}), "utf-8")
    untouched = other.read_bytes()

    assert is_done(_run(receipts, memory))

    text = _owned_text(memory, source_imports.OWNER, rel)
    after = source_imports.Receipt.model_validate_json(text)
    kept = {"key", "input_digest", "original_sha256", "source_hash", "ref", "protected"}
    assert after.model_dump(include=kept) == before.model_dump(include=kept)
    assert not holds(text.encode(), [WORDS]) and after.derivative["sha256"] == "f" * 64
    assert after.serialized() == text
    assert json.loads(witness.read_text("utf-8")) == {"receipt_sha256": vault_module.content_hash(text)}
    assert other.read_bytes() == untouched


def test_a_stop_between_the_proof_and_its_import_receipt_ends_the_same(memory, monkeypatch):
    rel, before = _import(memory)
    witness = upload_sessions._witness_path(
        private_state.store(memory.root, upload_sessions.SOURCE_STORE_DIRNAME), "source-one")
    witness.write_text(json.dumps({"receipt_sha256": vault_module.content_hash(before.serialized())}), "utf-8")
    with monkeypatch.context() as steps:
        steps.setattr(stored_memory, "commit", _die)
        with pytest.raises(Stop):
            _run(receipts, memory)
    assert _owned_text(memory, source_imports.OWNER, rel) == before.serialized()

    _run(receipts, memory)

    text = _owned_text(memory, source_imports.OWNER, rel)
    assert not holds(text.encode(), [WORDS])
    assert json.loads(witness.read_text("utf-8")) == {"receipt_sha256": vault_module.content_hash(text)}


class Stop(BaseException):
    """The process dies here."""


def _die(*_args, **_options):
    raise Stop


# Pointer writes.


def _corrected(memory, rel: str, why: str) -> str:
    done = set_frontmatter_field.set_pointer_field(
        memory.root, path=rel, field="project", value="coast", why=why, expected_hash=None, today=TODAY,
    )
    memory.settle()
    return done.pointer_write


def _pointer_source(project: str = "harbour") -> str:
    return _source(OLD_ID, "The keel holds.").replace("type: source\n", f"type: source\nproject: {project}\n")


def test_a_pointer_write_whose_reason_held_the_words_refuses_its_undo_and_changes_nothing(memory):
    rel = f"{SOURCES}/talk.md"
    memory.put(rel, _pointer_source())
    record = _corrected(memory, rel, "the survey merged")
    store = private_state.store(memory.root, pointer_write.STORE)
    loaded = {**pointer_write.load_record(memory.root, record), "reason": f"{WORDS}, so it merged"}
    pointer_write.replace_record(memory.root, pointer_write.STORE, record, loaded)
    page, progress = memory.text(rel), pages.Progress()

    assert is_done(_run(pointer_records, memory, progress))

    after = pointer_write.load_record(memory.root, record)
    assert {key: after[key] for key in loaded} == {**loaded, "reason": CUT}
    assert not any(holds(path.read_bytes(), [WORDS]) for path in store.iterdir())
    with pytest.raises(set_frontmatter_field.SetFrontmatterError) as refused:
        set_frontmatter_field.revert_pointer_field(
            memory.root, path=rel, record_id=record, fields=["project"], why="undo", expected_hash=None, today=TODAY,
        )
    assert refused.value.code == "POINTER_RECORD_CUT" and "removed on request" in refused.value.reason
    assert not holds(refused.value.reason.encode(), [WORDS])
    assert memory.text(rel) == page
    report = pages.Report(pages.Wordings([WORDS]), progress.state["report"])
    assert report.named(report.lost, LOST_POINTER_UNDO) == [rel]


def test_a_record_with_its_operation_loses_path_and_link_text_and_no_page_loses_its_entry(memory):
    gone = [f"{SOURCES}/{WORDS}.md", f"{SOURCES}/mira-swims-daily.md"]
    keel = f"{SOURCES}/keel.md"
    record = {
        "schema_version": 1, "id": "ab12", "page": gone[0], "reason": "moved", "at": "2026-07-03T10:00:00+00:00",
        "before_hash": "a" * 64, "after_hash": "b" * 64,
        "spans": [{"kind": "link", "key": "body", "before_at": 4, "after_at": 4,
                   "before": f"[[{WORDS}]]", "after": "[[mira-swims-daily|her]]"}],
    }
    pending = {**record, "id": "cd34", "page": gone[1]}
    plain = {**record, "id": "ef56", "page": keel, "spans": []}
    for stem, document in {"ab12": record, "cd34.pending": pending, "ef56": plain}.items():
        pointer_write.replace_record(memory.root, pointer_write.STORE, stem, document)
    pointer_write.replace_record(memory.root, pointer_write.OPERATIONS, "0a0b", {
        "schema_version": 1, "operation": "0a0b", "records": {gone[0]: "ab12", gone[1]: "cd34", keel: "ef56"},
    })

    _run(pointer_records, memory)

    stores = [private_state.store(memory.root, name) for name in (pointer_write.STORE, pointer_write.OPERATIONS)]
    assert not any(holds(path.read_bytes(), [WORDS]) for store in stores for path in store.iterdir())
    after = pointer_write.load_record(memory.root, "ab12")
    assert (after["before_hash"], after["after_hash"]) == ("a" * 64, "b" * 64)
    assert [span["before"] for span in after["spans"]] == [f"[[{CUT}]]"]
    records = pointer_write.operation_records(memory.root, "0a0b")
    assert sorted(records.values()) == ["ab12", "cd34", "ef56"] and records[keel] == "ef56"
    assert pointer_write.load_record(memory.root, "ef56") == plain


def test_the_loss_of_an_undo_is_kept_before_the_record_changes(memory, monkeypatch):
    pointer_write.replace_record(memory.root, pointer_write.STORE, "ab12", {
        "schema_version": 1, "page": f"{SOURCES}/keel.md", "reason": WORDS, "spans": [],
    })
    saved: dict = {}

    def save(state: dict) -> None:
        saved.clear()
        saved.update(json.loads(json.dumps(state)))

    with monkeypatch.context() as steps:
        steps.setattr(pointer_write, "replace_record", _die)
        with pytest.raises(Stop):
            _run(pointer_records, memory, pages.Progress({}, save))
    progress = pages.Progress(json.loads(json.dumps(saved)), save)
    _run(pointer_records, memory, progress)

    report = pages.Report(pages.Wordings([WORDS]), progress.state["report"])
    assert report.lost == [{"place": f"{SOURCES}/keel.md", "what": LOST_POINTER_UNDO, "count": 1}]


# Review decisions.


def _slot(memory, rel: str):
    return relation_review.load_lifecycle_prepared(memory.root, memory.identity(rel))


@pytest.mark.parametrize("carried", [False, True], ids=["of the last edit", "carried by a later edit"])
def test_a_decision_with_the_words_in_its_reason_holds_when_the_page_is_read_and_edited_next(memory, carried):
    rel = memory.note("Keel", "The keel holds.")
    memory.edit(rel, "keel holds", "keel is firm", relation_review_reason=f"{WORDS}, still nothing", **REVIEWED)
    identity, before = memory.identity(rel), _slot(memory, rel)
    fingerprint = before.decision_reference.rsplit("/", 1)[-1].removesuffix(".json")
    if carried:
        memory.edit(rel, "keel is firm", "keel is dry")
    findings = _review_findings(memory, rel)

    assert is_done(_run(review_reasons, memory))

    decision = relation_review.load_lifecycle_decision(memory.root, identity, fingerprint)
    after = _slot(memory, rel)
    assert decision.reason == CUT
    if not carried:
        assert after.decision_bytes_hash == vault_module.content_hash(memory.text(after.decision_reference))
        assert after.decision_bytes_hash != before.decision_bytes_hash
    assert [found for found in memory.holding(WORDS) if REVIEWS in found] == []
    assert _review_findings(memory, rel) == findings
    memory.edit(rel, "The keel", "The new keel")
    assert memory.reviewed(rel)


def test_a_decision_made_with_the_page_loses_its_reason_and_the_next_edit_asks_nothing(memory):
    memory.note("Mast", "The mast is spruce.")  # The first page of a memory needs no review.
    rel = memory.note("Keel", "The keel holds.", relation_review_reason=f"{WORDS}, nothing fits")
    created = relation_review.load_creation_receipt(memory.root, memory.identity(rel))
    findings = _review_findings(memory, rel)

    assert is_done(_run(review_reasons, memory))

    now = relation_review.load_creation_receipt(memory.root, memory.identity(rel))
    assert {**now.as_dict(), "reason": created.reason} == created.as_dict() and now.reason == CUT
    assert [found for found in memory.holding(WORDS) if REVIEWS in found] == []
    assert _review_findings(memory, rel) == findings
    memory.edit(rel, "keel holds", "keel is firm")


def _review_findings(memory, rel: str) -> list[str]:
    report = audit.audit(memory.root)
    return sorted(finding.category for finding in report.findings if finding.path == rel and "relat" in finding.category)


def test_a_decision_without_the_words_keeps_its_bytes(memory):
    rel = memory.note("Keel", "The keel holds.", relation_review_reason="John Smithson says nothing fits")
    memory.edit(rel, "keel holds", "keel is firm", relation_review_reason="Miranda swims daily", **REVIEWED)
    folder = memory.root / REVIEWS
    before = {path: path.read_bytes() for path in folder.rglob("*.json")}

    _run(review_reasons, memory, words=("John Smith", WORDS))

    assert before and {path: path.read_bytes() for path in folder.rglob("*.json")} == before


@pytest.mark.parametrize("memory", ["files"], indirect=True)
def test_a_page_whose_slot_is_gone_still_loses_the_reason_of_its_decision(memory):
    rel = memory.note("Keel", "The keel holds.")
    memory.edit(rel, "keel holds", "keel is firm", relation_review_reason=f"{WORDS}, still nothing", **REVIEWED)
    identity, slot = memory.identity(rel), _slot(memory, rel)
    relation_review.lifecycle_prepared_path(memory.root, identity).unlink()

    _run(review_reasons, memory)

    fingerprint = slot.decision_reference.rsplit("/", 1)[-1].removesuffix(".json")
    assert relation_review.load_lifecycle_decision(memory.root, identity, fingerprint).reason == CUT


def test_a_decision_and_its_slot_change_in_one_batch(memory, monkeypatch):
    rel = memory.note("Keel", "The keel holds.")
    memory.edit(rel, "keel holds", "keel is firm", relation_review_reason=f"{WORDS}, still nothing", **REVIEWED)
    batches, commit = [], stored_memory.commit

    def seen(root, writes, **options):
        batches.append(sorted(write.path.name for write in writes))
        commit(root, writes, **options)

    monkeypatch.setattr(stored_memory, "commit", seen)

    _run(review_reasons, memory)

    decision = _slot(memory, rel).decision_reference.rsplit("/", 1)[-1]
    assert sorted([decision, "prepared.json"]) in batches


def test_each_record_that_keeps_a_page_name_is_named_once_with_that_reason(memory):
    """A page that keeps its name keeps it in the records that lead to it."""
    kept = f"{SOURCES}/{WORDS}.md"
    memory.put(kept, _source(NEW_ID, "The keel holds."))
    rel, _entry = _correction(memory, "a typing error", kept)
    pointer_write.replace_record(memory.root, pointer_write.STORE, "ab12", {
        "schema_version": 1, "page": kept, "reason": "moved", "spans": [],
    })

    for cleaner in (receipts, pointer_records, review_reasons):
        _run(cleaner, memory)

    assert json.loads(_owned_text(memory, "source_corrections", rel))["new_path"] == kept
    assert "cut" not in pointer_write.load_record(memory.root, "ab12")
    named = kept_places.named_places(memory.root, pages.Wordings([WORDS]), progress=pages.Progress())
    needs = [found.need for found in named if "corrections/" in found.place or "pointer-writes" in found.place]
    assert sorted(needs) == sorted([receipts.KEPT, pointer_records.KEPT])


def test_a_stop_after_each_written_file_and_a_second_run_end_in_the_same_state(memory, monkeypatch):
    rel = memory.note("Keel", "The keel holds.")
    memory.edit(rel, "keel holds", "keel is firm", relation_review_reason=f"{WORDS}, still nothing", **REVIEWED)
    record = {"schema_version": 1, "page": f"{SOURCES}/{WORDS}.md", "reason": WORDS, "spans": []}
    slot = _slot(memory, rel)
    files = [memory.root / found for found in (slot.decision_reference, slot.reference)]
    reviews = {path.relative_to(memory.root).as_posix(): path.read_text("utf-8") for path in files}

    def fill() -> None:
        _correction(memory, WORDS, f"{SOURCES}/{WORDS}.md")
        _import(memory)
        pointer_write.replace_record(memory.root, pointer_write.STORE, "ab12", record)
        pointer_write.replace_record(memory.root, pointer_write.OPERATIONS, "0a0b", {
            "schema_version": 1, "operation": "0a0b", "records": {record["page"]: "ab12"},
        })
        for path, text in reviews.items():
            memory.put(path, text)

    def state() -> dict[str, str]:
        found = {path: memory.text(path) for path in reviews}
        for owner, folder in (("source_corrections", source_corrections.receipt_root(memory.root)),
                              (source_imports.OWNER, source_imports.receipt_root(memory.root))):
            for path in folder.glob("*.json"):
                name = path.relative_to(memory.root).as_posix()
                found[name] = _owned_text(memory, owner, name)
        for name in (pointer_write.STORE, pointer_write.OPERATIONS):
            found |= {f"{name}/{path.name}": path.read_text("utf-8")
                      for path in private_state.store(memory.root, name).iterdir()}
        return found

    def run() -> None:
        for cleaner in (receipts, pointer_records, review_reasons):
            _run(cleaner, memory)

    fill()
    before = state()
    run()
    after = state()
    assert before.keys() == after.keys() and all(before[name] != after[name] for name in before)
    run()
    assert state() == after
    steps = 5  # Two receipts, a record, its operation, and the decision with its slot.
    for wanted in range(1, steps + 1):
        fill()
        written: list[int] = []

        def counted(work, written=written, wanted=wanted):
            def step(*args, **options):
                work(*args, **options)
                written.append(1)
                if len(written) == wanted:
                    raise Stop
            return step

        with monkeypatch.context() as cut:
            cut.setattr(stored_memory, "commit", counted(stored_memory.commit))
            cut.setattr(pointer_write, "replace_record", counted(pointer_write.replace_record))
            with pytest.raises(Stop):
                run()
        memory.settle()
        now = state()
        assert all(now[name] in (before[name], after[name]) for name in now)
        run()
        assert state() == after

"""Sources, recaps, skills and originals: what a removal cuts, what it leaves, and what it names as lost."""
# ruff: noqa: F811 - a test names the imported fixture that it asks for

from __future__ import annotations

import json
import time

import pytest
from statement_removal_memory import (  # noqa: F401 - pytest finds fixtures by name
    INSIGHTS,
    SENTENCE,
    WORDS,
    Memory,
    coordinator_url,
    memory,
    served,
    stored,
    vault,
    writer,
)
from test_capture_attempts import attempts  # noqa: F401
from test_procedure_approval import approve_page
from test_source_eraser import IDENTITY, capture, erasable  # noqa: F401

from evermatter import (
    memory_refs,
    originals,
    procedure_approval,
    provenance,
    source_corrections,
    source_eraser,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.statement_removal import pages

SOURCE_ID = "0f6d1c1e-52a7-4f39-9a35-1c2d3e4f5a6b"
SOURCES = "Knowledge Base/Sources"


def _source(identity: str = SOURCE_ID, body: str = f"The keel holds. {SENTENCE}", **fields: str) -> str:
    front = "".join(f"{key}: {value}\n" for key, value in {"type": "source", **fields}.items())
    return f"---\n{front}exomem_id: {identity}\n---\n\n# Harbour talk\n\n{body}\n"


def _bound(text: str) -> str:
    """A page with an origin note on ``text`` as it is now."""
    note = provenance.encode_origin({
        "inputs": {"talk": {
            "reference": memory_refs.ref_from_markdown(text), "version": provenance.evidence_version(text),
        }},
        "assessments": [], "bindings": [],
    })
    return f"---\ntype: insight\n---\n\n{note}\n\n# Keel\n\nThe keel holds.\n"


def test_a_cut_source_names_the_pages_whose_origin_notes_bind_it_and_leaves_their_bytes(memory):
    rel, bound = f"{SOURCES}/Sessions/talk.md", f"{INSIGHTS}/keel.md"
    memory.put(rel, _source())
    memory.put(bound, _bound(memory.text(rel)))
    before = memory.text(bound)

    report = memory.remove(*memory.cuts(rel))

    assert memory.text(rel) == _source(body="The keel holds.")
    assert memory.text(bound) == before
    assert report.named(report.lost, "origin notes that bind this source") == [bound]
    assert report.named(report.lost, "earlier version numbers") == [rel]


def test_a_cut_page_that_no_origin_note_binds_names_no_origin_note(memory):
    rel, bound = f"{SOURCES}/Sessions/talk.md", f"{INSIGHTS}/keel.md"
    memory.put(rel, _source())
    memory.put(bound, _bound(_source("7d0f6c5a-1111-4222-8333-444455556666")))

    report = memory.remove(*memory.cuts(rel))

    assert report.named(report.lost, "origin notes that bind this source") == []


def test_a_source_without_a_custody_record_goes_whole_as_a_page_does(memory):
    rel = f"{SOURCES}/Sessions/talk.md"
    memory.put(rel, _source())

    report = memory.remove(memory.whole(rel))

    assert not memory.there(rel) and memory.holding(WORDS) == []
    assert report.counts == {"pages deleted": 1}


def test_a_correction_receipt_keeps_the_old_number_and_is_named(memory):
    rel = f"{SOURCES}/Sessions/talk.md"
    memory.put(rel, _source())
    receipt = source_corrections._receipt_path(memory.root, memory_refs.ref_from_markdown(memory.text(rel)))
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps({"replaced_hash": vault_module.content_hash(memory.text(rel))}), encoding="utf-8")
    before = receipt.read_bytes()

    report = memory.remove(*memory.cuts(rel))

    assert receipt.read_bytes() == before
    assert report.named(report.lost, "number in a correction receipt") == [rel]


def test_a_recap_and_the_recap_before_it_are_cut_and_lose_their_exact_text(memory):
    fields = {"source_type": "episode", "episode": "ep-" + "a1" * 16, "episode_digest": "d" * 64}
    recaps = [f"{SOURCES}/Episodes/2026-07-1{day}-harbour.md" for day in (4, 5)]
    for number, rel in enumerate(recaps):
        memory.put(rel, _source(f"0f6d1c1e-52a7-4f39-9a35-1c2d3e4f5a6{number}", **fields))

    report = memory.remove(*(mark for rel in recaps for mark in memory.cuts(rel)))

    assert all(memory.text(rel).endswith("The keel holds.\n") for rel in recaps)
    assert report.named(report.lost, "exact earlier recap text") == recaps
    assert memory.holding(WORDS) == []


def test_a_cut_skill_page_loses_its_approval_and_the_answer_says_so(memory):
    identity = "6b1f2c3e-0d4a-4e5f-8a9b-1c2d3e4f5a6b"
    rel, reference = f"{INSIGHTS}/release steps.md", memory_refs.memory_ref(identity)
    memory.put(rel, f"---\ntype: insight\nstatus: active\nexomem_id: {identity}\n---\n\n# Release\n\n"
                    f"- [technique] Tag the release from a clean checkout ^tag\n\n{SENTENCE}\n")
    approve_page(memory.root, rel, reference)
    assert procedure_approval.ledger(memory.root, reference).held

    report = memory.remove(*memory.cuts(rel))

    assert report.named(report.lost, "skill approval") == [rel]
    assert "^tag" in memory.text(rel) and WORDS not in memory.text(rel)


def test_a_page_that_names_an_imported_original_keeps_its_name_and_names_its_proof(memory):
    original = f"{SOURCES}/Sessions/{WORDS}.txt"
    rel = f"{SOURCES}/Sessions/{WORDS}.md"
    assert originals.note_original({"evidence_file": original}) == original
    memory.put(rel, _source(evidence_file=json.dumps(original)))

    report = memory.remove(*memory.cuts(rel))

    assert SENTENCE not in memory.text(rel)
    assert len(report.named(report.kept, "it belongs to an original file whose name it shares")) == 1
    assert len(report.named(report.lost, "proof of the imported original")) == 1


def test_a_page_that_may_not_be_written_stays_and_is_named(memory):
    rel, linker = f"{INSIGHTS}/{WORDS}.md", f"{INSIGHTS}/closed/harbour.md"
    memory.put(rel, f"# Plan\n\n{SENTENCE} The keel holds.\n")
    memory.put(linker, f"# Harbour\n\nSee [[{rel.removesuffix('.md')}]].\n")
    before = memory.text(linker)
    (memory.root / "Knowledge Base/_access.yaml").write_text("readonly:\n  - Notes/Insights/closed\n")

    report = memory.remove(memory.whole(rel))

    assert memory.text(linker) == before
    assert report.named(report.kept, "the access rules keep this page from being written") == [linker]
    assert not memory.there(rel)


@pytest.fixture
def captured(vault, attempts, erasable):
    """A captured Source with the words, in a memory of files that may erase it, and its writer."""
    manager, call = attempts
    rel, reference, _hash = capture(vault, call, content=f"The keel holds. {SENTENCE}")
    return Memory(vault), rel, reference, manager


def _held(manager: writer_lease.LeaseManager, work):
    """Run ``work`` as a command runs: under the writer boundary of the vault."""
    with request_scope(owner_principal(surface="mcp")):
        token = writer_lease._ACTIVE_LEASE_MANAGER.set(manager)
        try:
            return work()
        finally:
            writer_lease._ACTIVE_LEASE_MANAGER.reset(token)


def _remove(manager, memory: Memory, *marks, words=(WORDS,), progress=None):
    def work():
        with manager.mutation_guard(memory.root):
            return memory.remove(*marks, words=words, progress=progress)

    return _held(manager, work)


def test_a_source_in_custody_is_never_cut_or_renamed(captured):
    memory, rel, _reference, manager = captured
    before = memory.text(rel)

    report = _remove(manager, memory, *memory.cuts(rel), pages.Named(rel))

    assert memory.text(rel) == before
    assert report.named(report.kept, "a captured source that is held under custody") == [rel]
    assert report.counts == {}


def test_a_source_in_custody_that_a_page_links_to_stays_and_so_does_the_link(captured):
    memory, rel, _reference, manager = captured
    linker = f"{INSIGHTS}/harbour.md"
    memory.put(linker, f"# Harbour\n\nSee [[{rel.removesuffix('.md')}]].\n")
    before = memory.text(rel), memory.text(linker)

    report = _remove(manager, memory, memory.whole(rel))

    assert (memory.text(rel), memory.text(linker)) == before
    assert report.named(report.kept, "a captured source that is held under custody") == [rel]


def test_an_erasable_source_goes_whole_by_its_own_operation(captured):
    memory, rel, reference, manager = captured
    mark, progress = memory.whole(rel), pages.Progress()

    for _attempt in range(60):
        report = _remove(manager, memory, mark, progress=progress)
        if not report.waiting:
            break
        time.sleep(0.25)

    assert not memory.there(rel)
    assert report.waiting == [] and report.counts == {"captured sources erased": 1}
    assert report.kept == []
    assert pages.source_custody.read_manifest(memory.root, reference)[0].retirement.complete
    assert WORDS not in json.dumps(progress.state)


@pytest.mark.parametrize("words", [WORDS, IDENTITY["record_id"]], ids=["text", "identity"])
def test_an_erasure_that_was_cut_off_continues_without_the_page(captured, monkeypatch, words):
    """Also when the identity holds the words and the record of the capture, which had it as well, has expired."""
    memory, rel, _reference, manager = captured
    mark, saved = memory.whole(rel), {}
    real = source_eraser.erase

    def stop(*args):
        real(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as stopping:
        stopping.setattr(source_eraser, "erase", stop)
        with pytest.raises(KeyboardInterrupt):
            _remove(manager, memory, mark, words=(words,), progress=pages.Progress(
                save=lambda state: saved.update(json.loads(json.dumps(state)))))
    assert not memory.there(rel) and words not in json.dumps(saved)
    with manager.idempotency._connect() as conn:
        assert conn.execute("DELETE FROM capture_attempts").rowcount

    progress = pages.Progress(saved)
    for _attempt in range(60):
        report = _remove(manager, memory, mark, words=(words,), progress=progress)
        if not report.waiting:
            break
        time.sleep(0.25)

    assert report.waiting == [] and report.counts == {"captured sources erased": 1}

"""The lineage plan decides, from one snapshot, what a write must carry and stage."""

from __future__ import annotations

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401

from evermatter.vault_store import (
    derivation,
    lineage_claims,
    lineage_plan,
    page_lifetimes,
    read,
    write,
)

SOURCE = "Knowledge Base/Sources/Clinic visit.md"
RENAMED = "Knowledge Base/Sources/Clinic visit 2026.md"
NOTE = "Knowledge Base/Notes/Report.md"


def _visibility(paths, readable=lambda _path: True):
    by_key = {lineage_claims.key(path.removesuffix(".md").rsplit("/", 1)[-1]): path for path in paths}
    return lineage_plan.Visibility(locate=lambda ref: by_key.get(lineage_claims.key(ref)), readable=readable)


def _plan(stored, writes, **keywords):  # noqa: F811
    with read.request_snapshot(stored), read.snapshot(stored) as view:
        return lineage_plan.plan(view.connection, stored, writes, **keywords)


def _note(source_name, floor=None, prose=""):
    floor_line = f"inherited_sensitivity: [{', '.join(floor)}]\n" if floor else ""
    return f"---\ntype: note\nsources: ['[[{source_name}]]']\n{floor_line}---\n# Report\n{prose}"


def test_a_new_note_citing_a_classified_source_needs_its_class_and_an_identity(stored, writer):  # noqa: F811
    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic visit\n"))
    derivation.drain(stored, writer)
    with read.request_snapshot(stored), read.snapshot(stored) as view:
        source = page_lifetimes.by_path(view.connection, [SOURCE])[SOURCE].identity

    planned = _plan(stored, [lineage_plan.PageWrite(NOTE, None, _note("Clinic visit"))],
                    visibility=_visibility([SOURCE]))
    assert planned.refusals() == {NOTE: frozenset({"health"})}
    assert planned.births == {NOTE: ((lineage_claims.key("Clinic visit"), source),)}
    assert planned.needs_preparation

    carried = _plan(stored, [lineage_plan.PageWrite(NOTE, None, _note("Clinic visit", ["health"]))],
                    visibility=_visibility([SOURCE]))
    assert carried.refusals() == {}


def test_a_source_the_writer_cannot_read_binds_nothing_and_adds_no_class(stored, writer):  # noqa: F811
    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic visit\n"))
    derivation.drain(stored, writer)

    planned = _plan(stored, [lineage_plan.PageWrite(NOTE, None, _note("Clinic visit"))],
                    visibility=_visibility([SOURCE], readable=lambda _path: False))
    assert planned.refusals() == {}
    assert planned.births == {NOTE: ((lineage_claims.key("Clinic visit"), None),)}


def test_a_prose_edit_to_an_unbound_page_needs_no_preparation(stored, writer):  # noqa: F811
    before = "---\ntype: note\n---\n# Report\n"
    write.commit(writer, put(NOTE, before.encode()))
    derivation.drain(stored, writer)

    planned = _plan(stored, [lineage_plan.PageWrite(NOTE, before, before + "\nMore.\n")],
                    visibility=_visibility([]))
    assert not planned.needs_preparation
    assert planned.refusals() == {}


def test_a_staged_edit_binds_its_source_and_the_note_inherits_a_later_raise(stored, writer):  # noqa: F811
    from evermatter.vault_store import lineage_stage, page_sensitivity

    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic visit\n"))
    before = "---\ntype: note\n---\n# Report\n"
    write.commit(writer, put(NOTE, before.encode()))
    derivation.drain(stored, writer)

    def commit_planned(writes, body_of):
        planned = _plan(stored, writes, visibility=_visibility([SOURCE, NOTE]))
        assert planned.refusals() == {} and planned.pending == ()
        with read.request_snapshot(stored), read.snapshot(stored) as view:
            base, = view.connection.execute("SELECT generation FROM lineage_head").fetchone()
        with derivation.scope(stored):
            staged = lineage_stage.prepare(writer.handle.transaction, planned, base_generation=base,
                                           commit_paths=[write.path for write in writes], budget_seconds=5)
        assert staged.sealed
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "test", lineage_preparation=staged.preparation,
            puts=tuple(write.PagePut(item.path, body_of(item).encode()) for item in writes)))
        derivation.drain(stored, writer)

    cited = _note("Clinic visit", ["health"])
    commit_planned([lineage_plan.PageWrite(NOTE, before, cited)], lambda item: item.after)

    def effective(path):
        with read.request_snapshot(stored), read.snapshot(stored) as view:
            identity = page_lifetimes.by_path(view.connection, [path])[path].identity
            proof = page_sensitivity.current(view.connection, [(path, identity)]).get((path, identity))
        return None if proof is None else proof.classes.effective

    assert effective(NOTE) == frozenset({"health"})

    # A rollback keeps the binding by path and claim key, since page identities do not outlive the store.
    import json

    from evermatter.vault_store import rollback

    export = stored.parent / "lineage-export"
    export.mkdir()
    with read.request_snapshot(stored), read.snapshot(stored) as view:
        rollback._export_lineage_bindings(view.connection, export)
    assert [json.loads(line) for line in (export / "lineage-bindings.jsonl").read_text().splitlines()] == [
        {"dependent": NOTE, "claim": lineage_claims.key("Clinic visit"), "target": SOURCE},
    ]

    with read.request_snapshot(stored), read.snapshot(stored) as view:
        source_before = view.page(SOURCE).body.decode()
    raised = source_before.replace("sensitivity: [health]", "sensitivity: [health, financial]")
    commit_planned([lineage_plan.PageWrite(SOURCE, source_before, raised)], lambda item: item.after)
    assert effective(SOURCE) == frozenset({"health", "financial"})
    assert effective(NOTE) == frozenset({"health", "financial"})


def test_a_commit_refuses_when_a_cited_source_changed_after_the_plan(stored, writer):  # noqa: F811
    import pytest

    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic visit\n"))
    derivation.drain(stored, writer)
    planned = _plan(stored, [lineage_plan.PageWrite(NOTE, None, _note("Clinic visit", ["health"]))],
                    visibility=_visibility([SOURCE]))
    inputs = tuple((item.identity, item.path, item.revision, item.generation) for item in planned.inputs)

    with pytest.raises(write.StoreConflict, match="draws its classes from changed"):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(NOTE, _note("Clinic visit", ["health"]).encode()),),
            lineage_guard=("a claim rule the plan never saw", planned.guard[1]), lineage_subject=NOTE,
            lineage_planned=True))

    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health, financial]\n---\n# Clinic visit\n"))
    with pytest.raises(write.StoreConflict, match="draws its classes from changed"):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(NOTE, _note("Clinic visit", ["health"]).encode()),),
            lineage_inputs=inputs, lineage_subject=NOTE))
    with read.request_snapshot(stored), read.snapshot(stored) as view:
        assert view.bodies([NOTE]) == {}


def test_a_preparation_left_uncommitted_holds_the_slot_only_until_its_lease_ends(stored, writer):  # noqa: F811
    import pytest

    from evermatter.vault_store import lineage_stage

    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic visit\n"))
    other = "Knowledge Base/Notes/Other.md"
    derivation.drain(stored, writer)
    now = [1000.0]

    def stage(path):
        planned = _plan(stored, [lineage_plan.PageWrite(path, None, _note("Clinic visit", ["health"]))],
                        visibility=_visibility([SOURCE]))
        with derivation.scope(stored):
            return lineage_stage.prepare(writer.handle.transaction, planned, base_generation=0, commit_paths=[path],
                                         budget_seconds=5, clock=lambda: now[0])

    assert stage(NOTE).sealed  # never committed: the client gave up
    with pytest.raises(lineage_stage.SlotBusy):
        stage(other)
    now[0] += lineage_stage.LEASE_SECONDS + 1
    assert stage(other).sealed


def test_a_new_claim_rule_reads_proofs_as_unresolved_until_derive_moves_them_onto_it(
    stored, writer, monkeypatch,  # noqa: F811
):
    from evermatter.vault_store import page_sensitivity

    write.commit(writer, put(NOTE, b"---\ntype: note\nsensitivity: [health]\n---\n# Report\n"))
    derivation.drain(stored, writer)

    def proof():
        with read.request_snapshot(stored), read.snapshot(stored) as view:
            identity = page_lifetimes.by_path(view.connection, [NOTE])[NOTE].identity
            return page_sensitivity.current(view.connection, [(NOTE, identity)]).get((NOTE, identity))

    assert proof().classes.effective == frozenset({"health"})
    monkeypatch.setattr(lineage_claims, "rule_digest", lambda _root: "another-rule")
    monkeypatch.setattr(derivation, "_CLAIM_RULES", {})
    with derivation.scope(stored):
        derivation._apply_claim_rule(stored, writer)
    assert proof() is None
    derivation.drain(stored, writer)
    assert proof().classes.effective == frozenset({"health"})


def test_a_refused_write_frees_its_slot_and_the_runner_clears_an_abandoned_one(stored, writer):  # noqa: F811
    import pytest

    from evermatter.vault_store import lineage_stage

    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic visit\n"))
    derivation.drain(stored, writer)
    other = "Knowledge Base/Notes/Other.md"
    now = [1000.0]

    def stage(path):
        planned = _plan(stored, [lineage_plan.PageWrite(path, None, _note("Clinic visit", ["health"]))],
                        visibility=_visibility([SOURCE]))
        with derivation.scope(stored):
            staged = lineage_stage.prepare(writer.handle.transaction, planned, base_generation=0, commit_paths=[path],
                                           budget_seconds=5, clock=lambda: now[0])
        return planned, staged

    planned, staged = stage(NOTE)
    with pytest.raises(write.StoreConflict):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(NOTE, _note("Clinic visit", ["health"]).encode()),),
            lineage_preparation=staged.preparation, lineage_subject=NOTE, lineage_planned=True,
            lineage_guard=("a claim rule the plan never saw", planned.guard[1])))
    assert stage(other)[1].sealed  # the refused write's slot was freed at once

    # `other` never commits: once its lease ends, the runner clears the slot between requests.
    now[0] += lineage_stage.LEASE_SECONDS + 1
    with derivation.scope(stored):
        assert not lineage_stage.tend(writer.handle.transaction, clock=lambda: now[0])
    with read.request_snapshot(stored), read.snapshot(stored) as view:
        assert view.connection.execute(
            "SELECT COUNT(*) FROM lineage_intents WHERE state != 'complete'").fetchone()[0] == 0


def test_the_runner_walks_a_slot_its_requester_left_unsealed(stored, writer):  # noqa: F811
    from evermatter.vault_store import lineage_stage

    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic visit\n"))
    # A chain of citers outlasts the slices a requester always takes, so the walk is left unsealed.
    for index in range(4):
        cited = "Clinic visit" if index == 0 else f"Citer {index - 1}"
        write.commit(writer, put(f"Knowledge Base/Notes/Citer {index}.md", _note(cited).encode()))
        derivation.drain(stored, writer)
    with read.request_snapshot(stored), read.snapshot(stored) as view:
        source_before = view.page(SOURCE).body.decode()
    raised = source_before.replace("sensitivity: [health]", "sensitivity: [health, financial]")
    planned = _plan(stored, [lineage_plan.PageWrite(SOURCE, source_before, raised)],
                    visibility=_visibility([SOURCE]))
    with read.request_snapshot(stored), read.snapshot(stored) as view:
        base, = view.connection.execute("SELECT generation FROM lineage_head").fetchone()
    ticks = iter(range(10_000))
    with derivation.scope(stored):
        staged = lineage_stage.prepare(writer.handle.transaction, planned, base_generation=base, commit_paths=[SOURCE],
                                       budget_seconds=0.5, clock=lambda: float(next(ticks)))
        assert not staged.sealed
        while lineage_stage.tend(writer.handle.transaction, clock=lambda: float(next(ticks))):
            pass
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "raise", lineage_preparation=staged.preparation,
                                           puts=(write.PagePut(SOURCE, raised.encode()),), lineage_planned=True))


def test_a_claim_with_no_target_resolves_again_on_the_next_authored_write(stored, writer):  # noqa: F811
    from evermatter.vault_store import lineage_stage

    with read.request_snapshot(stored), read.snapshot(stored) as view:
        base, = view.connection.execute("SELECT generation FROM lineage_head").fetchone()
    early = _plan(stored, [lineage_plan.PageWrite(NOTE, None, _note("Clinic visit"))], visibility=_visibility([]))
    assert early.births == {NOTE: ((lineage_claims.key("Clinic visit"), None),)}
    with derivation.scope(stored):
        staged = lineage_stage.prepare(writer.handle.transaction, early, base_generation=base, commit_paths=[NOTE],
                                       budget_seconds=5)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "early", lineage_preparation=staged.preparation,
                                           puts=(write.PagePut(NOTE, _note("Clinic visit").encode()),),
                                           lineage_planned=True))
    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic visit\n"))
    derivation.drain(stored, writer)

    edited = _plan(stored, [lineage_plan.PageWrite(NOTE, _note("Clinic visit"), _note("Clinic visit", prose="More."))],
                   visibility=_visibility([SOURCE]))
    assert edited.refusals() == {NOTE: frozenset({"health"})}
    assert edited.needs_preparation


def test_a_new_citation_that_adds_no_class_stages_a_quiet_root(stored, writer):  # noqa: F811
    from evermatter.vault_store import lineage_stage

    second = "Knowledge Base/Sources/Follow-up.md"
    write.commit(writer, put(SOURCE, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic visit\n"))
    write.commit(writer, put(second, b"---\ntype: source\nsensitivity: [health]\n---\n# Follow-up\n"))
    write.commit(writer, put(NOTE, _note("Clinic visit", ["health"]).encode()))
    derivation.drain(stored, writer)
    before = _note("Clinic visit", ["health"])
    after = before.replace("sources: ['[[Clinic visit]]']", "sources: ['[[Clinic visit]]', '[[Follow-up]]']")
    planned = _plan(stored, [lineage_plan.PageWrite(NOTE, before, after)], visibility=_visibility([SOURCE, second]))
    with read.request_snapshot(stored), read.snapshot(stored) as view:
        identity = page_lifetimes.by_path(view.connection, [NOTE])[NOTE].identity
        base, = view.connection.execute("SELECT generation FROM lineage_head").fetchone()
    assert planned.refusals() == {} and planned.roots == (lineage_plan.Root(identity, walk=False),)
    with derivation.scope(stored):
        staged = lineage_stage.prepare(writer.handle.transaction, planned, base_generation=base, commit_paths=[NOTE],
                                       budget_seconds=5)
    assert staged.sealed
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "cite", lineage_preparation=staged.preparation,
                                           puts=(write.PagePut(NOTE, after.encode()),), lineage_planned=True,
                                           lineage_inputs=tuple((item.identity, item.path, item.revision,
                                                                 item.generation) for item in planned.inputs),
                                           lineage_guard=planned.guard, lineage_subject=NOTE))
    derivation.drain(stored, writer)
    from evermatter.vault_store import page_sensitivity

    with read.request_snapshot(stored), read.snapshot(stored) as view:
        proof = page_sensitivity.current(view.connection, [(NOTE, identity)])[(NOTE, identity)]
    assert proof.classes.effective == frozenset({"health"})


def test_planning_many_citing_notes_resolves_their_sources_in_one_lookup(stored, writer, monkeypatch):  # noqa: F811
    sources = [f"Knowledge Base/Sources/Visit {number}.md" for number in range(12)]
    for path in sources:
        write.commit(writer, put(path, f"---\ntype: source\n---\n# {path.rsplit('/', 1)[-1][:-3]}\n".encode()))
    derivation.drain(stored, writer)
    real = page_lifetimes.by_path
    calls = []

    def counted(conn, paths):
        calls.append(len(paths))
        return real(conn, paths)

    def lookups(count):
        calls.clear()
        notes = [lineage_plan.PageWrite(f"Knowledge Base/Notes/Visit note {number}.md", None,
                                        _note(f"Visit {number}")) for number in range(count)]
        with monkeypatch.context() as patched:
            patched.setattr(page_lifetimes, "by_path", counted)
            _plan(stored, notes, visibility=_visibility(sources))
        return len(calls)

    assert lookups(2) == lookups(12)

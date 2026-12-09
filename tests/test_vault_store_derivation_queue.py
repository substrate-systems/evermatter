"""A store-mode write holds the vault mutation boundary only for its canonical rows.

OpenSpec make-vault-store-canonical, the derivation queue. The commit stores a page and one
derivation intent for it; the store thread derives the search, identity and graph rows from the
intent after the writing request releases the boundary. The vault is the migration suite's
generated vault in store mode, with the store thread's writer bound.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import threading
import time
from contextlib import ExitStack, closing, nullcontext
from dataclasses import replace
from datetime import timedelta
from itertools import zip_longest
from types import MethodType, SimpleNamespace

import pytest
from test_connector_boundary import PUBLIC_SCOPE, configured_boundary  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import (  # noqa: F401
    bm25_paths,
    planned,
    revision,
    served,
    store_rows,
)

from evermatter import (
    commands,
    delete_directory,
    delete_file,
    epistemic_graph,
    lexstore,
    media_capacity,
    memory_refs,
    mutation_lock,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview, runtime, schema
from evermatter.governance import egress, page_admission, policy
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import (
    derivation,
    derive,
    lineage_bindings,
    lineage_pending,
    lineage_receipts,
    lineage_stage,
    mode,
    name_mention_pass,
    page_lifetimes,
    page_sensitivity,
    projection,
    read,
    rederive,
    sensitivity_flow,
    verify,
    write,
)

SMALL = "Knowledge Base/Notes/Small.md"
LARGE = "Knowledge Base/Notes/Large.md"
SMALL_TEXT = "---\ntitle: Small\ntype: note\n---\n# Small\n\nThe ferry leaves at dawn.\n"
#: 400 units, each with its own link: the page whose rows cost 400 times a small page's.
LARGE_TEXT = "---\ntitle: Large\ntype: note\n---\n# Large\n\n" + "".join(
    f"- [finding] The ferry calls at [[Harbour {number}]] on day {number}.\n"
    for number in range(400)
)
#: A derivation this slow, under the boundary, would show in any hold.
SLOW_DERIVATION_SECONDS = 2.0
#: A hold that grows by less than half the slow derivation did not derive under the boundary.
HOLD_GROWTH_LIMIT_MS = SLOW_DERIVATION_SECONDS * 1000 / 2


@pytest.fixture(autouse=True)
def _reset_managers():
    yield
    writer_lease.reset_managers_for_tests()


def save(root, rel, text):
    """A governed save as the store thread runs it: under the vault mutation boundary."""
    with writer_lease.get_manager().mutation_guard(root, operation="note_save"):
        vault_module.batch_atomic_write(
            [planned(root, rel, text, create_only=True)], vault_root=root, post_commit_fanout=False
        )


def holds(monkeypatch):
    """Each vault boundary hold in milliseconds, as the boundary itself times it."""
    held = []
    real = mutation_lock._record_timing

    def record(coordinator, timing):  # noqa: ANN001, ANN202 - the boundary's own private hook
        if coordinator.kind == mutation_lock.COORDINATOR_VAULT_BOUNDARY:
            held.append(timing["hold_ms"])
        real(coordinator, timing)

    monkeypatch.setattr(mutation_lock, "_record_timing", record)
    return held


def assert_rows_equal_a_cold_derivation(root, tmp_path):
    """The store's derived tables equal a derivation from the pages' files, made from scratch."""
    # The projector's step, run by hand: each stored page becomes its file, with its stored mtime.
    with read.snapshot(root) as view:
        for meta in view.pages():
            target = projection.write_file(root, meta.path, view.page(meta.path).body, durable=False)
            os.utime(target, ns=(meta.mtime_ns, meta.mtime_ns))
    expected = tmp_path / "expected.sqlite"
    verify.derive_expected(root, expected)
    with closing(sqlite3.connect(connection.store_path(root))) as store:
        comparison = verify.compare_tables(store, expected)
    assert comparison.tables, "the comparison must cover tables for this check to mean anything"
    assert comparison.differences == ()


def test_a_governed_write_holds_the_boundary_no_longer_when_its_derivation_is_slow(
    served, monkeypatch  # noqa: F811
):
    """A save whose search and graph rows take seconds to derive: the boundary is free in the
    meantime, and the save still returns with its rows derived."""
    held = holds(monkeypatch)
    delay = [0.0]
    real = lexstore.write_page_rows

    def write_page_rows(*arguments, **keywords):
        time.sleep(delay[0])
        return real(*arguments, **keywords)

    monkeypatch.setattr(lexstore, "write_page_rows", write_page_rows)
    save(served, SMALL, SMALL_TEXT)
    quick = held[-1]
    delay[0] = SLOW_DERIVATION_SECONDS
    save(served, "Knowledge Base/Notes/Slow.md", SMALL_TEXT.replace("Small", "Slow"))
    slow = held[-1]

    assert slow - quick < HOLD_GROWTH_LIMIT_MS, (
        f"the save held the boundary {slow:.0f} ms with a {SLOW_DERIVATION_SECONDS:.0f} s "
        f"derivation, against {quick:.0f} ms with an instant one"
    )
    assert "Knowledge Base/Notes/Slow.md" in bm25_paths(served, "Slow")


def test_a_large_page_runs_as_many_statements_under_the_boundary_as_a_small_one(
    served, writer, monkeypatch  # noqa: F811
):
    """The statements that a save runs while it holds the boundary, for a page of one unit and a
    page of 400 units and 400 links: the canonical rows cost the same for both."""
    coordinator = writer_lease.get_manager()._mutation_coordinator_for(served)
    statements = []

    def trace(statement):
        if coordinator.current_thread_holds_boundary():
            statements.append(statement)

    # The first save after a start also checks the writer's cached schema; this one pays for it.
    save(served, "Knowledge Base/Notes/Warm.md", SMALL_TEXT.replace("Small", "Warm"))
    writer.handle.connection.set_trace_callback(trace)
    try:
        save(served, SMALL, SMALL_TEXT)
        small = list(statements)
        statements.clear()
        save(served, LARGE, LARGE_TEXT)
        large = list(statements)
    finally:
        writer.handle.connection.set_trace_callback(None)
    print(f"statements under the boundary: {len(small)} for one unit, {len(large)} for 400 units and links")

    assert len(large) == len(small), "\n".join(
        f"{one[:70]!r:75} {other[:70]!r}" for one, other in zip_longest(small, large, fillvalue="")
    )
    assert LARGE in bm25_paths(served, "ferry")


def test_a_commit_whose_drain_never_ran_is_derived_at_the_next_start(
    served, writer, monkeypatch, tmp_path  # noqa: F811
):
    """A process that stopped after the commit and before its drain: the intents wait in the
    store, and the next start derives the rows that a cold derivation gives."""
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        save(served, SMALL, SMALL_TEXT.replace("dawn", "[[Alpha]] at dawn"))
    assert store_rows(served, "SELECT path FROM store_derivation_queue") == [(SMALL,)]
    assert bm25_paths(served, "ferry") == []

    derivation.started(served.resolve(), writer)
    derivation.drain(served.resolve(), writer)

    assert store_rows(served, "SELECT path FROM store_derivation_queue") == []
    assert bm25_paths(served, "ferry") == [SMALL]
    assert_rows_equal_a_cold_derivation(served, tmp_path)


class Killed(BaseException):
    """The process stopping mid-transaction: no handler of ordinary errors catches it."""


AMBER = "Knowledge Base/Entities/Libraries/Amber Registry.md"
AMBER_TEXT = b"---\ntitle: Amber Registry\ntype: entity\nentity_type: library\nstatus: active\n---\n"
MENTIONS = "SELECT COUNT(*) FROM graph_edges WHERE origin = 'name_mention'"
WALKS = "SELECT name_key, phase, after FROM graph_name_mention_pass"


def name_amber_in_notes(store_writer, count):
    source = b"---\ntype: insight\n---\n\nAmber Registry replied.\n"
    write.commit(store_writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=tuple(
        write.PagePut(f"Knowledge Base/Notes/Name repair {number:02}.md", source) for number in range(count)
    )))


def queue_amber(store_writer, monkeypatch, raw=AMBER_TEXT):
    """Commit the Entity and leave its derivation queued."""
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        write.commit(store_writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(write.PagePut(AMBER, raw),)))


def test_an_entity_page_that_sets_name_mentions_skip_loses_its_mentions_until_it_sets_it_back(stored, writer, monkeypatch):  # noqa: F811, E501
    """Store mode: the field changes the Entity's names, so the name walk drops and restores its mentions."""
    name_amber_in_notes(writer, 3)
    skipped = AMBER_TEXT.replace(b"active\n", b"active\nname_mentions: skip\n")
    for raw, expected in ((AMBER_TEXT, 3), (skipped, 0), (AMBER_TEXT, 3)):
        queue_amber(writer, monkeypatch, raw)
        derivation.drain(stored, writer)
        assert store_rows(stored, MENTIONS) == [(expected,)]
        assert store_rows(stored, WALKS) == []


def test_an_entity_receipt_completes_before_its_name_walk(stored, writer, monkeypatch):  # noqa: F811
    name_amber_in_notes(writer, 21)
    queue_amber(writer, monkeypatch)
    receipt = (AMBER, revision(stored))
    with writer.handle.transaction() as tx:
        lineage_receipts.track(tx, [receipt])

    with monkeypatch.context() as patch:
        patch.setattr(derivation, "_walk_name_mentions", lambda *_args: False)
        derivation.drain(stored, writer)
    head = revision(stored)
    with closing(connection.open_reader(connection.store_path(stored))) as reader:
        assert not derivation.holds_back(reader, head)
        assert lineage_receipts.complete(reader, [receipt])
        figures = derivation.figures(reader)
    assert (figures["derived_pending"], figures["name_changes_pending"]) == (0, 1)
    assert store_rows(stored, MENTIONS) == [(20,)]

    derivation.drain(stored, writer)
    with closing(connection.open_reader(connection.store_path(stored))) as reader:
        assert derivation.figures(reader)["name_changes_pending"] == 0
    assert store_rows(stored, MENTIONS) == [(21,)]


def test_an_entity_reports_its_mention_list_pending_until_its_name_walk_ends(stored, writer, monkeypatch):  # noqa: F811
    name_amber_in_notes(writer, 21)
    queue_amber(writer, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "_walk_name_mentions", lambda *_args: False)
        derivation.drain(stored, writer)

    building = commands.op_list_inbound_links(stored, target=AMBER, limit=64)["derived_mentions"]
    assert (building["status"], len(building["mentions"])) == ("pending", 20)
    assert building["outcome"] == epistemic_graph.NAME_MENTIONS_PENDING_OUTCOME

    derivation.drain(stored, writer)
    built = commands.op_list_inbound_links(stored, target=AMBER, limit=64)["derived_mentions"]
    assert (built["status"], len(built["mentions"])) == ("available", 21)
    assert "outcome" not in built


def test_an_entity_whose_name_walk_fails_reports_its_mention_list_incomplete(stored, writer, monkeypatch):  # noqa: F811
    """A walk stopped at a failing page read as `pending`, the state of a walk that is still making progress."""
    name_amber_in_notes(writer, 21)
    queue_amber(writer, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "_walk_name_mentions", lambda *_args: False)
        derivation.drain(stored, writer)
    assert commands.op_list_inbound_links(stored, target=AMBER, limit=64)["derived_mentions"]["status"] == "pending"

    real = derive._Derivation._graph_page

    def graph_page(self, rel):
        if rel.startswith("Knowledge Base/Notes/Name repair"):
            raise RuntimeError("the page broke")
        return real(self, rel)

    monkeypatch.setattr(derive._Derivation, "_graph_page", graph_page)
    derivation.drain(stored, writer)

    failing = commands.op_list_inbound_links(stored, target=AMBER, limit=64)["derived_mentions"]
    assert (failing["status"], len(failing["mentions"])) == ("incomplete", 20)
    assert failing["outcome"] == epistemic_graph.NAME_MENTIONS_INCOMPLETE_OUTCOME


def test_a_restarted_walk_reads_incomplete_until_it_passes_the_page_that_failed(stored, writer, monkeypatch):  # noqa: F811
    """A restart sends a failed walk back to its first page. A step there that succeeded over pages that
    had never failed cleared the failed attempts, so the list read `pending` before the walk was back at
    the failing page: a withheld Entity's edit changed what a reader of the visible Entity heard. The walk
    marked the failure where the failed step started, so deleted pages that moved the later steps'
    boundaries let a step end past that mark short of the failing page."""
    name_amber_in_notes(writer, 65)
    queue_amber(writer, monkeypatch)
    broken = {"Knowledge Base/Notes/Name repair 30.md"}
    real = derive._Derivation._graph_page

    def graph_page(self, rel):
        if rel in broken:
            raise RuntimeError("the page broke")
        return real(self, rel)

    monkeypatch.setattr(derive._Derivation, "_graph_page", graph_page)
    frozen = derivation._now()
    monkeypatch.setattr(derivation, "_now", lambda: frozen)
    derivation.drain(stored, writer)
    assert [attempts for (attempts,) in store_rows(stored, "SELECT attempts FROM graph_name_mention_pass")] == [1]

    def status():
        return commands.op_list_inbound_links(stored, target=AMBER, limit=64)["derived_mentions"]["status"]

    def one_step():
        # The store thread runs one walk step per stretch.
        derivation.drain(stored, writer, deadline=time.monotonic() + 600)
        return status()

    # Five deleted pages move where the walk's later steps end.
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", deletes=tuple(
        write.PageDelete(f"Knowledge Base/Notes/Name repair {number:02}.md") for number in range(5)
    )))
    # A withheld Entity takes the name as an alias, and its commit restarts the key's walk.
    with writer.handle.transaction() as tx:
        name_mention_pass.restart(tx, {"Knowledge Base/Entities/Organizations/Quarry Office.md": {
            "amber registry": {"Amber Registry"},
        }})
    # The recorded pages and the candidates short of the failing page, then the failing step again.
    assert [status(), one_step(), one_step()] == ["incomplete"] * 3
    assert [attempts for (attempts,) in store_rows(stored, "SELECT attempts FROM graph_name_mention_pass")] == [2]

    broken.clear()
    later = frozen + timedelta(seconds=derivation.RETRY_SECONDS * 8)
    monkeypatch.setattr(derivation, "_now", lambda: later)
    assert one_step() == "pending"
    derivation.drain(stored, writer)
    assert status() == "available"


def test_a_failed_walk_steps_alone_only_while_it_waits_to_retry(stored, writer, monkeypatch):  # noqa: F811
    """A walk that had failed stepped alone until it got past its failing page. After a restart sent it back
    to its first page, with that page healed, every walk that sorts after it stood still meanwhile."""
    zinc = "Knowledge Base/Entities/Organizations/Zinc Works.md"
    name_amber_in_notes(writer, 3)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=tuple(
        write.PagePut(f"Knowledge Base/Notes/Zinc report {number:02}.md", b"---\ntype: insight\n---\n\nZinc Works shipped.\n")
        for number in range(65)
    )))
    queue_amber(writer, monkeypatch)
    derivation.drain(stored, writer)
    # Zinc Works' walk stops after the step that its own commit runs.
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "_walk_name_mentions", lambda *_args: False)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(write.PagePut(
            zinc, b"---\ntitle: Zinc Works\ntype: entity\nentity_type: organization\nstatus: active\n---\n",
        ),)))

    def walk(key):
        return store_rows(stored, "SELECT phase, after, attempts FROM graph_name_mention_pass WHERE name_key = ?", key)

    def one_step():
        derivation.drain(stored, writer, deadline=time.monotonic() + 600)

    def failed_amber(**fields):
        # Amber Registry's walk failed in a step that would have ended at its last recorded page.
        with writer.handle.transaction() as tx:
            name_mention_pass.store(tx, [name_mention_pass.Walk(
                "amber registry", frozenset({AMBER}), spellings=frozenset({"Amber Registry"}), attempts=1,
                failed_at=(name_mention_pass.RECORDED, "Knowledge Base/Notes/Name repair 02.md"), **fields,
            )], ())

    # A restart sent the walk back to its first page, and the page has healed.
    failed_amber()
    waiting = walk("zinc works")
    one_step()
    assert walk("amber registry") == []
    assert walk("zinc works") != waiting

    # A walk whose page still fails steps alone when its retry comes, also after a store start.
    real = derive._Derivation._graph_page

    def graph_page(self, rel):
        if rel == "Knowledge Base/Notes/Name repair 01.md":
            raise RuntimeError("the page broke")
        return real(self, rel)

    monkeypatch.setattr(derive._Derivation, "_graph_page", graph_page)
    failed_amber(retry_at=derivation._stamp(derivation._now() - timedelta(seconds=1)))
    waiting = walk("zinc works")
    one_step()
    derivation.started(stored, writer)
    one_step()
    assert [attempts for _phase, _after, attempts in walk("amber registry")] == [3]
    assert walk("zinc works") == waiting


@pytest.mark.parametrize("restarted", [False, True])
def test_a_walk_is_never_charged_for_a_page_that_another_walk_failed_on(stored, writer, monkeypatch, restarted):  # noqa: F811
    """A failed step counted an attempt against every walk in it, also a walk that never reached the failing
    page: another Entity's list read `incomplete` and waited out a backoff. It happened on a walk's first
    failure, and when a withheld Entity's restart sent a walk that had failed back into the shared steps."""
    zinc = "Knowledge Base/Entities/Organizations/Zinc Works.md"
    name_amber_in_notes(writer, 45)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=tuple(
        write.PagePut(f"Knowledge Base/Notes/Zinc report {number:02}.md", b"---\ntype: insight\n---\n\nZinc Works shipped.\n")
        for number in range(60)
    )))
    # Both Entities' own batch runs the first step of their walks.
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "_walk_name_mentions", lambda *_args: False)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
            write.PagePut(AMBER, AMBER_TEXT),
            write.PagePut(zinc, b"---\ntitle: Zinc Works\ntype: entity\nentity_type: organization\nstatus: active\n---\n"),
        )))
    if restarted:
        with writer.handle.transaction() as tx:
            # Amber Registry's walk had failed, and a withheld Entity that takes its name restarts it.
            [amber] = name_mention_pass.for_keys(tx, ["amber registry"])
            name_mention_pass.store(tx, [replace(amber, attempts=1, failed_at=name_mention_pass.END)], ())
            name_mention_pass.restart(tx, {"Knowledge Base/Entities/Organizations/Quarry Office.md": {
                "amber registry": {"Amber Registry"},
            }})
    real = derive._Derivation._graph_page

    def graph_page(self, rel):
        if rel == "Knowledge Base/Notes/Name repair 30.md":
            raise RuntimeError("the page broke")
        return real(self, rel)

    monkeypatch.setattr(derive._Derivation, "_graph_page", graph_page)
    # No retry falls due: each walk is charged only for what it met in this drain.
    frozen = derivation._now()
    monkeypatch.setattr(derivation, "_now", lambda: frozen)
    derivation.drain(stored, writer)

    assert store_rows(stored, "SELECT name_key, attempts FROM graph_name_mention_pass") == [
        ("amber registry", 2 if restarted else 1),
    ]
    assert commands.op_list_inbound_links(stored, target=zinc, limit=64)["derived_mentions"]["status"] == "available"


def test_name_walk_survives_an_interrupted_step(stored, writer, monkeypatch):  # noqa: F811
    name_amber_in_notes(writer, 21)
    queue_amber(writer, monkeypatch)
    real = derive.resume_name_mentions

    def interrupted(*args, **kwargs):
        real(*args, **kwargs)
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(derive, "resume_name_mentions", interrupted)
        with pytest.raises(Killed):
            derivation.drain(stored, writer)
    assert store_rows(stored, MENTIONS) == [(20,)]
    assert store_rows(stored, "SELECT path FROM store_derivation_queue") == []
    assert [key for key, _phase, _after in store_rows(stored, WALKS)] == ["amber registry"]

    queue_amber(writer, monkeypatch, AMBER_TEXT.replace(b"active", b"retired"))
    derivation.started(stored, writer)
    derivation.drain(stored, writer)
    assert store_rows(stored, MENTIONS) == [(0,)]
    assert store_rows(stored, WALKS) == []
    assert store_rows(stored, "SELECT path FROM store_derivation_queue") == []


def test_an_entity_edit_that_keeps_its_names_keeps_its_walk(stored, writer, monkeypatch):  # noqa: F811
    name_amber_in_notes(writer, 45)
    queue_amber(writer, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "_walk_name_mentions", lambda *_args: False)
        derivation.drain(stored, writer)
        walked = store_rows(stored, WALKS)
        assert walked and walked[0][2]

        queue_amber(writer, monkeypatch, AMBER_TEXT + b"\nA body-only edit.\n")
        assert store_rows(stored, WALKS) == walked
        derivation.drain(stored, writer)
    assert store_rows(stored, MENTIONS) == [(40,)]

    derivation.drain(stored, writer)
    assert store_rows(stored, MENTIONS) == [(45,)]
    assert store_rows(stored, WALKS) == []


def test_an_entity_create_during_the_owner_pass_keeps_the_pass_cursor(stored, writer, monkeypatch):  # noqa: F811
    """An upgraded store with steady Entity edits: each one restarted the pass, which never finished."""
    name_amber_in_notes(writer, 21)
    monkeypatch.setattr(rederive, "BATCH_PAGES", 4)
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE store_meta SET value = '10' WHERE key = ?", (rederive.OWNER_SCHEMA,))
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    assert rederive.settle(stored, writer) == rederive.ADVANCED
    cursor = store_rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS)
    assert cursor

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(write.PagePut(AMBER, AMBER_TEXT),)))
    assert store_rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.PASS) == cursor

    for _ in range(20):
        if rederive.settle(stored, writer) in (rederive.DONE, rederive.IDLE):
            break
    derivation.drain(stored, writer)
    assert store_rows(stored, WALKS) == []
    assert store_rows(stored, MENTIONS) == [(21,)]
    assert mode.status(stored)["registry"] == rederive.CURRENT


def test_an_entity_created_before_the_upgrade_pass_reaches_every_note_naming_it(stored, writer):  # noqa: F811
    """A store at the previous owner version has no walk table. The Entity create left the cached
    name index in place, so the next note and the pass derived without the new name."""
    name_amber_in_notes(writer, 1)
    with writer.handle.transaction() as tx:
        tx.execute("DROP TABLE graph_name_mention_pass")
        tx.execute("DROP TABLE graph_name_mention_pass_entities")
        tx.execute("UPDATE store_meta SET value = '10' WHERE key = ?", (rederive.OWNER_SCHEMA,))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(write.PagePut(AMBER, AMBER_TEXT),)))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(write.PagePut(
        "Knowledge Base/Notes/Name repair later.md", b"---\ntype: insight\n---\n\nAmber Registry wrote back.\n",
    ),)))

    for _ in range(20):
        if rederive.settle(stored, writer) in (rederive.DONE, rederive.IDLE):
            break
    assert store_rows(stored, "SELECT value FROM store_meta WHERE key = ?", rederive.OWNER_SCHEMA) == [
        (str(rederive.OWNER_SCHEMA_VERSION),)
    ]
    assert store_rows(stored, MENTIONS) == [(2,)]


def test_a_name_walk_whose_page_keeps_failing_holds_back_no_other_walk(stored, writer, monkeypatch):  # noqa: F811
    """The step ran both walks in one transaction, and each failure set the same retry on both."""
    cobalt = "Knowledge Base/Entities/Libraries/Cobalt Registry.md"
    # The last page, which the first step of the walks leaves to the later steps.
    failing = "Knowledge Base/Notes/Cobalt 20.md"
    name_amber_in_notes(writer, 21)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=tuple(
        write.PagePut(f"Knowledge Base/Notes/Cobalt {number:02}.md", b"---\ntype: insight\n---\n\nCobalt Registry replied.\n")
        for number in range(21)
    )))
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
            write.PagePut(AMBER, AMBER_TEXT),
            write.PagePut(cobalt, AMBER_TEXT.replace(b"Amber", b"Cobalt")),
        )))
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "_walk_name_mentions", lambda *_args: False)
        derivation.drain(stored, writer)
    assert store_rows(stored, MENTIONS) == [(20,)]

    real = derive._Derivation._graph_page

    def graph_page(self, rel):
        if rel == failing:
            raise RuntimeError("the page broke")
        return real(self, rel)

    monkeypatch.setattr(derive._Derivation, "_graph_page", graph_page)
    derivation.drain(stored, writer)
    later = derivation._now() + timedelta(seconds=derivation.RETRY_SECONDS * 4)
    monkeypatch.setattr(derivation, "_now", lambda: later)
    derivation.drain(stored, writer)

    assert store_rows(stored, f"{MENTIONS} AND source_path LIKE 'Knowledge Base/Notes/Name repair%'") == [(21,)]
    assert [key for key, _phase, _after in store_rows(stored, WALKS)] == ["cobalt registry"]


def test_an_entity_whose_name_candidate_always_fails_lands_its_own_rows_on_its_retry(stored, writer, monkeypatch):  # noqa: F811
    failing = "Knowledge Base/Notes/Name repair 00.md"
    name_amber_in_notes(writer, 3)
    queue_amber(writer, monkeypatch)
    real = derive._Derivation._graph_page

    def graph_page(self, rel):
        if rel == failing:
            raise RuntimeError("the page broke")
        return real(self, rel)

    monkeypatch.setattr(derive._Derivation, "_graph_page", graph_page)
    # A retry time is stamped to the whole second, so on a running clock the retry can fall due inside this drain.
    frozen = derivation._now()
    monkeypatch.setattr(derivation, "_now", lambda: frozen)
    derivation.drain(stored, writer)
    assert store_rows(stored, "SELECT attempts FROM store_derivation_queue WHERE path = ?", AMBER) == [(1,)]

    later = frozen + timedelta(seconds=derivation.RETRY_SECONDS * 4)
    monkeypatch.setattr(derivation, "_now", lambda: later)
    derivation.drain(stored, writer)

    assert store_rows(stored, "SELECT path FROM store_derivation_queue") == []
    assert store_rows(stored, "SELECT COUNT(*) FROM graph_nodes WHERE path = ?", AMBER) == [(1,)]
    # The walk stops at the failing page and retries alone, as a failed intent does.
    assert store_rows(stored, "SELECT name_key, attempts > 0 FROM graph_name_mention_pass") == [("amber registry", 1)]


def test_an_owner_connections_read_that_the_budget_stops_reads_as_truncated_in_store_mode(served, writer, monkeypatch):  # noqa: F811
    """A bound store filters the owner's reads too, so a mark withheld from every filtered read left the
    owner's task leads without `links_truncated` when the read budget stopped the seek of their mentions."""
    from evermatter import request_budget, working_set
    from evermatter.governance import egress
    from evermatter.governance.principal import RequestPrincipal, request_scope

    entity = "Knowledge Base/Entities/Libraries/Flint Registry.md"
    notes = [f"Knowledge Base/Notes/Registry use {number}.md" for number in range(3)]
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
        write.PagePut(entity, b"---\ntitle: Flint Registry\ntype: entity\nentity_type: library\nstatus: active\n---\n"),
        *(write.PagePut(note, b"---\ntype: insight\n---\n\nFlint Registry logged the change.\n") for note in notes),
    )))
    by_path = {path: SimpleNamespace(status="active", ref=path, title=path) for path in (entity, *notes)}
    real = epistemic_graph._derived_neighbour_pages

    def budget_runs_out_inbound(conn, direction, *args, **kwargs):
        if direction == "inbound":
            raise request_budget.ReadBudgetExhausted
        return real(conn, direction, *args, **kwargs)

    monkeypatch.setattr(epistemic_graph, "_derived_neighbour_pages", budget_runs_out_inbound)

    def marks():
        visible = egress.restricted_release_filter(served)
        truncated: set[str] = set()
        working_set.read_connections(served, [entity], by_path=by_path, visible=visible, per_seed=1, truncated=truncated)
        return visible is not None, truncated

    assert marks() == (True, {entity})
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        assert marks() == (True, set())


@pytest.mark.parametrize("rename_title", [False, True])
def test_a_hub_edit_resumes_both_fragment_projections_after_an_interrupted_batch(
    served, writer, monkeypatch, tmp_path, rename_title,  # noqa: F811
):
    hub = "Knowledge Base/Notes/Signal Hub.md"
    hub_text = "---\ntitle: Signal Hub\ntype: note\n---\n# Signal Hub\n\n- [rule] A signal. ^old\n"
    for index in range(5):
        path = f"Knowledge Base/Notes/Signal Reader {index}.md"
        save(served, path, f"# Signal Reader {index}\n\n[[Signal Hub#^old]]\n\n"
             "## Claim\n- relations: supports: [[Signal Hub#^old]]\n\nThe light is visible.\n")
    save(served, hub, hub_text)
    derivation.drain(served, writer)
    landed = """
        SELECT COUNT(*) FROM graph_unit_links
        WHERE target_path = ? AND resolution = 'unit'
    """
    typed = """
        SELECT COUNT(*) FROM graph_edges
        WHERE dst_page_key = ? AND json_extract(metadata, '$.fragment_resolution') = 'unit'
    """
    assert store_rows(served, landed, hub) == [(10,)]
    assert store_rows(served, typed, f"file:{hub}") == [(5,)]

    edited_text = hub_text.replace("^old", "^new")
    if rename_title:
        edited_text = edited_text.replace("title: Signal Hub", "title: Renamed Hub")
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        with writer_lease.get_manager().mutation_guard(served):
            vault_module.batch_atomic_write(
                [planned(served, hub, edited_text, create_only=False)],
                vault_root=served, post_commit_fanout=False,
            )
    [original] = store_rows(served, "SELECT path, revision FROM store_derivation_queue")
    with derivation.scope(served), writer.handle.transaction() as tx:
        lineage_receipts.create_schema(tx)
        lineage_receipts.track(tx, [original])
    real = derive.resume_dependencies

    def interrupted(*args, **kwargs):
        real(*args, **kwargs)
        raise Killed

    monkeypatch.setattr(derivation, "BATCH_PAGES", 2)
    with monkeypatch.context() as patch:
        patch.setattr(derive, "resume_dependencies", interrupted)
        with pytest.raises(Killed):
            derivation.drain(served, writer)

    assert store_rows(served, "SELECT path FROM store_derivation_queue") == [(hub,)]
    assert store_rows(served, "SELECT path FROM graph_dependency_pass") == [(hub,)]
    assert not lineage_receipts.complete(writer.connection, [original])
    assert store_rows(served, landed, hub) == [(6,)]
    assert store_rows(served, typed, f"file:{hub}") == [(3,)]
    if rename_title:
        # The new receipt still owns links to the title dropped by the interrupted receipt.
        with monkeypatch.context() as patch:
            patch.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
            with writer_lease.get_manager().mutation_guard(served):
                vault_module.batch_atomic_write(
                    [planned(served, hub, edited_text.replace("^new", "^newer"), create_only=False)],
                    vault_root=served, post_commit_fanout=False,
                )
        [successor] = store_rows(served, "SELECT path, revision FROM store_derivation_queue")
        assert successor[1] > original[1]
        assert not lineage_receipts.complete(writer.connection, [original])
    derivation.started(served, writer)
    derivation.drain(served, writer)
    assert store_rows(served, "SELECT path FROM graph_dependency_pass") == []
    assert store_rows(served, "SELECT path FROM store_derivation_queue") == []
    assert store_rows(served, landed, hub) == [(0,)]
    assert store_rows(served, typed, f"file:{hub}") == [(0,)]
    assert lineage_receipts.complete(writer.connection, [original])
    if rename_title:
        assert lineage_receipts.complete(writer.connection, [successor])
    assert_rows_equal_a_cold_derivation(served, tmp_path)


def test_a_finished_queue_item_waits_for_its_shared_lookup_owner(
    served, writer, monkeypatch  # noqa: F811
):
    first = "Knowledge Base/Notes/Harbour A.md"
    second = "Knowledge Base/Notes/Harbour B.md"
    shared = "---\ntitle: Shared Harbour\ntype: note\n---\n# Shared Harbour\n"
    save(served, first, shared)
    save(served, second, shared)
    for index in range(5):
        save(served, f"Knowledge Base/Notes/Sailor {index}.md", "# Sailing\n\n[[Shared Harbour]]\n")
    derivation.drain(served, writer)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        with writer_lease.get_manager().mutation_guard(served):
            vault_module.batch_atomic_write(
                [planned(served, first, shared.replace("Shared Harbour", "North Harbour"), create_only=False),
                 planned(served, second, shared.replace("Shared Harbour", "South Harbour"), create_only=False)],
                vault_root=served, post_commit_fanout=False,
            )
    original, dependent = store_rows(served, "SELECT path, revision FROM store_derivation_queue ORDER BY path")
    assert original[0] == first and dependent[0] == second
    with derivation.scope(served), writer.handle.transaction() as tx:
        lineage_receipts.create_schema(tx)
        lineage_receipts.track(tx, [dependent])

    def stop_continuation(*_args, **_kwargs):
        raise Killed

    monkeypatch.setattr(derivation, "BATCH_PAGES", 2)
    with monkeypatch.context() as patch:
        patch.setattr(derive, "resume_dependencies", stop_continuation)
        with pytest.raises(Killed):
            derivation.drain(served, writer)
    assert store_rows(served, "SELECT path, revision FROM store_derivation_queue") == [original]
    assert not lineage_receipts.complete(writer.connection, [dependent])

    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        with writer_lease.get_manager().mutation_guard(served):
            vault_module.batch_atomic_write(
                [planned(served, first, shared.replace("Shared Harbour", "East Harbour"), create_only=False)],
                vault_root=served, post_commit_fanout=False,
            )
    [successor] = store_rows(served, "SELECT path, revision FROM store_derivation_queue")
    assert successor[0] == first and successor[1] > original[1]
    assert not lineage_receipts.complete(writer.connection, [dependent])

    derivation.started(served, writer)
    derivation.drain(served, writer)
    assert store_rows(served, "SELECT path FROM store_derivation_queue") == []
    assert lineage_receipts.complete(writer.connection, [dependent, original, successor])


@pytest.mark.parametrize("replace_before_drain", [False, True])
def test_canonical_write_binds_the_sealed_intent_to_its_actual_graph_revision(
    served, writer, monkeypatch, replace_before_drain  # noqa: F811
):
    prep = lineage_pending.Preparation(0, "alpha-lineage-edit")
    with derivation.scope(served), writer.handle.transaction() as tx:
        lineage_receipts.create_schema(tx)
        lineage_pending.create_schema(tx)
        lineage_pending.begin_preparation(tx, prep)
        lineage_pending.stage_members(tx, prep, ["alpha"])
        lineage_pending.stage_commit_work(tx, prep, [ALPHA])
        assert lineage_pending.advance_preparation(tx, prep)

    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        with writer_lease.get_manager().mutation_guard(served):
            with pytest.raises(OpError, match="does not match the graph work") as refused:
                write.commit(writer, write.StoreChange(
                    write.Origin.GOVERNED, "different page", puts=(write.PagePut(SMALL, SMALL_TEXT.encode()),),
                    lineage_preparation=prep,
                ))
            assert refused.value.code == write.CONFLICT
        with read.snapshot(served) as view:
            assert view.page(SMALL) is None
            assert lineage_pending.pending_members(view.connection, ["alpha"]) == frozenset()
        with writer_lease.get_manager().mutation_guard(served):
            committed = write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "edit source", puts=(write.PagePut(ALPHA, b"# Alpha\n\nCurrent content.\n"),),
                lineage_preparation=prep,
            ))
        original = (ALPHA, committed.revision)
        assert store_rows(served, "SELECT path, revision FROM store_derivation_queue") == [original]
        with read.snapshot(served) as view:
            assert lineage_pending.pending_members(view.connection, ["alpha", "unrelated"]) == {"alpha"}
        if replace_before_drain:
            with writer_lease.get_manager().mutation_guard(served):
                changed = write.commit(writer, write.StoreChange(
                    write.Origin.GOVERNED, "edit source again", puts=(write.PagePut(ALPHA, b"# Alpha\n\nLater.\n"),),
                ))
            assert store_rows(served, "SELECT path, revision FROM store_derivation_queue") == [(ALPHA, changed.revision)]

    with derivation.scope(served), writer.handle.transaction() as tx:
        assert lineage_pending.prove_work(tx, prep.generation).proved == 0
    derivation.drain(served, writer)
    assert lineage_receipts.complete(writer.connection, [original])
    assert store_rows(served, "SELECT path FROM lineage_intent_work WHERE generation = ?", prep.generation) == []


def test_staging_keeps_exact_preexisting_graph_work_when_its_queue_row_is_replaced(
    served, writer, monkeypatch  # noqa: F811
):
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        with writer_lease.get_manager().mutation_guard(served):
            first = write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "edit source", puts=(write.PagePut(ALPHA, b"# Alpha\n\nFirst edit.\n"),),
            ))
        original = (ALPHA, first.revision)
        prep = lineage_pending.Preparation(0, "reuse-existing-graph-work")
        with derivation.scope(served), writer.handle.transaction() as tx:
            lineage_receipts.create_schema(tx)
            lineage_pending.create_schema(tx)
            lineage_pending.begin_preparation(tx, prep)
            # A live write holds the slot, as lineage_stage leaves it, so no later write discards it.
            lineage_pending.touch(tx, prep, lineage_stage.TENURE, 1e18)
            lineage_pending.stage_members(tx, prep, ["citer"])
            with pytest.raises(lineage_pending.PreparationChanged, match="no queue entry or receipt"):
                lineage_pending.stage_work(tx, prep, [(ALPHA, first.revision + 1)])
            lineage_pending.stage_work(tx, prep, [original])

        with writer_lease.get_manager().mutation_guard(served):
            replaced = write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "edit source again", puts=(write.PagePut(ALPHA, b"# Alpha\n\nNext edit.\n"),),
            ))
        successor = (ALPHA, replaced.revision)
        assert store_rows(served, "SELECT path, revision FROM store_derivation_queue") == [successor]

    with derivation.scope(served), writer.handle.transaction() as tx:
        assert lineage_pending.advance_preparation(tx, prep)
        lineage_pending.activate(tx, prep)
        assert lineage_pending.prove_work(tx, prep.generation).proved == 0
    derivation.drain(served, writer)
    assert lineage_receipts.complete(writer.connection, [original, successor])
    assert store_rows(served, "SELECT path FROM lineage_intent_work WHERE generation = ?", prep.generation) == []


def test_lineage_drain_resumes_overlapping_intents_while_an_older_receipt_stalls(
    served, writer, monkeypatch  # noqa: F811
):
    source, stalled, a, b, independent = (
        f"Knowledge Base/Notes/{name}.md" for name in ("Seed", "Stalled", "First", "Second", "Independent")
    )
    paths = source, stalled, a, b, independent
    labelled = b"---\ntype: note\nsensitivity: [health]\n---\n# Seed\n"
    neutral = b"---\ntype: note\n---\n# Note\n"
    with writer_lease.get_manager().mutation_guard(served):
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "create pages", puts=tuple(
            write.PagePut(path, labelled if path == source else neutral) for path in paths
        )))
    with read.snapshot(served) as view:
        identities = {path: page.identity for path, page in page_lifetimes.by_path(view.connection, paths).items()}
        seed = (source, identities[source])
        assert page_sensitivity.current(view.connection, [seed])[seed].classes.effective == {"health"}

    def commit_lineage(active, base, path, targets=()):
        prep = lineage_pending.Preparation(base, f"edit-{base}")
        changes = [lineage_bindings.Change(lineage_bindings.Binding(
            identities[path], f"source-{position}", identities[target],
        )) for position, target in enumerate(targets)]
        with derivation.scope(served), active.handle.transaction() as tx:
            lineage_pending.begin_preparation(tx, prep)
            lineage_pending.stage_members(tx, prep, [identities[path]])
            lineage_pending.stage_bindings(tx, prep, changes)
            lineage_pending.stage_commit_work(tx, prep, [path])
        for _ in range(2 * len(paths)):
            with derivation.scope(served), active.handle.transaction() as tx:
                if lineage_pending.advance_preparation(tx, prep):
                    break
        else:
            pytest.fail("The synthetic affected set did not seal.")
        with writer_lease.get_manager().mutation_guard(served):
            write.commit(active, write.StoreChange(
                write.Origin.GOVERNED, "edit note", puts=(write.PagePut(path, neutral + f"\nEdit {base}.\n".encode()),),
                lineage_preparation=prep,
            ))

    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
        commit_lineage(writer, 0, stalled)
        commit_lineage(writer, 1, a, (source, b))
        commit_lineage(writer, 2, b, (a,))
        commit_lineage(writer, 3, independent, (source,))

    monkeypatch.setattr(derivation, "BATCH_PAGES", 2)
    targets = [(path, identities[path]) for path in (a, b, independent)]
    real_derive = derive.derive_paths

    def fail_old(*args, **kwargs):
        if stalled in kwargs.get("written", ()):
            raise RuntimeError("The older graph receipt is stalled.")
        return real_derive(*args, **kwargs)

    def stop_calculation(_flow):
        raise Killed

    # Give the store thread one calculation slice per checkout without starting a second owner thread.
    def one_slice(root, active, **_options):
        with derivation.scope(root):
            assert derivation._lineage(active).advance(active)
        return derivation.Drained(cut=True)

    server = SimpleNamespace(
        root=served, runtime=writer.handle, _idle_released=lambda: False, _requests=(), _slice_cut=False,
        _slice_ended=0.0, _derivation_tenure=None, _derive_failing=False,
        _competing_maintenance=lambda _site, **_marks: nullcontext(),
    )
    # The thread's own rule; with no queued request it never serves the queue before a slice.
    server._serves_queue_first = MethodType(runtime.StoreServer._serves_queue_first, server)
    retry_at = derivation._stamp(derivation._now() + timedelta(days=1))
    with monkeypatch.context() as sliced:
        sliced.setattr(derivation, "drain", one_slice)
        derivation.owe(served)
        runtime.StoreServer._derive_owed(server)
        assert not server._derive_failing
        with derivation.scope(served), writer.handle.transaction() as tx:
            tx.execute("UPDATE store_derivation_queue SET retry_at = ? WHERE path = ?", (retry_at, stalled))
        runtime.StoreServer._derive_owed(server)
        assert not server._derive_failing
        assert store_rows(served, "SELECT retry_at FROM store_derivation_queue WHERE path = ?", stalled) == [(retry_at,)]
        with derivation.scope(served), writer.handle.transaction() as tx:
            tx.execute("UPDATE store_derivation_queue SET retry_at = NULL WHERE path = ?", (stalled,))

    with ExitStack() as restart, read.snapshot(served) as pinned:
        pinned_revision = pinned.revision
        assert page_sensitivity.current(pinned.connection, targets) == {}
        with monkeypatch.context() as patch:
            patch.setattr(derive, "derive_paths", fail_old)
            with patch.context() as interruption:
                interruption.setattr(sensitivity_flow.Flow, "advance", stop_calculation)
                with pytest.raises(Killed):
                    derivation.drain(served, writer)
            [[graph_revision]] = store_rows(served, "SELECT revision FROM store_mode")
            assert graph_revision > pinned_revision
            database = writer.handle.path
            writer.handle.close()
            reopened = restart.enter_context(connection.open_writer(database, lease_check=lambda: True))
            resumed = type(writer)(served, reopened)
            restart.enter_context(preview.producing(served, resumed))
            derivation.started(served, resumed)
            derivation.drain(served, resumed)

            with read.snapshot(served, join_request=False) as current:
                assert current.revision > graph_revision
                proved = page_sensitivity.current(current.connection, targets)
                assert {key: value.classes.effective for key, value in proved.items()} == dict.fromkeys(targets, {"health"})
                assert lineage_pending.pending_members(current.connection, [identities[stalled]]) == {identities[stalled]}
                assert current.connection.execute("SELECT generation, watermark FROM lineage_head").fetchone() == (4, 0)
            assert page_sensitivity.current(pinned.connection, targets) == {}

        derivation.started(served, resumed)
        derivation.drain(served, resumed)
        assert store_rows(served, "SELECT generation, watermark FROM lineage_head") == [(4, 4)]
        commit_lineage(resumed, 4, source)
        derivation.drain(served, resumed)
        with read.snapshot(served, join_request=False) as view:
            proved = page_sensitivity.current(view.connection, targets)
            assert {key: value.classes.effective for key, value in proved.items()} == dict.fromkeys(targets, frozenset())
            assert view.connection.execute("SELECT generation, watermark FROM lineage_head").fetchone() == (5, 5)


def test_a_drain_stopped_inside_its_transaction_leaves_its_intents_for_the_next_start(
    served, writer, monkeypatch, tmp_path  # noqa: F811
):
    """A process that stopped while it derived a batch of two pages: the batch rolls back whole,
    and the next start derives the rows that a cold derivation gives."""
    real = lexstore.write_page_rows
    calls = []

    def stop_at_the_second_page(*arguments, **keywords):
        calls.append(1)
        if len(calls) == 2:
            raise Killed
        return real(*arguments, **keywords)

    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        with writer_lease.get_manager().mutation_guard(served, operation="note_save"):
            vault_module.batch_atomic_write(
                [
                    planned(served, SMALL, SMALL_TEXT, create_only=True),
                    planned(served, LARGE, SMALL_TEXT.replace("Small", "Large"), create_only=True),
                ],
                vault_root=served,
                post_commit_fanout=False,
            )
    with monkeypatch.context() as patch:
        patch.setattr(lexstore, "write_page_rows", stop_at_the_second_page)
        with pytest.raises(Killed):
            derivation.drain(served.resolve(), writer)
    assert sorted(store_rows(served, "SELECT path FROM store_derivation_queue")) == [
        (LARGE,),
        (SMALL,),
    ]
    assert bm25_paths(served, "ferry") == []

    derivation.started(served.resolve(), writer)
    derivation.drain(served.resolve(), writer)

    assert sorted(bm25_paths(served, "ferry")) == sorted([SMALL, LARGE])
    assert_rows_equal_a_cold_derivation(served, tmp_path)


def test_a_write_can_cite_the_source_that_the_write_before_it_created(served, source_schema):  # noqa: F811
    """Two saves back to back, the second citing the first's Source by its reference: the citation
    resolves through identity rows, which the first save derived before it returned."""
    from evermatter import add, commands

    with writer_lease.get_manager().mutation_guard(served):
        source = add.add(
            served,
            source_schema,
            title="Ferry timetable",
            content="The ferry leaves at dawn and returns at dusk.\n",
            source_type="session",
        )
    cited = commands.op_remember(
        served,
        title="Ferry finding",
        status="draft",
        content="## Observations\n\n- [finding] The ferry returns at dusk.\n",
        summary="A finding that cites the timetable.",
        sources=[source.ref],
    )

    assert cited["path"] in bm25_paths(served, "dusk")
    assert store_rows(served, "SELECT path FROM store_derivation_queue") == []


def test_a_reader_whose_snapshot_holds_underived_pages_is_told_so(served, writer, monkeypatch):  # noqa: F811
    """A search that runs while the store thread still derives a save's rows: it serves what the
    rows hold and says that recent pages lag, with counts and no path."""
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        save(served, SMALL, SMALL_TEXT)

    behind = read.request_registry_notice(served)
    assert behind is not None and "not yet in the search" in behind["notice"]
    assert (behind["lag"]["derived_pending"], behind["lag"]["derived_failed"]) == (1, 0)
    assert SMALL not in str(behind)

    derivation.drain(served.resolve(), writer)
    assert read.request_registry_notice(served) is None


HARBOUR = "Knowledge Base/Notes/Harbour.md"
LINKER = "Knowledge Base/Notes/Linker.md"


def fail_derivations(served, writer, monkeypatch, error, attempts):  # noqa: F811
    """Run the drain ``attempts`` times while every derivation raises ``error``."""

    def refuse(*_arguments, **_keywords):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(derive, "derive_paths", refuse)
        for _ in range(attempts):
            derivation.started(served.resolve(), writer)
            derivation.drain(served.resolve(), writer)


@pytest.mark.parametrize(
    ("error", "attempts", "code"),
    [
        (RuntimeError("the derivation broke"), derivation.ATTEMPTS, derivation.FAILED),
        (OpError(media_capacity.UPLOAD_SPACE_BUSY, "no room"), 1, derivation.NO_ROOM),
    ],
    ids=["failed", "no_room"],
)
def test_a_delete_counts_the_link_of_a_page_whose_derivation_did_not_land(
    served, writer, monkeypatch, error, attempts, code  # noqa: F811
):
    """A page that links to the target and whose rows failed, or wait for room: its link has no row,
    so a check that trusts the rows alone would trash the target and orphan the link."""
    save(served, HARBOUR, SMALL_TEXT.replace("Small", "Harbour"))
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        save(served, LINKER, SMALL_TEXT.replace("dawn", "dawn from [[Harbour]]"))
    fail_derivations(served, writer, monkeypatch, error, attempts)
    assert store_rows(served, "SELECT path, failed_code FROM store_derivation_queue") == [(LINKER, code)]

    with pytest.raises(delete_file.DeleteFileError) as refused:
        delete_file.delete_file(served, path=HARBOUR, confirm=True)

    assert refused.value.code == "INBOUND_LINKS"
    assert f"{LINKER}:" in refused.value.reason
    assert read.page_exists(served, HARBOUR)


def commit_pending_pages(served, writer, monkeypatch, count, name="Backlog", *, projected=False):  # noqa: F811
    """Commit ``count`` pages whose derivation does not run: a backlog, as a bulk save leaves one.

    ``projected`` also writes each page's file, as the projector does after a commit."""
    puts = tuple(
        write.PagePut(
            f"Knowledge Base/Notes/{name} {number}.md",
            f"---\ntitle: {name} {number}\ntype: note\n---\n# {name} {number}\n\nThe ferry waits.\n".encode(),
        )
        for number in range(count)
    )
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "bulk save", puts=puts))
    if projected:
        for put in puts:
            (served / put.rel).write_bytes(put.body)


def drain_all(served, writer):  # noqa: F811
    while store_rows(served, "SELECT 1 FROM store_derivation_queue LIMIT 1"):
        derivation.drain(served.resolve(), writer)


def test_a_link_guarded_write_refuses_while_more_pages_wait_than_a_check_reads(
    served, writer, monkeypatch  # noqa: F811
):
    """A delete that checks every link, with more pages waiting to derive than one check reads: it
    refuses, retryably, before it parses a waiting page, and commits nothing. Once the store thread
    has derived them the same delete runs."""
    save(served, HARBOUR, SMALL_TEXT.replace("Small", "Harbour"))
    commit_pending_pages(served, writer, monkeypatch, derivation.UNDERIVED_CAP + 1)
    parsed = []
    real = vault_module.inbound_rows
    monkeypatch.setattr(vault_module, "inbound_rows", lambda *arguments: parsed.append(arguments[0]) or real(*arguments))
    revision = store_rows(served, "SELECT revision FROM store_mode")

    with pytest.raises(OpError) as refused:
        delete_file.delete_file(served, path=HARBOUR, confirm=True)

    assert refused.value.code == read.DERIVED_BEHIND
    assert "Retry in a few seconds" in refused.value.remediation
    assert parsed == [], "the refused check parsed pages while it could not answer"
    assert read.page_exists(served, HARBOUR)
    assert store_rows(served, "SELECT revision FROM store_mode") == revision
    assert store_rows(served, "SELECT 1 FROM store_derivation_queue WHERE path = ?", HARBOUR) == []

    # The commit's own guard on the linking pages meets the same backlog inside its transaction.
    with pytest.raises(OpError) as guarded:
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "delete", deletes=(write.PageDelete(HARBOUR),),
            expect={HARBOUR: write.Expect(linked_from=frozenset())},
        ))

    assert guarded.value.code == read.DERIVED_BEHIND
    assert read.page_exists(served, HARBOUR)
    assert store_rows(served, "SELECT revision FROM store_mode") == revision

    drain_all(served, writer)
    delete_file.delete_file(served, path=HARBOUR, confirm=True)

    assert not read.page_exists(served, HARBOUR)


def test_a_page_read_right_after_a_save_keeps_its_ref_beside_a_backlog_past_the_cap(
    served, writer, monkeypatch  # noqa: F811
):
    """A saved page whose rows wait, among more waiting pages than one check reads: the ref of the
    page comes from its own stored bytes, and the check parses no other waiting page. A write asks
    for this ref after it commits, so a refusal here would answer an error for a write that stands."""
    identifier = "6f1c8e9a-2b4d-4c3e-9a7f-1d2e3f4a5b6c"
    body = f"---\ntitle: Tide table\nexomem_id: {identifier}\n---\n# Tide table\n".encode()
    tide = "Knowledge Base/Notes/Tide table.md"
    commit_pending_pages(served, writer, monkeypatch, derivation.UNDERIVED_CAP + 1)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "save", puts=(write.PagePut(tide, body),)))
    parsed = []
    real = memory_refs.identity_row
    monkeypatch.setattr(memory_refs, "identity_row", lambda root, rel, raw: parsed.append(rel) or real(root, rel, raw))

    ref = memory_refs.ReferenceIndex(served).ref_for_path(tide)

    assert ref == memory_refs.memory_ref(identifier)
    assert set(parsed) == {tide}, "the check parsed pages besides the one it was asked about"


def test_a_moved_page_keeps_its_ref_beside_a_backlog_past_the_cap(
    served, writer, monkeypatch  # noqa: F811
):
    """A move whose rows wait, among more waiting pages than one check reads: the identity row still
    names the old path, a page outside the question. Counted as an owner, that row would make the id
    of the moved page ambiguous and its ref empty."""
    identifier = "6f1c8e9a-2b4d-4c3e-9a7f-1d2e3f4a5b6c"
    before, after = "Knowledge Base/Notes/Tide table.md", "Knowledge Base/Notes/Archive/Tide table.md"
    body = f"---\ntitle: Tide table\nexomem_id: {identifier}\n---\n# Tide table\n".encode()
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file note", puts=(write.PagePut(before, body),)))
    drain_all(served, writer)
    commit_pending_pages(served, writer, monkeypatch, derivation.UNDERIVED_CAP + 1)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "move note",
                                               moves=(write.PageMove(before, after),)))

    assert memory_refs.ReferenceIndex(served).ref_for_path(after) == memory_refs.memory_ref(identifier)


def record_failures(writer, attempts):  # noqa: F811
    """Give every intent in the queue ``attempts`` recorded failures and a retry far ahead, as the
    drain leaves it, without running that many failing derivations."""
    later = derivation._stamp(derivation._now() + timedelta(seconds=derivation.MAX_RETRY_SECONDS))
    with writer.handle.transaction() as tx:
        tx.execute(
            "UPDATE store_derivation_queue SET attempts = ?, failed_code = ?, retry_at = ?",
            (attempts, derivation.FAILED, later),
        )


def pending_bytes(conn, paths=None):
    """What ``derivation.underived_parsed`` gives a check that keeps each page's stored bytes."""
    return derivation.underived_parsed(conn, paths, "stored bytes", lambda _rel, raw: raw)


def test_derivations_that_used_up_their_attempts_never_make_a_link_guarded_write_refuse(
    served, writer, monkeypatch  # noqa: F811
):
    """More pages whose derivation used up its attempts than one check reads, and a few that still
    wait: such an intent keeps retrying on a growing backoff and never leaves the queue while it
    fails, so counting it toward the cap would refuse every delete for good, the delete that frees room for those rows
    included. The delete runs, and the check still reads the failed pages' bytes, not their rows."""
    save(served, HARBOUR, SMALL_TEXT.replace("Small", "Harbour"))
    commit_pending_pages(served, writer, monkeypatch, derivation.UNDERIVED_CAP + 1, "Failed")
    record_failures(writer, derivation.ATTEMPTS)
    commit_pending_pages(served, writer, monkeypatch, 3, "Waiting")
    with read.snapshot(served) as view:
        found = pending_bytes(view.connection)
    assert all(found[f"Knowledge Base/Notes/Failed {number}.md"] for number in range(derivation.UNDERIVED_CAP + 1))

    delete_file.delete_file(served, path=HARBOUR, confirm=True)

    assert not read.page_exists(served, HARBOUR)


def test_derivations_that_failed_once_still_count_toward_the_cap(served, writer, monkeypatch):  # noqa: F811
    """More pages than one check reads, each failed once: they retry within seconds and leave the
    queue when a retry lands, so they are a backlog still, and a check that reads every one of them
    refuses. Exempting a page at its first failure let such a backlog be parsed in full."""
    commit_pending_pages(served, writer, monkeypatch, derivation.UNDERIVED_CAP + 1, "Retrying")
    record_failures(writer, 1)

    with read.snapshot(served) as view, pytest.raises(OpError) as refused:
        pending_bytes(view.connection)

    assert refused.value.code == read.DERIVED_BEHIND


def test_a_page_with_a_duplicated_id_has_no_ref_while_both_pages_wait_for_their_rows(
    served, writer, monkeypatch  # noqa: F811
):
    """Two pages that hold one id, both edited with their derivation held back. Each page's row
    names the id, so the id has two owners: the ref of either page is ambiguous, as it is once the
    rows arrive. Dropping a waiting owner's row without reading its bytes made one page the only
    owner."""
    identifier = "6f1c8e9a-2b4d-4c3e-9a7f-1d2e3f4a5b6c"
    first, second = "Knowledge Base/Notes/Tide table.md", "Knowledge Base/Notes/Tide copy.md"

    def page(title, extra=""):
        return f"---\ntitle: {title}\nexomem_id: {identifier}\n---\n# {title}\n{extra}".encode()

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file notes", puts=(
        write.PagePut(first, page("Tide table")), write.PagePut(second, page("Tide copy")),
    )))
    drain_all(served, writer)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "edit notes", puts=(
            write.PagePut(first, page("Tide table", "\nHigh at noon.\n")),
            write.PagePut(second, page("Tide copy", "\nHigh at noon.\n")),
        )))

    assert memory_refs.ReferenceIndex(served).ref_for_path(first) is None


def test_a_folder_delete_with_no_page_parses_no_waiting_page(served, writer, monkeypatch):  # noqa: F811
    """An empty folder is deleted while many pages wait, each with its file on disk. The links into
    the folder's pages are none, so the check has nothing to read: it must not parse every waiting
    page that the walk of the vault reaches."""
    (served / "Knowledge Base/Projects/Empty").mkdir(parents=True)
    commit_pending_pages(served, writer, monkeypatch, 400, projected=True)
    parsed = []
    real = vault_module.inbound_rows
    monkeypatch.setattr(vault_module, "inbound_rows", lambda *arguments: parsed.append(arguments[0]) or real(*arguments))

    with monkeypatch.context() as patch:  # the commit's own drain would parse them as well
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        delete_directory.delete_directory(served, path="Knowledge Base/Projects/Empty", confirm=True)

    assert parsed == [], "the delete parsed waiting pages that no link of the folder could come from"


def test_a_keyed_read_of_more_pages_than_the_cap_is_capped_like_a_read_of_every_page(
    served, writer, monkeypatch  # noqa: F811
):
    """A keyed read of the waiting pages among a caller's paths, when the caller names more paths
    than a check reads, and more pages wait than it reads: the paths would reach every waiting page,
    so the read takes the capped form and refuses instead of reading them all. Fewer paths read
    their own pages alone."""
    commit_pending_pages(served, writer, monkeypatch, 400)
    waiting = [f"Knowledge Base/Notes/Backlog {number}.md" for number in range(400)]

    with read.snapshot(served) as view:
        few = pending_bytes(view.connection, waiting[:10])
        with pytest.raises(OpError) as refused:
            pending_bytes(view.connection, waiting)

    assert sorted(few) == sorted(waiting[:10]) and all(body is not None for body in few.values())
    assert refused.value.code == read.DERIVED_BEHIND


def test_a_reference_names_where_a_moved_page_is_when_its_rows_failed_to_follow(
    served, writer, monkeypatch  # noqa: F811
):
    """A page moved by a commit whose derivation failed: its identity row still names the old path,
    so a citation that trusts it would resolve to a path where the store holds no page."""
    identifier = "6f1c8e9a-2b4d-4c3e-9a7f-1d2e3f4a5b6c"
    before, after = "Knowledge Base/Notes/Tide table.md", "Knowledge Base/Notes/Archive/Tide table.md"
    body = f"---\ntitle: Tide table\nexomem_id: {identifier}\n---\n# Tide table\n".encode()
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "file note", puts=(write.PagePut(before, body),)))
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "move note",
                                               moves=(write.PageMove(before, after),)))
    fail_derivations(served, writer, monkeypatch, RuntimeError("the derivation broke"), derivation.ATTEMPTS)
    assert store_rows(served, "SELECT path FROM identities WHERE exomem_id = ?", identifier) == [(before,)]

    assert memory_refs.resolve_identifier_read_only(served, memory_refs.memory_ref(identifier)) == after


def test_a_page_whose_derivation_failed_runs_apart_from_the_pages_of_a_later_save(
    served, writer, monkeypatch  # noqa: F811
):
    """A page whose rows failed once and fall due again beside a later save of two pages: the save's
    pages derive together, in one transaction. Taken into their batch, the failing page rolled the
    batch back, and the save's pages then ran one transaction each."""
    failing = "Knowledge Base/Notes/Failing.md"
    real = derive.derive_paths
    batches = []

    def derive_paths(tx, root, *, written, **keywords):
        batches.append(sorted(written))
        if failing in written:
            raise RuntimeError("the derivation broke")
        return real(tx, root, written=written, **keywords)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        save(served, failing, SMALL_TEXT.replace("Small", "Failing"))
    derivation.drain(served.resolve(), writer)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        with writer_lease.get_manager().mutation_guard(served, operation="note_save"):
            vault_module.batch_atomic_write(
                [
                    planned(served, SMALL, SMALL_TEXT, create_only=True),
                    planned(served, LARGE, SMALL_TEXT.replace("Small", "Large"), create_only=True),
                ],
                vault_root=served,
                post_commit_fanout=False,
            )
    batches.clear()
    # Later than the first retry falls due.
    later = derivation._now() + timedelta(seconds=derivation.RETRY_SECONDS * 4)
    monkeypatch.setattr(derivation, "_now", lambda: later)

    derivation.drain(served.resolve(), writer)

    assert batches == [[failing], sorted([LARGE, SMALL])]


def test_a_failed_batch_that_outlasts_a_slice_still_settles_one_page_of_its_revision(
    served, writer, monkeypatch  # noqa: F811
):
    """A save of a good and a bad page whose batch fails only after more than a slice. The drain
    took the deadline before it derived either page alone, so both intents stayed as they were and
    the next drain took the same batch again: the good page never derived, the bad one never
    failed, and every read waited for them."""
    good, bad = "Knowledge Base/Notes/Aaa Good.md", "Knowledge Base/Notes/Zzz Bad.md"
    real = derive.derive_paths

    def derive_paths(tx, root, *, written, **keywords):
        if bad in written:
            if len(written) > 1:
                time.sleep(derivation.SLICE_SECONDS * 1.3)
            raise RuntimeError("the derivation broke")
        return real(tx, root, written=written, **keywords)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        with writer_lease.get_manager().mutation_guard(served, operation="note_save"):
            vault_module.batch_atomic_write(
                [
                    planned(served, good, SMALL_TEXT.replace("Small", "Good"), create_only=True),
                    planned(served, bad, SMALL_TEXT.replace("Small", "Bad"), create_only=True),
                ],
                vault_root=served,
                post_commit_fanout=False,
            )

    derivation.drain(served.resolve(), writer, deadline=time.monotonic() + derivation.SLICE_SECONDS)
    after_one = store_rows(served, "SELECT path FROM store_derivation_queue")
    # A retry time has whole-second resolution, so a live clock can make the failure due again within this drain.
    frozen = derivation._now()
    monkeypatch.setattr(derivation, "_now", lambda: frozen)
    derivation.drain(served.resolve(), writer, deadline=time.monotonic() + derivation.SLICE_SECONDS)

    assert after_one == [(bad,)], "the first drain derived the good page"
    assert store_rows(served, "SELECT path, attempts, failed_code FROM store_derivation_queue") == [
        (bad, 1, derivation.FAILED)
    ]
    assert good in bm25_paths(served, "ferry")


def test_a_failed_batch_is_not_taken_whole_again_on_each_turn_of_the_store_thread(
    served, writer, monkeypatch  # noqa: F811
):
    """A save of six pages, the last one bad, whose batch fails only after more than a slice. Each
    turn of the store thread then derived one page alone and took the rest as a batch again, which
    failed again: five failing batches for one bad page, with every read waiting meanwhile."""
    bad = "Knowledge Base/Notes/Zzz Bad.md"
    good = [f"Knowledge Base/Notes/Good {number}.md" for number in range(5)]
    monkeypatch.setattr(derivation, "SLICE_SECONDS", 0.05)
    real = derive.derive_paths
    batches = []

    def derive_paths(tx, root, *, written, **keywords):
        batches.append(sorted(written))
        if bad in written:
            if len(written) > 1:
                time.sleep(derivation.SLICE_SECONDS * 2)
            raise RuntimeError("the derivation broke")
        return real(tx, root, written=written, **keywords)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        with writer_lease.get_manager().mutation_guard(served, operation="note_save"):
            vault_module.batch_atomic_write(
                [planned(served, rel, SMALL_TEXT.replace("Small", rel.split("/")[-1][:-3]), create_only=True)
                 for rel in (*good, bad)],
                vault_root=served,
                post_commit_fanout=False,
            )

    turns = 0
    # Drain until every good page is derived and the bad page has failed on its own too: a slice can
    # end after the last good page, before the bad page's own attempt records its code.
    while turns < 2 * (len(good) + 1) and store_rows(
        served, "SELECT 1 FROM store_derivation_queue WHERE path != ? OR failed_code IS NULL", bad
    ):
        derivation.drain(served.resolve(), writer, deadline=time.monotonic() + derivation.SLICE_SECONDS)
        turns += 1

    whole = [batch for batch in batches if len(batch) > 1]
    assert len(whole) == 1, f"the failed batch was taken {len(whole)} times"
    assert store_rows(served, "SELECT path FROM store_derivation_queue") == [(bad,)], "a good page waits"
    assert set(good) <= set(bm25_paths(served, "ferry"))
    attempts, code, retry_at = store_rows(
        served, "SELECT attempts, failed_code, retry_at FROM store_derivation_queue"
    )[0]
    assert attempts == 1, "the batch's failure counted as one of the page's own"
    assert code == derivation.FAILED and retry_at is not None


def test_a_check_beside_many_failed_pages_parses_each_of_them_once(served, writer, monkeypatch):  # noqa: F811
    """More pages whose derivation used up its attempts than one check reads, which stay queued for
    good while they fail: each check that reads every pending page parsed all of them again. Each
    parses at most once for as long as the page is unchanged, and a page that changed is read anew.
    A check by id reads only the pages whose commits recorded a claim to it, and these claim none."""
    save(served, HARBOUR, SMALL_TEXT.replace("Small", "Harbour"))
    failed = [f"Knowledge Base/Notes/Stuck {number}.md" for number in range(derivation.UNDERIVED_CAP + 44)]
    commit_pending_pages(served, writer, monkeypatch, len(failed), "Stuck")
    record_failures(writer, derivation.ATTEMPTS)
    links, identities = [], []
    real_links, real_identity = vault_module.inbound_rows, memory_refs._identity_from_bytes
    monkeypatch.setattr(vault_module, "inbound_rows", lambda *arguments: links.append(arguments[0]) or real_links(*arguments))
    monkeypatch.setattr(memory_refs, "_identity_from_bytes", lambda *arguments: identities.append(arguments[0]) or real_identity(*arguments))

    for _check in range(2):
        vault_module.store_pages_named(served, "Stuck 0")
        memory_refs.store_owners_by_prefix(served, "a")

    assert sorted(links) == sorted(failed), "a check parsed a failed page's links more than once"
    assert identities == [], "a check by id parsed failed pages that claim no id"

    # A save to one of them changes its bytes: a check that served the old parse would miss its link.
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "relink", puts=(
            write.PagePut(failed[0], SMALL_TEXT.replace("dawn", "dawn from [[Harbour]]").encode()),
        )))
    links.clear()

    with pytest.raises(delete_file.DeleteFileError) as refused:
        delete_file.delete_file(served, path=HARBOUR, confirm=True)

    assert refused.value.code == "INBOUND_LINKS" and f"{failed[0]}:" in refused.value.reason
    assert links == [failed[0]], "the check parsed pages that had not changed"


def test_an_upload_behind_a_backlog_derives_its_own_rows_while_it_holds_its_credit(
    served, writer, monkeypatch  # noqa: F811
):
    """An upload commits its page under the credit that reserves the room for its rows, behind a
    backlog that takes the whole slice. Its rows were derived from the oldest intent on, so the
    backlog took the slice and the upload's rows waited until its credit had ended: a retry for room
    that its reservation had covered."""
    upload = "Knowledge Base/Notes/Upload.md"
    for number in range(6):
        commit_pending_pages(served, writer, monkeypatch, 1, f"Older {number}")
    monkeypatch.setattr(derivation, "SLICE_SECONDS", 0.2)
    monkeypatch.setattr(derivation, "BATCH_PAGES", 1)  # a batch a revision, each as long as a slice
    real = derive.derive_paths

    def derive_paths(*arguments, **keywords):
        time.sleep(0.15)
        return real(*arguments, **keywords)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)

    with media_capacity.commit_credit("upload-session"):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "upload",
            puts=(write.PagePut(upload, SMALL_TEXT.encode() + b"\nFollow [[Beta#^signal]].\n"),),
        ))
        waiting = store_rows(served, "SELECT path FROM store_derivation_queue")

    assert upload not in {path for (path,) in waiting}, "the upload's rows waited for the backlog"
    assert waiting, "the older intents must still be queued for this check to mean anything"
    assert store_rows(
        served, "SELECT fragment FROM graph_unit_links WHERE source_path = ?", upload,
    ) == [("^signal",)]


def test_a_page_whose_derivation_failed_holds_no_reader_back(served, writer, monkeypatch):  # noqa: F811
    """A save whose derivation failed and waits for its retry, which can be minutes away. A reader
    that waited for it would wait out its whole bound on every request until then."""
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        save(served, SMALL, SMALL_TEXT)
    fail_derivations(served, writer, monkeypatch, RuntimeError("the derivation broke"), 1)
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 30.0)
    monkeypatch.setattr(runtime, "drains", lambda _root: True)  # a reader waits only for a drainer

    began = time.monotonic()
    with read.request_snapshot(served, catch_up=True):
        behind = read.request_registry_notice(served)
    waited = time.monotonic() - began

    assert waited < 5, f"the read waited {waited:.1f} s for a derivation that had failed"
    assert behind is not None and behind["lag"]["derived_pending"] == 1


def test_a_reader_with_no_drainer_answers_at_once_and_says_what_lags(served, writer, monkeypatch):  # noqa: F811
    """A save whose rows nothing in this process derives: the service is down after a crash, and
    a command-line read runs. Waiting for rows that would not arrive, every such read paid the
    whole wait bound."""
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        save(served, SMALL, SMALL_TEXT)
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 30.0)

    began = time.monotonic()
    with read.request_snapshot(served, catch_up=True):
        behind = read.request_registry_notice(served)
    waited = time.monotonic() - began

    assert waited < 5, f"the read waited {waited:.1f} s for rows that no process derives"
    assert behind is not None and behind["lag"]["derived_pending"] == 1


def test_a_fenced_owner_reads_about_pending_lineage_without_waiting_or_seeing_lag(
    served, writer, configured_boundary, monkeypatch,  # noqa: F811
):
    _, authenticate = configured_boundary
    owner = owner_principal(surface="library")
    fenced = authenticate("limited")
    assert fenced.resolved and fenced.audience_id == owner.audience_id
    assert egress.caller_restricted(served, principal=fenced)
    assert not egress.caller_restricted(served, principal=owner)

    with request_scope(owner):
        save(served, SMALL, SMALL_TEXT)
        safe = "Knowledge Base/Notes/Independent.md"
        save(served, safe, SMALL_TEXT.replace("Small", "Independent"))
        with read.snapshot(served) as view:
            identity = page_lifetimes.by_path(view.connection, [SMALL])[SMALL].identity
        prep = lineage_pending.Preparation(0, "classify-source")
        with derivation.scope(served), writer.handle.transaction() as tx:
            lineage_pending.begin_preparation(tx, prep)
            lineage_pending.stage_members(tx, prep, [identity])
            lineage_pending.stage_commit_work(tx, prep, [SMALL])
            assert lineage_pending.advance_preparation(tx, prep)
        with monkeypatch.context() as stopped:
            stopped.setattr(derivation, "drain", lambda *_args, **_kwargs: None)
            with writer_lease.get_manager().mutation_guard(served):
                write.commit(writer, write.StoreChange(
                    write.Origin.GOVERNED, "classify source", puts=(write.PagePut(
                        SMALL, SMALL_TEXT.replace("type: note", "type: note\nsensitivity: [health]").encode(),
                    ),), lineage_preparation=prep,
                ))

    class_scope = "01ARZ3NDEKTSV4RRFFQ69G5FB0"
    scopes = policy.governance_root(served) / "scopes"
    documents = {f"scopes/{path.name}": path.read_bytes() for path in scopes.glob("*.yaml")}
    documents["scopes/classes.yaml"] = f"governance_version: 1\nid: {class_scope}\nsensitivity: [health]\n".encode()
    compiled = policy.compile_documents(documents)
    monkeypatch.setattr(policy, "load", lambda _root: compiled)
    monkeypatch.setattr(runtime, "drains", lambda _root: True)
    waited = []

    def observe_wait(still_held_back, _seconds, *, may_progress):
        waited.append(still_held_back())
        return False

    monkeypatch.setattr(derivation, "caught_up", observe_wait)
    with request_scope(fenced), read.request_snapshot(served, catch_up=True):
        assert page_admission.scopes_many(served, [SMALL, safe], compiled) == {safe: frozenset({PUBLIC_SCOPE})}
        assert read.request_registry_notice(served) is None
        assert waited == []

    with request_scope(owner), read.request_snapshot(served, catch_up=True):
        assert waited == [True]
        assert read.request_registry_notice(served)["lag"]["derived_pending"] == 1


def test_personal_recall_waits_for_cross_page_replacement_rows(served, writer, monkeypatch):  # noqa: F811
    from test_context_catalogue import _built

    from evermatter import commands
    from evermatter.collection_store.preview import unbound
    from evermatter.governance.principal import library_scope

    save(served, "Knowledge Base/Notes/Observations/Beacon.md", (
        "---\ntype: insight\nstatus: active\nstance: true\n---\n\n"
        "## Claim\n- category: rule\n- id: earlier\n\nThe beacon flashes every eight seconds.\n"
    ))
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    recall = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
    with unbound(), library_scope():
        lexstore.ensure_fresh(served)
        _built(served).close()
        before = writer_lease.invoke_command(recall, served, turn="Which interval is current?")
        assert before["stance"]["state"] == "ready"
        assert [item["text"] for item in before["stance"]["items"]] == ["The beacon flashes every eight seconds."]

    successor = "Knowledge Base/Notes/Observations/Inspection.md"
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        save(served, successor, (
            "---\ntype: insight\nstatus: active\n---\n\n## Claim\n- category: rule\n- id: later\n"
            "- relations: supersedes: [[Notes/Observations/Beacon#earlier]]\n\n"
            "The beacon flashes every five seconds.\n"
        ))
    assert store_rows(served, "SELECT path FROM store_derivation_queue WHERE path = ?", successor) == [(successor,)]
    with unbound(), library_scope():
        pending = writer_lease.invoke_command(recall, served, turn="Which interval is current?")
        derivation.drain(served, writer)
        complete = writer_lease.invoke_command(recall, served, turn="Which interval is current?")

    assert pending["stance"]["state"] == "unavailable"
    assert complete["stance"]["state"] == "empty"


def test_a_reader_does_not_wait_for_a_write_that_committed_after_it_began(
    served, writer, monkeypatch  # noqa: F811
):
    """A read that began while one save's rows were pending, and during whose wait a second save
    committed. Waiting for the later save too, a reader under a steady stream of saves would wait
    out its whole bound on every request."""
    later = "Knowledge Base/Notes/Later.md"
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 30.0)
    monkeypatch.setattr(derivation, "BATCH_PAGES", 1)  # the drain derives the saves one at a time
    monkeypatch.setattr(runtime, "drains", lambda _root: True)  # this test drains, as the store thread
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        save(served, SMALL, SMALL_TEXT)
    waiting, answered = threading.Event(), threading.Event()
    real_caught_up = derivation.caught_up

    def caught_up(still_held_back, seconds, *, may_progress):
        waiting.set()
        return real_caught_up(still_held_back, seconds, may_progress=may_progress)

    monkeypatch.setattr(derivation, "caught_up", caught_up)
    seen = []

    def search():
        with read.request_snapshot(served, catch_up=True), read.snapshot(served) as view:
            seen.extend(path for (path,) in view.connection.execute(
                f"SELECT path FROM {lexstore.lexical_source(view.connection, 'pages')} WHERE path IN (?, ?)",
                (SMALL, later),
            ))
        answered.set()

    reader = threading.Thread(target=search, daemon=True)
    reader.start()
    assert waiting.wait(30), "the reader must wait for the first save for this check to mean anything"
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        save(served, later, SMALL_TEXT.replace("Small", "Later"))
    real = derive.derive_paths
    answered_first = []

    def derive_paths(tx, root, *, written, **keywords):
        if later in written:
            answered_first.append(answered.wait(10))
        return real(tx, root, written=written, **keywords)

    monkeypatch.setattr(derive, "derive_paths", derive_paths)
    derivation.drain(served.resolve(), writer)
    reader.join(30)

    assert answered_first == [True], "the reader waited for the save that committed after it began"
    assert seen == [SMALL]


def test_the_upgrade_records_the_ids_that_the_pages_queued_by_the_earlier_schema_claim(tmp_path, monkeypatch):
    """Pages that wait for derivation when the store upgrades: the earlier schema recorded no claim
    for them. A page left with no claim ('') would never show to a read by its id until its rows
    arrive, so that read could miss it; one left unknown (NULL) makes every such read parse all the
    waiting pages again. A reader that opens the store before its writer migrates it finds no claims
    and reads every waiting page, as the earlier release did."""
    tide = "6f1c8e9a-2b4d-4c3e-9a7f-1d2e3f4a5b6c"
    pages = {
        "Knowledge Base/Notes/Tide table.md": f"---\ntitle: Tide table\nexomem_id: {tide}\n---\n# Tide table\n".encode(),
        "Knowledge Base/Notes/Shopping.md": b"# Shopping\n",
    }
    deleted = "Knowledge Base/Notes/Old tide table.md"
    store = tmp_path / "collections.sqlite"
    with monkeypatch.context() as earlier:
        earlier.setattr(schema, "SCHEMA_VERSION", schema.ID_CLAIMS_SCHEMA_VERSION - 1)
        with connection.open_writer(store, lease_check=lambda: True) as handle, handle.transaction() as tx:
            for path, body in pages.items():
                tx.execute(
                    "INSERT INTO store_pages(path, body, sha256, size, revision) VALUES (?, ?, ?, ?, 1)",
                    (path, body, hashlib.sha256(body).hexdigest(), len(body)),
                )
            tx.executemany(
                "INSERT INTO store_derivation_queue(path, revision, operation, queued_at) "
                "VALUES (?, 1, 'derive', '2026-12-05T09:00:00Z')",
                [(path,) for path in (*pages, deleted)],
            )

    with closing(sqlite3.connect(store)) as earlier_store:
        before = derivation.claimants(earlier_store, [tide])
    with connection.open_writer(store, lease_check=lambda: True) as handle:
        claims = dict(handle.connection.execute("SELECT path, claim FROM store_derivation_queue"))
        after = derivation.claimants(handle.connection, [tide])

    assert before is None
    assert claims == {"Knowledge Base/Notes/Tide table.md": tide, "Knowledge Base/Notes/Shopping.md": "", deleted: ""}
    assert after == ["Knowledge Base/Notes/Tide table.md"]

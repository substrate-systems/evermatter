"""A restricted store caller's unit readers read the units of the pages it is released.

OpenSpec join-page-visibility-in-the-store, task 4.1 (D9, D10). Each test builds a store with open and
withheld pages, then reads as the external caller and counts the pages that the reader decided: a
reader that decides a withheld page spends the caller's bound on a page it can never be shown. The last
test holds the owner producer, the dreamer, to the trusted sources.
"""

from __future__ import annotations

import sys
import time

import dreamer_fixture as fx
import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_admitted_view import OWNER, read_as, settle
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, full_reads, restrict_external

from evermatter import (
    context_refs,
    dreamer_families,
    dreamer_store,
    epistemic_graph,
    semantic_index,
    unit_embeds,
    unit_moves,
)
from evermatter.governance import egress
from evermatter.governance.principal import library_scope, request_scope
from evermatter.graph_released import governed_reads
from evermatter.vault_store import (
    projector,
    read,
    relationships,
    store_guard,
    unit_anchors,
    write,
)

TARGET = "Knowledge Base/Notes/Target.md"
VISIBLE = "Knowledge Base/Notes/Visible Source.md"
HIDDEN = tuple(f"Knowledge Base/Notes/Hidden/Source {number}.md" for number in range(4))
SECRET_PAGE = "---\ntitle: Secret {number}\ntype: note\ntags: [secret]\n---\n# Secret {number}\n\n{body}\n"


def commit(writer, *puts, **change):  # noqa: F811
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "unit readers", puts=puts, **change))


def commit_referrers(stored, writer):  # noqa: F811
    """A unit that one open page and several withheld pages cite, with the external caller restricted."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(
        writer,
        write.PagePut(TARGET, b"# Target\n\n- [rule] Check the tide. ^tide\n"),
        write.PagePut(VISIBLE, b"# Visible Source\n\nSee [[Target#^tide]].\n"),
        *(
            write.PagePut(path, SECRET_PAGE.format(number=number, body="See [[Target#^tide]].").encode())
            for number, path in enumerate(HIDDEN)
        ),
    )
    settle(stored, writer)
    projector.Projector(stored, run=lambda work: work(writer)).run_pass()


@pytest.fixture
def decided(monkeypatch):
    """The paths that a graph reader asked its admitted parents to decide, in the order asked."""
    paths = []
    real = semantic_index.AdmittedParents.admit

    def recording(self, asked):
        asked = list(asked)
        paths.extend(asked)
        return real(self, asked)

    monkeypatch.setattr(semantic_index.AdmittedParents, "admit", recording)
    return paths


def test_released_units_shows_a_restricted_caller_only_the_units_of_released_pages(stored, writer):  # noqa: F811
    """The view that every unit reader of a restricted caller joins: a unit that belongs to a withheld
    page is no row of it, and the owner's own view of the page decides every row."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(
        writer,
        write.PagePut(TARGET, b"# Target\n\n- [rule] Check the tide. ^tide\n"),
        write.PagePut(HIDDEN[0], SECRET_PAGE.format(number=0, body="- [rule] Hide the lamp. ^lamp").encode()),
        relationship_change=relationships.Change(actor="owner", identities=(
            relationships.UnitIdentity("open-unit", TARGET, "tide"),
            relationships.UnitIdentity("secret-unit", HIDDEN[0], "lamp"),
        )),
    )
    settle(stored, writer)

    def units(snapshot):
        return {unit for (unit,) in snapshot.governed().execute("SELECT id FROM released_units")}

    assert read_as(stored, EXTERNAL, units) == {"open-unit"}
    assert read_as(stored, OWNER, units) == {"open-unit", "secret-unit"}


def test_a_restricted_unit_link_read_decides_no_withheld_source(stored, writer, decided):  # noqa: F811
    """Each withheld source of a unit that a hub links is decided before the page of links is cut, so
    the read spends a decision per withheld page on pages it cannot show."""
    commit_referrers(stored, writer)

    def sources(snapshot, *, governed):
        decided.clear()
        view = epistemic_graph.GraphView(
            stored, snapshot.connection, keep=egress.restricted_release_filter(stored), governed=governed,
        )
        return [source for source, _ in view.visible_unit_links(TARGET, incoming=True)], set(decided)

    with request_scope(EXTERNAL), governed_reads(stored) as governed, read.snapshot(stored) as snapshot:
        assert governed
        whole, whole_decided = sources(snapshot, governed=False)
        cut, cut_decided = sources(snapshot, governed=True)

    assert whole == cut == [VISIBLE]
    assert set(HIDDEN) <= whole_decided  # the uncut read decides each withheld source
    assert not set(HIDDEN) & cut_decided


def test_a_restricted_move_scan_decides_no_withheld_referrer(stored, writer, decided):  # noqa: F811
    """A move counts the pages that cite the unit against its limit: the owner's scan reaches every
    citing page, and a restricted caller's scan decides only the pages it is released."""
    commit_referrers(stored, writer)
    with library_scope():
        [unit] = semantic_index.selected_parent_index_state(stored, TARGET).document.units

    def referrers(principal):
        decided.clear()
        with request_scope(principal), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
            scope = None if principal is OWNER else egress.restricted_release_filter(stored)
            return unit_moves._referrers(snapshot, stored, unit, TARGET, scope, 100)

    assert set(referrers(OWNER)) == {VISIBLE, *HIDDEN}
    assert referrers(EXTERNAL) == {VISIBLE: {"Target#^tide"}}
    assert not set(HIDDEN) & set(decided)


def test_a_restricted_embed_decides_no_withheld_page_that_an_alias_leads_to(stored, writer, decided):  # noqa: F811
    """A unit moved to a withheld page leaves an alias at its old reference. The embed that still names the
    old reference is answered as missing, and the page the alias leads to is never decided."""
    restrict_external(stored, 'tags: ["secret"]')
    home, embedder = "Knowledge Base/Notes/Home.md", "Knowledge Base/Notes/Embedder.md"
    old_ref = context_refs.vault_ref(home) + "#old"
    commit(
        writer,
        write.PagePut(home, b"# Home\n\nThe tide table.\n"),
        write.PagePut(embedder, b"# Embedder\n\n![[Home#^old]]\n"),
        write.PagePut(HIDDEN[0], SECRET_PAGE.format(number=0, body="Waiting for the tide rule.").encode()),
    )
    settle(stored, writer)
    [(revision,)] = writer.connection.execute("SELECT revision FROM store_pages WHERE path = ?", (HIDDEN[0],))
    commit(
        writer,
        write.PagePut(HIDDEN[0], SECRET_PAGE.format(number=0, body="- [rule] Check the tide. ^current").encode()),
        expect={HIDDEN[0]: write.Expect(revision=revision)},
        anchor_landings=(unit_anchors.AnchorLanding(
            old_ref, relationships.UnitIdentity("tide", HIDDEN[0], "current"), require_projected=False,
        ),),
    )
    settle(stored, writer)
    projector.Projector(stored, run=lambda work: work(writer)).run_pass()
    with read.snapshot(stored) as snapshot:
        assert unit_anchors.lookup_many(snapshot.connection, [old_ref])[old_ref].parent_path == HIDDEN[0]
    decided.clear()

    with request_scope(EXTERNAL):
        expanded = unit_embeds.expand(stored, embedder, "![[Home#^old]]\n")

    assert expanded == {"state": "ready", "items": [{"status": "missing"}], "stopped": None}
    assert HIDDEN[0] not in decided


def test_a_restricted_unit_read_finds_its_rows_through_an_index(stored, writer):  # noqa: F811
    """A cut that no index covers walks the whole link or identity table for each request: a restricted
    caller's answers stay correct and a large vault answers in seconds."""
    commit_referrers(stored, writer)
    statements = []
    with request_scope(EXTERNAL), governed_reads(stored) as governed, read.snapshot(stored) as snapshot:
        assert governed
        connection = snapshot.connection
        view = epistemic_graph.GraphView(
            stored, connection, keep=egress.restricted_release_filter(stored), governed=governed,
        )
        connection.set_trace_callback(statements.append)
        try:
            assert [source for source, _ in view.visible_unit_links(TARGET, incoming=True)] == [VISIBLE]
            unit_anchors.lookup_many(connection, [context_refs.vault_ref(TARGET) + "#old"], governed=True)
        finally:
            connection.set_trace_callback(None)
        owned = ("graph_unit_links", "store_unit_aliases", "store_derivation_queue")
        selects = sorted({
            sql for sql in statements
            if sql.lstrip().upper().startswith(("SELECT", "WITH")) and any(table in sql for table in owned)
        })
        scans = {sql: found for sql in selects if (found := full_reads(connection, sql))}

    assert any("released_pages" in sql for sql in selects)
    assert any("released_units" in sql for sql in selects)
    assert scans == {}


class DreamerReads:
    """A dreamer page's graph connection that records each protected table the dreamer's own statements read bare."""

    def __init__(self, connection, bare, statements):
        self._connection = connection
        self.bare = bare
        self.statements = statements

    def execute(self, sql, *parameters):
        # The graph view shares this connection and reads bare tables of its own; only the dreamer's statements are judged.
        if sys._getframe(1).f_globals["__name__"] != dreamer_families.__name__:
            return self._connection.execute(sql, *parameters)
        with store_guard.recording() as found:
            cursor = self._connection.execute(sql, *parameters)
        self.bare.extend(found)
        self.statements.append(sql)
        return cursor

    def __getattr__(self, name):
        return getattr(self._connection, name)


def test_the_dreamers_statements_read_the_graph_tables_through_trusted_sources(vault, monkeypatch):  # noqa: F811
    """A dreamer statement that names a graph table, not the connection's trusted source, stops the owner
    producer on a store the day that table is denied to bare reads. No other test runs the dreamer on a store."""
    for rel, text in (
        (fx.SOURCE_ONE, fx.source("Field report one")),
        (fx.SOURCE_TWO, fx.source("Field report two")),
        (fx.ENTITY, fx.entity()),
        (fx.CAVITATION, fx.insight(
            "Pump cavitation", sources=["field-report-one"], updated="2026-05-01",
            links="Cavitation shows up on the [[Notes/Entities/orbit-pump]] above 40 litres a minute.",
        )),
        (fx.SEAL_WEAR, fx.insight(
            "Pump seal wear", sources=["field-report-two"], updated="2026-05-02",
            links="Seal wear on the [[Notes/Entities/orbit-pump]] doubles after a dry start.",
        )),
    ):
        fx.write(vault, rel, text)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    monkeypatch.setattr(
        store_guard, "PROTECTED", store_guard.PROTECTED | {"graph_nodes", "graph_edges", "graph_dependencies"},
    )

    bare, statements = [], []
    store = dreamer_store.DreamerStore(vault)
    conn = store.connect()
    ctx = dreamer_families.Context(vault_root=vault, store=store, conn=conn, now=time.time())
    try:
        ctx.graph()
        ctx._graph[0] = DreamerReads(ctx._graph[0], bare, statements)
        hydration = dreamer_families._hydration_detect(ctx, fx.ENTITY)
        linked = dreamer_families._linked_subjects(ctx, fx.CAVITATION)
        dreamer_families._profile_view(ctx, fx.ENTITY, keep=None)
        dreamer_families._fold_view(ctx, fx.ENTITY, keep=None)
    finally:
        ctx.close()
        store.close(conn)

    assert set(hydration["contributors"]) == {fx.CAVITATION, fx.SEAL_WEAR}
    assert linked == [fx.CAVITATION, fx.ENTITY]
    assert bare == []
    assert any("e.rowid" in sql for sql in statements)  # the edge rows were read in written order

"""A restricted caller's unit and witness readers read only the pages that its view releases.

OpenSpec join-page-visibility-in-the-store, D8 and D9, batch 5: the lexical page rows and the
semantic unit tables are protected, and a filtering caller's unit ranking takes its statistics
from the pages it is released. The restricted answer must be the one that the same caller gets
once the withheld pages are deleted.
"""

# Imported fixtures are requested by each test's arguments.
# ruff: noqa: F811
from __future__ import annotations

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import PAGES, UNIT_PAGES, dimension_read, write_pages
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_surface import clear_reader_caches
from test_vault_store_readers import EXTERNAL, full_reads, restrict_external
from test_vault_store_visibility_parity import delete_pages
from test_working_set_carry import (  # noqa: F401
    CARRY_PAGE,
    CARRY_TURN,
    _seed_carry_pages,
    budget_free,
)

from evermatter import (
    bm25,
    commands,
    find,
    lexstore,
    matching_lines,
    working_set,
    working_set_index,
    working_set_runtime,
)
from evermatter.governance import egress
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import read

SECRET_TAG = "tags: [secret]\n"


def unit_page(title, unit, front=""):
    return f"---\ntitle: {title}\ntype: note\n{front}---\n\n# {title}\n\n- [constraint] {unit}\n"


def entity_page(title, front=""):
    return (
        f"---\ntitle: {title}\ntype: entity\nentity_type: person\nstatus: active\n{front}---\n\n"
        f"# {title}\n\n## Summary\n\nKeeps the vantry window.\n"
    )


def store_vault(root, released, withheld):
    """The vault in store mode, with `withheld` hidden from the external caller."""
    write_pages(root, {**released, **withheld})
    restrict_external(root, 'tags: ["secret"]')
    build_indexes(root)
    assert migrate_apply(root) == 0


def ranked_units(root, query, k):
    """The external caller's ranked constraint units for `query`, as the working set's material
    lane asks for them."""
    find.clear_cache()
    with request_scope(EXTERNAL), read.request_snapshot(root):
        result = lexstore.get_store(root).search_semantic_units_result(
            [], k, ("constraint",), (), "kb", None,
            query_units=bm25.token_units(query, query=True),
            term_budget=working_set_runtime.material_term_budget(),
        )
    assert result.readiness.complete
    return [(hit.parent_path, hit.unit_ref, round(hit.lexical_score, 6)) for hit in result.value]


def test_a_restricted_unit_query_weighs_words_as_if_the_withheld_pages_were_absent(vault):
    """Among the released units "pruning" is the rarer word, so the unit that says it three times
    ranks first. The withheld units each say "pruning" once: counted in the ranking statistics,
    they made it the common word and put the "orchard" unit first."""
    orchard = "Knowledge Base/Notes/Grove/Grove A.md"
    pruning = "Knowledge Base/Notes/Grove/Grove B.md"
    released = {
        orchard: unit_page("Grove A", "Orchard orchard orchard pruning. ^a"),
        pruning: unit_page("Grove B", "Orchard pruning pruning pruning. ^b"),
        **{
            f"Knowledge Base/Notes/Grove/Ladder {n:02d}.md":
            unit_page(f"Ladder {n:02d}", f"Orchard ladder {n}. ^c")
            for n in range(12)
        },
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Shears {n:02d}.md":
        unit_page(f"Shears {n:02d}", f"Pruning shears {n} in the shed. ^s", SECRET_TAG)
        for n in range(40)
    }
    store_vault(vault, released, withheld)

    present = ranked_units(vault, "orchard pruning", 2)
    delete_pages(vault, withheld)
    absent = ranked_units(vault, "orchard pruning", 2)

    assert [path for path, _ref, _score in present] == [pruning, orchard]
    assert present == absent


def test_withheld_lines_do_not_move_the_matching_lines_of_a_recall(vault, monkeypatch):
    """A recall counts words over the released pages alone. Counted over withheld ones too, the order of a guest's own
    lines would tell that those pages exist."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    lantern = "Knowledge Base/Notes/Insights/Mast lantern.md"
    turn = "Is the mast lantern or the mast flag the older one?"
    released = {
        lantern: "---\ntitle: Mast lantern\ntype: insight\nstatus: active\n---\n\n# Mast lantern\n\n"
        "- [fact] The mast lantern burns oil. ^oil\n- [fact] The mast flag is torn. ^torn\n",
        **{
            f"Knowledge Base/Notes/Grove/Ladder {n:02d}.md": unit_page(f"Ladder {n:02d}", f"Orchard ladder {n}. ^c")
            for n in range(6)
        },
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Ship {n:02d}.md":
        unit_page(f"Ship {n:02d}", f"The lantern of ship {n} burns oil. ^s", SECRET_TAG)
        for n in range(12)
    }
    store_vault(vault, released, withheld)

    compile_block = matching_lines.compile_block
    monkeypatch.setattr(  # the page joins the reach as the link of a served lead would
        matching_lines, "compile_block",
        lambda root, caller, *, reach, **kwargs: compile_block(root, caller, reach={*reach, lantern}, **kwargs),
    )

    def lines(caller):
        clear_reader_caches(vault)
        working_set_runtime.reset_caches_for_tests()
        working_set_index.WorkingSetIndex(vault).rebuild()
        with request_scope(caller):
            return commands.op_activate_context(vault, turn=turn, max_chars=8000)["matching_lines"]

    present = lines(EXTERNAL)
    owner = lines(owner_principal(surface="library"))
    delete_pages(vault, withheld)

    assert [item["text"] for item in present["items"]] == ["The mast lantern burns oil.", "The mast flag is torn."]
    assert "Shed" not in str(present) and owner["items"] != present["items"]
    assert lines(EXTERNAL) == present


def test_a_restricted_unit_query_over_more_matches_than_one_transport_batch_completes(vault, monkeypatch):
    """Defect: past one transport batch of matched rows, the unit query read its candidates straight from
    `semantic_units`, which the store guard refuses a filtering caller, so the answer was "stale" with no units."""
    released = {
        f"Knowledge Base/Notes/Grove/Ladder {n:02d}.md": unit_page(f"Ladder {n:02d}", f"Orchard ladder {n}. ^c")
        for n in range(12)
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Shears {n:02d}.md":
        unit_page(f"Shears {n:02d}", f"Orchard shears {n}. ^s", SECRET_TAG)
        for n in range(6)
    }
    store_vault(vault, released, withheld)
    # A common word in a large vault matches more rows than a batch; here one row is a batch.
    monkeypatch.setattr(lexstore, "_OCCURRENCE_TRANSPORT_BATCH", 1)

    hits = ranked_units(vault, "orchard", 5)

    assert len(hits) == 5
    assert all(path in released for path, _ref, _score in hits)


#: The witness statement of `LexicalStore.family_target_resolutions`, one for each page of a key's
#: candidates.
WITNESS = "json_extract(r.value, '$[1]')"
LEXICAL_TABLES = {"pages", "wikilink_keys", "semantic_units", "store_pages_meta", "page_admission"}


def attribution_read(root, monkeypatch):
    """The external caller's `attribution` dimension read, with the witness statements that it ran
    and the lexical tables that each one reads end to end."""
    clear_reader_caches(root)
    # Two candidates a page, so that the withheld homonyms before the released survey take pages.
    monkeypatch.setattr(lexstore, "_OCCURRENCE_TRANSPORT_BATCH", 2)
    calls = []
    with request_scope(EXTERNAL), read.request_snapshot(root), read.snapshot(root) as snapshot:
        snapshot.connection.set_trace_callback(calls.append)
        try:
            answer = dimension_read(root, "attribution")
        finally:
            snapshot.connection.set_trace_callback(None)
        # A statement names this connection's trusted views, so its plan is read on this connection.
        witnesses = [sql for sql in calls if WITNESS in sql]
        scans = {sql: full_reads(snapshot.connection, sql) & LEXICAL_TABLES for sql in witnesses}
    return answer, witnesses, scans


def test_a_withheld_homonym_spends_no_witness_page_of_a_restricted_lookup(vault, monkeypatch):
    """Six withheld pages share the surveyed page's name and sort before it. Paged through and
    rejected one by one, each pair cost the caller's lookup a statement; cut in the statement, the
    lookup reads the one released survey, as in a vault without them, through an index."""
    homonyms = {
        f"Knowledge Base/Notes/Archive {n}/Lamp Survey.md":
        "---\ntitle: Lamp Survey\ntype: insight\ntags: [secret]\n---\n"
        "# Lamp Survey\n\nAn archived survey.\n"
        for n in range(6)
    }
    write_pages(vault, {**PAGES, **UNIT_PAGES, **homonyms})
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0

    present, present_witnesses, scans = attribution_read(vault, monkeypatch)
    delete_pages(vault, homonyms)
    absent, absent_witnesses, _scans = attribution_read(vault, monkeypatch)

    assert present["hits"] and present == absent
    assert present_witnesses and len(present_witnesses) == len(absent_witnesses)
    assert scans == {sql: set() for sql in present_witnesses}


def carry_terms(root, decided, monkeypatch):
    """The external caller's distinctive turn words and admitted page count, recording each stored
    note page that the read decided on its own."""
    from evermatter.governance import egress

    clear_reader_caches(root)
    publish = lexstore.LexicalStore._publish_verdicts
    decide = egress._decide_path

    def publishing(self, plan, admission):
        decided.extend(plan.missing)
        return publish(self, plan, admission)

    def deciding(vault_root, rel_path, **keywords):
        decided.append(str(rel_path))
        return decide(vault_root, rel_path, **keywords)

    monkeypatch.setattr(lexstore.LexicalStore, "_publish_verdicts", publishing)
    monkeypatch.setattr(egress, "_decide_path", deciding)
    with request_scope(EXTERNAL), read.request_snapshot(root):
        return working_set_runtime.rare_turn_terms(
            root, bm25.tokenize("orchard pruning ledger", query=True),
        )


def test_a_restricted_carry_admission_decides_no_stored_page_on_its_own(vault, monkeypatch):
    """A restricted turn's carry statistics count the pages that its caller is released. The
    caller's page cut admits every stored page in one statement; deciding each candidate page
    in Python made a restricted turn's cost grow with the vault, withheld pages included."""
    released = {
        f"Knowledge Base/Notes/Grove/Grove {n:02d}.md":
        unit_page(f"Grove {n:02d}", f"Orchard note {n} on pruning. ^g")
        for n in range(12)
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Ledger {n:02d}.md":
        unit_page(f"Ledger {n:02d}", f"Orchard ledger {n}. ^l", SECRET_TAG)
        for n in range(12)
    }
    store_vault(vault, released, withheld)

    decided = []
    present = carry_terms(vault, decided, monkeypatch)
    delete_pages(vault, withheld)
    absent = carry_terms(vault, [], monkeypatch)

    assert present == absent
    assert [path for path in decided if path.startswith("Knowledge Base/Notes/")] == []


def decisions_of(monkeypatch):
    """Each path that the release plane decides, in order: one at a time
    (`egress._decide_path`), or in a set that its scope classes decide
    (`egress._stored_admission_many`, which a catalogue's published verdicts call for
    each page whose row changed)."""
    decided = []
    decide = egress._decide_path
    decide_many = egress._stored_admission_many

    def deciding(vault_root, rel_path, **keywords):
        decided.append(str(rel_path))
        return decide(vault_root, rel_path, **keywords)

    def deciding_many(root, paths, publish, **keywords):
        decided.extend(map(str, paths))
        return decide_many(root, paths, publish, **keywords)

    monkeypatch.setattr(egress, "_decide_path", deciding)
    monkeypatch.setattr(egress, "_stored_admission_many", deciding_many)
    return decided


def test_a_restricted_find_ranks_units_without_deciding_each_named_parent(vault, monkeypatch):
    """The unit lane of a restricted `find` reads the parents that its caller is released.
    The caller may see the noticed pages' names, so `find` admits them, but not their
    text, so their units must not rank. Decided one by one through the catalogue's
    published verdicts, each noticed parent cost a release decision; the caller's cut
    names the released parents in one statement, and the hits are the ones that a vault
    without the noticed pages gives."""
    released = {
        f"Knowledge Base/Notes/Grove/Grove {n:02d}.md":
        unit_page(f"Grove {n:02d}", f"Orchard pruning note {n}. ^g")
        for n in range(6)
    }
    noticed = {
        f"Knowledge Base/Notes/Shed/Shears {n:02d}.md":
        unit_page(f"Shears {n:02d}", f"Orchard pruning shears {n}. ^s", SECRET_TAG)
        for n in range(12)
    }
    write_pages(vault, {**released, **noticed})
    restrict_external(vault, 'tags: ["secret"]')
    # Level 1 (a notice) names the page to the external caller and releases none of its text.
    rule = vault / "Knowledge Base" / "_Governance" / "rules" / "secret-external.yaml"
    rule.write_text(rule.read_text().replace("ceiling: 0", "ceiling: 1"))
    build_indexes(vault)
    assert migrate_apply(vault) == 0

    def unit_find():
        clear_reader_caches(vault)
        with request_scope(EXTERNAL):
            return commands.op_find(
                vault, query="orchard pruning", mode="keyword", result_level="unit", limit=3,
            )

    decided = decisions_of(monkeypatch)
    present = unit_find()
    asked = set(decided)
    delete_pages(vault, noticed)
    absent = unit_find()

    assert present and {hit["parent_path"] for hit in present} <= released.keys()
    assert present == absent
    assert asked & noticed.keys() == set()


def test_a_restricted_activation_carry_decides_no_stored_page_on_its_own(
    vault, budget_free, monkeypatch,
):
    """The carry of a turn that names no page counts and ranks the pages that its caller is
    released. The caller's own view of the request takes the caller's cut for the pages
    that the store holds; decided through the catalogue's published verdicts, each stored
    page cost a release decision, withheld pages included."""
    _seed_carry_pages(vault)
    withheld = {
        f"Knowledge Base/Notes/Shed/Quillon Log {n:02d}.md":
        unit_page(f"Quillon Log {n:02d}", f"Quillon vantry window log {n}. ^l", SECRET_TAG)
        for n in range(12)
    }
    write_pages(vault, withheld)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0

    def carried():
        clear_reader_caches(vault)
        with request_scope(EXTERNAL), read.request_snapshot(vault):
            packet = working_set.compile_packet(vault, turn=CARRY_TURN, max_chars=4000)
        return packet["abstained"], [unit["provenance"]["path"] for unit in packet["units"]]

    decided = decisions_of(monkeypatch)
    present = carried()
    asked = set(decided)
    delete_pages(vault, withheld)
    absent = carried()

    assert not present[0] and CARRY_PAGE in present[1]
    assert present == absent
    assert asked & withheld.keys() == set()


def test_a_dispatched_restricted_activation_carry_decides_no_stored_page_on_its_own(
    vault, budget_free, monkeypatch,
):
    """`activate_context` through the tool dispatcher hands its carry the release decision that
    the request already built for its caller. That decision is the caller's own release, so the
    carry's admission takes the caller's cut for the pages that the store holds. Read as a
    decision that another caller handed in, each stored page cost a release decision, withheld
    pages included, although the direct compile asked for none. The map lane reads the context
    catalogue, which this change leaves unguarded, so only the carry's admission is watched."""
    from evermatter import writer_lease

    _seed_carry_pages(vault)
    withheld = {
        f"Knowledge Base/Notes/Shed/Quillon Log {n:02d}.md":
        unit_page(f"Quillon Log {n:02d}", f"Quillon vantry window log {n}. ^l", SECRET_TAG)
        for n in range(12)
    }
    write_pages(vault, withheld)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    command = next(command for command in commands.COMMANDS if command.name == "activate_context")

    def carried():
        clear_reader_caches(vault)
        with request_scope(EXTERNAL):
            packet = writer_lease.invoke_command(command, vault, turn=CARRY_TURN, max_chars=4000)
        turn_slice = packet["turn_slice"]
        return packet["abstained"], turn_slice["state"], [item["path"] for item in turn_slice["items"]]

    decided, in_carry = decisions_of(monkeypatch), []
    admit, publish = lexstore.LexicalStore._request_admitted_paths, lexstore.LexicalStore._publish_verdicts

    def admitting(self, conn, context, scope="kb"):
        start = len(decided)
        try:
            return admit(self, conn, context, scope)
        finally:
            in_carry.append(decided[start:])

    def publishing(self, plan, admission):
        decided.extend(plan.missing)
        return publish(self, plan, admission)

    monkeypatch.setattr(lexstore.LexicalStore, "_request_admitted_paths", admitting)
    monkeypatch.setattr(lexstore.LexicalStore, "_publish_verdicts", publishing)
    present = carried()
    asked = {path for window in in_carry for path in window}
    assert in_carry, "the dispatched carry ranked on no admission"
    delete_pages(vault, withheld)
    absent = carried()

    assert not present[0] and present[1] == "ready" and CARRY_PAGE in present[2]
    assert present == absent
    assert asked & withheld.keys() == set()


def test_a_restricted_activation_times_each_stage_of_its_lexical_query(vault, budget_free):
    """A slow activation turn on a store-mode vault is attributed by the trace alone: the ranked
    query's six stages are spans inside `lexical.query`, each within its time."""
    from evermatter import call_spans, writer_lease

    _seed_carry_pages(vault)
    withheld = {
        f"Knowledge Base/Notes/Shed/Quillon Log {n:02d}.md":
        unit_page(f"Quillon Log {n:02d}", f"Quillon vantry window log {n}. ^l", SECRET_TAG)
        for n in range(12)
    }
    write_pages(vault, withheld)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    command = next(command for command in commands.COMMANDS if command.name == "activate_context")
    clear_reader_caches(vault)

    call = call_spans.MCP_CALL_TOKEN.set("activation-stages")
    try:
        with request_scope(EXTERNAL):
            packet = writer_lease.invoke_command(command, vault, turn=CARRY_TURN, max_chars=4000)
    finally:
        call_spans.MCP_CALL_TOKEN.reset(call)
    spans = {span["name"]: span for span in call_spans.pop_call_spans("activation-stages")}

    stages = [
        f"lexical.query.{stage}"
        for stage in ("admission", "catalogue_rows", "match", "statistics", "postings", "scoring")
    ]
    assert not packet["abstained"] and CARRY_PAGE in {item["path"] for item in packet["turn_slice"]["items"]}
    assert [name for name in stages if name not in spans] == [], sorted(spans)
    assert call_spans.OVERFLOW_SPAN not in spans
    assert "command.body" in spans
    # The stages are disjoint parts of the query, so together they cannot outlast it. Each span's
    # milliseconds are rounded to 0.01.
    assert sum(spans[name]["ms"] for name in stages) <= spans["lexical.query"]["ms"] + 0.005 * len(stages)


def test_a_dispatched_restricted_activation_decides_no_withheld_stored_page_on_its_own(
    vault, budget_free, monkeypatch,
):
    """The whole dispatched `activate_context` request, its map lane included, takes the caller's
    cut for the pages that the store holds. The map decided each catalogue entry on its own,
    withheld pages included, before it chose a single row."""
    from evermatter import writer_lease

    _seed_carry_pages(vault)
    write_pages(vault, {"Knowledge Base/Entities/People/Ada Quillon.md": entity_page("Ada Quillon")})
    withheld = {
        **{
            f"Knowledge Base/Notes/Shed/Quillon Log {n:02d}.md":
            unit_page(f"Quillon Log {n:02d}", f"Quillon vantry window log {n}. ^l", SECRET_TAG)
            for n in range(8)
        },
        # Entities are map rows, so the map lane reads them.
        **{
            f"Knowledge Base/Entities/People/Shed Keeper {n:02d}.md": entity_page(f"Shed Keeper {n:02d}", SECRET_TAG)
            for n in range(4)
        },
    }
    write_pages(vault, withheld)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    command = next(command for command in commands.COMMANDS if command.name == "activate_context")

    def activated():
        clear_reader_caches(vault)
        with request_scope(EXTERNAL):
            packet = writer_lease.invoke_command(command, vault, turn=CARRY_TURN, max_chars=4000)
        return packet["abstained"], packet["map"]["items"], packet["turn_slice"]["items"]

    decided = decisions_of(monkeypatch)
    publish = lexstore.LexicalStore._publish_verdicts

    def publishing(self, plan, admission):
        decided.extend(plan.missing)
        return publish(self, plan, admission)

    monkeypatch.setattr(lexstore.LexicalStore, "_publish_verdicts", publishing)
    present = activated()
    asked = set(decided)
    delete_pages(vault, withheld)
    absent = activated()

    assert not present[0] and present[1] and CARRY_PAGE in {item["path"] for item in present[2]}
    assert present == absent
    assert asked & withheld.keys() == set()


def test_a_restricted_task_discovery_decides_no_stored_page_on_its_own(vault, monkeypatch):  # noqa: F811
    """Task discovery offers the catalogue's pages that its caller may see. Decided through the
    release filter, each stored page cost a release decision, withheld pages included; the
    caller's cut decides the pages that the store holds."""
    from types import SimpleNamespace

    from evermatter import context_catalogue, context_views

    released = {
        f"Knowledge Base/Notes/Grove/Grove {n:02d}.md": unit_page(f"Grove {n:02d}", f"Orchard note {n}. ^g")
        for n in range(6)
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Ledger {n:02d}.md":
        unit_page(f"Ledger {n:02d}", f"Orchard ledger {n}. ^l", SECRET_TAG)
        for n in range(6)
    }
    store_vault(vault, released, withheld)
    entries = tuple(
        context_catalogue.TaskEntry(f"entry-{n}", "page", path, None, path.rsplit("/", 1)[-1][:-3], "active")
        for n, path in enumerate(sorted({**released, **withheld}))
    )
    catalogue = SimpleNamespace(task_entries=lambda: entries)

    decided = decisions_of(monkeypatch)
    with request_scope(EXTERNAL), read.request_snapshot(vault):
        caller = context_views.CallerView.current(vault)
        offered = {entry.path for entry in working_set._task_entries(vault, catalogue, caller)}

    assert offered == set(released)
    assert [path for path in decided if path.startswith("Knowledge Base/Notes/")] == []


def test_a_plan_anchor_whose_row_the_store_withholds_stays_withheld_behind_the_page_cut(vault, monkeypatch):  # noqa: F811
    """Defect: the cut wrappers were plain functions, which dropped the caller view's Planning-row release, so a plan
    anchor whose row the store withholds passed the map, task discovery and resolution once a cut applied."""
    from types import SimpleNamespace

    from test_vault_store_page_cut import SECRET_TAG, note, store_vault

    from evermatter import context_catalogue, context_views, plan_row_release
    from evermatter.working_set_resolve import AnchorFacts, anchor_visible

    board = "Knowledge Base/Planning/Board.md"
    store_vault(
        vault,
        {board: note("Board", "Plan board."), "Knowledge Base/Notes/Open.md": note("Open", "Open note.")},
        {"Knowledge Base/Notes/Secret.md": note("Secret", "Secret note.", SECRET_TAG)},
    )
    # The store withholds the row that the anchor names, though its page is released.
    monkeypatch.setattr(plan_row_release.PlanRowRelease, "released", lambda self, anchor_id, has_page: False)
    row = AnchorFacts(
        anchor_id="row-1", path=board, ref="exomem://plan/board/row-1", title="Row", kind="plan",
        lifecycle="active", aliases=(), terms=(), categories=(), neighbourhood=frozenset(),
    )
    with request_scope(EXTERNAL), read.request_snapshot(vault):
        caller = plan_row_release.PagesWithPlanRows(
            egress.restricted_release_filter(vault), plan_row_release.PlanRowRelease(vault)
        )
        assert egress.request_caller_cut(vault, caller, None) is not None
        assert not anchor_visible(row, caller)
        assert not anchor_visible(row, working_set._anchor_sees(vault, None, caller))
        # Task discovery wraps the caller's view in the same cut.
        catalogue = SimpleNamespace(task_entries=lambda: [
            context_catalogue.TaskEntry("row-1", "plan", board, "exomem://plan/board/row-1", "Row", "active"),
        ])
        current = context_views.CallerView.current(vault)
        assert getattr(current.visible, "plan_rows", None) is not None
        assert working_set._task_entries(vault, catalogue, current) == []


def test_the_media_worker_catalogue_reads_answer_in_store_mode(vault):
    """Defect: a catalogue read that named the lexical page table itself was refused by the store guard, so transcript
    matching found no subtitles page and no phrase hit in store mode."""
    rel = "Knowledge Base/Notes/Talk subtitles.md"
    store_vault(vault, {rel: unit_page("Talk subtitles", "the keeper trims the lantern wick")}, {})
    kind = lexstore.page_file_types(vault, [rel])[rel]

    phrase = tuple(bm25.tokenize("keeper trims the lantern", query=True))
    assert rel in lexstore.pages_of_types(vault, {kind}, limit=50)
    assert lexstore.phrase_candidates(vault, [phrase], file_types={kind}, limit=5) == [rel]

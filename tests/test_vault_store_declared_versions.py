"""An owner version that declares its pages costs a pass over those pages, not over the whole vault.

A pass once derived every row of every page after each new owner version. A version may now declare
the pages whose graph rows it changes (`rederive.GRAPH_ROWS_ONLY`). A pass over declared versions
alone must end at the rows of a pass over every page, and must fall back to that pass whenever
anything else of the store may be behind.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from test_frontmatter_link_targets import _derive_as_before, _pages
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_rederive import (
    READ_ONLY_NOTES,
    assert_cold_derivation,
    commit_policy,
    filler_pages,
    project,
    rows,
    settle_to_the_end,
)

from evermatter import epistemic_graph, semantic_index
from evermatter import vault as vault_module
from evermatter.governance import page_admission
from evermatter.relayout import store_change
from evermatter.vault_store import (
    derivation,
    derive,
    rederive,
    resident_catalogue,
    sensitivity_lineage,
    write,
)

MANAGED = "Knowledge Base/"
VERSION = rederive.FRONTMATTER_LINKS_OWNER_VERSION
DECLARED = "SELECT DISTINCT source_path FROM graph_edges WHERE origin = 'frontmatter' ORDER BY source_path"
EVERY_PAGE = (
    "SELECT path FROM store_pages UNION SELECT path FROM pages UNION SELECT path FROM identities ORDER BY path"
)


def put(root, bound, pages: dict[str, str]) -> None:
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=tuple(write.PagePut(rel, text.encode()) for rel, text in pages.items()),
    ))
    project(bound, root)
    derivation.drain(root, bound)


def meta(root, key: str) -> str | None:
    found = rows(root, "SELECT value FROM store_meta WHERE key = ?", key)
    return found[0][0] if found else None


def set_meta(bound, key: str, value: str) -> None:
    with bound.handle.transaction() as tx:
        rederive._set(tx, key, value)


def cursor(root) -> dict:
    return json.loads(meta(root, rederive.PASS))


@pytest.fixture
def older(stored, writer, monkeypatch):  # noqa: F811
    """A store that the release before settled, with pages that the new version changes among pages that it does not."""
    filler_pages(writer, stored, 6)
    with monkeypatch.context() as before:
        _derive_as_before(before)
        put(stored, writer, _pages(MANAGED))
        set_meta(writer, rederive.OWNER_SCHEMA, str(VERSION - 2))
        assert settle_to_the_end(stored, writer)[-1] == rederive.DONE
    assert meta(stored, rederive.OWNER_SCHEMA) == str(VERSION - 1)
    assert rederive.owner_schema_behind(writer.connection)
    return stored


@pytest.fixture
def derived(monkeypatch) -> dict[str, list[str]]:
    """The pages that each kind of derivation is given: every row of the page, or its graph rows alone."""
    seen: dict[str, list[str]] = {"every row": [], "graph rows": []}

    def record(kind, name):
        real = getattr(derive, name)

        def recorded(tx, root, rels, **options):
            seen[kind].extend(rels)
            return real(tx, root, rels, **options)

        monkeypatch.setattr(derive, name, recorded)

    record("every row", "rederive_pages")
    record("graph rows", "rederive_graph_rows")
    return seen


def named(root) -> list[str]:
    return [path for (path,) in rows(root, DECLARED)]


def every_page(root) -> list[str]:
    return [path for (path,) in rows(root, EVERY_PAGE)]


#: What moves with every write of a page's rows, even of equal ones: how often, in which order and under which row id.
WRITE_LOG = {"store_meta", "store_mode", "catalogue_changes", "unit_revisions"}
WRITE_COUNTERS = {"generation", "unit_links_generation", "frequency_revision"}


def dump(root) -> dict[str, list]:
    """Every row of every table but the log of the writes. A full-text index is compared by `assert_cold_derivation`."""
    tables = dict(rows(root, "SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
    indexes = tuple(f"{name}_" for name, sql in tables.items() if sql.startswith("CREATE VIRTUAL"))
    return {
        table: sorted((row for row in rows(root, f'SELECT * FROM "{table}"') if row[0] not in WRITE_COUNTERS), key=repr)
        for table, sql in tables.items()
        if table not in WRITE_LOG and not table.startswith(indexes) and not sql.startswith("CREATE VIRTUAL")
    }


def test_a_pass_over_a_declared_version_ends_at_the_rows_of_a_pass_over_every_page(
    older, writer, derived, monkeypatch, tmp_path,  # noqa: F811
):
    before, wanted = dump(older), named(older)
    assert 0 < len(wanted) < len(every_page(older)) - 6

    assert settle_to_the_end(older, writer)[-1] == rederive.DONE

    assert derived == {"every row": [], "graph rows": wanted}
    assert not rederive.owner_schema_behind(writer.connection)
    assert rederive.pending(writer.connection, older) == rederive.IDLE
    selective = dump(older)
    changed = {table for table in selective if selective[table] != before[table]}
    assert changed == {"graph_edges", "graph_dependencies", "graph_dependency_coverage"}
    assert_cold_derivation(older, tmp_path)

    monkeypatch.setattr(rederive, "GRAPH_ROWS_ONLY", {})
    set_meta(writer, rederive.OWNER_SCHEMA, str(VERSION - 1))
    settle_to_the_end(older, writer)
    assert sorted(derived["every row"]) == every_page(older)
    assert dump(older) == selective


def test_a_selection_joins_the_pages_of_every_declared_version_in_between(older, writer, derived, monkeypatch):  # noqa: F811
    filler = "SELECT path FROM store_pages WHERE path LIKE '%/Filler 00%'"
    monkeypatch.setattr(rederive, "OWNER_SCHEMA_VERSION", VERSION + 1)
    monkeypatch.setattr(rederive, "GRAPH_ROWS_ONLY", {**rederive.GRAPH_ROWS_ONLY, VERSION + 1: filler})

    settle_to_the_end(older, writer)

    assert derived["graph rows"] == sorted({*named(older), *(path for (path,) in rows(older, filler))})
    assert derived["every row"] == []
    assert meta(older, rederive.OWNER_SCHEMA) == str(VERSION + 1)


def test_a_version_that_declares_nothing_derives_every_page(older, writer, derived, monkeypatch):  # noqa: F811
    monkeypatch.setattr(rederive, "OWNER_SCHEMA_VERSION", VERSION + 1)

    settle_to_the_end(older, writer)

    assert derived == {"every row": every_page(older), "graph rows": []}
    assert meta(older, rederive.OWNER_SCHEMA) == str(VERSION + 1)


def test_a_pass_over_every_page_that_an_earlier_release_began_goes_on_over_the_declared_pages(
    older, writer, derived, monkeypatch, tmp_path,  # noqa: F811
):
    monkeypatch.setattr(rederive, "BATCH_PAGES", 20)
    with monkeypatch.context() as earlier:
        earlier.setattr(rederive, "GRAPH_ROWS_ONLY", {})
        assert rederive.settle(older, writer) == rederive.ADVANCED
    record = cursor(older)
    assert record.keys() == {"target", "after", *rederive._generation()}, "the record that the earlier release wrote"
    assert derived["every row"] == every_page(older)[:20]
    derived["every row"].clear()

    settle_to_the_end(older, writer)

    assert derived == {"every row": [], "graph rows": [path for path in named(older) if path > record["after"]]}
    assert derived["graph rows"] and derived["graph rows"] != named(older)
    assert_cold_derivation(older, tmp_path)


def test_a_release_that_knows_no_selective_pass_starts_such_a_pass_over(older, writer, monkeypatch):  # noqa: F811
    def cursor_of_that_release(tx):
        row = tx.execute("SELECT value FROM store_meta WHERE key = ?", (rederive.PASS,)).fetchone()
        recorded = json.loads(row[0])
        if (isinstance(recorded, dict) and isinstance(recorded.get("after"), str)
                and all(recorded.get(key) == value for key, value in rederive._generation().items())):
            return recorded
        return None

    monkeypatch.setattr(rederive, "BATCH_PAGES", 4)
    assert rederive.settle(older, writer) == rederive.ADVANCED
    assert rederive._cursor(writer.connection)["after"] == named(older)[3]
    assert cursor_of_that_release(writer.connection) is None

    monkeypatch.setattr(rederive, "GRAPH_ROWS_ONLY", {})
    assert rederive.settle(older, writer) == rederive.ADVANCED
    assert cursor_of_that_release(writer.connection)["after"] == every_page(older)[3], "it began at the first page"


def moved_parser(root, bound, monkeypatch):
    monkeypatch.setattr(semantic_index, "PARSER_VERSION", semantic_index.PARSER_VERSION + 1)


def moved_policy(root, bound, monkeypatch):
    commit_policy(bound, root, READ_ONLY_NOTES)
    project(bound, root)


def lost_lineage(root, bound, monkeypatch):
    set_meta(bound, sensitivity_lineage.READY, "0")


def moved_admission(root, bound, monkeypatch):
    monkeypatch.setattr(page_admission, "FACTS_VERSION", page_admission.FACTS_VERSION + 1)


def older_catalogue(root, bound, monkeypatch):
    with bound.handle.transaction() as tx:
        tx.execute("UPDATE meta SET value = '0' WHERE key = 'schema_version'")


def older_unit_links(root, bound, monkeypatch):
    with bound.handle.transaction() as tx:
        tx.execute("DELETE FROM graph_meta WHERE key = 'unit_links_generation'")


@pytest.mark.parametrize(
    "move", [moved_parser, moved_admission, moved_policy, lost_lineage, older_catalogue, older_unit_links],
)
def test_a_pass_starts_over_with_every_page_once_something_else_is_behind(
    older, writer, derived, monkeypatch, tmp_path, move,  # noqa: F811
):
    monkeypatch.setattr(rederive, "BATCH_PAGES", 4)
    assert rederive.settle(older, writer) == rederive.ADVANCED
    assert derived == {"every row": [], "graph rows": named(older)[:4]}

    move(older, writer, monkeypatch)
    derived["graph rows"].clear()
    settle_to_the_end(older, writer)

    assert derived == {"every row": every_page(older), "graph rows": []}
    assert not rederive.owner_schema_behind(writer.connection)
    if move is not moved_parser:  # the cold derivation of the test reads the parser's own version
        assert_cold_derivation(older, tmp_path)


def test_claim_rules_that_move_during_a_selective_pass_still_get_their_own_pass(
    older, writer, derived, monkeypatch,  # noqa: F811
):
    before = meta(older, sensitivity_lineage.DIGEST)
    monkeypatch.setattr(rederive, "BATCH_PAGES", 4)
    assert rederive.settle(older, writer) == rederive.ADVANCED
    monkeypatch.setattr(sensitivity_lineage.ClaimRules, "digest", lambda self: "other rules")

    settle_to_the_end(older, writer)
    assert derived["every row"] == []
    assert meta(older, sensitivity_lineage.DIGEST) == before, "no page derived its lineage under the new rules"

    for _ in range(20):
        if sensitivity_lineage.pending(writer.connection, older) != rederive.READY:
            break
        sensitivity_lineage.settle(older, writer)
    assert rederive.pending(writer.connection, older) == rederive.READY
    settle_to_the_end(older, writer)
    assert derived["every row"] == every_page(older)
    assert meta(older, sensitivity_lineage.DIGEST) == "other rules"


def test_a_page_saved_and_a_page_deleted_during_a_selective_pass_end_at_the_cold_rows(
    older, writer, monkeypatch, tmp_path,  # noqa: F811
):
    monkeypatch.setattr(rederive, "BATCH_PAGES", 4)
    wanted = named(older)
    assert rederive.settle(older, writer) == rederive.ADVANCED
    source = _pages(MANAGED)[wanted[0]]
    put(older, writer, {
        f"{MANAGED}Entities/Concepts/aa-before.md": source,
        f"{MANAGED}Entities/Concepts/zz-after.md": source,
        wanted[-2]: source.replace("Field 0", "Changed"),
    })
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=(write.PageDelete(wanted[1]), write.PageDelete(wanted[-1])),
    ))
    project(writer, older)

    settle_to_the_end(older, writer)
    derivation.drain(older, writer)
    assert not {wanted[1], wanted[-1]} & {*named(older)}
    assert_cold_derivation(older, tmp_path)


def test_a_selected_path_that_the_store_holds_no_page_at_leaves_no_rows(older, writer, tmp_path):  # noqa: F811
    gone = f"{MANAGED}Notes/zz-gone.md"
    with writer.handle.transaction() as tx:
        edge = tx.execute("SELECT * FROM graph_edges WHERE origin = 'frontmatter' LIMIT 1")
        columns = [name for name, *_ in edge.description]
        row = {**dict(zip(columns, edge.fetchone(), strict=True)), "source_path": gone, "edge_key": "left behind"}
        tx.execute(f"INSERT INTO graph_edges({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", (*row.values(),))
    assert named(older)[-1] == gone

    settle_to_the_end(older, writer)

    assert gone not in named(older)
    assert_cold_derivation(older, tmp_path)


def test_a_page_that_does_not_derive_keeps_the_version_unrecorded_and_is_named(older, writer, monkeypatch):  # noqa: F811
    broken = named(older)[6]
    derive_rows = epistemic_graph.page_graph_rows
    with monkeypatch.context() as patched:
        def fail(root, rel, *arguments, **options):
            if rel == broken:
                raise ValueError("no rows")
            return derive_rows(root, rel, *arguments, **options)

        patched.setattr(epistemic_graph, "page_graph_rows", fail)
        with pytest.raises(ValueError, match="no rows"):
            settle_to_the_end(older, writer)
        assert meta(older, rederive.OWNER_SCHEMA) == str(VERSION - 1)
        assert store_change.settle(writer) == f"{broken} does not derive: no rows."
        assert meta(older, rederive.OWNER_SCHEMA) == str(VERSION - 1)

    assert store_change.settle(writer) is None
    assert meta(older, rederive.OWNER_SCHEMA) == str(VERSION)


def test_an_object_that_the_pass_creates_makes_it_a_pass_over_every_page_for_later_builds_too(
    older, writer, derived, monkeypatch, tmp_path,  # noqa: F811
):
    with writer.handle.transaction() as tx:
        tx.execute("DROP TABLE prior_paths")
    monkeypatch.setattr(rederive, "BATCH_PAGES", 20)
    assert rederive.settle(older, writer) == rederive.ADVANCED
    assert cursor(older)["whole"] is True
    writer.handle.owner_objects_cookie = None  # a restarted service has another writer

    monkeypatch.setattr(rederive, "OWNER_SCHEMA_VERSION", VERSION + 1)
    monkeypatch.setattr(rederive, "GRAPH_ROWS_ONLY", {**rederive.GRAPH_ROWS_ONLY,
                                                      VERSION + 1: rederive.GRAPH_ROWS_ONLY[VERSION]})
    derived["every row"].clear()
    settle_to_the_end(older, writer)

    assert derived == {"every row": every_page(older), "graph rows": []}


def test_the_owner_objects_are_compared_once_per_writer_and_again_when_one_is_missing(
    older, writer, monkeypatch,  # noqa: F811
):
    calls = []
    create = rederive._create_owner_objects
    monkeypatch.setattr(rederive, "_create_owner_objects", lambda tx, root: calls.append(1) or create(tx, root))
    monkeypatch.setattr(rederive, "BATCH_PAGES", 4)
    writer.handle.owner_objects_cookie = None  # as a writer that has not compared them yet
    for _ in range(3):
        assert rederive.settle(older, writer) == rederive.ADVANCED
    assert len(calls) == 1

    with writer.handle.transaction() as tx:
        tx.execute("DROP TABLE prior_paths")
    assert rederive.settle(older, writer) == rederive.ADVANCED
    assert len(calls) == 2
    assert rows(older, "SELECT COUNT(*) FROM sqlite_master WHERE name = 'prior_paths'") == [(1,)]


def test_a_selective_pass_builds_the_resolver_once_after_a_start(older, writer, monkeypatch):  # noqa: F811
    built = []
    build = vault_module.WikilinkResolver.from_entries
    monkeypatch.setattr(vault_module.WikilinkResolver, "from_entries",
                        staticmethod(lambda *arguments, **options: built.append(1) or build(*arguments, **options)))
    monkeypatch.setattr(rederive, "BATCH_PAGES", 4)
    resident_catalogue.forget()

    outcomes = settle_to_the_end(older, writer)

    assert len(outcomes) > 3
    assert len(built) == 1


class Clock:
    """A clock that only the work moves: each derivation costs `fixed` once and `page` for each page."""

    def __init__(self, monkeypatch, fixed: float, page: float) -> None:
        self.now, self.pieces = 1000.0, []

        def cost(tx, root, rels, **options):
            self.now += fixed + page * len(rels)
            self.pieces.append(len(rels))
            return derive.ResolverDelta((), (), catalogue=({}, None), fixed_seconds=fixed)

        monkeypatch.setattr(rederive, "time", SimpleNamespace(monotonic=lambda: self.now))
        monkeypatch.setattr(derive, "rederive_pages", cost)
        monkeypatch.setattr(derive, "rederive_graph_rows", cost)


@pytest.mark.parametrize("graph_only", [False, True])
def test_a_piece_leaves_the_fixed_cost_out_of_a_pages_cost(stored, writer, monkeypatch, graph_only):  # noqa: F811
    clock = Clock(monkeypatch, fixed=0.25, page=0.0625)
    paths = [f"page {number:02d}" for number in range(rederive.BATCH_PAGES)]

    def batch(slice_seconds, stop=None) -> list[int]:
        clock.pieces.clear()
        with writer.handle.transaction() as tx:
            derived, _ = rederive._derive_pieces(
                tx, stored, writer, paths, (0, 0, ""), graph_only=graph_only,
                deadline=clock.now + slice_seconds, stop=stop,
            )
        assert derived == sum(clock.pieces)
        return list(clock.pieces)

    # Nothing is measured yet: four pages, then the four that fit beside the fixed cost in the half second left.
    assert batch(1.0) == [4, 4]
    assert batch(1.0) == [12]
    assert batch(0.0625) == [4], "a busy store still moves the pass"
    assert batch(1.0, stop=lambda: True) == [12], "a waiting request ends the batch after its piece"
    writer.handle.registry_pace = None
    assert batch(1.0, stop=lambda: True) == [4]
    # Three more pages would fit, but a piece of fewer than four does not pay for the fixed cost.
    writer.handle.registry_pace = None
    assert batch(0.9375) == [4]

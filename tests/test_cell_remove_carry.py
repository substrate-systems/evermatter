"""A cell's state moves to a fresh place without one item, and nothing else is lost (OpenSpec remove-item-from-cloud-cell).

The first half runs the carry on a real store cell: the migration suite's vault in store mode, with an item that other
pages, a Records row and the log name. The copy then takes the place of the old state at the same path, as a new volume
does under a cell, and a writer and the owner passes run on it. The second half checks the refusals on small hand-made
state, because each of them must stop the run before it writes anything.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import quote

import pytest
from test_collection_store_migration import stop_writer
from test_collection_store_writer import CID
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import FOLLOW_UP, HEALTH, OWNER, note, reads_as_fresh, settle_lineage
from test_vault_store_migration import ALPHA, BETA, DIAGRAM, build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_rederive import assert_cold_derivation, settle_to_the_end
from test_vault_store_scope_sets import commit

from evermatter import (
    cell_remove_carry,
    compiled_history,
    face_store,
    generated_fragment_store,
    memory_refs,
    registry_history,
    reserved_paths,
    semantic_index,
    state_families,
    state_migration,
    state_paths,
    unicode_forms,
    write_intake,
)
from evermatter import vault as vault_module
from evermatter.cell_remove_carry import CarryRefused, Code, Folders, Place, Removal
from evermatter.collection_store import connection, preview, schema
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import store as governance_store
from evermatter.governance.principal import request_scope
from evermatter.record_memory import record_memory
from evermatter.state_families import Tree
from evermatter.vault_store import (
    derivation,
    migrate,
    mode,
    projector,
    read,
    redacted_log,
    rederive,
    scope_pass,
    sensitivity_lineage,
    store_guard,
    write,
)

KEY = bytes(range(32))

FIRST_SCAN = "Knowledge Base/Sources/First Scan.md"
SCAN = "Knowledge Base/Sources/Clinic Scan.md"
SCAN_ID = "00000000-0000-4000-8000-0000000000a1"
PHRASE = "The scan shows a sprained ankle."
HARBOUR = "Knowledge Base/Sources/Harbour Scan.md"
SUMMARY = "Knowledge Base/Notes/Visit Summary.md"
SUMMARY_ID = "00000000-0000-4000-8000-0000000000a2"
TIDES = "Knowledge Base/Notes/Tide Table.md"
LATER = "Knowledge Base/Notes/Later.md"

ITEM = Removal(pages=frozenset({SCAN}), identities=frozenset({SCAN_ID}))

#: The tables that a carry writes anew: the log gets its tokens, and the owners start their passes again.
REWRITTEN = frozenset({"store_audit", "store_meta", "store_mode_objects", "item_reference_state", "item_date_state",
                       "sensitivity_retired", "sensitivity_removals", "sensitivity_retired_unknown",
                       "sensitivity_assessments"})


# ------------------------------------------------------------------------------------------------------- a store cell


@dataclass(frozen=True)
class Cell:
    root: Path
    folders: Folders
    #: The point of the log before the item's last rows.
    followed: int


@contextmanager
def opened(root: Path) -> Iterator[CollectionWriter]:
    """The store's writer, bound as the store thread binds it, and closed at the end, so that the state can move."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        bound = CollectionWriter(root, handle)
        token = preview._BOUND.set((root.resolve(), bound, False))
        try:
            yield bound
        finally:
            preview._BOUND.reset(token)


def settled(root: Path, bound: CollectionWriter) -> None:
    """Write every file and run the derivation and the owner passes, until nothing is due."""
    assert not (unsettled := projector.drain(root, bound)), unsettled
    derivation.drain(root, bound)
    settle_to_the_end(root, bound)
    settle_lineage(root, bound)
    retry = scope_pass.Retry()
    while scope_pass.settle(root, bound, retry) == rederive.ADVANCED:
        pass
    derivation.drain(root, bound)


def scan_page(
    extra: str, title: str = "Clinic Scan", identity: str = SCAN_ID, text: str = PHRASE,
) -> bytes:
    return note(f"title: {title}\ntype: source\nexomem_id: {identity}\nevidence_file: {DIAGRAM}\n{extra}",
                f"{text} See [[diagram.bin]].\n")


def moved_from(path: str) -> str:
    """The line by which a moved page keeps its old path, so that an old link still leads to it."""
    return f"moved_from:\n  - path: {path}\n"


def kept_history(root: Path, path: str, source: str, wordings: list[str]) -> list[str]:
    """Write one history entry for each earlier wording of the page, the oldest first. Return their paths."""
    parent_ref = semantic_index.build_parent_index_state(root, path, source=source).document.parent_ref
    directory = root / compiled_history.history_dir(parent_ref)
    directory.mkdir(parents=True)
    written = []
    for at, wording in enumerate(wordings):
        moment = dt.datetime(2026, 1, 1, 0, 0, at, tzinfo=dt.UTC)
        file = directory / f"{registry_history.version_id(moment, f'{at:08x}')}.json"
        file.write_text(json.dumps({
            "version": compiled_history.ENTRY_VERSION, "path": path, "parent_ref": parent_ref,
            "before_hash": vault_module.content_hash(wording), "prior": {"source": wording},
            "actor": {"audience": "owner"}, "affected_units": [],
        }), encoding="utf-8")
        written.append(file.relative_to(root).as_posix())
    return written


def summary_text(wording: str) -> str:
    return note(f"title: Visit Summary\ntype: note\nexomem_id: {SUMMARY_ID}\nsources: [\"[[Clinic Scan]]\"]\n",
                f"{wording}\n").decode()


def fragment(root: Path) -> Path:
    """A generated file of another Source, in the reserved folder that holds them."""
    return generated_fragment_store.canonical_root(root) / "other-source" / "head.json"


@pytest.fixture(params=[HEALTH], ids=["a known class"])
def label(request) -> str:
    return request.param


@pytest.fixture
def cell(vault, label) -> Cell:  # noqa: F811
    """A store cell with an item that shares its original, moved once, and is cited by a page and a Records row; beside
    it an old citation of another moved page, a grant, a face setting and a held save that have nothing to do with it."""
    root = vault
    (root / "Knowledge Base/Sources").mkdir(exist_ok=True)
    (root / FIRST_SCAN).write_bytes(scan_page(f"{label}\n"))
    (root / HARBOUR).write_bytes(scan_page("", "Harbour Scan", memory_refs.new_id(), "The harbour at low water."))
    current = summary_text("The visit went well.")
    (root / SUMMARY).write_text(current)
    kept_history(root, SUMMARY, current, [summary_text("The visit is planned."), summary_text("The visit was moved."),
                                          summary_text("The visit took place.")])
    fragment(root).parent.mkdir(parents=True)
    fragment(root).write_text('{"kept": "a generated file of another Source"}\n')
    build_indexes(root)
    assert migrate_apply(root) == 0

    with opened(root) as bound:
        settled(root, bound)
        move(bound, FIRST_SCAN, SCAN, scan_page(f"{label}\n{moved_from(FIRST_SCAN)}"))
        # Its new title is another one too, so only the old path answers the old link.
        move(bound, BETA, TIDES, note(f"title: Tide Table\ntype: note\n{moved_from(BETA)}", "High water at noon.\n"))
        settled(root, bound)
        with request_scope(OWNER):
            bound.append_record(CID, item={"title": "Clinic follow-up"}, item_key=FOLLOW_UP, sources=(SCAN,), why="capture")
        followed = stored(root, "SELECT max(seq) FROM store_audit")[0][0]
        commit(bound, {SCAN: scan_page(f"{label}\n{moved_from(FIRST_SCAN)}", text=f"{PHRASE} It heals.")})
        settled(root, bound)

    with closing(governance_store.open_connection(root)) as grants, grants:
        grants.execute(
            "INSERT INTO governance_session_grants (grant_id, authorization_session, audience, purpose, ceiling, paths, "
            "fingerprints, token_jti, status, prepared_event_id, created_at, expires_at, revoked_at, "
            "membership_manifest, policy_fingerprint) VALUES ('grant-1', 'session-1', 'external', 'review', 6, ?, '[]', "
            "'token-1', 'active', NULL, 1.0, 2.0, NULL, '[]', 'policy-1')", (json.dumps([TIDES]),),
        )
    with closing(face_store.connect_index(root)) as faces:
        face_store.record_opt_in(faces, at="2026-01-05T10:00:00+00:00", surface="test")
    with write_intake._write(root, create=True) as held:
        held.execute(
            "INSERT INTO intake (id, command, arguments, principal, surface, state, accepted_at, updated_at, "
            "next_attempt_at, error_code) VALUES ('held-1', 'create_note', ?, 'principal:owner', 'mcp', 'queued', 1.0, "
            "1.0, 1.0, 'WRITER_BUSY')", (json.dumps({"title": "Harbour plan", "content": "Count the boats."}),),
        )
    return Cell(root, at_rest(root), followed)


def move(bound: CollectionWriter, src: str, dst: str, body: bytes) -> None:
    moves = (write.PageMove(src, dst, body=body),)
    write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "tidy", moves=moves))


def at_rest(root: Path) -> Folders:
    """The state folders once nothing writes to them and every SQLite log is inside its database."""
    stop_writer()
    state = state_paths.vault_state_dir(root)
    for file in list(state.rglob("*")):
        if file.is_file() and file.stat().st_size and file.read_bytes()[:16] == b"SQLite format 3\x00":
            with closing(sqlite3.connect(file)) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return Folders(vault=root, state=state)


def fresh(tmp_path: Path) -> Folders:
    return Folders(vault=tmp_path / "new" / "vault", state=tmp_path / "new" / "state")


def answered(source: Folders, removal: Removal) -> Removal:
    """The removal with each place that still names the item listed as staying. Nothing else may stand in the way."""
    found = cell_remove_carry.examine(source, removal)
    assert set(found.blockers) <= {Code.NAMES_ITEM}, CarryRefused(found.blockers)
    return replace(removal, stays=removal.stays | frozenset(found.blockers.get(Code.NAMES_ITEM, ())))


def put_in_place(source: Folders, target: Folders, tmp_path: Path) -> Folders:
    """Give the new folders the old ones' places. Return the old folders, set aside."""
    aside = Folders(vault=tmp_path / "old" / "vault", state=tmp_path / "old" / "state")
    aside.vault.parent.mkdir()
    for old, kept, new in ((source.vault, aside.vault, target.vault), (source.state, aside.state, target.state)):
        old.rename(kept)
        new.rename(old)
    state_migration.reset_state_resolution_cache_for_tests()
    return aside


def carried(cell: Cell, tmp_path: Path, removal: Removal = ITEM) -> tuple[Folders, cell_remove_carry.Examined]:
    target = fresh(tmp_path)
    did = cell_remove_carry.carry(cell.folders, target, answered(cell.folders, removal), KEY)
    return put_in_place(cell.folders, target, tmp_path), did


def raw(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


def stored(root: Path, sql: str, *arguments) -> list[tuple]:
    with closing(raw(connection.store_path(root))) as conn:
        return conn.execute(sql, arguments).fetchall()


def rows_of(path: Path) -> dict[str, set[tuple]]:
    """Every row of every table that no owner derives, each with its row id where the table has one.

    A carry builds the schema in a fresh file, so only what an object is counts there, not its place in the file. The
    owner pass makes the tables of inbound links itself, so a carried store starts without them.
    """
    with closing(raw(path)) as conn:
        kinds = {name: without for name, without in conn.execute(
            "SELECT name, wr FROM pragma_table_list WHERE schema = 'main' AND type != 'view'")}
        found = {
            name: set(conn.execute(f'SELECT {"" if kinds[name] else "rowid, "}* FROM "{name}"'))
            for name, entry in store_guard.REGISTRY.items() if name in kinds and not entry.derived
        }
        made_by_the_pass = migrate._tables_created_by(vault_module.create_inbound_schema)
        found["sqlite_schema"] = {row for row in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema")
                                  if row[2] not in made_by_the_pass}
        return found


def classes_by_item(root: Path) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for key, cls in stored(root, "SELECT i.key, s.class FROM sensitivity_items i JOIN sensitivity_support s "
                                 "ON s.item_id = i.item_id WHERE i.retired = 0"):
        found.setdefault(key, set()).add(cls)
    return found


def holds(folder: Path, text: str) -> list[str]:
    return sorted(file.relative_to(folder).as_posix() for file in folder.rglob("*")
                  if file.is_file() and text.encode() in file.read_bytes())


def test_everything_but_the_item_survives_and_the_new_cell_starts_and_rebuilds(cell, tmp_path):
    """Defect: a carry that loses or renumbers a row of something else, or a new cell that a writer cannot open, whose
    passes do not end, or whose derived rows differ from a cold derivation of its files."""
    root = cell.root
    with closing(raw(cell.folders.state / ".governance.sqlite")) as grants:
        granted = grants.execute("SELECT * FROM governance_session_grants").fetchall()
    faces, edges = face_store.read_setting(root), "SELECT * FROM graph_edges WHERE source_path = ? ORDER BY edge_key"
    cited = stored(root, edges, ALPHA)
    assert granted and faces.enabled and faces.consent_at, "the state must hold them for this check to mean anything"
    assert any(TIDES in str(edge) for edge in cited), "the old name of the moved page must still lead to it"
    assert stored(root, "SELECT path FROM prior_paths WHERE prior_path = ?", BETA) == [(TIDES,)]

    old, did = carried(cell, tmp_path)

    before, after = rows_of(old.state / cell_remove_carry.STORE_FILENAME), rows_of(connection.store_path(root))
    with closing(raw(old.state / cell_remove_carry.STORE_FILENAME)) as store:
        units = [unit for (unit,) in store.execute("SELECT id FROM store_unit_ids WHERE parent_path = ?", (SCAN,))]
    texts = (SCAN, SCAN_ID, FIRST_SCAN, *units)
    assert before.keys() == after.keys()
    for table in before.keys() - REWRITTEN:
        assert not after[table] - before[table], f"{table} holds a row that the old store did not hold"
        unrelated = [row for row in before[table] - after[table] if not any(text in str(row) for text in texts)]
        assert not unrelated, f"{table} lost a row of something else"
    assert {row[1] for row in before["store_pages"]} - {row[1] for row in after["store_pages"]} == {SCAN}
    assert DIAGRAM in {row[1] for row in after["store_binaries"]}, "another Source still needs the shared original"
    assert (root / DIAGRAM).read_bytes() == (old.vault / DIAGRAM).read_bytes()
    assert not (root / SCAN).exists() and (root / HARBOUR).read_bytes() == (old.vault / HARBOUR).read_bytes()
    counters = "SELECT name, seq FROM sqlite_sequence ORDER BY name"
    with closing(raw(old.state / cell_remove_carry.STORE_FILENAME)) as store:
        counted = {name: seq for name, seq in store.execute(counters) if name in before}
    assert {name: seq for name, seq in stored(root, counters) if name in before} == counted

    with closing(raw(state_paths.vault_state_dir(root) / ".governance.sqlite")) as grants:
        assert grants.execute("SELECT * FROM governance_session_grants").fetchall() == granted
    assert face_store.read_setting(root) == faces
    with closing(raw(write_intake.store_path(root))) as intake:
        held = intake.execute("SELECT id, arguments, state FROM intake").fetchall()
    assert [(each, json.loads(arguments)["title"], state) for each, arguments, state in held] == [
        ("held-1", "Harbour plan", "queued")]
    assert fragment(root).read_bytes() == (old.vault / fragment(root).relative_to(root)).read_bytes()
    assert holds(old.vault, PHRASE) and holds(old.state, PHRASE)
    assert not holds(root, PHRASE) and not holds(state_paths.vault_state_dir(root), PHRASE)
    assert {place.path for place in did.gone if place.tree is Tree.VAULT} == {SCAN}

    assert mode.store_mode_active(root)
    with opened(root) as bound:
        settled(root, bound)
        assert mode.status(root)["registry"] == rederive.CURRENT
        assert_cold_derivation(root, tmp_path)
        reads_as_fresh(root)
        assert stored(root, edges, ALPHA) == cited, "the old citation leads where it led"
        last = stored(root, "SELECT max(seq) FROM store_audit")[0][0]
        commit(bound, {LATER: note("title: Later\ntype: note\n")})
        settled(root, bound)
    assert stored(root, "SELECT seq FROM store_audit WHERE path = ?", LATER) == [(last + 1,)]


@pytest.mark.parametrize("label", [HEALTH, 'sensitivity: ["tidal"]'], ids=["a known class", "a class nobody defined"],
                         indirect=True)
def test_what_refers_to_the_item_keeps_the_class_that_it_had_through_it(cell, tmp_path):
    """Defect: a Records row or a page that was withheld because of the item is shown after the item is gone."""
    root = cell.root
    before = classes_by_item(root)
    row = stored(root, "SELECT row_id FROM items WHERE item_key = ?", FOLLOW_UP)[0][0]
    assert before[f"/row/{row}"] and before[SUMMARY], "both must have a class through the item"

    _old, did = carried(cell, tmp_path)
    assert did.kept_names

    with opened(root) as bound:
        settled(root, bound)
        after = classes_by_item(root)
        # The shared original has the class of a page only while that page links to it, as after an ordinary delete.
        for key in before.keys() - {SCAN, sensitivity_lineage.BINARY_KEY + DIAGRAM}:
            assert before[key] <= after.get(key, set()), key
        reads_as_fresh(root)
    removed = {text for table in ("sensitivity_retired", "sensitivity_removals", "sensitivity_retired_unknown")
               for row in stored(root, f"SELECT * FROM {table}") for text in map(str, row)}
    # Only a name that something which stays still cites keeps the class. No other word of the item does.
    cited_as = {name for (name,) in stored(root, "SELECT lookup_key FROM sensitivity_retired") if SCAN in name}
    assert cited_as <= {name for (name,) in stored(
        root, "SELECT c.lookup_key FROM sensitivity_claims c JOIN sensitivity_items i ON i.item_id = c.stater "
              "WHERE c.reverse = 0 AND i.retired = 0")}
    assert {text for text in removed if SCAN in text or FIRST_SCAN in text or PHRASE in text} == cited_as
    assert stored(root, "SELECT count(*) FROM sensitivity_removals WHERE inputs IS NOT NULL") == [(0,)]


def test_a_caller_without_the_class_still_gets_neither_the_row_nor_the_page(cell, tmp_path):
    """Defect: the class survives in a table, and the request that a guest sends reads past it."""
    root = cell.root
    restrict_external(root, HEALTH)
    source = at_rest(root)

    def told(who) -> tuple[str, tuple[str, ...] | None]:
        with request_scope(who):
            return str(record_memory(root, "query", collection=CID)), sensitivity_lineage.page_classes(root, SUMMARY)

    carried(replace(cell, folders=source), tmp_path)
    with opened(root) as bound:
        settled(root, bound)
        assert "Clinic follow-up" not in told(EXTERNAL)[0]
        assert "Clinic follow-up" in told(OWNER)[0]
        assert told(OWNER)[1] == ("health",)


def test_the_log_keeps_every_row_and_no_reader_starts_over(cell, tmp_path):
    """Defect: a log row of the item that keeps its path, its digest or its reason, a log that loses a row, or a reader
    whose point lies before such rows and that then reads the whole store again."""
    root = cell.root
    columns = "SELECT seq, revision, operation, origin, at, path, from_path, sha256, reason FROM store_audit ORDER BY seq"
    before = stored(root, columns)
    others = audited(root, [DIAGRAM, TIDES, ALPHA])
    assert audited(root, [SCAN]) and others[TIDES], "the log must know both pages for this check to mean anything"
    _old, did = carried(cell, tmp_path)
    after = stored(root, columns)

    assert [row[:5] for row in after] == [row[:5] for row in before]
    touched = [(old, new) for old, new in zip(before, after, strict=True) if old != new]
    assert did.redacted == len(touched) and {old[5] for old, _new in touched} == {SCAN, FIRST_SCAN}
    for old, (*_, path, from_path, digest, reason) in touched:
        assert path.startswith("removed-") and (from_path is None) == (old[6] is None)
        assert digest is None and reason == redacted_log.REASON
    assert not any(SCAN in str(row) or FIRST_SCAN in str(row) for row in after)
    moved = next(new for old, new in touched if old[2] == "move" and old[6] is not None)
    assert moved[6] == next(new[5] for old, new in touched if old[0] == moved[0] - 1), "the move keeps its two sides"

    with read.request_snapshot(root), read.snapshot(root) as view:
        reached, changed = view.pages_changed_since(cell.followed)
        assert reached == after[-1][0] and not any(path.startswith("removed-") for path in changed)
    assert audited(root, [SCAN]) == {}, "no byte of the item counts as Evermatter's own"
    assert audited(root, [DIAGRAM, TIDES, ALPHA]) == others


def audited(root: Path, paths: list[str]) -> dict[str, set[str]]:
    """The hashes that the projector takes from the log for each of these files, as if no file were recorded yet."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return projector._audited_for(reader, paths, {})


def test_a_page_reads_its_history_when_one_entry_is_gone(cell, tmp_path):
    """Defect: one missing history entry hides the others, or stops the read of the page."""
    root = cell.root
    prefix = compiled_history.history_root()
    entries = [path for (path,) in stored(root, "SELECT path FROM store_pages WHERE path LIKE ? ORDER BY path", f"{prefix}/%")]
    assert len(entries) == 3
    with request_scope(OWNER):
        earlier = compiled_history.read(root, path=SUMMARY)["revisions"]
    assert len(earlier) == 3
    at_rest(root)

    carried(cell, tmp_path, replace(ITEM, pages=ITEM.pages | {entries[1]}))

    with opened(root) as bound:
        settled(root, bound)
        with request_scope(OWNER):
            left = compiled_history.read(root, path=SUMMARY)["revisions"]
    assert [each["version"] for each in left] == [
        each["version"] for each in earlier if each["version"] != Path(entries[1]).stem]


def test_a_page_that_gives_up_its_citation_gets_its_new_bytes_in_the_file_and_the_store(cell, tmp_path):
    """Defect: a changed page whose file and whose stored row say different things, so the projector overwrites one."""
    root = cell.root
    body = note(f"title: Visit Summary\ntype: note\nexomem_id: {SUMMARY_ID}\n", "The visit went well.\n")
    carried(cell, tmp_path, replace(ITEM, changed={Place(Tree.VAULT, SUMMARY): body}))

    assert (root / SUMMARY).read_bytes() == body
    assert stored(root, "SELECT body, size FROM store_pages WHERE path = ?", SUMMARY) == [(body, len(body))]
    with opened(root) as bound:
        settled(root, bound)
        assert_cold_derivation(root, tmp_path)
    assert (root / SUMMARY).read_bytes() == body


def test_a_row_of_a_history_and_a_changed_original_refuse(cell, tmp_path):
    """Defect: a carry that cuts a hash-chained history, or that gives an original new bytes and keeps its digest."""
    removal = answered(cell.folders, ITEM)
    first = stored(cell.root, "SELECT json_array(rowid) FROM txns ORDER BY rowid LIMIT 1")[0][0]
    row = Place(Tree.STATE, cell_remove_carry.STORE_FILENAME, "txns", first)
    refused = replace(removal, going=frozenset({row}), changed={Place(Tree.VAULT, DIAGRAM): b"other bytes"})
    with pytest.raises(CarryRefused) as stopped:
        cell_remove_carry.carry(cell.folders, fresh(tmp_path), refused, KEY)
    assert row in stopped.value.blockers[Code.HISTORY_ROW]
    assert Place(Tree.VAULT, DIAGRAM) in stopped.value.blockers[Code.CANNOT_CHANGE]
    assert not fresh(tmp_path).vault.exists() and not fresh(tmp_path).state.exists()


def test_a_store_with_an_unknown_table_or_work_left_refuses(cell, monkeypatch):
    """Defect: a table that a later release adds is dropped or carried unseen, or a class that is not derived yet is lost."""
    store = connection.store_path(cell.root)
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("CREATE TABLE a_table_with_no_entry(path TEXT)")
    at_rest(cell.root)
    found = cell_remove_carry.examine(cell.folders, ITEM).blockers
    assert found[Code.UNKNOWN_TABLE] == [Place(Tree.STATE, store.name, "a_table_with_no_entry")]

    with closing(sqlite3.connect(store)) as conn:
        conn.execute("DROP TABLE a_table_with_no_entry")
    with opened(cell.root) as bound, monkeypatch.context() as waiting:
        waiting.setattr(derivation, "committed", lambda *_arguments: None)  # the service stops before it derives the save
        commit(bound, {LATER: note("title: Later\ntype: note\n")})
    at_rest(cell.root)
    assert Code.WORK_WAITS in cell_remove_carry.examine(cell.folders, ITEM).blockers


# ------------------------------------------------------------------------------------- what a populated cell may hold


def _dropped_only_what_rebuilds(found: cell_remove_carry.Examined) -> None:
    for place in found.left:
        name = state_families.database_name(place.path)
        reserved = reserved_paths.classify_logical(name).descriptor_id
        if reserved is None:
            family = state_families.family_of(place.tree, place.path)
            assert family.rebuildable and family.why, place
            continue
        descriptor = next(each for each in reserved_paths.internal_state_registry() if each.id == reserved)
        locks = descriptor.placement is reserved_paths.StatePlacement.TARGET_ADJACENT
        assert locks or descriptor.rebuildable and not any(name.endswith(kept) for kept in descriptor.kept), place


def test_every_file_of_a_file_mode_cell_has_an_answer(vault):  # noqa: F811
    """Defect: a file of a cell that no registry knows, or a family that no rebuild gives back and that stays behind."""
    found = cell_remove_carry.examine(at_rest(vault), Removal(pages=frozenset()))
    assert not found.blockers, CarryRefused(found.blockers)
    assert found.carried and found.left and not found.gone
    _dropped_only_what_rebuilds(found)


def test_every_file_and_table_of_a_store_cell_has_an_answer(cell, tmp_path):
    """Defect: as above in store mode, or a store table without the mark of a derived one that arrives empty."""
    found = cell_remove_carry.examine(cell.folders, Removal(pages=frozenset()))
    assert not found.blockers, CarryRefused(found.blockers)
    _dropped_only_what_rebuilds(found)
    store = connection.store_path(cell.root)
    with closing(raw(store)) as conn:
        assert store_guard.unclassified(conn) == []
    assert set(schema.TABLES) <= store_guard.REGISTRY.keys()
    # These four are also what a collection replica leaves empty, so a new mark changes what a second machine gets.
    assert set(schema.DERIVED_INDEX_TABLES) == {"item_references", "field_spans", "field_span_state", "item_dates"}

    old, _did = carried(cell, tmp_path, Removal(pages=frozenset()))
    before, after = rows_of(old.state / store.name), rows_of(store)
    assert {name for name in before if before[name] != after[name]} <= REWRITTEN
    assert before["store_audit"] == after["store_audit"]


# ------------------------------------------------------------------------------------------ refusals, on hand-made state

KEEPER = "Knowledge Base/Notes/Keeper.md"
CAFE = "Knowledge Base/Notes/Café visit.md"
QUEUE = ".write-intake.sqlite"
GONE = Removal(pages=frozenset({CAFE}))


@pytest.fixture
def small(tmp_path) -> Folders:
    """A file-mode vault of two pages, and a state folder with one database that holds a deleted row."""
    folders = Folders(vault=tmp_path / "vault", state=tmp_path / "state")
    (folders.vault / CAFE).parent.mkdir(parents=True)
    (folders.vault / CAFE).write_text("---\ntitle: Café visit\n---\n\nThe bill was high.\n", encoding="utf-8")
    (folders.vault / KEEPER).write_text("---\ntitle: Keeper\n---\n\nThe keeper reads the tide.\n")
    folders.state.mkdir()
    with closing(sqlite3.connect(folders.state / QUEUE)) as conn, conn:
        conn.execute("PRAGMA secure_delete = OFF")
        conn.execute("CREATE TABLE intake(id INTEGER PRIMARY KEY AUTOINCREMENT, arguments TEXT)")
        conn.execute("CREATE TABLE named(intake_id INTEGER REFERENCES intake(id))")
        conn.executemany("INSERT INTO intake(arguments) VALUES (?)",
                         [("keep the boats",), ("a row that was deleted",), ("count the nets",), ("the last one",)])
        conn.execute("DELETE FROM intake WHERE id IN (2, 4)")
    return folders


def queue(folders: Folders, sql: str, *arguments) -> list[tuple]:
    with closing(sqlite3.connect(folders.state / QUEUE)) as conn, conn:
        return conn.execute(sql, arguments).fetchall()


def refusal(source: Folders, target: Folders, removal: Removal) -> dict[Code, tuple[Place, ...]]:
    with pytest.raises(CarryRefused) as stopped:
        cell_remove_carry.carry(source, target, removal, KEY)
    assert all(code.value in str(stopped.value) for code in stopped.value.blockers)
    return stopped.value.blockers


def test_a_carry_leaves_the_item_and_the_remains_of_deleted_rows_behind(small, tmp_path):
    """Defect: a byte copy of a database, whose free pages still hold what somebody deleted, or a counter that starts
    again and gives a new save the number of an old one."""
    assert b"a row that was deleted" in (small.state / QUEUE).read_bytes(), "the old file must still hold the row"
    target = fresh(tmp_path)
    did = cell_remove_carry.carry(small, target, GONE, KEY)

    assert b"a row that was deleted" not in (target.state / QUEUE).read_bytes()
    assert queue(target, "SELECT id, arguments FROM intake") == [(1, "keep the boats"), (3, "count the nets")]
    queue(target, "INSERT INTO intake(arguments) VALUES ('a new save')")
    assert queue(target, "SELECT max(id) FROM intake") == [(5,)]
    assert (target.vault / KEEPER).read_bytes() == (small.vault / KEEPER).read_bytes()
    assert (target.vault / KEEPER).stat().st_mtime_ns == (small.vault / KEEPER).stat().st_mtime_ns
    assert not (target.vault / CAFE).exists() and did.gone == [Place(Tree.VAULT, CAFE)]
    assert (small.vault / CAFE).exists(), "the old state stays as it was"


NAMED = "Notes/Café visit.md"


@pytest.mark.parametrize("text", [
    NAMED, json.dumps({"path": NAMED}), quote(NAMED), NAMED.upper(), unicode_forms.normalize("NFD", NAMED),
    "[[Notes/Café visit]]", "[[Notes/Café visit|the visit]]",
], ids=["plain", "json", "address", "upper case", "decomposed", "link", "link with a label"])
def test_a_row_that_names_the_item_stops_the_carry_until_the_caller_answers(small, tmp_path, text):
    """Defect: a mention in another spelling is carried in silence, or a listed answer is ignored."""
    queue(small, "INSERT INTO intake(arguments) VALUES (?)", f"before {text} after")
    row = Place(Tree.STATE, QUEUE, "intake", "[5]")
    target = fresh(tmp_path)
    assert refusal(small, target, GONE) == {Code.NAMES_ITEM: (row,)}
    assert not target.vault.exists() and not target.state.exists()

    went = replace(target, vault=tmp_path / "a" / "vault", state=tmp_path / "a" / "state")
    did = cell_remove_carry.carry(small, went, replace(GONE, going=frozenset({row})), KEY)
    assert row in did.gone
    assert queue(went, "SELECT id FROM intake") == [(1,), (3,)]

    did = cell_remove_carry.carry(small, target, replace(GONE, stays=frozenset({row})), KEY)
    assert did.named == [row]
    assert queue(target, "SELECT id FROM intake") == [(1,), (3,), (5,)]


def test_another_page_whose_name_begins_alike_is_no_mention(small, tmp_path):
    """Defect: a carry that refuses, or drops a row, for a page that only shares the beginning of a name."""
    queue(small, "INSERT INTO intake(arguments) VALUES ('[[Notes/Café visitors]]')")
    cell_remove_carry.carry(small, fresh(tmp_path), GONE, KEY)


def test_a_mention_across_two_pieces_of_a_large_file_is_found(small, tmp_path, monkeypatch):
    """Defect: a file that is read in pieces hides a name that the cut divides."""
    monkeypatch.setattr(cell_remove_carry, "_CHUNK", 7)
    (small.state / ".due-state-emission.json").write_text(json.dumps({"shown": {NAMED: "2026-01-01"}}))
    assert refusal(small, fresh(tmp_path), GONE) == {
        Code.NAMES_ITEM: (Place(Tree.STATE, ".due-state-emission.json"),)}


def test_a_row_that_something_else_needs_is_not_dropped(small, tmp_path):
    """Defect: a dropped row leaves another row that points at nothing."""
    queue(small, "INSERT INTO named(intake_id) VALUES (3)")
    row = Place(Tree.STATE, QUEUE, "intake", "[3]")
    assert refusal(small, fresh(tmp_path), replace(GONE, going=frozenset({row}))) == {
        Code.TIED_ROW: (Place(Tree.STATE, QUEUE, "named", "[1]"),)}


def _unknown_file(small: Folders) -> Removal:
    (small.state / "a-new-feature.sqlite").write_bytes(b"state of a later release")
    return GONE


def _older_store(small: Folders) -> Removal:
    (small.state / "collections.sqlite.before-a-repair").write_bytes(b"a whole store")
    return GONE


def _log_waits(small: Folders) -> Removal:
    (small.state / f"{QUEUE}-wal").write_bytes(b"pages that are not in the database yet")
    return GONE


def _damaged(small: Folders) -> Removal:
    (small.state / QUEUE).write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
    return GONE


def _virtual_table(small: Folders) -> Removal:
    queue(small, "CREATE VIRTUAL TABLE words USING fts5(text)")
    return GONE


def _page_that_is_not_there(small: Folders) -> Removal:
    return Removal(pages=frozenset({CAFE, "Knowledge Base/Notes/Nowhere.md"}))


def _row_that_is_not_there(small: Folders) -> Removal:
    return replace(GONE, going=frozenset({Place(Tree.STATE, QUEUE, "intake", "[99]")}))


def _database_with_new_bytes(small: Folders) -> Removal:
    return replace(GONE, changed={Place(Tree.STATE, QUEUE): b"text"})


@pytest.mark.parametrize(("spoil", "code"), [
    (_unknown_file, Code.UNKNOWN_FILE),
    (_older_store, Code.OLDER_STORE),
    (_log_waits, Code.LOG_WAITS),
    (_damaged, Code.UNREADABLE),
    (_virtual_table, Code.UNKNOWN_TABLE),
    (_page_that_is_not_there, Code.NOT_FOUND),
    (_row_that_is_not_there, Code.NOT_FOUND),
    (_database_with_new_bytes, Code.CANNOT_CHANGE),
])
def test_state_that_the_carry_does_not_know_refuses_before_anything_is_written(small, tmp_path, spoil, code):
    """Defect: a file, a table or a list that fits no rule is carried, dropped or ignored in silence."""
    removal, target = spoil(small), fresh(tmp_path)
    assert set(refusal(small, target, removal)) == {code}
    assert not target.vault.exists() and not target.state.exists()


def test_a_bad_file_does_not_hide_the_other_reasons(small, tmp_path):
    """Defect: the first refusal ends the look, so an operator finds the reasons one run at a time."""
    _unknown_file(small)
    _damaged(small)
    _older_store(small)
    assert set(refusal(small, fresh(tmp_path), GONE)) == {Code.UNKNOWN_FILE, Code.UNREADABLE, Code.OLDER_STORE}


@pytest.mark.skipif(sys.platform == "win32", reason="an ordinary Windows account may not make a symbolic link")
def test_a_link_in_the_vault_refuses_and_a_file_keeps_its_mode(small, tmp_path):
    """Defect: a link that carries a file from outside the state, or a private file that the copy opens to others."""
    os.chmod(small.state / QUEUE, 0o600)
    target = fresh(tmp_path)
    cell_remove_carry.carry(small, target, GONE, KEY)
    assert (target.state / QUEUE).stat().st_mode & 0o777 == 0o600

    (small.vault / "Knowledge Base/Notes/Linked.md").symlink_to(small.vault / KEEPER)
    other = replace(target, vault=tmp_path / "b" / "vault", state=tmp_path / "b" / "state")
    assert refusal(small, other, GONE) == {Code.LINK: (Place(Tree.VAULT, "Knowledge Base/Notes/Linked.md"),)}


def test_a_target_that_holds_something_and_a_missing_source_refuse(small, tmp_path):
    """Defect: a second run mixes its copy with what an earlier run left, or a mistyped folder passes for an empty one."""
    target = fresh(tmp_path)
    target.vault.mkdir(parents=True)
    (target.vault / "left-over.md").write_text("from an earlier run")
    assert refusal(small, target, GONE) == {Code.TARGET_NOT_EMPTY: (Place(Tree.VAULT, ""),)}
    missing = replace(small, state=tmp_path / "nowhere")
    assert refusal(missing, fresh(tmp_path / "other"), GONE) == {Code.FOLDER_MISSING: (Place(Tree.STATE, ""),)}


def test_a_short_key_refuses(small, tmp_path):
    """Defect: a key that somebody can guess, so that a token of the log can be checked against a path."""
    with pytest.raises(ValueError, match="32 random bytes"):
        cell_remove_carry.carry(small, fresh(tmp_path), GONE, b"short")


def test_an_empty_account_and_an_empty_file_are_carried(tmp_path):
    """Defect: a carry that needs something to carry."""
    source = Folders(vault=tmp_path / "vault", state=tmp_path / "state")
    (source.vault / "Knowledge Base/Notes").mkdir(parents=True)
    (source.vault / KEEPER).write_bytes(b"")
    (source.vault / "Knowledge Base/Ideas").mkdir()
    source.state.mkdir()
    target = fresh(tmp_path)
    cell_remove_carry.carry(source, target, Removal(pages=frozenset()), KEY)
    assert (target.vault / KEEPER).read_bytes() == b""
    assert (target.vault / "Knowledge Base/Ideas").is_dir() and list(target.state.iterdir()) == []


def test_the_home_of_the_service_is_carried_without_its_locks(small, tmp_path):
    """Defect: the home that holds the state folder is copied twice, or a file of it that nobody knows is dropped."""
    home = tmp_path / "host"
    state = home / ".local" / "state" / "evermatter" / "state" / "cell"
    state.parent.mkdir(parents=True)
    small.state.rename(state)
    counters, lock = home / ".cache/exomem/commit-generations/one", home / ".cache/exomem/mutation-locks/one"
    for file in (counters, lock):
        file.parent.mkdir(parents=True)
        file.write_text("7")
    source = Folders(vault=small.vault, state=state, host=home)
    new = tmp_path / "new" / "host"
    target = Folders(vault=tmp_path / "new" / "vault", state=new / state.relative_to(home), host=new)

    did = cell_remove_carry.carry(source, target, GONE, KEY)

    assert (new / counters.relative_to(home)).read_text() == "7"
    assert not (new / lock.relative_to(home)).exists() and Place(Tree.HOST, ".cache/exomem/mutation-locks/one") in did.left
    assert queue(target, "SELECT id FROM intake") == [(1,), (3,)]
    assert not [place for place in did.carried if place.tree is Tree.HOST and QUEUE in place.path]

    (home / "a-new-file").write_text("from a later release")
    other = replace(target, vault=tmp_path / "c" / "vault", state=tmp_path / "c" / "host" / state.relative_to(home),
                    host=tmp_path / "c" / "host")
    assert refusal(source, other, GONE) == {Code.UNKNOWN_FILE: (Place(Tree.HOST, "a-new-file"),)}

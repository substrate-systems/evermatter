"""Cells for the tests of a removal (OpenSpec remove-item-from-cloud-cell): a real store cell with an item that pages, a
Records row and the log name, and a small hand-made account of files.

A test module that uses a fixture imports it, and the fixtures `vault` and `coordinator_url` that `cell` rests on.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from test_collection_store_migration import stop_writer
from test_collection_store_writer import CID
from test_sensitivity_lineage import FOLLOW_UP, HEALTH, OWNER, note, settle_lineage
from test_vault_store_migration import BETA, DIAGRAM, build_indexes, migrate_apply
from test_vault_store_rederive import settle_to_the_end
from test_vault_store_scope_sets import commit

from evermatter import (
    cell_remove_carry,
    compiled_history,
    face_store,
    generated_fragment_store,
    memory_refs,
    registry_history,
    semantic_index,
    state_paths,
    write_intake,
)
from evermatter import vault as vault_module
from evermatter.cell_remove_carry import CarryRefused, Code, Folders, Removal
from evermatter.collection_store import connection, preview, views
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import store as governance_store
from evermatter.governance.principal import request_scope
from evermatter.vault_store import derivation, importer, projector, rederive, scope_pass, write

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
    views.drain_pending(bound)
    assert not (unsettled := projector.drain(root, bound)), unsettled
    derivation.drain(root, bound)
    # The service sweeps for files that it has not seen; a view written above is one.
    importer.Importer(root, run=lambda work: work(bound)).sweep()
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


def unrelated_state(root: Path) -> None:
    """A grant, a face setting and a held save, which have nothing to do with any item."""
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


@pytest.fixture(params=[HEALTH], ids=["a known class"])
def label(request) -> str:
    return request.param


@pytest.fixture
def cell(vault, label) -> Cell:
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

    unrelated_state(root)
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


def raw(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)


def stored(root: Path, sql: str, *arguments) -> list[tuple]:
    with closing(raw(connection.store_path(root))) as conn:
        return conn.execute(sql, arguments).fetchall()


def holds(folder: Path, text: str) -> list[str]:
    return sorted(file.relative_to(folder).as_posix() for file in folder.rglob("*")
                  if file.is_file() and text.encode() in file.read_bytes())


# ------------------------------------------------------------------------------------------------- a hand-made account

KEEPER = "Knowledge Base/Notes/Keeper.md"
CAFE = "Knowledge Base/Notes/Café visit.md"
QUEUE = ".write-intake.sqlite"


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


def number(at: int) -> str:
    """The id of page number `at` of a hand-made account."""
    return f"00000000-0000-4000-8000-{at:012x}"


def account(tmp_path: Path) -> Folders:
    """A file-mode account without a page."""
    folders = Folders(vault=tmp_path / "account" / "vault", state=tmp_path / "account" / "state")
    (folders.vault / "Knowledge Base/Notes").mkdir(parents=True)
    folders.state.mkdir()
    return folders


def put(folders: Folders, path: str, identity: int | None, fields: str = "", text: str = "") -> str:
    """Write a page of a hand-made account below the managed folder. Return its vault path."""
    kind = "source" if path.startswith("Sources/") else "note"
    named = f"exomem_id: {number(identity)}\n" if identity is not None else ""
    return put_file(folders, path, note(f"title: {Path(path).stem}\ntype: {kind}\n{named}{fields}", f"{text}\n"))


def put_file(folders: Folders, path: str, body: bytes | str) -> str:
    """Write a file below the managed folder. Return its vault path."""
    file = folders.vault / "Knowledge Base" / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))
    return f"Knowledge Base/{path}"


def put_in_trash(folders: Folders, name: str, origin: str, identity: int | None, fields: str = "", text: str = "") -> str:
    """Write a deleted page with the record that names its old place. Return its vault path."""
    path = put(folders, f"_trash/2026-01-05/{name}", identity, fields, text)
    (folders.vault / f"{path}.meta.json").write_text(json.dumps({
        "original_path": origin, "trashed_at": "2026-01-05T10:00:00+00:00"}))
    return path

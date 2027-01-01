"""What a store-mode vault's graph and link readers answer (OpenSpec make-vault-store-canonical,
tasks 3.1 and 3.2, the graph half).

The vault is the migration suite's vault with typed relations, moved into store mode by the real
migrate route. Its file-built graph sidecar is then replaced by a sentinel and every projected page
is poisoned, so a reader that still takes either fails or serves the poison.
"""

from __future__ import annotations

import builtins
import contextlib
import hashlib
import inspect
import io
import json
import os
import sqlite3
import sys
import threading
from contextlib import closing
from functools import cache
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
from test_connector_boundary import SCOPE
from test_connector_boundary import configured_boundary as configured_boundary  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_private_vocabulary_instances import private_instances as private_instances  # noqa: F401
from test_vault_store_embeddings import catch_up
from test_vault_store_embeddings import encoder as encoder  # noqa: F401
from test_vault_store_migration import (  # noqa: F401
    build_indexes,
    migrate_apply,
    rollback_apply,
    vault,
)
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_readers import (
    EXTERNAL,
    SENTINEL,
    damage_every_owned_projection,
    restrict_external,
)
from test_vault_store_rederive import PROFILES, project, settle_to_the_end, store_writer
from test_vault_store_write_path import commits_since
from test_vault_store_write_path import served as served  # noqa: F401

from evermatter import (
    access,
    commands,
    delete_directory,
    epistemic_graph,
    find,
    foreground_priority,
    freshness,
    graph_read_publication,
    graph_sync,
    held_fs,
    lexstore,
    memory_refs,
    recover_from_trash,
    request_budget,
    semantic_index,
    semantic_units,
    sidecar_store,
    warmup,
    working_set,
    working_set_runtime,
    writer_lease,
)
from evermatter import vault as vaults
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview
from evermatter.governance import egress, lifecycle, page_admission, scope_sets, trusted_views
from evermatter.governance import policy as policy_module
from evermatter.governance.principal import library_scope, request_scope
from evermatter.vault_store import (
    derivation,
    mode,
    ownership,
    read,
    rederive,
    scope_pass,
    store_guard,
    targets,
    write,
)
from evermatter.vocabulary import instances

INSIGHTS = "Knowledge Base/Notes/Insights"
CLAIM = f"{INSIGHTS}/Lantern Claim.md"
EVIDENCE = f"{INSIGHTS}/Tide Evidence.md"
RIVAL = f"{INSIGHTS}/Rival.md"
TIDE = "Knowledge Base/Notes/Tide.md"
TIDE_TWIN = "Knowledge Base/Entities/Tide.md"
SECRET = "Knowledge Base/Notes/Secret Log.md"
OUTSIDE = "Harbour Log.md"
PAGES = {
    CLAIM: (
        "---\ntitle: Lantern Claim\ntype: insight\n---\n# Lantern Claim\n\n"
        "The lighthouse lantern burns all night.\n\n## Relations\n\n"
        f"- supports [[{EVIDENCE[:-3]}]]\n- contradicts [[Rival Theory]]\n\n"
        "The keeper checks [[Tide]] against [[Notes/Alpha]], and [[Notes/Alpha]] again.\n"
    ),
    EVIDENCE: (
        "---\ntitle: Tide Evidence\ntype: insight\n---\n# Tide Evidence\n\n"
        "The lighthouse tide log that [[Lantern Claim]] rests on.\n"
    ),
    RIVAL: "---\ntitle: Rival Theory\ntype: insight\n---\n# Rival\n\nThe lighthouse is dark.\n",
    TIDE: "---\ntitle: Tide\ntype: note\n---\n# Tide\n\nThe lighthouse tide.\n",
    TIDE_TWIN: "---\ntitle: Tide entity\ntype: note\n---\n# Tide\n\nA homonym.\n",
    SECRET: (
        "---\ntitle: Secret Log\ntype: note\ntags: [secret]\n---\n# Secret Log\n\n"
        "The lighthouse log names [[Lantern Claim]].\n\n## Relations\n\n"
        f"- supports [[{CLAIM[:-3]}]]\n"
    ),
    OUTSIDE: f"# Harbour Log\n\nThe harbour log cites [[{CLAIM[:-3]}]].\n",
}


LAMP = f"{INSIGHTS}/Lamp Analysis.md"
#: Units for the dimension reads, apart from the lantern claim's graph: an attributed claim derived
#: from a survey (`attribution`, whose display reads that origin edge) and a claim that supports it
#: (`argument`). A withheld third `Tide` makes the lantern claim's `[[Tide]]` resolve differently
#: for the external caller, so that caller's reads re-derive the claim's edges in its own view.
UNIT_PAGES = {
    LAMP: (
        "---\ntitle: Lamp Analysis\ntype: insight\n---\n# Lamp Analysis\n\n"
        "## Claim\n- id: oil\n- asserted_by: Keeper team\n"
        "- relations: derived_from: [[Lamp Survey]]\n\nThe lighthouse lamp burns oil.\n\n"
        "## Claim\n- relations: supports: [[#oil]]\n\nThe lamp room smells of oil.\n"
    ),
    f"{INSIGHTS}/Lamp Survey.md": (
        "---\ntitle: Lamp Survey\ntype: insight\n---\n# Lamp Survey\n\n"
        "## Claim\n\nThe keepers counted the oil casks.\n"
    ),
    "Knowledge Base/Notes/Hidden/Tide.md": (
        "---\ntitle: Tide\ntype: note\ntags: [secret]\n---\n# Tide\n\nA withheld tide note.\n"
    ),
}


def write_pages(root, pages=PAGES):
    for rel, text in pages.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


def dimension_read(root, dimension):
    """A unit search filtered by `dimension`, with the marks its group's display sets."""
    answer = commands.op_ask_memory(
        root, query="", mode="keyword", scope="kb-only", result_level="unit",
        filters={"unit.dimension": {"$eq": dimension}}, limit=15,
    )
    return {"hits": answer["hits"], "groups": answer.get("dimension_groups")}


def inbound(root, target):
    answer = commands.op_list_inbound_links(root, target=target)
    rows = sorted(
        (row["path"], row["line_number"], row["context"], row["raw_target"])
        for row in answer["inbound"]
    )
    return answer["count"], rows


def graph_answers(root):
    """What each graph and link reader answers, as plain data. An inbound list is compared in
    (path, line) order: file mode lists it in the order that the filesystem walks the folders."""
    asked = commands.op_ask_memory(root, query="lighthouse lantern", limit=15)
    packed = commands.op_find(root, query="lighthouse lantern", limit=15, pack=True)
    return {
        "ask": asked["hits"],
        "pack": packed.get("pack"),
        "context": commands.op_graph_context(root, path=CLAIM),
        "context depth 2": commands.op_graph_context(root, path=CLAIM, depth=2),
        "context supports": commands.op_graph_context(
            root, path=CLAIM, relation_types=["supports"]
        ),
        "supports": [
            hit.path for hit in find.find(root, query="", relations=["supports"], limit=15)
        ],
        "relation of": [
            hit.path for hit in find.find(root, query="", relation_of=CLAIM, limit=15)
        ],
        "inbound": {rel: inbound(root, rel) for rel in (*PAGES, "Knowledge Base/Notes/Alpha.md")},
        # Membership needs the typed edges; the attribution group's origin mark reads them.
        "argument": dimension_read(root, "argument"),
        "attribution": dimension_read(root, "attribution"),
    }


def answers_for_both_callers(root):
    owner = graph_answers(root)
    with request_scope(EXTERNAL):
        external = graph_answers(root)
    return {"owner": owner, "external": external}


def comparable_graph(root, value):
    """Compare the units addressed in each mode, outside the measured graph request."""
    @cache
    def document(parent):
        path = memory_refs.resolve_identifier_read_only(root, parent)
        return semantic_index.selected_parent_index_state(root, path).document

    def compare(item):
        if isinstance(item, dict):
            result = {key: compare(value) for key, value in item.items()}
            reference = item.get("unit_ref")
            if isinstance(reference, str) and (parent := semantic_units.fingerprint_bound_parent(reference)):
                unit = document(parent).resolve_unit(reference).unit
                assert unit is not None, f"graph returned an unavailable unit reference: {reference}"
                if unit.anchor is None:
                    result["unit_ref"] = (parent, unit.fingerprint, unit.span.start_offset)
            return result
        if isinstance(item, list):
            return [compare(value) for value in item]
        return item

    return compare(value)


#: The freshness module's functions that only fold a number, reading neither the registry nor the disk, so a
#: store-mode read that calls one consults no file-mode witness.
FRESHNESS_ARITHMETIC = frozenset({"stored_file_number"})

#: The seams through which a reader asks for a file-mode repair, lexical or graph, beyond the
#: `machinery` seams that `record_store_reads` stubs; each still runs into those stubs.
REPAIR_REQUESTS = (
    (lexstore, "request_repair"),
    (lexstore, "request_lag_repair"),
    (lexstore, "_schedule_runtime_catalog_repair"),
    (lexstore, "ensure_fresh"),
    (epistemic_graph, "_record_graph_repair_demand"),
    (working_set_runtime, "_defer_lexical_repair"),
)

#: The package's source folder; code objects name their file by this absolute path.
_SOURCE = os.path.dirname(find.__file__) + os.sep


def census_call(sink, name, function):
    """`function`, recording each call from outside its own module with the nearest source frame."""
    own = function.__code__.co_filename

    def recorded(*arguments, **keywords):
        frame = sys._getframe(1)
        if frame.f_code.co_filename != own:
            while frame is not None and not frame.f_code.co_filename.startswith(_SOURCE):
                frame = frame.f_back
            where = "tests" if frame is None else (
                f"{frame.f_code.co_filename[len(_SOURCE):]}:{frame.f_lineno} {frame.f_code.co_name}"
            )
            sink.append((name, where, threading.get_ident()))
        return function(*arguments, **keywords)

    return recorded


class _ReadListing:
    """A folder listing that the recorder read whole to count it: it iterates, and closes as a
    context manager, as the iterator of `os.scandir` does."""

    def __init__(self, entries):
        self._entries = iter(entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._entries)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def close(self):
        pass


@contextlib.contextmanager
def record_store_reads(root, monkeypatch, *, page_paths=None):
    """Record page filesystem reads, sidecar connections, repair and store snapshots.

    Keep the graph test and the registry surface test on the same instrument. Repair seams
    record intent without starting a background repair against deliberately damaged files.

    A page read through the held filesystem is recorded where every backend passes it: the `file`,
    `children` and `enumerate` calls of the class that the vault uses. On Linux the backend's own
    native calls are watched as well, which also sees a stat by name. Windows has no such seam, so
    a by-name check that its backend makes inside a single call is not measured there.

    Walk work is recorded inside the vault whatever the path's owner. `listings` holds one
    `(folder, entry count)` for each `os.scandir` or `os.listdir` call and each held `children` or
    `enumerate` call, `entries` one vault-relative path for each entry that those calls returned,
    and `stats` one `(call, path)` for each `os.stat` or `os.lstat` call. A directory entry's own
    `stat()` makes no `os` call, so `stats` does not see it.
    """
    events = {name: [] for name in (
        "page_io", "sidecars", "snapshots", "snapshot_threads", "request_threads", "machinery",
        "checkpoints", "protected_reads", "listings", "entries", "stats", "witnesses", "repairs",
    )}

    bases = (Path(root), Path(root).resolve())
    with held_fs.acquire(Path(root)).require() as filesystem:
        filesystem_type = type(filesystem)
    #: The vault-relative folder of each held directory, from the `parent` call that made it.
    folders = {}

    def page_owned(rel):
        if page_paths is not None:
            return rel in page_paths
        return rel is not None and ownership.classify(rel) is ownership.Ownership.PAGE

    def relative(path, dir_fd=None):
        """The call's vault-relative target, also through a descriptor or a held directory's descriptor.

        The kernel names an open descriptor at /proc/self/fd, so this sees descriptor reads on Linux only.
        """
        try:
            if isinstance(path, int):
                path = os.readlink(f"/proc/self/fd/{path}")
            elif dir_fd is not None:
                path = Path(os.readlink(f"/proc/self/fd/{dir_fd}")) / os.fsdecode(path)
            target = Path(os.fsdecode(path))
        except (TypeError, OSError):
            return None
        for base in bases:
            if target.is_relative_to(base):
                return target.relative_to(base).as_posix()
        return None  # A path outside the vault.

    def watching(real, operation):
        def watched(path, *arguments, **keywords):
            rel = relative(path, keywords.get("dir_fd"))
            if page_owned(rel):
                events["page_io"].append((operation, rel))
            if rel is not None and operation in ("stat", "lstat"):
                events["stats"].append((operation, rel))
            return real(path, *arguments, **keywords)

        return watched

    def listed(folder, names):
        events["listings"].append((folder, len(names)))
        events["entries"].extend(PurePosixPath(folder, name).as_posix() for name in names)

    def counting_scandir(real):
        """`os.scandir`, read whole so that its entries can be counted; it iterates and closes as the
        real iterator does."""
        def scandir(path=".", *arguments, **keywords):
            rel = relative(path)
            if page_owned(rel):
                events["page_io"].append(("scandir", rel))
            with real(path, *arguments, **keywords) as scanned:
                entries = list(scanned)
            if rel is not None:
                listed(rel, [entry.name for entry in entries])
            return _ReadListing(entries)

        return scandir

    def counting_listdir(real):
        def listdir(path=".", *arguments, **keywords):
            names = real(path, *arguments, **keywords)
            rel = relative(path)
            if rel is not None:
                listed(rel, [os.fsdecode(name) for name in names])
            return names

        return listdir

    def held_parent(real):
        def parent(self, relative, *arguments, **keywords):
            held = real(self, relative, *arguments, **keywords)
            if held.ok:
                folders[id(held.value)] = relative
            return held

        return parent

    def held_file(real):
        def file(self, parent, leaf, *arguments, **keywords):
            rel = PurePosixPath(folders.get(id(parent), ""), leaf).as_posix()
            if page_owned(rel):
                events["page_io"].append(("file", rel))
            return real(self, parent, leaf, *arguments, **keywords)

        return file

    def held_listing(operation, real):
        def listing(self, parent, *arguments, **keywords):
            held = real(self, parent, *arguments, **keywords)
            records = held.value if held.ok else ()
            for record in records:
                rel = PurePosixPath(folders.get(id(parent), ""), record.relative_path).as_posix()
                if page_owned(rel):
                    events["page_io"].append((operation, rel))
            if held.ok:
                listed(folders.get(id(parent), "."), [record.relative_path for record in records])
            return held

        return listing

    real_reader = connection.store_reader
    real_connect = sqlite3.connect
    real_request = read.request_snapshot

    @contextlib.contextmanager
    def requesting(*arguments, **keywords):
        with real_request(*arguments, **keywords):
            scope = read._REQUEST.get()
            if scope is not None and scope.thread not in events["request_threads"]:
                events["request_threads"].append(scope.thread)
            yield

    real_latest_removal = sidecar_store._latest_removal
    removal_checks = []

    def checking_removals(vault_root, *, now=False):
        # An index that a request writes asks the store once more for a removal since its pages were read. That is no
        # second view of the pages.
        removal_checks.extend([1] if now else [])
        try:
            return real_latest_removal(vault_root, now=now)
        finally:
            removal_checks.clear()

    def counting(*arguments, **keywords):
        if removal_checks:
            return real_reader(*arguments, **keywords)
        events["snapshots"].append(1)
        events["snapshot_threads"].append(threading.get_ident())
        return real_reader(*arguments, **keywords)

    def connecting(database, *arguments, **keywords):
        # These are the two retired sidecar filename suffixes, not a semantic vocabulary.
        if any(suffix in str(database) for suffix in (".graph.sqlite", ".lexical.sqlite")):
            events["sidecars"].append(str(database))
        return real_connect(database, *arguments, **keywords)

    real_bounded_read = graph_sync._read_bounded_bytes

    def reading_graph_state(path, *arguments, **keywords):
        """A file-mode graph artifact read (floor, checkpoint, acknowledgement, receipt, a prior copy),
        recorded; the read still answers."""
        events["checkpoints"].append(Path(path).name)
        return real_bounded_read(path, *arguments, **keywords)

    with monkeypatch.context() as patch:
        # The one reader that every graph_sync artifact read passes through, whichever state reader
        # or caller (the media worker included) asks for it.
        patch.setattr(graph_sync, "_read_bounded_bytes", reading_graph_state)
        patch.setattr(sidecar_store, "_latest_removal", checking_removals)
        for owner_module, name in (
            (epistemic_graph, "graph_lag"),
            (epistemic_graph, "schedule_background_rebuild"),
            (graph_read_publication, "published"),
            (vaults, "_build_inbound_index"),
            (find, "schedule_inbound_rebuild"),
            (lexstore, "_schedule_repair"),
            (epistemic_graph, "_sqlite_connect_owned"),
        ):
            patch.setattr(
                owner_module, name,
                lambda *a, _name=name, **k: events["machinery"].append(_name),
            )
        watched_calls = [
            (os, "stat"), (os, "lstat"), (os, "open"), (builtins, "open"), (io, "open"),
        ]
        patch.setattr(os, "scandir", counting_scandir(os.scandir))
        patch.setattr(os, "listdir", counting_listdir(os.listdir))
        if os.name != "nt":
            # The POSIX backend imports `posix`, so a module-level import would stop collection on
            # Windows.
            from evermatter import _held_fs_posix

            # The held filesystem binds its own native calls, so patching `os` does not reach them.
            # Its `_open` stays: the capability probe requires it in `os.supports_dir_fd`, and on
            # Linux a held open below the root goes through openat2, watched below.
            watched_calls += [(_held_fs_posix, "_stat"), (_held_fs_posix, "_scandir")]
            real_openat2 = _held_fs_posix._linux_openat2
            held_open = watching(
                lambda name, parent, *rest, dir_fd: real_openat2(parent, name, *rest), "openat2"
            )
            patch.setattr(
                _held_fs_posix, "_linux_openat2",
                lambda parent, name, *rest: held_open(name, parent, *rest, dir_fd=parent),
            )
        for owner_module, name in watched_calls:
            patch.setattr(owner_module, name, watching(getattr(owner_module, name), name))
        # Every entry into the file-mode freshness witnesses, and every repair request, with the
        # source frame that asked; each still answers (3.2).
        for name, function in vars(freshness).items():
            if name in FRESHNESS_ARITHMETIC:
                continue
            if inspect.isfunction(function) and function.__module__ == freshness.__name__:
                patch.setattr(freshness, name, census_call(events["witnesses"], name, function))
        for owner_module, name in REPAIR_REQUESTS:
            patch.setattr(
                owner_module, name,
                census_call(events["repairs"], name, getattr(owner_module, name)),
            )
        patch.setattr(filesystem_type, "parent", held_parent(filesystem_type.parent))
        patch.setattr(filesystem_type, "file", held_file(filesystem_type.file))
        patch.setattr(filesystem_type, "children", held_listing("children", filesystem_type.children))
        patch.setattr(
            filesystem_type, "enumerate", held_listing("enumerate", filesystem_type.enumerate)
        )
        patch.setattr(connection, "store_reader", counting)
        patch.setattr(read, "request_snapshot", requesting)
        patch.setattr(sqlite3, "connect", connecting)
        # A protected table that a plain reader reads outside a governed view, with the view it sat in (D9).
        with store_guard.recording() as events["protected_reads"]:
            yield events


@pytest.mark.timeout(500)
def test_each_graph_reader_answers_from_the_store_as_it_answers_in_file_mode(
    vault, monkeypatch  # noqa: F811
):
    """A graph or link reader that still takes the file-built sidecar, the walk of the files or a
    projected page: it refuses, misses a page that only the store holds or serves the poison, where
    file mode answers the same bytes. Or a store branch that re-proves the graph, opens a second
    snapshot, drops the restricted caller's filter, or stats a stored page's file per read."""
    restrict_external(vault, 'tags: ["secret"]')
    write_pages(vault)
    write_pages(vault, UNIT_PAGES)
    build_indexes(vault)
    find.clear_cache()
    in_file_mode = answers_for_both_callers(vault)
    owner, external = in_file_mode["owner"], in_file_mode["external"]
    assert owner["supports"] and owner["context"]["edges"] and owner["ask"]
    for caller in (owner, external):
        assert "Lamp Analysis" in {hit["parent_title"] for hit in caller["argument"]["hits"]}
        assert any(hit.get("display") for hit in caller["attribution"]["hits"])
    assert {row[0] for row in owner["inbound"][CLAIM][1]} == {EVIDENCE, SECRET, OUTSIDE}
    assert SECRET not in {row[0] for row in external["inbound"][CLAIM][1]}
    expected = comparable_graph(vault, in_file_mode)
    assert migrate_apply(vault) == 0

    damage_every_owned_projection(vault, "poisoned")
    sidecar = epistemic_graph.sidecar_path(vault)
    sidecar.unlink()
    sidecar.write_bytes(SENTINEL)  # a read of the file-built graph fails
    vaults.clear_inbound_index()
    find.clear_cache()
    with record_store_reads(vault, monkeypatch) as events:
        in_store_mode = answers_for_both_callers(vault)
        assert SENTINEL.decode().strip() not in json.dumps(in_store_mode, default=str)
        assert events["machinery"] == []
        assert events["checkpoints"] == []
        # Retain this regression's original stat contract; the surface test also checks opens.
        assert not [event for event in events["page_io"] if event[0] in ("stat", "lstat")]
        assert events["sidecars"] == []
        events["snapshots"].clear()
        commands.op_graph_context(vault, path=CLAIM, depth=2)
        commands.op_list_inbound_links(vault, target=CLAIM)
        assert len(events["snapshots"]) == 2, "one snapshot for each tool call"
    assert comparable_graph(vault, in_store_mode) == expected


def test_a_store_commit_expires_vocabulary_continuations_and_advances_census(vault):  # noqa: F811
    """A binary-record commit advances the store revision without rewriting graph rows."""
    from test_vault_store_migration import DIAGRAM
    from test_vocabulary_projection import fixture_many_edges

    from evermatter import relation_census, vocabulary_projection
    from evermatter.collection_store.writer import CollectionWriter

    path = fixture_many_edges(vault)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    with library_scope(), read.request_snapshot(vault):
        first = vocabulary_projection.for_write(vault, path=path)
        generation = relation_census.census(vault)["graph_generation"]
        with read.snapshot(vault) as view:
            record = view.binary_records((DIAGRAM,))[DIAGRAM]
    assert first["continuation"]
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(vault, handle), write.StoreChange(
            write.Origin.GOVERNED, "test",
            binaries=(write.BinaryRecord(record.path, record.sha256, record.size),),
        ))
    with library_scope(), read.request_snapshot(vault):
        with pytest.raises(ValueError, match="VOCABULARY_CONTINUATION_STALE"):
            vocabulary_projection.for_write(vault, path=path, continuation=first["continuation"])
        assert relation_census.census(vault)["graph_generation"] == generation + 1


def test_a_graph_read_borrows_the_request_snapshot_and_hands_it_back_unchanged(
    stored, writer  # noqa: F811
):
    """A graph reader that opens its own snapshot reads a later revision than the request's search
    rows; one whose ``close`` or ``rollback`` ends the request's snapshot makes the next read of the
    request see another revision; a nested read whose ``close`` clears the outer reader's deadline;
    and a deadline handler or SQL function left on a pooled connection aborts or haunts a later
    request's reads."""
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    index = epistemic_graph.EpistemicGraphIndex(stored)
    with read.request_snapshot(stored):
        before = read.current_revision(stored)
        outer = index._open_read_snapshot()
        nodes = trusted_views.source(outer, "graph_nodes")
        assert outer.execute(f"SELECT COUNT(*) FROM {nodes} WHERE path = ?", (CLAIM,)).fetchone()[0] >= 1
        outer.create_function("exomem_probe", 0, lambda: 1)
        outer.set_progress_handler(lambda: 1, 1)  # a deadline that has passed
        inner = index._open_read_snapshot()
        inner.close()
        with pytest.raises(sqlite3.OperationalError):
            outer.execute(f"SELECT exomem_probe() FROM {nodes}").fetchall()
        with pytest.raises(sqlite3.ProgrammingError):
            outer.rollback()
        with pytest.raises(sqlite3.ProgrammingError):
            outer.commit()
        outer.close()
        write.commit(writer, put(EVIDENCE, PAGES[EVIDENCE].encode()))
        with read.snapshot(stored) as view:
            assert view.revision == before
            assert view.connection.execute(
                f"SELECT COUNT(*) FROM {trusted_views.source(view.connection, 'graph_nodes')}"
            ).fetchone()
            # SQLite keeps the name, but the reader's function and what it holds are gone.
            with pytest.raises(sqlite3.OperationalError, match="user-defined function raised"):
                view.connection.execute("SELECT exomem_probe()")
    assert commits_since(stored, before) == 1


def test_a_nested_reader_with_its_own_deadline_gives_the_outer_readers_back_when_it_closes(
    stored, writer  # noqa: F811
):
    """An inner reader that sets its own deadline replaces the outer reader's until the last lend
    of the snapshot closes, so the outer reader runs under a deadline that is not its own."""
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    index = epistemic_graph.EpistemicGraphIndex(stored)
    work = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 100) SELECT SUM(x) FROM c"
    with read.request_snapshot(stored):
        outer = index._open_read_snapshot()
        outer.set_progress_handler(lambda: 1, 1)  # the outer reader's deadline has passed
        inner = index._open_read_snapshot()
        inner.set_progress_handler(lambda: 0, 1)  # the inner reader has time left
        assert inner.execute(work).fetchone()[0] == 5050
        inner.close()
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            outer.execute(work).fetchall()
        outer.close()


def test_a_nested_readers_deadline_ends_with_its_lend_when_the_outer_reader_has_none(
    stored, writer  # noqa: F811
):
    """An outer reader with no deadline must not be interrupted by an inner reader's one."""
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    index = epistemic_graph.EpistemicGraphIndex(stored)
    work = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 100) SELECT SUM(x) FROM c"
    with read.request_snapshot(stored):
        outer = index._open_read_snapshot()
        inner = index._open_read_snapshot()
        inner.set_progress_handler(lambda: 1, 1)  # the inner reader's deadline has passed
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            inner.execute(work).fetchall()
        inner.close()
        assert outer.execute(work).fetchone()[0] == 5050
        outer.close()


@pytest.mark.timeout(300)
def test_a_graph_and_link_read_serves_and_says_so_while_a_schema_change_is_applied(
    stored, writer  # noqa: F811
):
    """A graph reader that refuses as warming for a pass that ends in minutes, or one that serves
    rows derived under the previous schema without saying so; a derived view that reads ready and
    current over those rows; and a restricted caller that is shown the revisions, which count the
    vault's writes."""
    for rel in (CLAIM, EVIDENCE, RIVAL):
        write.commit(writer, put(rel, PAGES[rel].encode()))
    write.commit(writer, put(PROFILES, b"profiles: {}\n"))
    find.clear_cache()

    context = commands.op_graph_context(stored, path=CLAIM)
    links = commands.op_list_inbound_links(stored, target=EVIDENCE)
    asked = commands.op_ask_memory(stored, query="lighthouse", limit=15)
    view = commands.read_memory_stored(stored, path="exomem://map")
    with request_scope(EXTERNAL):
        restricted = commands.op_graph_context(stored, path=CLAIM)
        restricted_view = commands.read_memory_stored(stored, path="exomem://map")

    assert context["available"] and context["edges"] and links["count"] == 1
    assert context["lag"]["registry"] == links["lag"]["registry"] == view["lag"]["registry"] == "rebuilding"
    assert context["notice"] == links["notice"] == asked["notice"] == view["notice"]
    assert view["state"] != "ready" or view["stale"] is True
    assert restricted["notice"] == context["notice"] and "lag" not in restricted
    assert restricted_view["notice"] == context["notice"] and "lag" not in restricted_view

    project(writer, stored)
    settle_to_the_end(stored, writer)

    settled = commands.op_graph_context(stored, path=CLAIM)
    settled_view = commands.read_memory_stored(stored, path="exomem://map")
    assert "notice" not in settled and "lag" not in settled
    assert "notice" not in settled_view and "lag" not in settled_view


def drop_link_tables(root):
    """Return the store to what an older build left: no link tables and no owner version."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            for table in ("inbound_links", "inbound_sources"):
                tx.execute(f"DROP TABLE {table}")
            tx.execute(
                "DELETE FROM store_mode_objects WHERE name LIKE 'inbound%'"
            )
            tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.OWNER_SCHEMA,))


def link_rows(root):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return {
            table: sorted(reader.execute(f"SELECT * FROM {trusted_views.source(reader, table)}").fetchall())
            for table in ("inbound_links", "inbound_sources")
        }, sorted(
            name for name, in reader.execute(
                "SELECT name FROM store_mode_objects WHERE name LIKE 'inbound%'"
            )
        )


def test_governed_inbound_keeps_unowned_lines_and_basename_competitors(vault):  # noqa: F811
    """The store keeps unowned sources and counts only released basename competitors."""
    target = "Knowledge Base/Notes/Beacon.md"
    source = "Notes/Guide.md"
    hidden_source = "Knowledge Base/Notes/Withheld.md"
    restrict_external(vault, 'tags: ["secret"]')
    write_pages(vault, {
        target: "---\ntitle: Beacon\n---\nThe light marks a safe landing.\n",
        "Notes/Beacon.md": "---\ntitle: Beacon\ntags: [secret]\n---\nAn older beacon.\n",
        source: "# Guide\n\nSee [[Knowledge Base/Notes/Beacon]].\nAlso see [[Beacon]].\n",
        hidden_source: "---\ntitle: Withheld\ntags: [secret]\n---\nSee [[Knowledge Base/Notes/Beacon]].\n",
    })
    build_indexes(vault)

    def replies():
        with library_scope():
            owner = inbound(vault, target)
        with request_scope(EXTERNAL):
            external = inbound(vault, target)
        return owner, external

    before = replies()
    assert migrate_apply(vault) == 0
    owner, external = replies()
    assert (owner, external) == before
    assert {path for path, _line, _context, _target in owner[1]} == {source, hidden_source}
    assert {raw for _path, _line, _context, raw in external[1]} == {"Knowledge Base/Notes/Beacon", "Beacon"}
    assert {path for path, _line, _context, _target in external[1]} == {source}
    assert owner[0] == external[0] == 2
    with request_scope(EXTERNAL):
        integrity = targets.inbound_links(vault, [target])[target]
        assert hidden_source in integrity.bound
    with closing(connection.open_reader(connection.store_path(vault))) as reader:
        with pytest.raises(sqlite3.DatabaseError, match="is prohibited"):
            reader.execute("SELECT source_path FROM inbound_links").fetchall()


def test_governed_inbound_omits_waiting_pages_and_recovers_failed_sources(vault):  # noqa: F811
    target = "Knowledge Base/Notes/Beacon.md"
    waiting = "Knowledge Base/Notes/Waiting.md"
    failed = "Knowledge Base/Notes/Failed.md"
    hidden = "Knowledge Base/Notes/Hidden failure.md"
    link = f"See [[{target[:-3]}]].\n"
    restrict_external(vault, 'tags: ["secret"]')
    write_pages(vault, {
        target: "# Beacon\n",
        waiting: link,
        failed: link,
        hidden: f"---\ntags: [secret]\n---\n{link}",
    })
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    with store_writer(vault) as bound, bound.handle.transaction() as tx:
        derivation.enqueue(tx, [waiting, failed, hidden], [], 1, "2000-01-01T00:00:00Z")
        for path in (failed, hidden):
            tx.execute(
                "UPDATE store_derivation_queue SET attempts = 1, failed_code = ? WHERE path = ?",
                (derivation.FAILED, path),
            )
            tx.execute("DELETE FROM inbound_links WHERE source_path = ?", (path,))

    with request_scope(EXTERNAL):
        assert [(row[0], row[3]) for row in inbound(vault, target)[1]] == [(failed, target[:-3])]
    with library_scope():
        assert {row[0] for row in inbound(vault, target)[1]} == {waiting, failed, hidden}


def test_a_restricted_planner_read_keeps_waiting_pages_and_never_decides_an_owned_source(vault):  # noqa: F811
    """A move or link rewrite plans from this read. It must still list a visible page whose rows wait for
    the derivation, or the rewrite misses that page's link. It must reach no withheld source."""
    target = "Knowledge Base/Notes/Beacon.md"
    seen = "Knowledge Base/Notes/Seen.md"
    waiting = "Knowledge Base/Notes/Waiting.md"
    hidden = "Knowledge Base/Notes/Hidden.md"
    link = f"See [[{target[:-3]}]].\n"
    restrict_external(vault, 'tags: ["secret"]')
    write_pages(vault, {
        target: "# Beacon\n", seen: link, waiting: link, hidden: f"---\ntags: [secret]\n---\n{link}",
    })
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    with store_writer(vault) as bound, bound.handle.transaction() as tx:
        derivation.enqueue(tx, [waiting], [], 1, "2000-01-01T00:00:00Z")

    with request_scope(EXTERNAL), read.request_snapshot(vault):
        keep = egress.visible_page_filter(vault)
        decided: list[str] = []

        def visible(path):
            decided.append(path)
            return keep(path)

        governed = vaults.find_inbound_wikilinks_many(vault, [target], visible=visible, governed=True)
        legacy = vaults.find_inbound_wikilinks_many(vault, [target], visible=keep)
    assert {hit.path for hit in governed[target]} == {seen, waiting}
    assert governed == legacy
    assert set(decided) <= {waiting}


def test_a_restricted_move_or_delete_check_counts_its_links_without_deciding_an_owned_source(
    vault, monkeypatch,  # noqa: F811
):
    """A restricted writer's move and delete checks count the links it may see. Filtered link by link, each
    withheld linking page costs a decision; read through the caller's governed views, it costs none. The
    commit still binds every linking page, and the owner still counts every link."""
    target = "Knowledge Base/Notes/Beacon.md"
    seen = "Knowledge Base/Notes/Seen.md"
    hidden = tuple(f"Knowledge Base/Notes/Hidden {number}.md" for number in range(3))
    unowned = "Notes/Outside.md"
    link = f"See [[{target[:-3]}]].\n"
    restrict_external(vault, 'tags: ["secret"]')
    write_pages(vault, {
        target: "# Beacon\n", seen: link, unowned: link,
        **{path: f"---\ntags: [secret]\n---\n{link}" for path in hidden},
    })
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    decided: list[str] = []
    release_filter = egress.restricted_release_filter

    def recording(root, *args, **kwargs):
        keep = release_filter(root, *args, **kwargs)
        if keep is None:
            return None

        def visible(path):
            decided.append(path)
            return keep(path)

        return visible

    monkeypatch.setattr(egress, "restricted_release_filter", recording)
    with request_scope(EXTERNAL):
        checks = targets.inbound_links(vault, [target], governed=True)
        counted = targets.visible_links(vault, checks)
    assert {link.path for link in counted[target]} == {seen, unowned}
    assert checks[target].bound == {seen, unowned, *hidden}
    assert not set(hidden) & set(decided)
    with library_scope():
        owner = targets.visible_links(vault, targets.inbound_links(vault, [target], governed=True))
    assert {link.path for link in owner[target]} == {seen, unowned, *hidden}


def test_governed_recursive_walk_stops_at_a_withheld_intermediary(vault):  # noqa: F811
    start = "Knowledge Base/Notes/Launch.md"
    middle = "Knowledge Base/Notes/Midpoint.md"
    end = "Knowledge Base/Notes/Landing.md"
    restrict_external(vault, 'tags: ["secret"]')
    write_pages(vault, {
        start: f"# Launch\n\nSee [[{middle[:-3]}]].\n",
        middle: f"---\ntags: [secret]\n---\nSee [[{end[:-3]}]].\n",
        end: "# Landing\n",
    })
    build_indexes(vault)
    assert migrate_apply(vault) == 0

    def reachable():
        with read.request_snapshot(vault), read.snapshot(vault) as snapshot:
            return {path for (path,) in snapshot.governed().execute("""
                WITH RECURSIVE walk(node_key) AS (
                    SELECT node_key FROM released_nodes WHERE path = ?
                    UNION
                    SELECT e.dst_key FROM walk JOIN released_edges AS e ON e.src_key = walk.node_key
                )
                SELECT n.path FROM walk JOIN released_nodes AS n ON n.node_key = walk.node_key
            """, (start,))}

    with library_scope():
        assert reachable() == {start, middle, end}
    with request_scope(EXTERNAL):
        assert reachable() == {start}


def test_inbound_target_refusal_does_not_depend_on_the_inbound_index(vault):  # noqa: F811
    """An unavailable inbound index must affect only a target whose links the caller can see."""
    restrict_external(vault, 'tags: ["secret"]')
    write_pages(vault)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    drop_link_tables(vault)

    with request_scope(EXTERNAL):
        hidden = commands.op_list_inbound_links(vault, target=SECRET)
        missing = commands.op_list_inbound_links(vault, target="Knowledge Base/Notes/Missing.md")
        assert hidden == missing and hidden["inbound"] == [] and hidden["count"] == 0
        with pytest.raises(OpError) as unavailable:
            commands.op_list_inbound_links(vault, target=CLAIM)
    assert unavailable.value.code == read.DERIVED_BEHIND


@pytest.mark.timeout(500)
def test_a_store_from_an_older_build_refuses_link_reads_until_its_pass_derives_them(
    vault, tmp_path  # noqa: F811
):
    """A store that an older build set up has no link tables: a reader that answers "no inbound
    links" from it tells an agent that a page is safe to delete; one that answers once the pass's
    first batch has created the tables counts only the pages that the batch reached; an upgrade
    that leaves its tables out of the rollback record keeps them after a rollback; one that never
    fills them serves an empty list as complete."""
    write_pages(vault)
    # More stored pages than one batch derives, which sort before every page that links the claim.
    write_pages(vault, {
        f"Knowledge Base/Almanac/Entry {index:02d}.md": f"# Entry {index:02d}\n"
        for index in range(rederive.BATCH_PAGES + 8)
    })
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    derived = link_rows(vault)
    drop_link_tables(vault)

    figures = mode.status(vault)
    assert (figures["registry"], figures["owner_schema"]) == ("unknown", "behind")
    with pytest.raises(OpError) as refused:
        commands.op_list_inbound_links(vault, target=CLAIM)
    assert refused.value.code == read.DERIVED_BEHIND

    path = connection.store_path(vault)
    with connection.open_writer(path, lease_check=lambda: True) as handle:
        from evermatter.collection_store.writer import CollectionWriter

        upgrading = CollectionWriter(vault, handle)
        write.commit(upgrading, put(RIVAL, PAGES[RIVAL].encode()))  # a commit before the pass
        project(upgrading, vault)
        assert rederive.settle(vault, upgrading) == rederive.ADVANCED
        assert mode.status(vault)["owner_schema"] == "behind"
        with pytest.raises(OpError) as refused:
            commands.op_list_inbound_links(vault, target=CLAIM)
        assert refused.value.code == read.DERIVED_BEHIND
        with pytest.raises(OpError) as refused:
            targets.inbound_links(vault, [CLAIM])  # a move's or a delete's check
        assert refused.value.code == read.DERIVED_BEHIND
        settle_to_the_end(vault, upgrading)

    assert link_rows(vault) == derived
    figures = mode.status(vault)
    assert (figures["registry"], figures["owner_schema"]) == ("current", "current")
    assert inbound(vault, CLAIM)[0] == 4  # the secret log links twice

    assert rollback_apply(vault, tmp_path / "export") == 0
    with closing(connection.open_reader(path)) as reader:
        assert reader.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'inbound%'"
        ).fetchall() == []
        assert reader.execute(
            "SELECT 1 FROM store_meta WHERE key = ?", (rederive.OWNER_SCHEMA,)
        ).fetchall() == []


#: When set, the plan test writes each graph and link statement's ``EXPLAIN QUERY PLAN`` here: the
#: plans that tasks.md 3.2 records, run with ``EVERMATTER_READERS_DRILL_PAGES`` at scale.
PLAN_REPORT = os.environ.get("EVERMATTER_GRAPH_PLAN_REPORT")
GENERATED = int(os.environ.get("EVERMATTER_READERS_DRILL_PAGES", "40"))


def linked_page(index, *, pages=None):
    """A generated note that links to the claim and to its neighbour, as a vault's notes link."""
    pages = GENERATED if pages is None else pages
    units = "".join(
        f"- [constraint] The keeper logs observation {unit} of lantern {index}. ^observation-{unit}\n"
        for unit in range(int(os.environ.get("EVERMATTER_ADMISSION_DRILL_UNITS", "0")))
    )
    return (
        f"Knowledge Base/Notes/Gen/Page-{index:04d}.md",
        (
            f"---\nexomem_id: 00000000-0000-4000-8000-{index:012d}\n"
            f"title: Page {index}\ntype: note\n"
            f"created: 2026-01-{index % 28 + 1:02d}\n"
            f"updated: 2026-06-{index % 28 + 1:02d}\nproject: harbour\n"
            f"tags: [navigation, fieldwork, cohort-{index % 10}]\n"
            "aliases: []\nstatus: active\n"
            "summary: Observations from the lighthouse survey\n"
            "sources: []\nrelated: []\n---\n"
            f"# Page {index}\n\n"
            f"The lantern number {index} burns at the lighthouse, as [[Lantern Claim]] says; "
            f"see [[Page-{(index + 1) % max(pages, 1):04d}]].\n"
            + (f"\n## Observations\n{units}" if units else "")
        ).encode(),
    )


#: The class layouts of the store-load drill, by caller: each caller's scope selects its class alone, so lineage
#: decides everything that it withholds. "class hub" withholds the pages that cite one labelled hub; "class dense"
#: withholds a labelled quarter of the pages and the quarter that cites them.
CLASS_CALLERS = {"class hub": "health", "class dense": "financial"}
CLASS_HUB = "Knowledge Base/Notes/Keeper Health Log.md"
CLASS_GROUP = 64
CLASS_HUB_PAGE = b"---\ntitle: Keeper Health Log\ntype: note\nsensitivity: [health]\n---\n# Keeper Health Log\n"


def with_class_layouts(index, body, *, pages, hub_links):
    """Generated page `index` with the class layouts' labels and three inheriting `sources` claims.

    By index modulo 4: 0 holds `financial` and cites pages of residue 3, 1 cites pages of residue 0 and so
    inherits it, 2 cites residue 3 and 3 cites residue 2. Half the pages stay released for the dense caller,
    so its answers are not empty. A page past the hub's links also cites the class hub. A class passes along every
    citation, so a page cites only its own group of `CLASS_GROUP` pages: one label withholds one group, not the vault.
    """
    cited = {0: 3, 1: 0, 2: 3, 3: 2}[index % 4]
    place, width = index // 4, CLASS_GROUP // 4
    first = place - place % width
    width = max(min(width, pages // 4 - first), 1)
    targets = [f"[[Page-{(first + (place - first + step) % width) * 4 + cited:04d}]]" for step in (1, 2, 3)]
    if hub_links is not None and index >= hub_links:
        targets.append("[[Keeper Health Log]]")
    body = body.replace(b"sources: []", f"sources: {json.dumps(targets)}".encode())
    if index % 4 == 0:
        body = body.replace(b"status: active\n", b"status: active\nsensitivity: [financial]\n")
    return body


def commit_linked(writer, pages, *, hub_links=None, sweep_degrees=(), link_cycle_pages=None,  # noqa: F811
                  class_layouts=False):
    for start in range(0, pages, 200):
        puts = []
        for index in range(start, min(pages, start + 200)):
            rel, body = linked_page(index, pages=link_cycle_pages)
            if class_layouts:
                body = with_class_layouts(index, body, pages=pages, hub_links=hub_links)
            if hub_links is not None and index >= hub_links:
                body = body.replace(b"[[Lantern Claim]]", b"the keeper")
            body += b"".join(f"\nAlso [[Sweep {degree}]].\n".encode() for degree in sweep_degrees if index < degree)
            puts.append(write.PagePut(rel, body))
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "drill", puts=tuple(puts)))


#: The graph and link calls that the plan test reads through and the drill times, at the tool entry.
GRAPH_CALLS = {
    "ask_memory": lambda root: commands.op_ask_memory(root, query="lighthouse lantern", limit=15),
    "graph_context depth 2": lambda root: commands.op_graph_context(root, path=CLAIM, depth=2),
    "find supports": lambda root: find.find(root, query="", relations=["supports"], limit=15),
    "find relation_of": lambda root: find.find(
        root, query="lantern", relation_of=CLAIM, limit=15
    ),
    "list_inbound_links, every page": lambda root: commands.op_list_inbound_links(
        root, target=CLAIM
    ),
    "list_inbound_links, one link": lambda root: commands.op_list_inbound_links(
        root, target=linked_page(1)[0]
    ),
}
#: When set, the plan test writes each call's median cold and warm milliseconds here.
DRILL_REPORT = os.environ.get("EVERMATTER_GRAPH_DRILL_REPORT")


def graph_and_link_reads(root):
    answers = {name: call(root) for name, call in GRAPH_CALLS.items()}
    assert answers["ask_memory"]["hits"] and answers["graph_context depth 2"]["edges"]
    assert answers["find supports"] and answers["find relation_of"]
    assert answers["list_inbound_links, every page"]["count"] >= GENERATED
    assert answers["list_inbound_links, one link"]["count"] == 1


def drill_figures(root):
    import statistics
    import time

    figures = {}
    for name, call in GRAPH_CALLS.items():
        cold, warm = [], []
        for _ in range(3):
            find.clear_cache()
            for times in (cold, warm):
                started = time.perf_counter()
                call(root)
                times.append((time.perf_counter() - started) * 1000)
        figures[name] = {
            "cold_ms": round(statistics.median(cold)),
            "warm_ms": round(statistics.median(warm)),
            "cold_samples_ms": cold,
            "warm_samples_ms": warm,
        }
    with request_scope(EXTERNAL):
        cold, warm = [], []
        for _ in range(3):
            find.clear_cache()
            for times in (cold, warm):
                started = time.perf_counter()
                assert GRAPH_CALLS["find relation_of"](root)
                times.append((time.perf_counter() - started) * 1000)
        figures["find relation_of external"] = {
            "cold_ms": round(statistics.median(cold)),
            "warm_ms": round(statistics.median(warm)),
            "cold_samples_ms": cold,
            "warm_samples_ms": warm,
        }
    return figures


@pytest.mark.timeout(1800)
def test_each_graph_and_link_statement_finds_its_rows_through_an_index(
    stored, writer, monkeypatch  # noqa: F811
):
    """A dropped index, or a graph or link reader that adds a predicate no index covers, makes a
    10,000-page vault answer in seconds and fails no other test: each answer is still correct."""
    for rel in (CLAIM, EVIDENCE, RIVAL):
        write.commit(writer, put(rel, PAGES[rel].encode()))
    commit_linked(writer, GENERATED)
    restrict_external(stored, 'tags: ["secret"]')
    find.clear_cache()
    graph_and_link_reads(stored)  # the admitted sets are read once per revision, as file mode does
    if DRILL_REPORT:
        Path(DRILL_REPORT).write_text(json.dumps({"pages": GENERATED, **drill_figures(stored)}))
    find.reset_page_and_result_caches()
    from test_vault_store_readers import full_reads

    owned = ("graph_", "inbound_", "page_admission")
    selects: set[str] = set()
    scans = {}
    plans = {}
    real = connection.store_reader

    @contextlib.contextmanager
    def tracing(*arguments, **keywords):
        with real(*arguments, **keywords) as reader:
            statements = []
            reader.set_trace_callback(statements.append)
            try:
                yield reader
            finally:
                reader.set_trace_callback(None)
                # A statement may name this connection's trusted views, which exist on no other connection, so its
                # plan is read here, on the connection that ran it.
                for sql in {
                    sql for sql in statements
                    if sql.lstrip().upper().startswith(("SELECT", "WITH")) and any(t in sql for t in owned)
                }:
                    selects.add(sql)
                    if found := {t for t in full_reads(reader, sql) if t and t.startswith(owned)}:
                        scans[sql] = found
                    if PLAN_REPORT:
                        plans[sql] = [row[-1] for row in reader.execute(f"EXPLAIN QUERY PLAN {sql}")]

    with monkeypatch.context() as patch:
        patch.setattr(connection, "store_reader", tracing)
        graph_and_link_reads(stored)

    assert any("inbound_links" in sql for sql in selects) and any("graph_edges" in sql for sql in selects)
    if PLAN_REPORT:
        Path(PLAN_REPORT).write_text(json.dumps({"pages": GENERATED, "plans": plans}, indent=1))
    assert scans == {}


@pytest.mark.timeout(300)
def test_a_commit_writes_the_link_rows_of_its_own_pages_and_no_others(
    stored, writer, monkeypatch  # noqa: F811
):
    """A commit that rebuilds the link rows of the whole vault, or of every page that links to the
    one it wrote, costs O(pages) on every write (``log.md`` is rewritten by almost every write);
    one that forgets a moved or deleted page's rows keeps listing links that no page holds."""
    for rel in (CLAIM, EVIDENCE, RIVAL):
        write.commit(writer, put(rel, PAGES[rel].encode()))
    commit_linked(writer, GENERATED)
    statements = []
    writer.connection.set_trace_callback(statements.append)
    try:
        moved = linked_page(3)[0].replace("Page-0003", "Moved")
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "test",
            puts=(write.PagePut(EVIDENCE, PAGES[EVIDENCE].encode() + b"\nMore [[Rival]].\n"),),
            moves=(write.PageMove(linked_page(3)[0], moved),),
            deletes=(write.PageDelete(linked_page(4)[0]),),
        ))
    finally:
        writer.connection.set_trace_callback(None)
    touched = [sql for sql in statements if "inbound_" in sql and "SELECT" not in sql]
    pages = (EVIDENCE, linked_page(3)[0], moved, linked_page(4)[0])

    assert touched and all(any(f"'{rel}'" in sql for rel in pages) for sql in touched)
    assert all(any(f"'{rel}'" in sql for sql in touched) for rel in pages)

    def link(path, body):
        number, line = next(
            (number, line) for number, line in enumerate(body.decode().splitlines(), 1)
            if "[[Lantern Claim]]" in line
        )
        return (path, number, line.strip(), "Lantern Claim")

    kept = [link(*linked_page(index)) for index in range(GENERATED) if index not in (3, 4)]
    assert inbound(stored, CLAIM)[1] == sorted(
        [*kept, link(moved, linked_page(3)[1]), link(EVIDENCE, PAGES[EVIDENCE].encode())]
    )


BIN_CITE = f"{INSIGHTS}/Bin Cite.md"
BIN_HIDDEN = "Knowledge Base/Notes/Secret Bin.md"
BIN_TWIN = "Knowledge Base/Notes/diagram.bin.md"
BIN_TARGET = "Knowledge Base/Notes/diagram.bin"

BIN_CITE_BODY = (
    "---\ntitle: Bin Cite\ntype: note\n---\n# Bin Cite\n\n"
    "Bare [[diagram.bin]] here.\n"
    "Embed ![[diagram.bin]] too.\n"
    "Alias [[diagram.bin|the map]].\n"
    "Path [[Notes/diagram.bin]] form.\n"
    "Full [[Knowledge Base/Notes/diagram.bin]] form.\n"
)
BIN_HIDDEN_BODY = (
    "---\ntitle: Secret Bin\ntype: note\ntags: [secret]\n---\n# Secret Bin\n\n"
    "Cites [[diagram.bin]] quietly.\n"
)
BIN_TWIN_BODY = (
    "---\ntitle: Diagram Bin\ntype: note\n---\n# Diagram Bin\n\n"
    "Self-cites [[diagram.bin]].\n"
)


def test_an_extensioned_target_counts_every_exact_filename_link(stored, writer):  # noqa: F811
    """`[[diagram.bin]]` names the file: a store-mode read counts every raw target that is exactly
    the filename (bare, embedded or aliased), like the graph's recorded link targets did, while a
    page's stem rule keeps the path forms. A caller that may not see a source never sees its link,
    and a page that shares the filename links to itself without counting."""
    restrict_external(stored, 'tags: ["secret"]')
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(BIN_CITE, BIN_CITE_BODY.encode()),
            write.PagePut(BIN_HIDDEN, BIN_HIDDEN_BODY.encode()),
        ),
    ))
    expected = [
        (BIN_CITE, 7, "Bare [[diagram.bin]] here.", "diagram.bin"),
        (BIN_CITE, 8, "Embed ![[diagram.bin]] too.", "diagram.bin"),
        (BIN_CITE, 9, "Alias [[diagram.bin|the map]].", "diagram.bin"),
        (BIN_CITE, 10, "Path [[Notes/diagram.bin]] form.", "Notes/diagram.bin"),
        (BIN_CITE, 11, "Full [[Knowledge Base/Notes/diagram.bin]] form.",
         "Knowledge Base/Notes/diagram.bin"),
        (BIN_HIDDEN, 8, "Cites [[diagram.bin]] quietly.", "diagram.bin"),
    ]
    assert inbound(stored, BIN_TARGET) == (len(expected), sorted(expected))
    # The release gate asks which pages the target names: a binary names none, so a
    # restricted caller gets the absence shape rather than the binary's links.
    with request_scope(EXTERNAL):
        assert inbound(stored, BIN_TARGET) == (0, [])

    # A page whose stem is the filename makes the stem count one, so the page rule also opens the
    # basename bucket: the extensioned rule must add no duplicate of what it already counted, and
    # the page's self-link stays out. The gate then decides the page the target names, and the
    # hidden source's row still leaves the answer.
    write.commit(writer, put(BIN_TWIN, BIN_TWIN_BODY.encode()))
    assert inbound(stored, BIN_TARGET) == (len(expected), sorted(expected))
    with request_scope(EXTERNAL):
        answer = commands.op_list_inbound_links(stored, target=BIN_TARGET)
    assert sorted(
        (row["path"], row["line_number"]) for row in answer["inbound"]
    ) == sorted((row[0], row[1]) for row in expected[:5])


@pytest.mark.timeout(500)
def test_store_unit_parent_seed_filters_owned_twins_before_the_candidate_cap(vault, monkeypatch):  # noqa: F811
    identity = memory_refs.new_id()
    visible = "Knowledge Base/Notes/Visible Unit.md"
    hidden = "Knowledge Base/Notes/Hidden Unit.md"
    unit_source = (
        f"---\ntype: insight\nexomem_id: {identity}\n{{tags}}---\n\n"
        "# Unit\n\n- [finding] An anchored claim. ^witness\n"
    )
    write_pages(vault, {
        visible: unit_source.format(tags=""),
        hidden: unit_source.format(tags="tags: [secret]\n"),
    })
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    monkeypatch.setattr(epistemic_graph, "UNIT_PARENT_REF_MAX_CANDIDATES", 1)
    calls = []

    with request_scope(EXTERNAL), read.request_snapshot(vault), read.snapshot(vault) as snapshot:
        snapshot.connection.set_trace_callback(calls.append)
        try:
            answer = commands.op_graph_context(
                vault, unit_ref=f"{memory_refs.memory_ref(identity)}#witness", depth=0,
            )
        finally:
            snapshot.connection.set_trace_callback(None)

    assert answer["unit_status"] == "found"
    assert {node["path"] for node in answer["seeds"]} == {visible}
    assert any("FROM released_unit_parents" in sql for sql in calls)


@pytest.mark.timeout(500)
def test_graph_context_counts_only_released_edges_toward_its_inspection_cap(vault, monkeypatch):  # noqa: F811
    """A hub's withheld rows spend none of the edge inspection cap that a restricted caller can see
    the effect of: the cap is the caller's own, and the read takes its rows from the released view."""
    hub = "Knowledge Base/Notes/Hub.md"
    visible = "Knowledge Base/Notes/Visible Spoke.md"
    pages = {
        hub: "---\ntitle: Hub\ntype: note\n---\n# Hub\n\nThe hub.\n",
        visible: "---\ntitle: Visible Spoke\ntype: note\n---\n# Visible Spoke\n\nCites [[Hub]].\n",
        **{
            f"Knowledge Base/Notes/Hidden/Spoke {number}.md": (
                f"---\ntitle: Hidden Spoke {number}\ntype: note\ntags: [secret]\n---\n"
                f"# Hidden Spoke {number}\n\nCites [[Hub]].\n"
            )
            for number in range(12)
        },
    }
    write_pages(vault, pages)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    monkeypatch.setattr(epistemic_graph, "EDGE_INSPECTION_MULTIPLIER", 1)
    calls = []

    with request_scope(EXTERNAL), read.request_snapshot(vault), read.snapshot(vault) as snapshot:
        snapshot.connection.set_trace_callback(calls.append)
        try:
            answer = commands.op_graph_context(vault, path=hub, max_nodes=2, max_edges=2)
        finally:
            snapshot.connection.set_trace_callback(None)

    assert {edge["source_path"] for edge in answer["edges"]} == {visible}
    assert not any("edge inspection capped" in entry for entry in answer["truncation"])
    assert any("FROM released_edges" in sql for sql in calls)


@pytest.mark.timeout(500)
def test_connections_of_a_restricted_store_caller_read_the_released_edges(vault):  # noqa: F811
    """The connections that activation serves come from the released edges: a hub's withheld
    spokes are cut in the statement, before the derived read's page, and the visible spoke is served."""
    hub = "Knowledge Base/Notes/Hub.md"
    visible = "Knowledge Base/Notes/Visible Spoke.md"
    pages = {
        hub: "---\ntitle: Hub\ntype: note\n---\n# Hub\n\nThe hub.\n",
        visible: "---\ntitle: Visible Spoke\ntype: note\n---\n# Visible Spoke\n\nCites [[Hub]].\n",
        "Knowledge Base/Notes/Hidden/Spoke.md": (
            "---\ntitle: Hidden Spoke\ntype: note\ntags: [secret]\n---\n# Hidden Spoke\n\nCites [[Hub]].\n"
        ),
    }
    write_pages(vault, pages)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    calls = []

    with request_scope(EXTERNAL), read.request_snapshot(vault), read.snapshot(vault) as snapshot:
        snapshot.connection.set_trace_callback(calls.append)
        try:
            served = working_set.read_connections(
                vault, [hub], by_path={path: SimpleNamespace(status="active", ref=path, title=path) for path in (hub, visible)},
                visible=egress.restricted_release_filter(vault), per_seed=5,
            )
        finally:
            snapshot.connection.set_trace_callback(None)

    assert {seed: [item.target_path for item in listed] for seed, (listed, _omitted) in served.items()} == {
        hub: [visible],
    }
    assert any("FROM released_edges" in sql for sql in calls)


@contextlib.contextmanager
def traced_sql(vault):  # noqa: F811
    """The SQL that a restricted caller's read runs on its request's snapshot, in order."""
    calls = []
    with request_scope(EXTERNAL), read.request_snapshot(vault), read.snapshot(vault) as snapshot:
        snapshot.connection.set_trace_callback(calls.append)
        try:
            yield calls
        finally:
            snapshot.connection.set_trace_callback(None)


@pytest.mark.timeout(500)
def test_relation_participants_of_a_restricted_store_caller_read_the_released_edges(vault, monkeypatch):  # noqa: F811
    """The relation filter's candidate edges are cut where they are read: the withheld page that supports
    the claim is no participant, and its edge is gone before any candidate is made of it."""
    write_pages(vault)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0

    read_edges, real = [], epistemic_graph._stored_candidates

    def candidates(rows, **keywords):
        read_edges.extend(rows)
        return real(rows, **keywords)

    monkeypatch.setattr(epistemic_graph, "_stored_candidates", candidates)

    with traced_sql(vault) as calls:
        hits = find.find(vault, query="", relation_of=CLAIM, mode="keyword", graph=False)

    assert EVIDENCE in {hit.path for hit in hits}
    assert SECRET not in {hit.path for hit in hits}
    ends = {path for row in read_edges for path in row[:2]}
    assert EVIDENCE in ends and SECRET not in ends
    # The request's page cut decides the edges of a hub (`Released.edges_by_page`).
    assert any("cut_author" in sql for sql in calls)


@pytest.mark.timeout(500)
def test_dimension_edges_of_a_restricted_store_caller_read_the_released_edges(vault):  # noqa: F811
    """A unit dimension's membership comes from the stored edges that the caller is released, so a
    withheld page's edges neither give a unit a family nor spend the read."""
    write_pages(vault, {**PAGES, **UNIT_PAGES})
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0

    with traced_sql(vault) as calls:
        answer = dimension_read(vault, "argument")

    assert answer["hits"]
    assert any("FROM released_edges" in sql for sql in calls)


@pytest.mark.timeout(500)
def test_each_graph_caller_that_serves_a_restricted_store_caller_reads_the_released_edges(vault):  # noqa: F811
    """Defect: a caller that reaches the graph through its own call, not a tool's entry, reads the whole
    edge table and leaves the withheld page's edges to Python. Each one binds the caller's views itself."""
    from evermatter import context_pack, memory_context, referent_runtime, review_context

    write_pages(vault)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    anchor = SimpleNamespace(status="resolved", path=CLAIM, neighbourhood=())
    callers = {
        "context_pack": lambda: context_pack._graph_enrichment(vault, [SimpleNamespace(rel_path=CLAIM)]),
        "review_context": lambda: review_context._graph_section(
            vault, path=CLAIM, ref_resolver=review_context._ReferenceResolver(vault), max_nodes=10, max_edges=10,
        ),
        "memory_context": lambda: memory_context.assemble_context(vault, path=CLAIM),
        "working_set": lambda: working_set._neighbourhood_paths(
            vault, [anchor], visible=egress.restricted_release_filter(vault),
        ),
        "find": lambda: find.find(vault, query="lighthouse lantern", limit=15, graph=True),
        "referent_runtime": lambda: referent_runtime._edge_facts(
            vault, anchors=[CLAIM], entity_paths=frozenset({EVIDENCE}), graph=True, anchor_cap=5,
            keep=egress.edge_view(vault, find.caller_admission(vault)),
            resolver=find.recall_resolver_snapshot(vault),
        ),
    }

    reading_the_table = []
    for name, call in callers.items():
        with traced_sql(vault) as calls:
            call()
        if not any("FROM released_edges" in sql for sql in calls):
            reading_the_table.append(name)

    assert reading_the_table == []


ENTITY = "Knowledge Base/Entities/Libraries/Flint Registry.md"


def mention_pages(hidden):
    """A library Entity, one visible note that names it, and `hidden` withheld notes that sort ahead of it."""
    return {
        ENTITY: (
            "---\ntitle: Flint Registry\ntype: entity\nentity_type: library\nstatus: active\n---\n"
        ),
        "Knowledge Base/Notes/Visible use.md": (
            "---\ntitle: Visible use\ntype: insight\n---\n\nFlint Registry logged the change.\n"
        ),
        **{
            f"Knowledge Base/Notes/Hidden/Use {number:02d}.md": (
                f"---\ntitle: Hidden use {number}\ntype: insight\ntags: [secret]\n---\n\n"
                "Flint Registry logged the change.\n"
            )
            for number in range(hidden)
        },
    }


def commit_mentions(writer, stored, *, hidden):  # noqa: F811
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "mentions", puts=tuple(
        write.PagePut(rel, text.encode()) for rel, text in mention_pages(hidden).items()
    )))
    project(writer, stored)


@pytest.mark.timeout(500)
def test_derived_mentions_of_a_restricted_caller_spend_their_page_on_released_rows(stored, writer):  # noqa: F811
    """A page of derived mentions counts released rows only: twelve withheld mentions that sort ahead of
    the visible one cost the read no seek past them, so one statement serves a page of one."""
    commit_mentions(writer, stored, hidden=12)
    restrict_external(stored, 'tags: ["secret"]')

    with traced_sql(stored) as calls:
        mentions = commands.op_list_inbound_links(stored, target=ENTITY, limit=1)["derived_mentions"]

    assert [row["path"] for row in mentions["mentions"]] == ["Knowledge Base/Notes/Visible use.md"]
    pages = [sql for sql in calls if sql.startswith("SELECT source_path, json_extract(metadata, '$.line') FROM")]
    assert len(pages) == 1 and "FROM released_edges" in pages[0]


@pytest.mark.timeout(500)
def test_each_released_graph_statement_finds_its_rows_through_an_index(vault):  # noqa: F811
    """A cut that no index serves would make a restricted caller's read scan the whole edge table: the
    answers stay right, so only the plan shows it. The census reads the whole vault by design and is left out."""
    from test_vault_store_readers import full_reads

    from evermatter.graph_released import governed_reads

    write_pages(vault, {**PAGES, **UNIT_PAGES, **mention_pages(3)})
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    assert migrate_apply(vault) == 0

    with traced_sql(vault) as calls:
        find.find(vault, query="", relation_of=CLAIM, mode="keyword", graph=False)
        dimension_read(vault, "argument")
        commands.op_list_inbound_links(vault, target=ENTITY, limit=1)
        statements = sorted({
            sql for sql in calls
            if sql.lstrip().upper().startswith(("SELECT", "WITH")) and ("FROM released_" in sql or "cut_author" in sql)
        })
        # A trusted view's name is random for each connection, so the plan is read on the one that ran the
        # statements: the request's snapshot, which `governed_reads` joins and binds as the readers did.
        with governed_reads(vault) as governed:
            assert governed
            bound = read.lend(vault)
            try:
                scans = {
                    sql: found for sql in statements
                    if (found := {t for t in full_reads(bound, sql) if t.startswith("graph_")})
                }
            finally:
                bound.close()

    assert len(statements) >= 4
    assert scans == {}


@pytest.mark.timeout(500)
def test_a_deadline_that_cuts_a_restricted_read_refuses_and_serves_no_page_of_it(
    stored, writer, monkeypatch,  # noqa: F811
):
    """D10: the deadline stops the derived mentions' seek, and a restricted caller is refused with the retry
    and the narrowing instead of a page of what the seek reached; the owner's reply is unchanged."""
    commit_mentions(writer, stored, hidden=12)
    restrict_external(stored, 'tags: ["secret"]')
    budget = request_budget.RequestBudget(seconds=30)
    allowed = epistemic_graph.GraphView.allowed

    def spend_budget(view, path):
        verdict = allowed(view, path)
        budget.deadline = 0
        return verdict

    monkeypatch.setattr(epistemic_graph.GraphView, "allowed", spend_budget)

    with request_budget.checking(request_budget.ReadCheckpoint(budget)), request_scope(EXTERNAL):
        with pytest.raises(OpError) as refused:
            commands.op_list_inbound_links(stored, target=ENTITY, limit=1)
    assert refused.value.code == "GRAPH_READ_DEADLINE_REACHED"
    assert "Retry once" in refused.value.remediation
    assert all(word in refused.value.remediation for word in ("limit", "depth", "max_nodes"))

    owner_budget = request_budget.RequestBudget(seconds=30)
    with request_budget.checking(request_budget.ReadCheckpoint(owner_budget)), library_scope():
        assert "derived_mentions" in commands.op_list_inbound_links(stored, target=ENTITY, limit=1)


@pytest.mark.timeout(500)
def test_the_correction_context_of_a_unit_reads_the_store_snapshot(vault):  # noqa: F811
    """The correction context of ``activate_context`` and ``context_pack`` asks the file-mode
    freshness registry for its checkpoint: in store mode it has none, so every call answers
    ``unavailable`` and a claim that another unit corrects is served without its correction."""
    from test_relation_fragment_targets import (
        DUP_ID,
        DUP_TARGET,
        SOURCE,
        TARGET,
        _source_text,
        _target_text,
    )

    from evermatter import freshness, semantic_index, semantic_language_registry, unit_corrections

    registry = semantic_language_registry.registry_path(vault)
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        "schema_version: 1\ncategories:\n  config:\n    description: Configuration facts\n"
        "    aliases: [configuration]\nkinds: {}\n"
    )
    for rel, text in (
        (TARGET, _target_text()),
        (DUP_TARGET, f"---\ntype: insight\ntitle: Frag dup\nexomem_id: {DUP_ID}\n---\n# Frag dup\n\n"
         "## Observations\n- [configuration] First ^dup\n- [configuration] Second ^dup\n"),
        (SOURCE, _source_text()),
    ):
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text)
    build_indexes(vault)
    reference = semantic_index.current_parent_index_state(
        vault, TARGET
    ).document.resolve_fragment("rich-1").unit.unit_ref
    # File mode serves the context from a live checkpoint, as a service's watcher keeps it.
    freshness.seed(vault, "vault", (
        (str(path), freshness.stat_signature(path)) for path in vaults.walk_vault_md(vault)
    ))
    find.evict_resolver_caches(vault)
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    find.recall_resolver_snapshot(
        vault, expected_checkpoint=freshness.live_recall_checkpoint(vault, "vault")
    )
    in_file_mode = unit_corrections.discover(vault, [reference], accept=lambda _row: True)
    assert in_file_mode["status"] == "available" and in_file_mode["units"]
    freshness.invalidate(vault)
    assert migrate_apply(vault) == 0
    damage_every_owned_projection(vault, "poisoned")
    sidecar = epistemic_graph.sidecar_path(vault)
    sidecar.unlink()
    sidecar.write_bytes(SENTINEL)
    find.evict_resolver_caches(vault)

    with read.request_snapshot(vault):
        find.recall_resolver_snapshot(vault)  # the request's resolver, as its recall lanes build it
        in_store_mode = unit_corrections.discover(vault, [reference], accept=lambda _row: True)

    assert in_store_mode == in_file_mode


@pytest.mark.parametrize("mode", ["keyword", "hybrid", "vector"])
def test_stored_family_dimensions_fill_the_limit_before_ranking(stored, writer, encoder, mode):  # noqa: F811
    """Better-ranked nonmembers cannot hide the units whose authored relations qualify them."""
    source = "Knowledge Base/Notes/Family source.md"
    target = "Knowledge Base/Notes/Family target.md"
    body = "# Family source\n\n" + "\n".join(
        f"## Claim\n- id: noise-{index}\n\nSignal signal signal signal.\n"
        for index in range(24)
    )
    body += "\n".join(
        f"## Claim\n- id: member-{index}\n- relations: derived_from: [[Family target]]\n\n"
        f"The signal has qualifying source material for outcome {index}.\n"
        for index in range(3)
    )
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
        write.PagePut(source, body.encode()), write.PagePut(target, b"# Family target\n\nSurvey material.\n"),
    )))
    if mode != "keyword":
        catch_up(stored)
    result = commands.op_ask_memory(
        stored, query="signal", scope="kb-only", mode=mode, result_level="unit",
        filters={"unit.dimension": {"$eq": "provenance"}}, limit=2, graph=False,
    )
    assert len(result["hits"]) == 2
    assert all("qualifying source material" in hit["excerpt"] for hit in result["hits"])
    if mode == "keyword":
        positive = {"unit.dimension": {"$eq": "provenance"}}
        for expression in (
            {"$not": positive},
            {"unit.dimension": {"$ne": "provenance"}},
            {"$and": [{"unit.dimension": {"$eq": "kind"}}, {"$not": positive}]},
        ):
            negative = commands.op_ask_memory(
                stored, query="signal", scope="kb-only", mode=mode, result_level="unit",
                filters=expression, limit=2, graph=False,
            )
            assert len(negative["hits"]) == 2
            assert all("Signal signal signal signal." in hit["excerpt"] for hit in negative["hits"])
        nested = commands.op_ask_memory(
            stored, query="signal", scope="kb-only", mode=mode, result_level="unit",
            filters={"$or": [positive, {"unit.kind": {"$eq": "question"}}]}, limit=2, graph=False,
        )
        assert len(nested["hits"]) == 2
        assert all("qualifying source material" in hit["excerpt"] for hit in nested["hits"])
        from evermatter import request_budget

        for expression in (positive, {"$not": positive}):
            token = request_budget.set_current(request_budget.RequestBudget(seconds=0))
            try:
                with pytest.raises(find.RetrievalIndexWarming):
                    commands.op_ask_memory(
                        stored, query="signal qualifying", scope="kb-only", mode=mode, result_level="unit",
                        filters=expression, limit=2, graph=False,
                    )
            finally:
                request_budget.reset_current(token)


def test_a_family_dimension_ranks_its_first_hits_the_same_at_any_limit(stored, writer, encoder):  # noqa: F811
    """A small limit must not rank members by the eligible set's own term statistics.

    Corpus statistics favour the rare `alpha`; among the members `beta` is the rare term. Noise
    outranks every member in both lanes, so only the small limit's windows miss the members.
    """
    def claim(name, text, relation=""):
        return f"## Claim\n- id: {name}\n{relation}\n{text}\n"

    derived = "- relations: derived_from: [[Family target]]\n"
    members = [claim(f"a-{index}", f"Beta material for case {index}.", derived) for index in range(3)]
    members += [claim(
        f"b-{index}", f"Alpha material for case {index}, with many further words about other matters "
        "that make this claim much longer than the rest.", derived,
    ) for index in range(10)]
    noise = [claim(f"noise-{index}", "Beta gamma delta beta gamma delta beta gamma delta.") for index in range(40)]
    filler = [
        write.PagePut(f"Knowledge Base/Notes/Filler {page}.md", (f"# Filler {page}\n\n" + "\n".join(
            claim(f"filler-{index}", f"Unrelated filler number {index}.") for index in range(10)
        )).encode())
        for page in range(8)
    ]
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
        write.PagePut("Knowledge Base/Notes/Family source.md",
                      ("# Family source\n\n" + "\n".join(members)).encode()),
        write.PagePut("Knowledge Base/Notes/Noise.md", ("# Noise\n\n" + "\n".join(noise)).encode()),
        write.PagePut("Knowledge Base/Notes/Family target.md", b"# Family target\n\nSurvey material.\n"),
        *filler,
    )))
    catch_up(stored)

    def first_hits(limit):
        result = commands.op_ask_memory(
            stored, query="alpha beta gamma delta", scope="kb-only", mode="hybrid", result_level="unit",
            filters={"unit.dimension": {"$eq": "provenance"}}, limit=limit, graph=False,
        )
        return [hit["excerpt"] for hit in result["hits"]]

    assert first_hits(3) == first_hits(60)[:3]


def test_a_family_dimension_finds_members_the_vector_ranks_last_in_one_read(
    stored, writer, encoder, monkeypatch,  # noqa: F811
):
    """Catches vector reads that grow with the other units of a member's page, and a filtered search
    that stops short of members that both lanes rank last."""
    body = "# Family source\n\n" + "\n".join(
        f"## Claim\n- id: noise-{index}\n\nSignal number {index}.\n" for index in range(300)
    )
    # The members carry no query word: both lanes rank all 300 nonmembers above them.
    body += "\n".join(
        f"## Claim\n- id: member-{index}\n- relations: derived_from: [[Family target]]\n\n"
        f"Qualifying source material for outcome {index}.\n"
        for index in range(3)
    )
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
        write.PagePut("Knowledge Base/Notes/Family source.md", body.encode()),
        write.PagePut("Knowledge Base/Notes/Family target.md", b"# Family target\n\nSurvey material.\n"),
    )))
    catch_up(stored)
    reads = []
    real = find._vector_unit_candidates
    monkeypatch.setattr(
        find, "_vector_unit_candidates", lambda *a, **k: reads.append(k["candidate_limit"]) or real(*a, **k),
    )

    result = commands.op_ask_memory(
        stored, query="signal", scope="kb-only", mode="hybrid", result_level="unit",
        filters={"unit.dimension": {"$eq": "provenance"}}, limit=2, graph=False,
    )

    assert len(reads) == 1, f"the vector lane read windows of {reads}"
    assert len(result["hits"]) == 2
    assert all("Qualifying source material" in hit["excerpt"] for hit in result["hits"])
    assert "notice" not in result


def test_a_stopped_scan_says_more_matches_may_exist_when_the_vector_lane_cannot_return_every_member(
    stored, writer, encoder,  # noqa: F811
):
    """Catches a hybrid result that drops the partial-coverage notice because the member read was
    complete, although the vector lane returns only one window and more members than that exist."""
    body = "# Family source\n\n" + "\n".join(
        f"## Claim\n- id: noise-{index}\n\nSignal number {index}.\n" for index in range(300)
    )
    # Forty-one members: more than the vector lane's window at limit 2, so it cannot return them all.
    body += "\n".join(
        f"## Claim\n- id: member-{index}\n- relations: derived_from: [[Family target]]\n\n"
        f"Qualifying source material for outcome {index}.\n"
        for index in range(40)
    )
    body += (
        "\n## Claim\n- id: member-last\n- relations: derived_from: [[Family target]]\n\n"
        "Signal xylophone member.\n"
    )
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
        write.PagePut("Knowledge Base/Notes/Family source.md", body.encode()),
        write.PagePut("Knowledge Base/Notes/Family target.md", b"# Family target\n\nSurvey material.\n"),
    )))
    catch_up(stored)

    result = commands.op_ask_memory(
        stored, query="signal", scope="kb-only", mode="hybrid", result_level="unit",
        filters={"unit.dimension": {"$eq": "provenance"}}, limit=2, graph=False,
    )

    assert len(result["hits"]) == 2
    assert result.get("notice") == commands._SEARCH_NOTICE_DIMENSION


@pytest.mark.parametrize(
    ("mode", "restricted"), [("keyword", False), ("hybrid", False), ("hybrid", True)],
    ids=["keyword", "hybrid", "hybrid-restricted"],
)
def test_a_sparse_family_dimension_checks_no_more_rows_as_the_corpus_grows(
    stored, writer, encoder, monkeypatch, mode, restricted,  # noqa: F811
):
    """Catches exact checks that grow with the corpus when a family's members are one unit in nine
    and lack the query word, a stopped scan whose result does not say more matches may exist or
    calls it a failed search method, and a stopped scan that is not cached like a full one.
    A restricted caller ranks its lexical lane by admitted statistics, a separate branch."""
    def sources(first):
        return tuple(
            write.PagePut(f"Knowledge Base/Notes/Source {index:02d}.md", (
                f"# Source {index}\n\n"
                + "\n".join(f"## Claim\n- id: noise-{unit}\n\nSignal note {unit}.\n" for unit in range(8))
                + f"\n## Claim\n- id: member-{index}\n- relations: derived_from: [[Family target]]\n\n"
                f"Qualifying source material {index}.\n"
            ).encode())
            for index in range(first, first + 8)
        )

    # One window of rejected rows stops a scan, so eight pages already pass the bound.
    monkeypatch.setattr(find, "_DIMENSION_MEMBER_WINDOWS", 1)
    if restricted:
        restrict_external(stored, 'tags: ["secret"]')
    checks: list[str] = []
    real = lexstore._SelectedUnits.matches_filter
    monkeypatch.setattr(
        lexstore._SelectedUnits, "matches_filter", lambda self, row, unit: checks.append(row[1]) or real(self, row, unit),
    )

    def ask(filters):
        checks.clear()
        with request_scope(EXTERNAL) if restricted else contextlib.nullcontext():
            result = commands.op_ask_memory(
                stored, query="signal", scope="kb-only", mode=mode, result_level="unit",
                filters=filters, limit=2, graph=False,
            )
        return result, len(checks)

    grouped = {"unit.dimension": {"$eq": "provenance"}}
    # A filter that asks for dimension groups is never cached, so the repeat names the same members
    # through `$or`, which asks for none.
    ungrouped = {"$or": [{"unit.dimension": {"$eq": "provenance"}}, {"unit.dimension": {"$eq": "currency"}}]}

    def search(*puts):
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=puts))
        if mode != "keyword":
            catch_up(stored)
        find.clear_cache()
        return ask(grouped)

    smaller, smaller_checks = search(
        *sources(0), write.PagePut("Knowledge Base/Notes/Family target.md", b"# Family target\n\nSurvey material.\n"),
    )
    larger, larger_checks = search(*sources(8), *sources(16))
    first, first_checks = ask(ungrouped)
    repeat, repeat_checks = ask(ungrouped)

    assert larger_checks == smaller_checks
    for result in (smaller, larger, first, repeat):
        # The agent reads that the filter covered the best matches only, not that a method failed.
        assert result["notice"] == commands._SEARCH_NOTICE_DIMENSION
        # Keyword search needs the query word, which no member holds; the vector lane ranks members.
        assert len(result["hits"]) == (0 if mode == "keyword" else 2)
        assert all("Qualifying source material" in hit["excerpt"] for hit in result["hits"])
    assert repeat["hits"] == first["hits"]
    # The cache serves the repeat with its notice; a restricted caller's search is never cached.
    assert first_checks > 0
    assert repeat_checks == (first_checks if restricted else 0)


@pytest.mark.parametrize(
    ("limit", "superseded", "notice"), [(5, 0, False), (10, 0, False), (5, 2, True)],
    ids=["limit-5", "limit-10", "newest-pages-superseded"],
)
def test_a_stopped_keyword_scan_says_more_matches_may_exist_only_when_release_keeps_too_few(
    stored, writer, limit, superseded, notice,  # noqa: F811
):
    """Catches a keyword notice decided on the over-fetch pool, which a policy makes larger than the
    caller's limit: a scan that stops after the limit is full still said more matches may exist.
    A unit of a superseded page ranks after every active match, including those past the stop."""
    def source(page):
        status = "status: superseded\n" if page >= 10 - superseded else ""
        body = "\n".join(f"## Claim\n- id: noise-{unit}\n\nSignal note {unit}.\n" for unit in range(18))
        body += "".join(
            f"\n## Claim\n- id: member-{member}\n- relations: derived_from: [[Family target]]\n\n"
            f"Signal from member {page}{member}.\n"
            for member in "ab"
        )
        return write.PagePut(
            f"Knowledge Base/Notes/Source {page}.md",
            f"---\nupdated: 2026-01-{10 + page}\n{status}---\n# Source {page}\n\n{body}".encode(),
        )

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
        *(source(page) for page in range(10)),
        write.PagePut("Knowledge Base/Notes/Family target.md", b"# Family target\n\nSurvey material.\n"),
    )))
    # Any policy makes release over-fetch, so the search asks for about twice the caller's limit.
    restrict_external(stored, 'tags: ["secret"]')

    result = commands.op_ask_memory(
        stored, query="signal", scope="kb-only", mode="keyword", result_level="unit",
        filters={"unit.dimension": {"$eq": "provenance"}}, limit=limit, graph=False,
    )

    excerpts = [hit["excerpt"] for hit in result["hits"]]
    assert len(excerpts) == limit
    if not superseded:
        # The newest members in recency order, as a scan without a bound returns them.
        newest = [f"Signal from member {page}{member}." for page in range(9, -1, -1) for member in "ab"]
        assert excerpts == newest[:limit]
    assert (result.get("notice") == commands._SEARCH_NOTICE_DIMENSION) is notice


def test_a_family_dimension_does_no_graph_work_for_unrelated_pages(stored, writer, monkeypatch):  # noqa: F811
    """Pages that no family edge touches add no per-unit membership work to a filtered search."""
    source = "Knowledge Base/Notes/Family source.md"
    target = "Knowledge Base/Notes/Family target.md"
    body = "# Family source\n\n" + "\n".join(
        f"## Claim\n- id: member-{index}\n- relations: derived_from: [[Family target]]\n\n"
        f"The signal has qualifying source material for outcome {index}.\n"
        for index in range(3)
    )

    def unrelated(first, count):
        return tuple(
            write.PagePut(f"Knowledge Base/Notes/Unrelated {index}.md", (f"# Unrelated {index}\n\n" + "\n".join(
                f"## Claim\n- id: noise-{unit}\n\nSignal signal signal from page {index}.\n" for unit in range(5)
            )).encode())
            for index in range(first, first + count)
        )

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
        write.PagePut(source, body.encode()), write.PagePut(target, b"# Family target\n\nSurvey material.\n"),
        *unrelated(0, 10),
    )))
    calls = []
    counted = epistemic_graph.dependency_keys_for_page

    def counting(path, title):
        calls.append(path)
        return counted(path, title)

    monkeypatch.setattr(epistemic_graph, "dependency_keys_for_page", counting)

    def membership_reads():
        calls.clear()
        for ranking in ("keyword", "hybrid"):
            result = commands.op_ask_memory(
                stored, query="signal", scope="kb-only", mode=ranking, result_level="unit",
                filters={"unit.dimension": {"$eq": "provenance"}}, limit=2, graph=False,
            )
            assert len(result["hits"]) == 2
        return len(calls)

    small = membership_reads()
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=unrelated(10, 40)))
    assert membership_reads() == small


def test_stored_family_dimensions_keep_the_authors_private_meaning(vault, private_instances):  # noqa: F811
    """The query's same-named extension cannot replace a private author's family."""
    from evermatter import relation_registry, semantic_language_registry
    from evermatter.vocabulary import instances

    dimension = (
        "schema_version: 1\ndimensions:\n  family_view:\n    labels: {en: Family view}\n"
        "    description: Selected relation families\n    members: {families: [derivation]}\n"
    )
    categories = instances.select(vault, semantic_language_registry.CATEGORY_SPEC).overlay(vault)
    categories.parent.mkdir(parents=True, exist_ok=True)
    categories.write_text(dimension)
    for scope, parent in ((None, "contradicts"), (SCOPE, "derived_from")):
        overlay = instances.select(vault, relation_registry.SPEC, scope).overlay(vault)
        overlay.parent.mkdir(parents=True, exist_ok=True)
        overlay.write_text(
            "schema_version: 1\nextensions:\n"
            f"  x.explains: {{parent: {parent}, description: Explains an observation}}\n"
            "  x.old_explanation: {parent: contradicts, description: Previous wording, "
            "status: deprecated, replaced_by: x.explains}\n",
        )
    source = "Knowledge Base/Notes/Private explanation.md"
    target = "Knowledge Base/Notes/Family survey.md"
    write_pages(vault, {
        source: (
            f"---\ntype: insight\nprojects: [private-project]\nregistry_scope: {SCOPE}\n---\n"
            "# Private explanation\n\n## Claim\n- id: private-origin\n"
            "- relations: x.explains: [[Family survey#landing]]\n\nSignal from a private origin.\n\n"
            "## Claim\n- id: core-origin\n- relations: core.derived_from: [[Family survey#landing]]\n\n"
            "Signal from a qualified core origin.\n\n"
            "## Claim\n- id: old-origin\n- relations: x.old_explanation: [[Family survey#landing]]\n\n"
            "Signal from an old private origin.\n\n"
            "## Claim\n- id: self\n- relations: core.derived_from: [[#self]]\n\nSignal from a self reference.\n"
        ),
        target: (
            "---\ntype: note\n---\n# Family survey\n\n## Claim\n- id: landing\n\nA survey target.\n\n"
            "## Claim\n- id: other\n\nAn unrelated survey target.\n"
        ),
    })
    relation_registry.clear_cache()
    with request_scope(private_instances("full")):
        build_indexes(vault)
        assert migrate_apply(vault) == 0
        answer = commands.op_ask_memory(
            vault, query="signal", mode="keyword", scope="kb-only", result_level="unit",
            filters={"$and": [
                {"unit.dimension": {"$eq": "provenance"}}, {"page.type": {"$eq": "insight"}},
            ]}, limit=3, graph=False,
        )
        landed = commands.op_ask_memory(
            vault, query="survey", mode="keyword", scope="kb-only", result_level="unit",
            filters={"$and": [
                {"unit.dimension": {"$eq": "provenance"}}, {"page.type": {"$eq": "note"}},
            ]}, limit=10, graph=False,
        )
        before = commands.op_ask_memory(
            vault, query="", mode="keyword", scope="kb-only", result_level="unit",
            filters={"unit.dimension": {"$eq": "family_view"}}, limit=100, graph=False,
        )
        with store_writer(vault) as editing:
            write.commit(editing, put(categories.relative_to(vault).as_posix(),
                                      dimension.replace("[derivation]", "[contradiction]").encode()))
        semantic_language_registry.clear_cache()
        find.clear_cache()
        after = commands.op_ask_memory(
            vault, query="", mode="keyword", scope="kb-only", result_level="unit",
            filters={"unit.dimension": {"$eq": "family_view"}}, limit=100, graph=False,
        )
    assert len(answer["hits"]) == 3
    assert {hit["excerpt"] for hit in answer["hits"]} == {
        "Signal from a private origin.", "Signal from a qualified core origin.", "Signal from an old private origin.",
    }
    assert all(hit["display"]["origin"]["from"] for hit in answer["hits"])
    assert [hit["excerpt"] for hit in landed["hits"]] == ["A survey target."]
    assert {hit["excerpt"] for hit in before["hits"]} == {
        "Signal from a private origin.", "Signal from a qualified core origin.", "Signal from an old private origin.",
        "A survey target.",
    }
    assert after["hits"] == []


def test_stored_dimension_resolves_an_unreturned_author_without_parsing_its_page(
    stored, writer, monkeypatch, record_testsuite_property,  # noqa: F811
):
    """Withholding a title competitor reveals an incoming edge without reopening its author."""
    source = "Knowledge Base/Notes/Survey explanation.md"
    target = "Knowledge Base/Notes/Survey results.md"
    twin = "Knowledge Base/Notes/Hidden survey.md"
    restrict_external(stored, 'tags: ["secret"]')
    target_body = (
        b"---\ntitle: Shared survey\n---\n# Survey results\n\n"
        b"## Claim\n- id: first\n\nBeacon output increased.\n\n"
        b"## Claim\n- id: second\n\nBeacon output stayed stable.\n"
    )
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "notes", puts=(
        write.PagePut(source, b"# Survey explanation\n\n## Claim\n- relations: derived_from: [[Shared survey]]\n\nAn explanation.\n"),
        write.PagePut(target, target_body),
        write.PagePut(twin, b"---\ntitle: Shared survey\ntags: [secret]\n---\n# Hidden survey\n\nA competitor.\n"),
    )))
    from evermatter import call_spans

    parsed, family_parsed = [], []
    phase, prepared = 0, 0
    parse_page = find.find_corpus.parse_page
    real_span = call_spans.span

    @contextlib.contextmanager
    def observing_span(name, fields=None, **options):
        nonlocal phase, prepared
        family = name in {"dimension.prepare", "dimension.display"}
        if family:
            phase += 1
            prepared += 1
        try:
            with real_span(name, fields, **options) as measured:
                yield measured
        finally:
            if family:
                phase -= 1

    def parsing(path, *args, **kwargs):
        parsed.append(kwargs.get("resolved_relative") or Path(path).relative_to(stored).as_posix())
        if phase:
            family_parsed.append(parsed[-1])
        return parse_page(path, *args, **kwargs)

    monkeypatch.setattr(call_spans, "span", observing_span)
    monkeypatch.setattr(find.find_corpus, "parse_page", parsing)
    monkeypatch.setattr(find, "_parse_page", parsing)
    with request_scope(EXTERNAL):
        answer = commands.op_ask_memory(
            stored, query="beacon", mode="keyword", scope="kb-only", result_level="unit",
            filters={"unit.dimension": {"$eq": "provenance"}}, limit=2, graph=False,
        )
    assert len(answer["hits"]) == 2
    assert {hit["parent_path"] for hit in answer["hits"]} == {target}
    record_testsuite_property("stored_dimension_whole_call_parsed_pages", len(parsed))
    record_testsuite_property("stored_dimension_family_phase_parsed_pages", len(family_parsed))
    assert prepared > 0
    assert set(family_parsed) <= {target}
    assert set(parsed) <= {target}


def test_dimension_preparation_reuses_facts_only_inside_the_same_live_snapshot(stored, writer):  # noqa: F811
    """A second borrowed preparation cannot reuse a closed view or a preceding snapshot's positive membership."""
    from evermatter import epistemic_dimensions, relation_registry, semantic_language_registry

    source = "Knowledge Base/Notes/Origin.md"
    target = "Knowledge Base/Notes/Stable target.md"
    other = "Knowledge Base/Notes/Other target.md"
    body = b"# Stable target\n\n## Claim\n- id: stable\n\nA stable claim.\n"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "notes", puts=(
        write.PagePut(source, b"# Origin\n\n## Relations\n- derived_from [[Stable target]]\n- derived_from [[Other target]]\n"),
        write.PagePut(target, body), write.PagePut(other, body.replace(b"Stable", b"Other")),
    )))
    dimensions = epistemic_dimensions.StoredUnitDimensions(
        stored, epistemic_dimensions.membership(semantic_language_registry.core_registry(),
                                                relation_registry.load_registry(stored), only=("provenance",)),
        keep=None, needs_edges=True,
    )
    page = {"path": target}
    # The incoming edge ends at the page, so its membership does not depend on the target's unchanged occurrence.
    unit = {"kind": "claim", "form": "rich", "row_keys": ()}
    with read.request_snapshot(stored):
        dimensions.prepare({target})
        dimensions.prepare({other})
        assert "provenance" in dimensions(page, unit)
    write.commit(writer, put(source, b"# Origin\n\nThe origin no longer cites either target.\n"))
    with read.request_snapshot(stored):
        dimensions.prepare({target})
        assert "provenance" not in dimensions(page, unit)


def test_a_retired_collection_alias_cannot_supply_an_ordinary_family_endpoint(served, writer):  # noqa: F811
    """A legacy alias still resolves to its row but cannot qualify a unit through a removed item file."""
    from test_collection_store_migration import WORK

    from evermatter import semantic_contract
    from evermatter.collection_store import aliases, conversion

    (retired,) = writer.connection.execute(
        "SELECT i.view_path FROM items i JOIN collections c USING(collection_id) WHERE c.manifest_path = ? LIMIT 1",
        (WORK,),
    ).fetchone()
    assert conversion.convert(served, WORK, why="Retire item files for a boundary check")["phase"] == "complete"
    assert not (served / retired).exists()
    assert aliases.retired(writer.connection, retired) is not None
    title = retired.removesuffix(".md")
    write.commit(writer, put("Knowledge Base/Notes/Retired title.md", (
        f"---\ntitle: {title}\n---\n\n# Former item\n"
    ).encode()))
    with read.request_snapshot(served):
        canonical, warning = vaults.normalize_wikilink(
            title, served,
            resolver=vaults.WikilinkResolver.from_entries(served, (("Knowledge Base/Notes/Retired title.md", title),)),
        )
        corpus = semantic_contract.build_corpus_context(served)
        resolved = semantic_contract.resolve_corpus_wikilinks(corpus, (title,))[title]
    assert (canonical, warning) == (title, None)
    assert (resolved.status, resolved.path) == ("retired", None)
    source = "Knowledge Base/Notes/Retired origin.md"
    write.commit(writer, put(source, (
        "# Retired origin\n\n## Claim\n- relations: derived_from: [[" + retired + "]]\n\n"
        "The archived signal has no ordinary page endpoint.\n"
    ).encode()))
    unfiltered = commands.op_ask_memory(
        served, query="archived signal", mode="keyword", scope="kb-only", result_level="unit", limit=2, graph=False,
    )
    assert source in {hit["parent_path"] for hit in unfiltered["hits"]}
    answer = commands.op_ask_memory(
        served, query="archived signal", mode="keyword", scope="kb-only", result_level="unit",
        filters={"unit.dimension": {"$eq": "provenance"}}, limit=2, graph=False,
    )
    assert answer["hits"] == []


def test_a_relation_filter_answers_from_the_store_when_the_sidecar_file_is_gone(
    stored, writer  # noqa: F811
):
    """A graph reader that asks whether the file-built sidecar exists before it reads the store: in
    a store-mode vault whose state holds no sidecar, every relation filter reports warming."""
    for rel in (CLAIM, EVIDENCE, RIVAL):
        write.commit(writer, put(rel, PAGES[rel].encode()))
    epistemic_graph.sidecar_path(stored).unlink(missing_ok=True)
    find.clear_cache()

    found = find.find(stored, query="", relations=["supports"], limit=15)
    participants = epistemic_graph.EpistemicGraphIndex(stored).relation_participants(["supports"])

    assert {hit.path for hit in found} == {CLAIM, EVIDENCE}
    assert (participants.status, participants.paths) == ("available", frozenset({CLAIM, EVIDENCE}))


def test_a_link_hub_reads_no_author_summary_and_binds_policy_once(
    stored, writer, monkeypatch,  # noqa: F811
):
    """Core links must not parse each author or stat the access policy once per endpoint."""
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    commit_linked(writer, 100)
    interpreted, summaries, policies = [], [], []
    parent = semantic_index.Interpretations.parent
    load = epistemic_graph.GraphView._summaries
    policy = access._policy_state

    def interpret(self, path, metadata):
        interpreted.append(path)
        return parent(self, path, metadata)

    def loading(self, paths):
        summaries.extend(paths)
        return load(self, paths)

    def reading_policy(*args, **kwargs):
        policies.append(1)
        return policy(*args, **kwargs)

    monkeypatch.setattr(semantic_index.Interpretations, "parent", interpret)
    monkeypatch.setattr(epistemic_graph.GraphView, "_summaries", loading)
    monkeypatch.setattr(access, "_policy_state", reading_policy)
    result = epistemic_graph.EpistemicGraphIndex(stored).relation_participants([], anchor=CLAIM)

    assert result.status == "available"
    assert {path for path in result.paths if "/Gen/" in path} == {
        linked_page(index)[0] for index in range(100)
    }
    assert len(policies) < 12, f"policy reads grew with hub degree: {len(policies)}"
    assert not any("/Gen/" in path for path in interpreted + summaries)


def test_an_interpretation_reads_the_binding_configuration_once(tmp_path, monkeypatch):
    """Interpreting another author must not re-read connector configuration for every page."""
    reads = []
    real = instances.configuration

    def configuration(root):
        reads.append(1)
        return real(root)

    monkeypatch.setattr(instances, "configuration", configuration)
    interpretation = semantic_index.Interpretations(tmp_path)
    assert interpretation.definitions("first.md", {}) is not None
    assert interpretation.definitions("second.md", {}) is not None
    interpretation.admitted_instances()
    interpretation.dependency()
    interpretation.public_dependency()
    assert len(reads) == 1


@pytest.mark.parametrize("relations", [None, ["supports"]])
def test_a_repeated_store_find_reads_no_graph_statement(stored, writer, monkeypatch, relations):  # noqa: F811
    """A result-cache hit must skip graph resolution, including anchored key validation."""
    for rel in (CLAIM, EVIDENCE, RIVAL):
        write.commit(writer, put(rel, PAGES[rel].encode()))
    find.clear_cache()
    kwargs = dict(query="", relation_of=CLAIM, relations=relations, mode="keyword", graph=False)
    first = find.find(stored, **kwargs)
    assert first
    statements = []
    real = connection.store_reader

    @contextlib.contextmanager
    def tracing(*args, **kwargs):
        with real(*args, **kwargs) as reader:
            reader.set_trace_callback(statements.append)
            try:
                yield reader
            finally:
                reader.set_trace_callback(None)

    monkeypatch.setattr(connection, "store_reader", tracing)
    timings = find.FindTimings()
    second = find.find(stored, **kwargs, timings=timings)
    assert second == first and timings.cache["hit"]
    # The graph tables share the `graph_` name prefix that their schema fixes; a statement naming one reads them.
    assert not [sql for sql in statements if "graph_" in sql.lower()]


def test_relation_matching_keeps_units_symmetry_unavailable_instances_and_withheld_names(vault):  # noqa: F811
    """Slim core matching must preserve file-mode answers at the vocabulary and privacy boundaries."""
    unavailable = f"{INSIGHTS}/Unavailable.md"
    pages = {
        **PAGES, **UNIT_PAGES,
        LAMP: UNIT_PAGES[LAMP] + "\n## Claim\n- relations: supports: [[Tide Evidence]]\n\nOil is evidence.\n",
        unavailable: (
            "---\ntitle: Unavailable\ntype: note\nregistry_scope: missing\n---\n"
            "A core link to [[Tide Evidence]] survives unavailable extension definitions.\n"
        ),
    }
    del pages[TIDE_TWIN]  # Leave one visible homonym and one withheld homonym.
    write_pages(vault, pages)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)

    def answers():
        index = epistemic_graph.EpistemicGraphIndex(vault)
        keep = egress.edge_view(vault, None)
        def resolver():
            return find.recall_resolver_snapshot(vault)
        results = {
            "unit": index.relation_participants(["supports"], keep=keep, resolver=resolver),
            "symmetric inbound": index.relation_participants(
                ["contradicts"], direction="inbound", keep=keep, resolver=resolver,
            ),
            "symmetric outbound": index.relation_participants(
                ["contradicts"], direction="outbound", keep=keep, resolver=resolver,
            ),
            "homonym": index.relation_participants([], anchor=TIDE, keep=keep, resolver=resolver),
            "unavailable": index.relation_participants([], anchor=unavailable, keep=keep),
        }
        assert LAMP in results["unit"].paths
        assert results["symmetric inbound"].paths == results["symmetric outbound"].paths
        assert {CLAIM, RIVAL} <= results["symmetric inbound"].paths
        assert results["unavailable"].status == "temporarily_unavailable"
        return results

    before = {"owner": answers()}
    with request_scope(EXTERNAL):
        before["external"] = answers()
        assert CLAIM in before["external"]["homonym"].paths
        assert SECRET not in before["external"]["unit"].paths
    migrate_apply(vault)
    find.clear_cache()
    assert answers() == before["owner"]
    with request_scope(EXTERNAL):
        assert answers() == before["external"]


@pytest.mark.parametrize("twin_withheld", [True, False])
@pytest.mark.parametrize("title", ["Garden greenhouse plan", "Garden / greenhouse plan"])
def test_a_link_to_a_title_keeps_its_edge_for_a_reader_whether_or_not_a_withheld_page_shares_it(
    vault, title, twin_withheld,  # noqa: F811
):
    """A restricted reader's graph answers as the vault without the withheld pages would.

    The link resolves to the visible page for this reader either way, so the page that links it
    stays a participant. A title that holds "/" must be read like any other title.
    """
    visible = "Knowledge Base/Notes/Greenhouse.md"
    source = "Knowledge Base/Notes/Planner.md"
    pages = {
        visible: f'---\ntitle: "{title}"\ntype: note\n---\n# Plan\n\nThe visible plan.\n',
        source: f"---\ntitle: Planner\ntype: note\n---\n# Planner\n\nSee [[{title}]].\n",
    }
    if twin_withheld:
        pages["Knowledge Base/Notes/Hidden/Greenhouse.md"] = (
            f'---\ntitle: "{title}"\ntype: note\ntags: [secret]\n---\n# Plan\n\nA withheld plan.\n'
        )
    write_pages(vault, pages)
    restrict_external(vault, 'tags: ["secret"]')
    build_indexes(vault)
    index = epistemic_graph.EpistemicGraphIndex(vault)
    with request_scope(EXTERNAL):
        answer = index.relation_participants(
            [], anchor=visible, keep=egress.edge_view(vault, None),
            resolver=lambda: find.recall_resolver_snapshot(vault),
        )
    assert answer.paths == frozenset({source})


@pytest.mark.parametrize("change", ["store commit", "policy", "caller"])
def test_withheld_names_follow_the_store_policy_and_caller(stored, writer, change):  # noqa: F811
    """A stale visibility cache reveals a withheld homonym by removing a visible link or endpoint."""
    from dataclasses import replace

    source = f"{INSIGHTS}/Survey.md"
    visible = f"{INSIGHTS}/Signal.md"
    hidden = f"{INSIGHTS}/Other.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "homonyms", puts=(
        write.PagePut(source, b"---\ntitle: Survey\ntype: note\n---\nSee [[Beacon]].\n"),
        write.PagePut(visible, b"---\ntitle: Beacon\ntype: note\ntags: [blocked]\n---\nVisible beacon.\n"),
        write.PagePut(hidden, (
            "---\ntitle: " + ("Other" if change == "store commit" else "Beacon")
            + "\ntype: note\ntags: [secret]\n---\nPrivate beacon.\n"
        ).encode()),
    )))
    project(writer, stored)
    restrict_external(stored, 'tags: ["secret"]')
    governance = stored / "Knowledge Base" / "_Governance"
    if change == "caller":
        (governance / "scopes" / "blocked.yaml").write_text(
            'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAW\nname: Blocked\ntags: [blocked]\n'
        )
        (governance / "rules" / "partner.yaml").write_text(
            'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB1\n'
            'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAW"]\naudience: partner\nceiling: 0\n'
        )

    def answer(who, anchor, withheld):
        with request_scope(who):
            find.clear_cache()  # Clear result/resolver caches; the revision's name cache must stay valid.
            hits = find.find(stored, query="", relation_of=anchor, mode="keyword", graph=False)
            assert source in {hit.path for hit in hits}
            assert withheld not in json.dumps([(hit.path, hit.title, hit.excerpt) for hit in hits])
            return [(hit.path, hit.title, hit.excerpt) for hit in hits]

    before = answer(EXTERNAL, visible, hidden)
    assert answer(EXTERNAL, visible, hidden) == before
    if change == "store commit":
        write.commit(writer, put(hidden, (
            b"---\ntitle: Beacon\ntype: note\ntags: [secret]\n---\nPrivate beacon.\n"
        )))
        assert answer(EXTERNAL, visible, hidden) == before
    elif change == "policy":
        scope = governance / "scopes" / "secret.yaml"
        scope.write_text(scope.read_text().replace('["secret"]', '["blocked"]'))
        assert answer(EXTERNAL, hidden, visible) == before
    else:
        assert answer(replace(EXTERNAL, audience_id="partner"), hidden, visible) == before


def test_a_commit_that_joins_a_withheld_page_to_a_name_regroups_the_names_of_a_warm_process(
    stored, writer,  # noqa: F811
):
    """Defect: the pages that share a name are kept from an earlier resolver, so a page newly titled
    like a visible one is not seen as a homonym, and a link to the visible page resolves as in the full
    vault: the restricted reader loses the link that the vault without the withheld page holds."""
    source, visible, hidden = f"{INSIGHTS}/Survey.md", f"{INSIGHTS}/Signal.md", f"{INSIGHTS}/Other.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "homonyms", puts=(
        write.PagePut(source, b"---\ntitle: Survey\ntype: note\n---\nSee [[Beacon]].\n"),
        write.PagePut(visible, b"---\ntitle: Beacon\ntype: note\n---\nVisible beacon.\n"),
        write.PagePut(hidden, b"---\ntitle: Other\ntype: note\ntags: [secret]\n---\nPrivate beacon.\n"),
    )))
    project(writer, stored)
    restrict_external(stored, 'tags: ["secret"]')

    def answer():
        with request_scope(EXTERNAL):
            hits = find.find(stored, query="", relation_of=visible, mode="keyword", graph=False)
        assert hidden not in json.dumps([(hit.path, hit.title, hit.excerpt) for hit in hits])
        return [(hit.path, hit.title, hit.excerpt) for hit in hits]

    before = answer()
    assert source in {path for path, _, _ in before}
    assert answer() == before
    write.commit(writer, put(hidden, b"---\ntitle: Beacon\ntype: note\ntags: [secret]\n---\nPrivate beacon.\n"))
    assert answer() == before


def test_a_repeated_restricted_hub_does_not_recheck_unchanged_pages(
    stored, writer, monkeypatch,  # noqa: F811
):
    """A new graph operation must not repeat visibility decisions on unchanged linking pages."""
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    commit_linked(writer, 40)
    restrict_external(stored, 'tags: ["secret"]')
    def participants():
        with read.request_snapshot(stored):
            return epistemic_graph.EpistemicGraphIndex(stored).relation_participants(
                [], anchor=CLAIM, keep=egress.edge_view(stored, find.caller_admission(stored)),
                resolver=lambda: find.recall_resolver_snapshot(stored),
            )

    with request_scope(EXTERNAL):
        assert participants().paths
        checked = []
        permits = egress.content_permits

        def checking(root, path, *args, **kwargs):
            checked.append(path)
            return permits(root, path, *args, **kwargs)

        monkeypatch.setattr(egress, "content_permits", checking)
        find.clear_cache()
        assert participants().paths
        # Every endpoint still passes recall admission; its stable release verdict needs no new read.
        assert not any("/Gen/" in path for path in checked)


def test_a_restricted_hub_read_classifies_each_path_once(stored, writer):  # noqa: F811
    """Defect: each admission layer of one request classifies an endpoint again, and each classification
    rebuilds the collection layer roots, so ownership work grows with hub degree several times over."""
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    restrict_external(stored, 'tags: ["cohort-0"]')
    layer_reads = {}
    for links in (20, 40):
        commit_linked(writer, links)
        sample = admission_sample(stored, "few withheld", "participants")
        assert sample["result_count"] >= links * 9 // 10
        assert sample["ownership_classifications"] == sample["distinct_classified"], sample
        layer_reads[links] = sample["layer_folder_reads"]
    assert layer_reads[40] == layer_reads[20], layer_reads


def test_a_new_caller_views_first_find_checks_content_floors_only_for_exception_pages(stored, writer):  # noqa: F811
    """Defect: the first find of a new caller view publishes every catalogue page's verdict through the
    per-page content floor, so that find grows with the vault; only pages without stored facts need it."""
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    scope = stored / "Knowledge Base" / "_Governance" / "scopes" / "secret.yaml"
    for links, cohort in ((20, "cohort-0"), (40, "cohort-1")):
        commit_linked(writer, links)
        if scope.exists():
            scope.write_text(scope.read_text().replace("cohort-0", cohort))  # a policy edit: a new view
        else:
            restrict_external(stored, f'tags: ["{cohort}"]')
        first = admission_sample(stored, "few withheld", "find")
        warm = admission_sample(stored, "few withheld", "find")
        # A store-mode find takes its admission from the page cut and publishes no verdict (D9).
        assert first["publication_decisions"] == 0, first
        assert first["content_floor_checks"] == warm["content_floor_checks"], (first, warm)
        assert warm["ownership_classifications"] == warm["distinct_classified"], warm


def test_a_repeated_restricted_hub_read_looks_up_names_and_held_pages_once(stored, writer):  # noqa: F811
    """Defect: every restricted read looks up every name in the vault to find the pages that share
    one, and reads an endpoint's held state once per admission layer, so both grow with the vault."""
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    restrict_external(stored, 'tags: ["cohort-0"]')
    lookups = {}
    for links in (20, 40):
        commit_linked(writer, links)
        admission_sample(stored, "few withheld", "participants")  # the first read after the commit
        sample = admission_sample(stored, "few withheld", "participants")
        assert sample["result_count"] >= links * 9 // 10
        assert sample["held_page_reads"] == sample["distinct_held_reads"], sample
        lookups[links] = sample["name_candidate_lookups"]
    assert lookups[40] == lookups[20], lookups


def test_a_restricted_hub_read_after_a_commit_evaluates_only_the_pages_whose_facts_changed(stored, writer):  # noqa: F811
    """Defect: every restricted request decodes and evaluates every endpoint's facts, so the read after a
    one-page commit grows with the hub's degree."""
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    restrict_external(stored, 'tags: ["cohort-0"]')
    work = {}
    for links in (20, 40):
        commit_linked(writer, links)
        admission_sample(stored, "few withheld", "participants")  # fills what the commit changed
        path, body = linked_page(1)
        # A tag that no selector names, new to this round: an earlier round's text is rightly still known.
        write.commit(writer, put(path, body.replace(b"cohort-1]", f"cohort-1, round-{links}]".encode())))
        sample = admission_sample(stored, "few withheld", "participants")
        assert sample["result_count"] >= links * 9 // 10
        assert sample["subject_decodes"] == 1, sample
        work[links] = sample["subject_decodes"], sample["membership_evaluations"]
    assert work[40] == work[20], work


def cpu_pressure():
    """The host's CPU stall share over the last ten seconds, or None where the kernel does not report it."""
    try:
        with open("/proc/pressure/cpu") as pressure:
            return float(pressure.readline().split()[1].partition("=")[2])
    except (OSError, IndexError, ValueError):
        return None


def host_identity():
    """The CPU model of this host and the time of one fixed loop on it.

    Two reports from different hosts differ in their timings for a reason that the code does not carry. The
    loop does the same work on every host, so its time says how fast this host is at the moment, and the
    model says what the host is. The model is None where the host does not report it.
    """
    import time

    model = None
    try:
        with open("/proc/cpuinfo") as cpuinfo:
            model = next((line.partition(":")[2].strip() for line in cpuinfo if line.startswith("model name")), None)
    except OSError:
        pass
    runs = []
    for _ in range(3):
        digest, started = b"calibration", time.perf_counter()
        for _ in range(100_000):
            digest = hashlib.sha256(digest).digest()
        runs.append(time.perf_counter() - started)
    return {"cpu_model": model, "cpu_count": os.cpu_count(), "calibration_seconds": min(runs)}


def timed_scope_pass(root, held):
    """Run the scope-set pass to its end, and say whether it got there, in how many batches and how long it took.

    A batch is a call that ran: the call that ends the pass runs one too, so it counts.
    """
    import time

    retry, batches = scope_pass.Retry(), 0
    wall, cpu = time.perf_counter(), time.process_time()
    while (outcome := scope_pass.settle(root, held, retry)) in (rederive.ADVANCED, rederive.DONE):
        batches += 1
        if outcome == rederive.DONE:
            break
    return {"covered": outcome == rederive.DONE, "batches": batches,
            "wall": time.perf_counter() - wall, "cpu": time.process_time() - cpu}


def scope_row_counts(conn, epoch):
    """The stored scope-set rows, how many an `epoch` other than theirs leaves old and how many resolved."""
    rows, stale, resolved = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(epoch != ?1), 0), COALESCE(SUM(state = ?2), 0) FROM page_scope_set",
        (epoch, scope_sets.RESOLVED),
    ).fetchone()
    return {"rows": rows, "stale": stale, "resolved": resolved}


#: The function that evaluates the ownership rule once; a memoised `classify` calls it only on a miss.
OWNERSHIP_RULE = "classify_by_rule"


def drill_subprocess_env():
    """The environment of a cold cell's new interpreter, which imports this module from the tests directory.

    The test session turns warm-ups off for its own process; the new interpreter stands for a service
    process, whose warm-up steps would each return at once under that switch.
    """
    path = os.pathsep.join(filter(None, [str(Path(__file__).parent), os.environ.get("PYTHONPATH")]))
    return {**{key: value for key, value in os.environ.items() if key != "EVERMATTER_DISABLE_WARMUP"}, "PYTHONPATH": path}


def drill_subprocess(arguments):
    """Run one cold cell's new interpreter; a failure shows that process's own error."""
    import subprocess

    ran = subprocess.run([sys.executable, "-c", *arguments], capture_output=True, text=True, timeout=1800,
                         env=drill_subprocess_env())
    assert ran.returncode == 0, ran.stderr[-4000:]
    return json.loads(ran.stdout.splitlines()[-1])


def service_warm_up(root):
    """The warm-up a store-mode service runs at its start: the background warm, then the request-path warm.

    Returns the seconds it took and the seconds of each warm step. A step the service would run
    that did not run makes a cold cell that does not describe a service, so each is checked here.
    """
    import logging
    import time

    from evermatter import foreground_priority, readiness, runtime_resources, server_runtime, warmup

    done = []

    class Record(logging.Handler):
        def emit(self, record):
            done.append(record.getMessage())

    began = time.perf_counter()
    readiness.begin_warm()
    try:
        with foreground_priority.cancellable(None), runtime_resources.model_work("bulk", cancel_event=None):
            steps = warmup.warm_all(root)
    finally:
        readiness.finish_warm()
    # The request-path warm never raises and says only in its log whether it ran.
    handler = Record(level=logging.INFO)
    logger = logging.getLogger(server_runtime.__name__)
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        server_runtime._warm_request_path(root)  # noqa: SLF001 - the service's own warm, not exported
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    assert any(message.startswith("request-path warm done") for message in done), done
    assert "store_reads" in steps, ("the background warm skipped its store-read step", steps)
    return time.perf_counter() - began, steps


#: The entity that the drill's recall turn names, so the turn's own words reach a lead and the turn slice runs.
KEEPER = "Knowledge Base/Entities/People/Lantern Keeper.md"
KEEPER_PAGE = (
    b"---\ntitle: Lantern Keeper\ntype: entity\nentity_type: person\nstatus: active\naliases: [keeper]\n---\n\n"
    b"# Lantern Keeper\n\n## Summary\n\nTends the lantern at the lighthouse.\n"
)
RECALL_TURN = "What does the Lantern Keeper log about the lantern at the lighthouse?"


def recall_context_packet(root):
    """One recall_context turn that names an entity, through the dispatcher that holds its own pins and egress."""
    command = next(command for command in commands.COMMANDS if command.name == "activate_context")
    packet = writer_lease.invoke_command(command, root, turn=RECALL_TURN, max_chars=8000)
    # An abstention is a fast answer that names nothing, so it must never read as a served turn.
    assert not packet["abstained"], packet["next_action"]
    # A turn that reaches no lead leaves the slice empty and times less than a real turn does.
    assert packet["turn_slice"]["state"] == "ready", packet["turn_slice"]
    return packet


def admission_sample(root, caller, operation, anchor=CLAIM):
    """One graph-reader sample, including the scalar work hidden by an elapsed time.

    Wall time is the budget figure; CPU time beside it tells a slow read from a loaded host.
    """
    import time

    import yaml

    from evermatter import find_corpus, reserved_paths, state_paths, writer_lease
    from evermatter.collection_store import ownership as collection_ownership
    from evermatter.governance import membership, page_admission
    from evermatter.governance.principal import library_scope

    counters = {"scalar_decisions": 0, "page_parses": 0, "yaml_decodes": 0,
                "ordinary_scalar_decisions": 0, "ordinary_page_parses": 0,
                "ownership_classifications": 0, "page_hydrations": 0,
                "admitted_publications": 0, "published_candidates": 0,
                "layer_folder_reads": 0, "descriptor_matches": 0, "subject_decodes": 0,
                "membership_evaluations": 0, "publication_decisions": 0, "coordinator_status_calls": 0,
                "name_candidate_lookups": 0, "held_page_reads": 0, "content_floor_checks": 0}
    classified, held, lanes = set(), set(), {}

    def counted(name, real):
        def call(*args, **kwargs):
            counters[name] += 1
            if name in ("scalar_decisions", "page_parses"):
                path = str(args[1] if name == "scalar_decisions" else args[0])
                if path.startswith(str(root) + "/"):
                    path = path[len(str(root)) + 1:]
                if path.startswith("Knowledge Base/Notes/"):
                    counters["ordinary_" + name] += 1
            elif name == "ownership_classifications":
                classified.add(args[0])
            return real(*args, **kwargs)
        return call

    publish = lexstore.LexicalStore.published_admitted_paths
    decide_verdicts = lexstore.LexicalStore._publish_verdicts
    held_pages = read.StoreSnapshot.held_pages

    def published(self, scope, checkpoint, admission, candidates, **kwargs):
        counters["admitted_publications"] += 1
        counters["published_candidates"] += len(candidates)
        return publish(self, scope, checkpoint, admission, candidates, **kwargs)

    def deciding_verdicts(self, plan, admission):
        counters["publication_decisions"] += len(plan.missing)
        return decide_verdicts(self, plan, admission)

    def reading_held(self, rels):
        rels = list(rels)
        counters["held_page_reads"] += len(rels)
        held.update(rels)
        return held_pages(self, rels)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(egress, "_decide_path", counted("scalar_decisions", egress._decide_path))
        patch.setattr(find_corpus, "_parse_page_after_checkpoint",
                      counted("page_parses", find_corpus._parse_page_after_checkpoint))
        # Both safe_load and the vault's libyaml loader call this decoder entry.
        patch.setattr(yaml, "load", counted("yaml_decodes", yaml.load))
        patch.setattr(ownership, OWNERSHIP_RULE,
                      counted("ownership_classifications", getattr(ownership, OWNERSHIP_RULE)))
        patch.setattr(find, "_resolve_page", counted("page_hydrations", find._resolve_page))
        patch.setattr(lexstore.LexicalStore, "published_admitted_paths", published)
        patch.setattr(lexstore.LexicalStore, "_publish_verdicts", deciding_verdicts)
        patch.setattr(read.StoreSnapshot, "held_pages", reading_held)
        patch.setattr(collection_ownership, "layer_folders",
                      counted("layer_folder_reads", collection_ownership.layer_folders))
        patch.setattr(reserved_paths.InternalStateDescriptor, "matches",
                      counted("descriptor_matches", reserved_paths.InternalStateDescriptor.matches))
        patch.setattr(page_admission, "_subject", counted("subject_decodes", page_admission._subject))
        patch.setattr(membership, "evaluate_subject",
                      counted("membership_evaluations", membership.evaluate_subject))
        patch.setattr(writer_lease.LeaseCoordinatorClient, "status",
                      counted("coordinator_status_calls", writer_lease.LeaseCoordinatorClient.status))
        patch.setattr(epistemic_graph, "_link_candidates_for_key",
                      counted("name_candidate_lookups", epistemic_graph._link_candidates_for_key))
        patch.setattr(egress, "content_permits", counted("content_floor_checks", egress.content_permits))
        with library_scope(), request_scope(EXTERNAL) if caller != "owner" else contextlib.nullcontext():
            started, cpu_started = time.perf_counter(), time.process_time()
            if operation == "recall_context":
                packet = recall_context_packet(root)
                size = len(packet["map"]["items"])
                # Task discovery is unavailable by design under a release policy, so the report names each lane's state.
                lanes = {lane: packet[lane]["state"] for lane in ("map", "turn_slice", "task_context")}
            else:
                # The pins that the tool dispatcher holds for a store read, and its ownership finish.
                with read.request_snapshot(root), collection_ownership.read_scope(root) as owned:
                    if operation == "participants":
                        with state_paths.resolution_scope():
                            answer = epistemic_graph.EpistemicGraphIndex(root).relation_participants(
                                [], anchor=anchor, keep=egress.edge_view(root, find.caller_admission(root)),
                                resolver=lambda: find.recall_resolver_snapshot(root),
                            )
                        size = len(answer.paths)
                    elif operation == "unit_find":
                        # The semantic lane, whose parents come from the page cut; keyword mode, since the drill runs without embeddings.
                        size = len(find.find(root, query="lantern", mode="keyword", scope="kb-only",
                                             result_level="unit", limit=15))
                    else:
                        size = len(GRAPH_CALLS["find relation_of"](root))
                    owned.finish()
            elapsed = (time.perf_counter() - started) * 1000
            cpu = (time.process_time() - cpu_started) * 1000
    return {"ms": elapsed, "cpu_ms": cpu, "result_count": size, **counters, **({"lanes": lanes} if lanes else {}),
            "distinct_classified": len(classified), "distinct_held_reads": len(held), "load": os.getloadavg() if hasattr(os, "getloadavg") else None,
            "cpu_pressure_avg10": cpu_pressure()}


def assert_answered(root, sample, caller, operation, state):
    """A cell times a real answer: every caller of the drill may read pages that match."""
    cell = f"{caller}/{operation}/{state}"
    if caller in CLASS_CALLERS:
        assert_class_cell(root, sample, cell)
    assert sample["result_count"] > 0, f"{cell}: an empty answer measures no read"


def assert_class_cell(root, sample, cell):
    """A class cell speaks for lineage only when the store proves it and the answer holds a released page."""
    # Imported here: the workflow runs this module on main's code too, where no class caller is declared.
    from evermatter.vault_store import sensitivity_lineage

    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        reason = sensitivity_lineage.unsettled(reader, None)
    assert reason is None, f"{cell}: {reason}"
    assert sample["result_count"] > 0, f"{cell}: an empty answer measures no lineage read"


def run_owed_work(root, writer):  # noqa: F811
    """Run what a service's store thread owes after a change: derivation, class lineage, then the stored scope sets.

    A page that waits for its scope set is absent for a restricted caller, so a read before this times an empty answer.
    """
    from evermatter.vault_store import scope_pass, sensitivity_lineage

    derivation.drain(root, writer)
    while sensitivity_lineage.settle(root, writer) == rederive.ADVANCED:
        pass
    retry = scope_pass.Retry()
    while scope_pass.pending(writer.connection, root, retry) == rederive.READY:
        scope_pass.settle(root, writer, retry)
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        assert reader.execute("SELECT COUNT(*) FROM scope_set_queue").fetchone() == (0,)


def end_registry_pass(writer):  # noqa: F811
    """End the pass that the registry cells began. No registry changed, so the pages it did not reach are current too."""
    with writer.handle.transaction() as tx:
        overlay = tx.execute("SELECT value FROM store_meta WHERE key = ?", (rederive.OVERLAY_REVISION,)).fetchone()[0]
        rederive._set(tx, rederive.REGISTRY_REVISION, overlay)
        tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.PASS,))


def declared_store_load_cells(contract):
    """Every caller, operation and state a store-load bar declares, as the report's `caller/operation/state` names.

    The bars and their reference are the one source of what the drill must judge.
    """
    scopes = contract.references["store-load-drill"]["cells"]
    return [
        f"{caller}/{operation}/{state}"
        for bar in contract.bars if bar.reference == "store-load-drill"
        for operation in bar.operations
        for caller in scopes[bar.id]["callers"]
        for state in scopes[bar.id]["states"]
    ]


def store_load_verdicts(report):
    """Judge each cell of a drill report against the latency contract's bar for its caller and state.

    The bar's reference lists the callers and states that it covers. A cell that no bar covers is
    reported as unbudgeted, so it never reads as a pass. A cold service cell also judges its warm-up.
    A caller's warm-up is one declared cell that each of its cold service cells measures, so the
    worst of them stands: a slow warm-up behind one operation is never averaged away by the others.
    """
    import statistics
    import time

    from evermatter import latency_watch
    from evermatter.request_latency_contract import load_contract

    contract = load_contract()
    scopes = contract.references["store-load-drill"]["cells"]
    now = time.time()

    def judge(tool, millis, caller, state):
        covering = [
            bar for bar in contract.bars
            if bar.reference == "store-load-drill" and bar.covers(tool, False)
            and caller in scopes[bar.id]["callers"] and state in scopes[bar.id]["states"]
        ]
        assert len(covering) <= 1, f"{caller}/{tool}/{state} has two bars: {[bar.id for bar in covering]}"
        spread = {"min_ms": min(millis), "max_ms": max(millis)}
        if not covering:
            return {"bar": None, "verdict": "unbudgeted", "samples": len(millis),
                    "p50_ms": statistics.median(millis), "ceiling_ms": None, **spread}
        [bar] = covering
        samples = [
            latency_watch.make_sample(
                at=now, tool=tool, client="drill", deep=False, total_ms=value, spans=None,
                bar_id=bar.id, source="declared-series", trusted_tool=True,
            )
            for value in millis
        ]
        [row] = latency_watch.summarize(samples, now=now, contract=contract)
        return {"bar": bar.id, "verdict": row["verdict"], "samples": row["samples"],
                "p50_ms": row["p50_ms"], "ceiling_ms": row["ceiling_ms"], **spread}

    def worse(row, other):
        return (row["verdict"] != "observed-within-bar", row["p50_ms"]) > (
            other["verdict"] != "observed-within-bar", other["p50_ms"])

    verdicts = {}
    for cell, found in report["samples"].items():
        caller, operation, state = cell.split("/")
        verdicts[cell] = judge(operation, [sample["ms"] for sample in found], caller, state)
        if state == "cold service":
            warm_up = judge("warm_all", [sample["warm_up_seconds"] * 1000 for sample in found], caller, state)
            name = f"{caller}/warm_all/{state}"
            if name not in verdicts or worse(warm_up, verdicts[name]):
                verdicts[name] = warm_up
    return verdicts


def assert_store_load_budgets(budgets):
    """Fail unless the run reached the load target, judged every declared cell and kept each within its bar.

    ``budgets`` is the report's `budgets`: its `target_reached` and the verdicts of its `cells`. A run that
    measured only part of what the contract declares, or below the size it declares, must not pass for it.
    """
    from evermatter.request_latency_contract import load_contract

    verdicts = budgets["cells"]
    judged = {name: row for name, row in verdicts.items() if row["bar"]}
    unjudged = [name for name in declared_store_load_cells(load_contract()) if name not in judged]
    assert not unjudged, f"cells that a bar declares were not judged: {unjudged}"
    over = {name: row for name, row in judged.items() if row["verdict"] != "observed-within-bar"}
    assert not over, f"cells outside their budget: {over}"
    assert budgets["target_reached"], "the vault is below the load target, so these verdicts do not speak for it"


# A cell fails only when its p50 is both more than 10% and more than 25 ms slower than main's and its samples do not
# overlap main's (its fastest is slower than main's slowest). The ratio and the floor are assumed; the overlap test
# uses the two runs' own spread, so a cell whose samples vary as much as the difference is not called a regression.
REGRESSION_RATIO = 1.10
REGRESSION_FLOOR_MS = 25

def judge_against_base(budgets, base_budgets):
    """Judge every cell of this run against main's run of the same drill on the same runner, bar or no bar.

    The workflow runs this branch's drill module on main's code, so both runs time each cell the same way.
    ``budgets`` and ``base_budgets`` are the `budgets` of this run's report and of the base run's. Each cell keeps
    its row and gains an `acceptance`:
    - "regression": slower than main beyond both tolerances, inside its bar, over it or with no bar, and with even its
      fastest sample slower than main's median, so one fast or slow sample of three does not decide the cell;
    - "unmeasured": has a bar but its verdict is neither within nor measured over it — insufficient, partial,
      unavailable or pending — so nothing was judged;
    - "debt": measured over its bar on both this run and main, and no worse than main;
    - "over-bar": measured over its bar while main has no cell or was not measured over it, so judged on its bar alone;
    - "within-bar": inside its bar and no regression;
    - "unbudgeted": no bar and no regression; `base_p50_ms` is None when main has nothing to compare it with.
    """
    judged = {}
    for name, row in budgets["cells"].items():
        base = base_budgets["cells"].get(name)
        slower_by = row["p50_ms"] - base["p50_ms"] if base else 0
        regressed = (
            bool(base) and row["p50_ms"] > base["p50_ms"] * REGRESSION_RATIO and slower_by > REGRESSION_FLOOR_MS
            and row.get("min_ms", row["p50_ms"]) > base["p50_ms"]
        )
        if row["bar"] and row["verdict"] not in ("observed-within-bar", "failed"):
            acceptance = "unmeasured"
        elif regressed:
            acceptance = "regression"
        elif not row["bar"]:
            acceptance = "unbudgeted"
        elif row["verdict"] == "observed-within-bar":
            acceptance = "within-bar"
        else:
            acceptance = "debt" if base and base["verdict"] == "failed" else "over-bar"
        judged[name] = {**row, "acceptance": acceptance, "base_p50_ms": base["p50_ms"] if base else None}
    return judged


def assert_no_regression(budgets, base_budgets):
    """Fail on a regression against main, a declared cell that was not judged, or a run below the load target.

    A cell measured over its bar on both sides that is no worse than main is latency debt: it is printed so the log
    records it, and it passes.
    """
    from evermatter.request_latency_contract import load_contract

    judged = judge_against_base(budgets, base_budgets)
    unjudged = [name for name in declared_store_load_cells(load_contract()) if not judged.get(name, {}).get("bar")]
    assert not unjudged, f"cells that a bar declares were not judged: {unjudged}"
    unmeasured = {name: row["verdict"] for name, row in judged.items() if row["acceptance"] == "unmeasured"}
    assert not unmeasured, f"cells that could not be judged against their bar: {unmeasured}"
    for name, row in judged.items():
        if row["acceptance"] == "debt":
            print(f"latency debt: {name} p50 {row['p50_ms']:.0f} ms, base {row['base_p50_ms']:.0f} ms, ceiling {row['ceiling_ms']} ms")
        elif row["base_p50_ms"] is None:
            print(f"no main baseline: {name} p50 {row['p50_ms']:.0f} ms, {row['acceptance']}")
    regressed = {name: row for name, row in judged.items() if row["acceptance"] == "regression"}
    assert not regressed, f"cells slower than main: {regressed}"
    over = {name: row for name, row in judged.items() if row["acceptance"] == "over-bar"}
    assert not over, f"cells outside their budget that main was not also measured outside: {over}"
    assert budgets["target_reached"], "the vault is below the load target, so these verdicts do not speak for it"


def drill_series(milliseconds, count=3, warm_up_seconds=1.0):
    """The samples of one drill cell: each read's milliseconds and the warm-up that preceded it."""
    return [{"ms": milliseconds, "warm_up_seconds": warm_up_seconds} for _ in range(count)]


def test_the_store_load_budgets_fail_a_slow_cell_and_never_pass_a_cell_without_a_bar():
    """A drill that reports medians but judges none of them passes every run, so each verdict is pinned."""
    from evermatter.request_latency_contract import load_contract

    contract = load_contract()
    owner_first = contract.bar("store-load-owner-first-read").threshold_ms
    caller_later = contract.bar("store-load-caller-later-read").threshold_ms
    caller_first = contract.bar("store-load-caller-first-read").threshold_ms
    warm_up = contract.bar("store-load-warm-up").threshold_ms / 1000

    verdicts = store_load_verdicts({"samples": {
        "owner/find/cold service": drill_series(owner_first),
        "owner/participants/cold service": drill_series(owner_first + 1),
        "owner/find/warm": drill_series(owner_first * 100),
        "owner/recall_context/cold service": drill_series(owner_first * 100),
        "few withheld/participants/warm": drill_series(caller_later + 1),
        "few withheld/find/first after commit": drill_series(caller_later),
        "homonym/participants/first after policy change": drill_series(caller_first),
        "most withheld/find/warm": drill_series(caller_later, count=2),
        # Two operations start a service that warms up slowly in the first and quickly in the second.
        "few withheld/participants/cold service": drill_series(caller_first, warm_up_seconds=warm_up * 4),
        "few withheld/find/cold service": drill_series(caller_first, warm_up_seconds=warm_up / 30),
    }})

    assert {name: row["verdict"] for name, row in verdicts.items() if row["bar"]} == {
        "owner/find/cold service": "observed-within-bar",
        "owner/participants/cold service": "failed",
        "few withheld/participants/warm": "failed",
        "few withheld/find/first after commit": "observed-within-bar",
        "homonym/participants/first after policy change": "observed-within-bar",
        "most withheld/find/warm": "insufficient",
        "owner/warm_all/cold service": "observed-within-bar",
        "few withheld/participants/cold service": "observed-within-bar",
        "few withheld/find/cold service": "observed-within-bar",
        "few withheld/warm_all/cold service": "failed",
    }
    # The decision sets no budget for an owner's later request, so it is reported and never judged.
    assert verdicts["owner/find/warm"] == {
        "bar": None, "verdict": "unbudgeted", "samples": 3, "p50_ms": owner_first * 100, "ceiling_ms": None,
        "min_ms": owner_first * 100, "max_ms": owner_first * 100,
    }
    # recall_context is judged by its own activation bars, not by the store-load read bars, so here it is only reported.
    assert verdicts["owner/recall_context/cold service"]["verdict"] == "unbudgeted"


def test_a_run_that_judged_less_than_the_contract_declares_fails_when_it_asserts():
    """Defect: an asserting run that measured only some declared cells passed for all of them."""
    from evermatter.request_latency_contract import load_contract

    contract = load_contract()
    owner_first = contract.bar("store-load-owner-first-read").threshold_ms

    partial = store_load_verdicts({"samples": {"owner/find/cold service": drill_series(owner_first)}})
    assert partial["owner/find/cold service"]["verdict"] == "observed-within-bar"
    with pytest.raises(AssertionError, match="were not judged"):
        assert_store_load_budgets({"target_reached": True, "cells": partial})

    # The control: every declared cell, each within its bar, passes. The warm-up cells come from the cold service cells.
    every = {
        cell: drill_series(1.0) for cell in declared_store_load_cells(contract) if "/warm_all/" not in cell
    }
    every_verdict = store_load_verdicts({"samples": every})
    assert_store_load_budgets({"target_reached": True, "cells": every_verdict})
    with pytest.raises(AssertionError, match="below the load target"):
        assert_store_load_budgets({"target_reached": False, "cells": every_verdict})


def drill_budgets(cells, target_reached=True):
    """A report's `budgets` for the given cells, each a drill series, judged against the contract's bars."""
    return {"target_reached": target_reached, "cells": store_load_verdicts({"samples": cells})}


def declared_within_bar():
    """Every declared cell at one millisecond. The warm-up cells come from the cold service cells."""
    from evermatter.request_latency_contract import load_contract

    return {cell: drill_series(1.0) for cell in declared_store_load_cells(load_contract()) if "/warm_all/" not in cell}


def test_a_cell_over_its_bar_that_main_also_misses_at_the_same_p50_passes_as_debt(capsys):
    from evermatter.request_latency_contract import load_contract

    owner_first = load_contract().bar("store-load-owner-first-read").threshold_ms
    slow = {"owner/find/cold service": drill_series(owner_first * 2)}
    budgets = drill_budgets(declared_within_bar() | slow)
    base = drill_budgets(declared_within_bar() | slow)

    assert judge_against_base(budgets, base)["owner/find/cold service"]["acceptance"] == "debt"
    assert_no_regression(budgets, base)
    assert "latency debt: owner/find/cold service" in capsys.readouterr().out


def test_a_cell_within_its_bar_that_is_slower_than_main_beyond_both_tolerances_is_a_regression():
    from evermatter.request_latency_contract import load_contract

    owner_first = load_contract().bar("store-load-owner-first-read").threshold_ms
    budgets = drill_budgets(declared_within_bar() | {"owner/find/cold service": drill_series(owner_first * 0.9)})
    base = drill_budgets(declared_within_bar() | {"owner/find/cold service": drill_series(owner_first * 0.5)})

    row = judge_against_base(budgets, base)["owner/find/cold service"]
    assert (row["verdict"], row["acceptance"]) == ("observed-within-bar", "regression")
    with pytest.raises(AssertionError, match="slower than main"):
        assert_no_regression(budgets, base)


def test_a_cell_over_its_bar_and_slower_than_main_is_a_regression():
    from evermatter.request_latency_contract import load_contract

    owner_first = load_contract().bar("store-load-owner-first-read").threshold_ms
    budgets = drill_budgets(declared_within_bar() | {"owner/find/cold service": drill_series(owner_first * 3)})
    base = drill_budgets(declared_within_bar() | {"owner/find/cold service": drill_series(owner_first * 2)})

    assert judge_against_base(budgets, base)["owner/find/cold service"]["acceptance"] == "regression"
    with pytest.raises(AssertionError, match="slower than main"):
        assert_no_regression(budgets, base)


def test_noise_inside_the_tolerance_passes():
    # Slower by more than 10% but by less than the floor: a cell of a few milliseconds.
    # Slower by more than the floor but by less than 10%: a cell of a second, inside its 2 s bar.
    cases = (("owner/find/cold service", 1.0, 2.0), ("few withheld/find/cold service", 1000.0, 1050.0))
    for cell, base_ms, now_ms in cases:
        budgets = drill_budgets(declared_within_bar() | {cell: drill_series(now_ms)})
        base = drill_budgets(declared_within_bar() | {cell: drill_series(base_ms)})
        assert judge_against_base(budgets, base)[cell]["acceptance"] == "within-bar", cell
        assert_no_regression(budgets, base)


def test_a_slower_median_with_a_sample_at_main_median_is_not_a_regression():
    """One of three samples as fast as main's median: the medians differ by more than the ratio inside the cell's
    own spread."""
    cell = "owner/recall_context/warm"
    base = drill_budgets(declared_within_bar() | {cell: [{"ms": ms, "warm_up_seconds": 1.0} for ms in (4400, 4450, 4500)]})
    budgets = drill_budgets(
        declared_within_bar() | {cell: [{"ms": ms, "warm_up_seconds": 1.0} for ms in (4420, 4950, 5000)]}
    )

    assert judge_against_base(budgets, base)[cell]["acceptance"] == "unbudgeted"
    assert_no_regression(budgets, base)


def test_a_slow_first_sample_of_main_does_not_excuse_a_slower_cell():
    """Defect: the judge compared this run's fastest sample with main's slowest, so main's cold first sample let a
    cell half as slow again pass."""
    cell = "owner/recall_context/first after commit"
    base = drill_budgets(
        declared_within_bar() | {cell: [{"ms": ms, "warm_up_seconds": 1.0} for ms in (9000, 4400, 4450)]}
    )
    budgets = drill_budgets(
        declared_within_bar() | {cell: [{"ms": ms, "warm_up_seconds": 1.0} for ms in (9500, 6600, 6700)]}
    )

    assert judge_against_base(budgets, base)[cell]["acceptance"] == "regression"
    with pytest.raises(AssertionError, match="slower than main"):
        assert_no_regression(budgets, base)


def test_a_cell_that_main_lacks_fails_when_it_is_over_its_bar():
    from evermatter.request_latency_contract import load_contract

    owner_first = load_contract().bar("store-load-owner-first-read").threshold_ms
    budgets = drill_budgets(declared_within_bar() | {"owner/find/cold service": drill_series(owner_first * 2)})
    base = {"target_reached": True, "cells": {}}

    assert judge_against_base(budgets, base)["owner/find/cold service"]["acceptance"] == "over-bar"
    with pytest.raises(AssertionError, match="main was not also measured outside"):
        assert_no_regression(budgets, base)


def test_a_branch_cell_with_too_few_samples_fails_the_comparison():
    """Defect: a cell below its bar's min_samples became debt against any base, so a run that measured
    nothing passed."""
    budgets = drill_budgets(declared_within_bar() | {"owner/find/cold service": drill_series(1.0, count=2)})
    base = drill_budgets(declared_within_bar())

    row = judge_against_base(budgets, base)["owner/find/cold service"]
    assert (row["verdict"], row["acceptance"]) == ("insufficient", "unmeasured")
    with pytest.raises(AssertionError, match="'owner/find/cold service': 'insufficient'"):
        assert_no_regression(budgets, base)


def test_a_cell_over_its_bar_is_debt_only_when_main_was_measured_over_it_too():
    """Defect: a cell over its bar became debt whenever main had any cell, even one that measured nothing."""
    from evermatter.request_latency_contract import load_contract

    owner_first = load_contract().bar("store-load-owner-first-read").threshold_ms
    slow = {"owner/find/cold service": drill_series(owner_first * 2)}
    budgets = drill_budgets(declared_within_bar() | slow)

    base = drill_budgets(declared_within_bar() | slow)
    assert judge_against_base(budgets, base)["owner/find/cold service"]["acceptance"] == "debt"
    assert_no_regression(budgets, base)

    thin_base = drill_budgets(
        declared_within_bar() | {"owner/find/cold service": drill_series(owner_first * 2, count=2)}
    )
    assert judge_against_base(budgets, thin_base)["owner/find/cold service"]["acceptance"] == "over-bar"
    with pytest.raises(AssertionError, match="main was not also measured outside"):
        assert_no_regression(budgets, thin_base)


def test_a_cell_with_no_bar_that_is_slower_than_main_is_a_regression():
    """Defect: the judge skipped every cell without a bar, so a slower activation or unit lane passed."""
    cell = "few withheld/recall_context/warm"
    budgets = drill_budgets(declared_within_bar() | {cell: drill_series(6000.0)})
    base = drill_budgets(declared_within_bar() | {cell: drill_series(4000.0)})

    row = judge_against_base(budgets, base)[cell]
    assert (row["bar"], row["acceptance"]) == (None, "regression")
    with pytest.raises(AssertionError, match="slower than main"):
        assert_no_regression(budgets, base)


@pytest.mark.skipif(not os.environ.get("EVERMATTER_DRILL_REPORT"), reason="Judges a finished drill report")
def test_store_load_drill_acceptance():
    """The workflow's judge: a branch passes when it is no worse than main's merge base, or on its bars for a main dispatch."""
    budgets = json.loads(Path(os.environ["EVERMATTER_DRILL_REPORT"]).read_text())["budgets"]
    if base_report := os.environ.get("EVERMATTER_DRILL_BASE_REPORT"):
        assert_no_regression(budgets, json.loads(Path(base_report).read_text())["budgets"])
    else:
        assert_store_load_budgets(budgets)


def fitted_slope(samples):
    """Least-squares milliseconds per link and the fixed intercept, over (links, milliseconds) pairs."""
    count = len(samples)
    mean_links = sum(links for links, _ in samples) / count
    mean_ms = sum(ms for _, ms in samples) / count
    spread = sum((links - mean_links) ** 2 for links, _ in samples)
    slope = sum((links - mean_links) * (ms - mean_ms) for links, ms in samples) / spread
    return {"us_per_link": slope * 1000, "intercept_ms": mean_ms - slope * mean_links}


@pytest.mark.parametrize("binding", ["none", "production writer"])
def test_a_fence_moved_during_a_restricted_store_read_refuses_the_read(
    stored, writer, binding  # noqa: F811
):
    """Defect: the terminal ownership proof reuses the coordinator status that the read took at its
    start, so a read releases its payload after the coordinator moved the collection store fence.

    A served graph read binds no writer; a store-routed read binds the production writer, whose
    proof reads through that writer's connection instead of a reader snapshot.
    """
    from dataclasses import replace

    from test_managed_collections_migration import OPERATOR_SECRET

    from evermatter import writer_lease
    from evermatter.collection_store import ownership as collection_ownership

    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    commit_linked(writer, 20)
    restrict_external(stored, 'tags: ["cohort-0"]')
    command = next(command for command in commands.COMMANDS if command.name == "find")
    leaf, payloads = command.leaf, []

    def leaf_then_fence_moves(*args, **kwargs):
        payloads.append(leaf(*args, **kwargs))
        assert collection_ownership._READ.get().initial is not None, "the read proved its ownership"
        client = collection_ownership._manager(stored).client
        operator = writer_lease.LeaseCoordinatorClient(replace(client.config, token=OPERATOR_SECRET))
        fence = client.collection_store_fence()
        operator.transition_collection_store_fence(
            expected_generation=fence.generation, store_id="99999999-9999-4999-8999-999999999999",
        )
        return payloads[-1]

    token = preview._BOUND.set((stored.resolve(), writer, True)) if binding != "none" else None
    try:
        with request_scope(EXTERNAL), pytest.raises(OpError) as refused:
            writer_lease.invoke_command(
                replace(command, leaf=leaf_then_fence_moves), stored,
                query="lantern", relation_of=CLAIM, limit=15,
            )
    finally:
        if token is not None:
            preview._BOUND.reset(token)
    assert payloads and payloads[0], "the leaf answered before the fence moved"
    assert refused.value.code == "COLLECTION_STORE_UNAVAILABLE"


def resolver_maps(resolver):
    return {
        "full_paths": resolver.full_paths, "kb_stripped": resolver.kb_stripped,
        "stems": resolver.stems, "titles": resolver.titles,
        "candidates_by_key": resolver.candidates_by_key,
    }


def test_a_store_commit_advances_the_resident_resolver_to_what_a_rebuild_holds(stored, writer):  # noqa: F811
    """Defect: the commit's patch of the resident resolver, or of its homonym groups, drifts from a
    rebuild at the commit's revision, so a link resolves to another page, or a withheld page's name
    stops changing what a restricted caller's links resolve to."""
    beacon, twin = "Knowledge Base/Notes/Beacon.md", "Knowledge Base/Entities/Beacon.md"
    (stored / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Notes/Vault Hidden/\n")
    for rel in (CLAIM, EVIDENCE, RIVAL, TIDE, TIDE_TWIN):
        write.commit(writer, put(rel, PAGES[rel].encode()))
    commit_linked(writer, 20)
    restrict_external(stored, 'tags: ["cohort-0"]')

    def participants(resolver):
        with library_scope(), request_scope(EXTERNAL), read.request_snapshot(stored):
            return epistemic_graph.EpistemicGraphIndex(stored).relation_participants(
                [], anchor=CLAIM, keep=egress.edge_view(stored, find.caller_admission(stored)),
                resolver=resolver,
            )

    def change(**edits):
        return write.StoreChange(write.Origin.GOVERNED, "test", **edits)

    # A restricted read leaves the resident resolver and its homonym groups.
    participants(lambda: find.recall_resolver_snapshot(stored))
    steps = {
        "create": put(beacon, b"---\ntitle: Beacon\n---\n# Beacon\n\nIt lights [[Lantern Claim]].\n"),
        "title shared with another page": put(beacon, b"---\ntitle: Rival Theory\n---\n# Beacon\n"),
        "stem shared with another page": put(twin, b"---\ntitle: Beacon twin\n---\n# Beacon\n"),
        "stem no longer shared": change(deletes=(write.PageDelete(twin),)),
        # A title with "/" is a link name too: this one reads as the path of another page.
        "title reads as another page's path": put(
            beacon, b"---\ntitle: Knowledge Base/Notes/Tide\n---\n# Beacon\n"
        ),
        "title no longer reads as that path": put(beacon, b"---\ntitle: Beacon\n---\n# Beacon\n"),
        "move": change(moves=(write.PageMove(beacon, f"{INSIGHTS}/Beacon Moved.md"),)),
        "Unicode name": put(
            "Knowledge Base/Notes/Café Fähre.md",
            "---\ntitle: Café Fähre\n---\n# Ferry\n\nSee [[Café Fähre]].\n".encode(),
        ),
        "page becomes withheld": put(
            TIDE, PAGES[TIDE].replace("type: note\n", "type: note\ntags: [cohort-0]\n").encode()
        ),
        "move into an excluded folder": change(
            moves=(write.PageMove(RIVAL, "Knowledge Base/Notes/Vault Hidden/Rival.md"),)
        ),
        "delete": change(deletes=(write.PageDelete(EVIDENCE),)),
    }

    def holds_what_a_rebuild_holds(step):
        resident, checkpoint, token = find.borrow_recall_resolver(stored)
        assert checkpoint == read.recall_checkpoint(stored, "vault"), step
        entries = lexstore.get_store(stored).recall_resolver_entries("vault", checkpoint)
        rebuilt = vaults.WikilinkResolver.from_entries(stored, entries)
        assert resolver_maps(resident) == resolver_maps(rebuilt), step
        kept = epistemic_graph._HOMONYM_PATHS[stored]
        assert kept.publication is token, step
        assert kept.paths == epistemic_graph._homonym_paths(stored, rebuilt, lambda: None), step
        assert participants(lambda: find.recall_resolver_snapshot(stored)) == participants(
            rebuilt.fork
        ), step

    for step, commit in steps.items():
        write.commit(writer, commit)
        holds_what_a_rebuild_holds(step)
    # A folder trash moves several pages and a binary out of the vault scope in one commit. A
    # governed page in the folder makes it a governed deletion, and its `Tide` is a third `Tide`.
    harbour = "Knowledge Base/Notes/Harbour"
    (stored / harbour).mkdir(parents=True)
    (stored / harbour / "chart.bin").write_bytes(b"chart")
    write.commit(writer, change(
        puts=(
            write.PagePut(f"{harbour}/Tide.md", b"---\ntitle: Harbour Tide\n---\n# Tide\n\n[[Lantern Claim]]\n"),
            write.PagePut(f"{harbour}/Ledger.md", b"---\ntitle: Harbour Tide\ntags: [cohort-0]\n---\n# Ledger\n"),
        ),
        binaries=(write.BinaryRecord(f"{harbour}/chart.bin", hashlib.sha256(b"chart").hexdigest(), 5),),
    ))

    @contextlib.contextmanager
    def bound_writer():
        # The lifecycle writers commit through the writer that the service binds for a request.
        token = preview._BOUND.set((stored.resolve(), writer, False))
        try:
            yield
        finally:
            preview._BOUND.reset(token)

    with bound_writer():
        trashed = delete_directory.delete_directory(
            stored, path=harbour, confirm=True, recursive=True, force_orphan=True
        )
    assert lifecycle.is_tombstoned(stored, f"{harbour}/Ledger.md")
    assert not (stored / harbour / "chart.bin").exists()
    holds_what_a_rebuild_holds("governed folder trash")
    # Its recovery brings the pages back in one commit, two of them one title's homonyms.
    with bound_writer():
        recover_from_trash.recover_from_trash(stored, trash_path=trashed.trash_path)
    assert not lifecycle.is_tombstoned(stored, f"{harbour}/Ledger.md")
    with read.snapshot(stored) as view:
        assert view.page_meta(f"{harbour}/Ledger.md") is not None
    holds_what_a_rebuild_holds("governed folder recovery")
    with library_scope(), request_scope(EXTERNAL):
        patched = GRAPH_CALLS["find relation_of"](stored), GRAPH_CALLS["graph_context depth 2"](stored)
        find.evict_resolver_caches(stored)
        epistemic_graph._HOMONYM_PATHS.clear()
        assert patched == (
            GRAPH_CALLS["find relation_of"](stored), GRAPH_CALLS["graph_context depth 2"](stored)
        )


def test_a_commit_and_the_next_restricted_read_look_up_only_the_names_it_touched(
    stored, writer, monkeypatch  # noqa: F811
):
    """Defect: a commit drops the resident resolver's homonym groups, so the first restricted read
    after it looks up every link name in the vault again, or the commit does it instead.

    A restricted read looks up the names that link to its withheld pages, which a warm read shows, and
    after a commit at most the one link name that names the changed page. The commit's own lookups
    must not grow with the vault.
    """
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    restrict_external(stored, 'tags: ["cohort-0"]')
    during_commits = []
    for size in (20, 60):
        commit_linked(writer, size)
        admission_sample(stored, "few withheld", "find")
        warm = admission_sample(stored, "few withheld", "find")
        during_commit = []

        def counted(*args, found=during_commit, real=epistemic_graph._link_candidates_for_key):
            found.append(1)
            return real(*args)

        with monkeypatch.context() as patch:
            patch.setattr(epistemic_graph, "_link_candidates_for_key", counted)
            write.commit(writer, put(EVIDENCE, PAGES[EVIDENCE].encode() + f"\n{size}\n".encode()))
        after = admission_sample(stored, "few withheld", "find")
        assert after["result_count"] == warm["result_count"] > 0
        assert after["name_candidate_lookups"] - warm["name_candidate_lookups"] <= 1, (size, warm, after)
        during_commits.append(len(during_commit))
    assert during_commits[0] == during_commits[1], during_commits


def a_restricted_hub(stored, writer, pages=20):  # noqa: F811
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    commit_linked(writer, pages)
    restrict_external(stored, 'tags: ["cohort-0"]')


def a_new_process_state():
    """The memos a process fills as it serves, empty, as they are after a start."""
    page_admission.forget_scopes()
    ownership._classified.cache_clear()
    epistemic_graph.forget_homonyms()


def test_a_second_read_in_the_process_classifies_no_path(stored, writer):  # noqa: F811
    """Defect: every request classifies the owner of each page it touches again, so the cost of a hub
    request grows with the hub however warm the process is.

    Ownership is a function of the path and of settings that no request changes.
    """
    a_restricted_hub(stored, writer)
    a_new_process_state()
    first = admission_sample(stored, "few withheld", "find")
    second = admission_sample(stored, "few withheld", "find")
    assert first["ownership_classifications"] > 0, "the first read classifies, or this test proves nothing"
    assert second["ownership_classifications"] == 0, (first, second)
    assert second["result_count"] == first["result_count"] > 0


def hub_hits(root):
    """The pages that a restricted caller's search filtered to the hub returns, in order."""
    with library_scope(), request_scope(EXTERNAL):
        return [getattr(hit, "path", None) or hit.parent_path for hit in GRAPH_CALLS["find relation_of"](root)]


def test_a_warmed_service_decodes_no_subject_in_its_first_restricted_read(stored, writer):  # noqa: F811
    """Defect: the first restricted read after a start decodes and evaluates every page's selector facts,
    which the service could have done while it was idle.

    The control read has no warm-up; it must decode, or a zero below proves nothing.
    """
    a_restricted_hub(stored, writer)
    a_new_process_state()
    control = admission_sample(stored, "few withheld", "find")
    assert control["subject_decodes"] > 0, control
    a_new_process_state()
    warmup.warm_store_reads(stored)
    served = admission_sample(stored, "few withheld", "find")
    assert served["subject_decodes"] == 0 and served["membership_evaluations"] == 0, served
    assert served["result_count"] == control["result_count"] > 0


def test_a_warmed_service_groups_no_name_in_its_first_restricted_read(stored, writer):  # noqa: F811
    """Defect: the first restricted read after a start groups every name of the recall resolver to find the
    names that two pages share, which the service could have done while it was idle.

    The control read has no warm-up; it must group, or a zero below proves nothing.
    """
    a_restricted_hub(stored, writer)
    a_new_process_state()
    control = admission_sample(stored, "few withheld", "participants")
    assert control["name_candidate_lookups"] > 0, control
    a_new_process_state()
    warmup.warm_store_reads(stored)
    served = admission_sample(stored, "few withheld", "participants")
    assert served["name_candidate_lookups"] == 0, served
    assert served["result_count"] == control["result_count"] > 0


def test_a_request_during_the_store_read_warm_up_gets_the_answer_it_gets_after_it(stored, writer, monkeypatch):  # noqa: F811
    """Defect: the warm-up holds something that a request needs, or lets one read half-filled memos
    differently, so a request that arrives during a start is refused, waits for the warm-up or answers otherwise.

    The warm-up parks after its first batch, with later batches still to fill.
    """
    monkeypatch.setattr(read, "KEYS_PER_QUERY", 7)
    a_restricted_hub(stored, writer)
    expected = hub_hits(stored)
    assert expected
    a_new_process_state()
    parked, resume, failures = threading.Event(), threading.Event(), []
    scopes_many = page_admission.scopes_many

    def parks_the_warm_up(*args, **kwargs):
        found = scopes_many(*args, **kwargs)
        if threading.current_thread().name == "store-read-warm-up":
            parked.set()
            assert resume.wait(60), "the request did not finish while the warm-up was parked"
        return found

    def warm_up():
        try:
            warmup.warm_store_reads(stored)
        except BaseException as error:  # noqa: BLE001 - reported to the test thread
            failures.append(error)

    monkeypatch.setattr(page_admission, "scopes_many", parks_the_warm_up)
    warming = threading.Thread(target=warm_up, name="store-read-warm-up")
    warming.start()
    try:
        assert parked.wait(60), "the warm-up reached its first batch"
        assert hub_hits(stored) == expected
    finally:
        resume.set()
        warming.join(60)
    assert not warming.is_alive() and not failures, failures
    assert hub_hits(stored) == expected


def test_the_store_read_warm_up_stops_between_batches_when_it_is_stopped(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a warm-up that ignores the stop it was given keeps reading the store while the service
    shuts down or hands over to its successor.
    """
    monkeypatch.setattr(read, "KEYS_PER_QUERY", 7)
    a_restricted_hub(stored, writer)
    stop, batches = threading.Event(), []
    scopes_many = page_admission.scopes_many

    def stops_after_a_batch(*args, **kwargs):
        batches.append(args[1])
        stop.set()
        return scopes_many(*args, **kwargs)

    monkeypatch.setattr(page_admission, "scopes_many", stops_after_a_batch)
    with pytest.raises(foreground_priority.BulkCancelled), foreground_priority.cancellable(stop):
        warmup.warm_store_reads(stored)
    assert len(batches) == 1, "it read one batch and no more"


def test_a_policy_that_changes_during_the_store_read_warm_up_owns_the_memo_after_it(stored, writer, monkeypatch):  # noqa: F811
    """Defect: the warm-up fills every batch under the policy it loaded at its start, so after a policy
    change its later batches replace the scope sets that requests filled under the live policy.
    """
    monkeypatch.setattr(read, "KEYS_PER_QUERY", 7)
    a_restricted_hub(stored, writer)
    a_new_process_state()
    scope = stored / "Knowledge Base/_Governance/scopes/secret.yaml"
    batches = []
    scopes_many = page_admission.scopes_many

    def changes_the_policy_after_a_batch(*args, **kwargs):
        found = scopes_many(*args, **kwargs)
        if not batches:
            scope.write_text(scope.read_text().replace("cohort-0", "cohort-1"))
        batches.append(args[1])
        return found

    monkeypatch.setattr(page_admission, "scopes_many", changes_the_policy_after_a_batch)
    warmup.warm_store_reads(stored)
    assert len(batches) > 1, "later batches ran after the change, or this test proves nothing"
    live = policy_module.load(stored).fingerprint
    assert live in page_admission._SCOPE_MEMOS[str(stored)].header, "the memo that the pass leaves is the live policy's"


def test_the_store_read_warm_up_waits_for_foreground_work_before_each_name_it_groups(stored, writer, monkeypatch):  # noqa: F811
    """Defect: the name grouping runs in one stretch, so a request that arrives during a start waits
    behind a pass that grows with the vault (0.3 s of CPU at 50,000 pages).
    """
    a_restricted_hub(stored, writer)
    a_new_process_state()
    events = []
    yield_to_foreground = foreground_priority.yield_to_foreground
    look_up = epistemic_graph._link_candidates_for_key

    def yields(*args, **kwargs):
        events.append("yield")
        return yield_to_foreground(*args, **kwargs)

    def looks_up(*args, **kwargs):
        events.append("name")
        return look_up(*args, **kwargs)

    monkeypatch.setattr(foreground_priority, "yield_to_foreground", yields)
    monkeypatch.setattr(epistemic_graph, "_link_candidates_for_key", looks_up)
    warmup.warm_store_reads(stored)
    assert events.count("name") > 1, "the pass groups several names, or this test proves nothing"
    assert all(before == "yield" for before, name in zip(events, events[1:], strict=False) if name == "name"), events


@pytest.mark.parametrize("caller", ["owner", "few withheld"])
def test_store_hub_ranking_reads_yaml_only_for_selected_pages(stored, writer, caller, monkeypatch):  # noqa: F811
    """A linked page's unique identifier must not force YAML decoding for every ranked candidate."""
    # Keep secondary link degrees constant as the main hub grows; the final next-page target is absent.
    monkeypatch.setattr(sys.modules[__name__], "GENERATED", 241)
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    commit_linked(writer, 120)
    restrict_external(stored, 'tags: ["cohort-0"]')
    sample = admission_sample(stored, caller, "find")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "grow hub", puts=tuple(
            write.PagePut(*linked_page(index)) for index in range(120, 240)
        ),
    ))
    larger = admission_sample(stored, caller, "find")
    assert sample["result_count"] == 15
    assert larger["result_count"] == sample["result_count"]
    # Emitted pages retain full release proofs; doubling unselected candidates must add no decodes.
    assert larger["yaml_decodes"] <= sample["yaml_decodes"], (sample, larger)


@pytest.mark.timeout(500)
def test_a_store_hub_find_gives_every_caller_the_hits_that_ranking_its_whole_pool_gives(
    stored, writer, monkeypatch,  # noqa: F811
):
    """Store-mode find ranks a hub's pool only as deep as its answer needs. Here the pool is deeper
    than that window, and the multipliers lift insights from below the window's raw order above
    the superseded notes that fill it. Every caller must get the hits of a pass over the whole
    pool, and never a withheld page, including a withheld insight that would lead the answer."""
    from evermatter import find_candidates
    from evermatter.ranking_config import DEFAULT_RANKING

    limit = 5
    hub = "Knowledge Base/Notes/Hub"
    pages, withheld_tags = {}, {}

    def page(rel, kind, tag, day, body):
        pages[rel] = (
            f"---\ntitle: {PurePosixPath(rel).stem}\ntype: {kind}\nupdated: {day}\n"
            + ("status: superseded\n" if kind == "note" and "Superseded" in rel else "")
            + f"tags: [{tag}]\n---\n# {PurePosixPath(rel).stem}\n\n{body}\n"
        ).encode()
        withheld_tags[rel] = tag

    # Newest first in the keyword lane, and a second mention ranks the superseded notes first in
    # BM25: they fill the raw order past the window, in cohorts that no caller withholds.
    window = max(limit * DEFAULT_RANKING.candidate_multiplier, DEFAULT_RANKING.candidate_floor)
    superseded = window + 10
    for n in range(superseded):
        page(f"{hub}/Superseded-{n:03d}.md", "note", f"cohort-{6 + n % 4}", f"2026-06-{28 - n % 28:02d}",
             "The lantern, the lantern again, as [[Lantern Claim]] says.")
    insights = []
    for n in range(24):
        rel = f"{hub}/Insight-{n:03d}.md"
        insights.append(rel)
        # The first four sit in the cohort that every restricted caller withholds.
        page(rel, "insight", "cohort-0" if n < 4 else f"cohort-{6 + n % 4}", f"2026-04-{28 - n:02d}",
             "The lantern, as [[Lantern Claim]] says.")
    for n in range(80):
        page(f"{hub}/Note-{n:03d}.md", "note", f"cohort-{n % 6}", f"2026-02-{28 - n % 28:02d}",
             "The keeper wrote a long entry about the weather, the tide, the boats and the lantern, "
             "as [[Lantern Claim]] says.")
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "hub", puts=tuple(
        write.PagePut(rel, body) for rel, body in pages.items()
    )))
    restrict_external(stored, 'tags: ["cohort-0"]')
    scope = stored / "Knowledge Base/_Governance/scopes/secret.yaml"
    collect, oracle_runs = find_candidates.collect_candidates, []

    def ranking_the_whole_pool(*args, **kwargs):
        oracle_runs.append(1)
        return collect(*args, **{**kwargs, "bounded_ranking": False})

    def answer(caller, whole_pool):
        find.reset_result_cache()
        with pytest.MonkeyPatch.context() as patch:
            if whole_pool:
                patch.setattr(find_candidates, "collect_candidates", ranking_the_whole_pool)
            with library_scope(), request_scope(EXTERNAL) if caller != "owner" else contextlib.nullcontext():
                return find.find(stored, query="lantern", relation_of=CLAIM, limit=limit)

    # Most withheld keeps six of the ten cohorts out, so its admitted pool still exceeds the window.
    selectors = {"owner": 0, "few withheld": 1, "most withheld": 6, "homonym": 1}
    twin = "Knowledge Base/Notes/Hidden/Insight-000.md"
    for caller, cohorts in selectors.items():
        withheld = {f"cohort-{index}" for index in range(cohorts)}
        scope.write_text(scope.read_text().split("tags:")[0] + f"tags: {json.dumps(sorted(withheld))}\n")
        if caller == "homonym":
            # A withheld namesake of an answer page, newer and more on topic than every page above.
            page(twin, "insight", "cohort-0", "2026-07-01", "The lantern, the lantern, as [[Lantern Claim]] says.")
            write.commit(writer, put(twin, pages[twin]))
        bounded, runs = answer(caller, whole_pool=False), len(oracle_runs)
        whole = answer(caller, whole_pool=True)
        assert len(oracle_runs) > runs, "the comparison pass ran, or this test compares an answer with itself"

        assert [hit.path for hit in bounded] == [hit.path for hit in whole], caller
        assert bounded == whole, caller
        assert len(bounded) == limit, caller
        if caller != "owner":
            assert not {hit.path for hit in bounded} & {
                rel for rel, tag in withheld_tags.items() if tag in withheld
            }, caller
        # The answer comes from below the window's raw order, or this test proves nothing.
        assert {hit.path for hit in bounded} <= set(insights) | {twin}, caller


@pytest.mark.timeout(500)
def test_a_store_hub_find_gives_every_caller_the_hits_that_reading_the_whole_catalogue_gives(
    stored, writer,  # noqa: F811
):
    """Store-mode find reads its lexical lanes for the hub's pool alone, from the page rows that the
    store keeps between requests. Every caller must get the hits, in the order, that the statements
    over the whole catalogue give: after each policy change, and after a commit that rewrites,
    removes and adds pool pages. No answer holds a withheld page or a page outside the pool, and at
    a limit above the pool each caller gets every matching page that it may read. A scene frame
    still answers as its video, which the kept rows name as its parent."""
    from evermatter.ranking_config import DEFAULT_RANKING

    hub, strays = "Knowledge Base/Notes/Hub", "Knowledge Base/Notes/Stray"
    link = "as [[Lantern Claim]] says."
    pages, tags = {}, {}

    def page(rel, tag, day, body):
        stem = PurePosixPath(rel).stem
        pages[rel] = (
            f"---\ntitle: {stem}\ntype: note\nupdated: {day}\ntags: [{tag}]\n---\n# {stem}\n\n{body}\n"
        ).encode()
        tags[rel] = tag

    for n in range(60):
        # One to three mentions, so the BM25 lane and the newest-first keyword lane order them apart.
        page(f"{hub}/Log-{n:03d}.md", f"cohort-{n % 6}", f"2026-03-{28 - n % 28:02d}",
             "The harbour light burns. " * (1 + n % 3) + f"The keeper agrees, {link}")
    for n in range(24):
        # The word inside a longer one: the keyword lane alone finds these.
        page(f"{hub}/Side-{n:03d}.md", f"cohort-{n % 6}", f"2026-04-{28 - n:02d}", f"A harbourside walk, {link}")
    for n in range(12):
        page(f"{hub}/Quiet-{n:03d}.md", f"cohort-{n % 6}", f"2026-05-{28 - n:02d}", f"The tide turns, {link}")
    # Newer and more on topic than every pool page, with no link to the hub. They outnumber the
    # deepest lane window of the caller with the smallest pool (the keyword lane reads three times
    # the candidate floor), so a lane that ranked them would leave that caller's pages no place.
    for n in range(3 * DEFAULT_RANKING.candidate_floor + 10):
        page(f"{strays}/Stray-{n:03d}.md", f"cohort-{n % 6}", "2026-06-01", "The harbour, the harbour, the harbour keeper.")
    # Only the frame holds the word. It answers as its video, which every caller may read.
    media = f"{hub}/media/walk.mp4"
    video, frame = f"{media}.md", f"{media}.frames/scene.jpg.md"
    footage = {
        video: f"---\ntitle: Walk video\ntype: source\nmedia_type: video\n---\n# Walk\n\nA transcript, {link}\n",
        frame: (
            f"---\ntitle: Scene\ntype: source\nparent_media: {media}\nmedia_type: video\nframe_ts: 0.1\n"
            f"evidence_file: {media}.frames/scene.jpg\nupdated: 2026-01-01\n---\n# Scene\n\n"
            f"The harbour light at dusk, {link}\n"
        ),
    }
    write.commit(writer, put(CLAIM, PAGES[CLAIM].encode()))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "hub", puts=(
        *(write.PagePut(rel, body) for rel, body in pages.items()),
        *(write.PagePut(rel, body.encode()) for rel, body in footage.items()),
    )))
    restrict_external(stored, 'tags: ["cohort-0"]')
    scope = stored / "Knowledge Base/_Governance/scopes/secret.yaml"
    catalogue_reads = []

    def answer(caller, query, limit, whole_catalogue):
        find.reset_result_cache()
        with pytest.MonkeyPatch.context() as patch:
            if whole_catalogue:
                # Without its kept page rows, each lane runs its statement over the whole catalogue.
                patch.setattr(lexstore.LexicalStore, "_stored_page_rows", lambda *_: catalogue_reads.append(1))
            with library_scope(), request_scope(EXTERNAL) if caller != "owner" else contextlib.nullcontext():
                return find.find(stored, query=query, relation_of=CLAIM, limit=limit)

    def check(caller, withheld):
        scope.write_text(scope.read_text().split("tags:")[0] + f"tags: {json.dumps(sorted(withheld))}\n")
        # A scene frame is absent from the graph's released rows until the scope-set pass reaches it (design D4).
        timed_scope_pass(stored, writer)
        readable = {rel for rel, tag in tags.items() if caller == "owner" or tag not in withheld}
        # A window below the pool, the whole pool, and two words that the lanes combine differently.
        for query, limit in (("harbour", 5), ("harbour", 100), ("harbour keeper", 100)):
            pooled, reads = answer(caller, query, limit, whole_catalogue=False), len(catalogue_reads)
            whole = answer(caller, query, limit, whole_catalogue=True)
            assert len(catalogue_reads) > reads, "the comparison read ran, or this test compares an answer with itself"

            assert [hit.path for hit in pooled] == [hit.path for hit in whole], (caller, query, limit)
            assert pooled == whole, (caller, query, limit)
            assert {hit.path for hit in pooled} <= {rel for rel in readable if rel.startswith(hub)} | {video}, (caller, query)
            assert {hit.relation_match["counterpart"] for hit in pooled} == {CLAIM}, (caller, query)
            if (query, limit) == ("harbour", 100):
                # Every page of the pool that holds the word and that this caller may read, and no other.
                assert {hit.path for hit in pooled} == {
                    rel for rel in readable if rel.startswith(hub) and b"harbour" in pages[rel]
                } | {video}, caller

    check("owner", set())
    check("few withheld", {"cohort-0"})
    # Four of the six cohorts: a caller whose pool is a small part of the hub's.
    check("most withheld", {f"cohort-{index}" for index in range(4)})
    # A withheld namesake of an answer page, in the pool, newer and more on topic than that page.
    twin = f"{hub}/Hidden/Log-001.md"
    page(twin, "cohort-0", "2026-07-01", f"The harbour light, the harbour light, the harbour keeper, {link}")
    write.commit(writer, put(twin, pages[twin]))
    check("homonym", {"cohort-0"})

    # One commit moves pages into and out of the answer: the kept rows must follow each of them.
    leaves, joins, removed, added = f"{hub}/Log-002.md", f"{hub}/Quiet-002.md", f"{hub}/Log-003.md", f"{hub}/New-000.md"
    page(leaves, "cohort-2", "2026-07-02", f"The tide turns, {link}")
    page(joins, "cohort-2", "2026-07-02", f"The harbour light burns for the keeper, {link}")
    page(added, "cohort-3", "2026-07-03", f"The harbour keeper lights the harbour, {link}")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "rewrite", deletes=(write.PageDelete(removed),),
        puts=tuple(write.PagePut(rel, pages[rel]) for rel in (leaves, joins, added)),
    ))
    del pages[removed], tags[removed]
    check("owner", set())
    check("few withheld", {"cohort-0"})


def test_a_stores_ordering_rows_equal_its_full_ranking_rows_field_for_field(stored, writer):  # noqa: F811
    """Find orders its whole candidate pool from slim rows; each field they hold or decode on demand
    must be the full ranking row's, including a status that is not a plain string."""
    import dataclasses

    from evermatter import find_types

    media = "Knowledge Base/media/lighthouse.mp4"
    pages = {
        f"{INSIGHTS}/Plain.md": "---\ntitle: Plain\ntype: insight\nupdated: 2026-03-04\nstatus: active\n---\n# Plain\n\nA lantern.\n",
        f"{INSIGHTS}/Listed.md": "---\ntitle: Listed\ntype: insight\nstatus: [draft, review]\n---\n# Listed\n\nA lantern.\n",
        f"{INSIGHTS}/Old.md": (
            "---\ntitle: Old\ntype: insight\nstatus: superseded\nsuperseded_by: [Plain, Listed]\n---\n# Old\n\nA lantern.\n"
        ),
        f"{INSIGHTS}/Unicode.md": "---\ntitle: Ünï Ünicode\ntype: note\n---\n# Ünï\n\nThe [[Plain]] lantern, see [[Listed]].\n",
        f"{media}.frames/scene.jpg.md": (
            f"---\ntitle: Scene\ntype: source\nparent_media: {media}\nmedia_type: video\nframe_ts: 0.1\n"
            f"evidence_file: {media}.frames/scene.jpg\nupdated: 2026-01-01\n---\n# Scene\n\nA frame.\n"
        ),
        f"{media}.md": "---\ntitle: Lighthouse video\ntype: source\nmedia_type: video\n---\n# Video\n\nA transcript.\n",
    }
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "ordering", puts=tuple(write.PagePut(rel, body.encode()) for rel, body in pages.items()),
    ))

    def rankings(**kwargs):
        with library_scope(), read.request_snapshot(stored):
            result = lexstore.eligibility_metadata_result(
                stored, set(pages), scope="vault", freshness=None, include_ranking=True, **kwargs,
            )
        assert result.readiness.complete
        return result.value

    full, ordering = rankings(), rankings(ordering_only=True)
    assert set(ordering) == set(full) and set(pages) <= set(full)
    for rel in full:
        for field in dataclasses.fields(find_types.RankingPage):
            expected, found = getattr(full[rel].ranking, field.name), getattr(ordering[rel].ranking, field.name)
            if field.name == "frontmatter":
                expected, found = dict(expected), dict(found)
            assert found == expected, (rel, field.name)
        assert full[rel].parent == ordering[rel].parent and full[rel].updated == ordering[rel].updated


@pytest.mark.parametrize("damage", [
    "'$.title', 5",
    "'$.stem_set', 'not a list'",
    "'$.outbound_targets', json('{}')",
])
def test_a_stored_ranking_row_with_a_mistyped_text_field_declines_a_slim_read_as_a_full_one(
    stored, writer, damage  # noqa: F811
):
    """Defect: a slim row decodes its text on first read, so a mistyped text field raised mid-ranking
    where the full read declines the catalogue read."""
    rel = f"{INSIGHTS}/Plain.md"
    write.commit(writer, put(rel, b"---\ntitle: Plain\ntype: insight\n---\n# Plain\n\nA lantern.\n"))
    with writer.handle.transaction() as tx:
        tx.execute(f"UPDATE pages SET ranking_json = json_set(ranking_json, {damage}) WHERE path = ?", (rel,))

    for kwargs in ({}, {"ordering_only": True}):
        with library_scope(), read.request_snapshot(stored):
            result = lexstore.eligibility_metadata_result(
                stored, {rel}, scope="vault", freshness=None, include_ranking=True, **kwargs,
            )
        assert (result.readiness.complete, result.value) == (False, None), kwargs


@pytest.mark.skipif(not os.environ.get("EVERMATTER_ADMISSION_DRILL_REPORT"), reason="Explicit load drill")
# A mark overrides `--timeout`, so the dispatched drill at the load target sets its own limit here.
@pytest.mark.timeout(int(os.environ.get("EVERMATTER_ADMISSION_DRILL_TIMEOUT_SECONDS", "1800")))
def test_restricted_admission_drill(stored, writer):  # noqa: F811
    """Measure a realistic hub before and after commits and owner-pass revision bumps."""
    import statistics

    from evermatter.governance import membership
    from evermatter.request_latency_contract import load_contract

    links = int(os.environ.get("EVERMATTER_ADMISSION_DRILL_LINKS", str(GENERATED)))
    # The degree sweep reads smaller hubs of the same corpus: the first `degree` pages also link to their anchor.
    degrees = [int(value) for value in os.environ.get("EVERMATTER_ADMISSION_DRILL_DEGREES", "").split(",") if value]
    anchors = {degree: CLAIM if degree == links else f"{INSIGHTS}/Sweep {degree}.md" for degree in degrees}
    for rel in (CLAIM, EVIDENCE, RIVAL):
        write.commit(writer, put(rel, PAGES[rel].encode()))
    write.commit(writer, put(KEEPER, KEEPER_PAGE))
    for degree, anchor in anchors.items():
        if anchor != CLAIM:
            write.commit(writer, put(anchor, f"---\ntitle: Sweep {degree}\ntype: insight\n---\n# Sweep\n".encode()))
    write.commit(writer, put(CLASS_HUB, CLASS_HUB_PAGE))
    # Every caller reads the corpus with the class layouts, so a class caller's cells compare with the others'.
    commit_linked(writer, GENERATED, hub_links=links, class_layouts=True,
                  sweep_degrees=tuple(degree for degree, anchor in anchors.items() if anchor != CLAIM))
    restrict_external(stored, 'tags: ["cohort-0"]')
    scope = stored / "Knowledge Base/_Governance/scopes/secret.yaml"
    head = scope.read_text().split("tags:")[0]
    report = {"pages": GENERATED, "hub_links": links, "host": host_identity(),
              "units_per_page": int(os.environ.get("EVERMATTER_ADMISSION_DRILL_UNITS", "0")), "samples": {}}
    report_path = Path(os.environ["EVERMATTER_ADMISSION_DRILL_REPORT"])
    repeats = int(os.environ.get("EVERMATTER_ADMISSION_DRILL_REPEATS", "3"))
    # The default callers and states are the ones a bar declares; a profile run names others, such as the cold process.
    declared = [cell.split("/") for cell in declared_store_load_cells(load_contract())]
    callers = os.environ.get("EVERMATTER_ADMISSION_DRILL_CALLERS", ",".join(dict.fromkeys(caller for caller, _, _ in declared))).split(",")
    operations = os.environ.get("EVERMATTER_ADMISSION_DRILL_OPERATIONS", "participants,find").split(",")
    states = os.environ.get("EVERMATTER_ADMISSION_DRILL_STATES", ",".join(dict.fromkeys(state for _, _, state in declared))).split(",")
    # A class change labels a page that released pages cite, so the change withholds them; a removal releases them.
    changed = []
    for index in range(repeats):
        rel, body = linked_page(index * 4 + 3)
        changed.append((rel, with_class_layouts(index * 4 + 3, body, pages=GENERATED, hub_links=links)))
    tag_scope = head + 'tags: ["cohort-0"]\n'
    for caller in callers:
        selector = '["cohort-0"]' if caller != "most withheld" else (
            '[' + ', '.join(f'"cohort-{i}"' for i in range(9)) + ']'
        )
        selected = f"tags: {selector}\n"
        if caller in CLASS_CALLERS:
            selected = f'sensitivity: ["{CLASS_CALLERS[caller]}"]\n'
        else:
            tag_scope = head + selected
        scope.write_text(head + selected)
        if caller == "homonym":
            write.commit(writer, put("Knowledge Base/Notes/Hidden/Page-0001.md", (
                b"---\ntitle: Page 1\ntype: note\ntags: [cohort-0]\n---\n# Hidden twin\n"
            )))
        for operation in operations:
            for state in states:
                samples = []
                run_owed_work(stored, writer)
                if state in ("first after commit", "first after policy change"):
                    # A caller view this process has not seen yet is the cold cell's cost, not this one's.
                    admission_sample(stored, caller, operation)
                for repeat in range(repeats):
                    if state in ("cold process", "cold service"):
                        # A new process: nothing is memoised. A service has also run the warm-up that its
                        # start runs, whose seconds the sample reports beside the read's own.
                        samples.append(drill_subprocess([
                            "import json,sys; from pathlib import Path; "
                            "from test_vault_store_graph_readers import admission_sample, service_warm_up; "
                            "root=Path(sys.argv[1]); "
                            "warmed,steps=service_warm_up(root) if sys.argv[4] == 'service' else (0.0,{}); "
                            "print(json.dumps({**admission_sample(root,sys.argv[2],sys.argv[3]),"
                            "'warm_up_seconds':warmed,'warm_up_steps':steps}))",
                            str(stored), caller, operation, state.split()[1],
                        ]))
                        assert_answered(stored, samples[-1], caller, operation, state)
                        continue
                    if state == "first after commit":
                        write.commit(writer, put(EVIDENCE, PAGES[EVIDENCE].encode() + f"\n{repeat}\n".encode()))
                    elif state == "first after policy change" and caller in CLASS_CALLERS:
                        # A class scope stands alone, so the edit renames it: the policy fingerprint reads the
                        # document's bytes, so this is a new caller view that names the same pages.
                        scope.write_text(head.replace("name: Secret", f"name: Secret {repeat}") + selected)
                    elif state == "first after policy change":
                        # An edit that names the same pages: a new caller view, so no scope set is memoised for it.
                        scope.write_text(head + f"tags: {selector[:-1]}, \"edit-{repeat}\"]\n")
                    elif state in ("first after a class change", "first after a class removal"):
                        rel, body = changed[repeat]
                        label = f"sensitivity: [{CLASS_CALLERS.get(caller, 'health')}]\n".encode()
                        write.commit(writer, put(rel, body.replace(b"status: active\n", b"status: active\n" + label)))
                        if state == "first after a class removal":
                            admission_sample(stored, caller, operation)
                            write.commit(writer, put(rel, body))
                    elif state == "registry pass":
                        if repeat == 0:
                            with writer.handle.transaction() as tx:
                                rederive._set(tx, rederive.OVERLAY_REVISION, str(read.current_revision(stored)))
                        rederive.settle(stored, writer)
                    else:
                        admission_sample(stored, caller, operation)
                    membership.clear_memo()
                    samples.append(admission_sample(stored, caller, operation))
                    assert_answered(stored, samples[-1], caller, operation, state)
                    if state == "first after policy change":
                        scope.write_text(head + selected)
                    elif state in ("first after a class change", "first after a class removal"):
                        if state == "first after a class change":
                            write.commit(writer, put(rel, body))
                        # The store thread's recheck releases the citers, so the next repeat starts from the same lineage.
                        run_owed_work(stored, writer)
                if state == "registry pass":
                    end_registry_pass(writer)
                report["samples"][f"{caller}/{operation}/{state}"] = samples
                report_path.write_text(json.dumps(report, indent=2))
    # The passes and the selector census below measure the last tag caller's policy, as they did before the class
    # callers: the census evaluates stored subjects, which carry no lineage classes.
    scope.write_text(tag_scope)
    report["sweep"] = {}
    for caller in callers if degrees else ():
        scope.write_text(head + "tags: " + (
            '["cohort-0"]' if caller != "most withheld" else
            '[' + ', '.join(f'"cohort-{i}"' for i in range(9)) + ']'
        ) + "\n")
        for anchor in anchors.values():
            admission_sample(stored, caller, "participants", anchor)
        # Interleave the degrees so a load swing during the sweep reaches each of them alike.
        swept = {degree: [] for degree in degrees}
        for _ in range(repeats):
            for degree, anchor in anchors.items():
                swept[degree].append(admission_sample(stored, caller, "participants", anchor))
        report["sweep"][caller] = {"samples": {str(degree): found for degree, found in swept.items()}}
        for clock in ("ms", "cpu_ms"):
            for pick in ("min", "median"):
                choose = min if pick == "min" else statistics.median
                report["sweep"][caller][f"{clock}_{pick}"] = fitted_slope(
                    [(degree, choose(sample[clock] for sample in found)) for degree, found in swept.items()]
                )
        report_path.write_text(json.dumps(report, indent=2))
    # The scope-set pass over the epoch that the drill's policy edits left. The registry pass finishes first,
    # because the scope-set pass waits for it, and it derives each row on its way, so this pass has little to do.
    import time

    while rederive.settle(stored, writer) == rederive.ADVANCED:
        pass
    first_pass = timed_scope_pass(stored, writer)
    # The drill counts whole tables, which the store guard denies on a request's reader.
    with closing(connection.open_reader(connection.store_path(stored), governed=False)) as whole:
        report["rows"] = {table: whole.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                          for table in ("store_pages", "semantic_units", "graph_nodes", "graph_edges")}
    with read.snapshot(stored) as snapshot:
        if snapshot.connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'page_scope_set'").fetchone():
            report["scope_sets"] = {
                **scope_sets.census(snapshot.connection, stored, scope_sets.current_basis(stored).epoch),
                # The pass that fills the rows under the epoch the drill left, which the registry pass has just
                # derived already: `upgrade_pass` below is the window of a release. `covered` is false when the pass
                # could not run to its end, and then the seconds are no window.
                "pass": {"covered": first_pass["covered"], "seconds": first_pass["wall"], "batches": first_pass["batches"]},
            }
        if snapshot.connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'page_admission'").fetchone():
            from evermatter.governance import page_admission, policy

            facts = snapshot.connection.execute("SELECT path, simple, subject FROM page_admission").fetchall()
            subjects = [page_admission._subject(raw, path) for path, simple, raw in facts if simple]
            compiled = policy.load(stored)
            started = time.perf_counter()
            sets = {membership.evaluate_metadata_selectors(subject, compiled) for subject in subjects}
            report["census"] = {
                "facts": len(facts), "simple": len(subjects), "exceptions": len(facts) - len(subjects),
                "distinct_selector_sets": len(sets),
                "selector_us_per_page": (time.perf_counter() - started) * 1e6 / len(subjects),
            }
    if "scope_sets" in report:
        # The absence window of an upgrade (D4): a release moves the epoch and changes no page, so every stored row
        # is old and the pass derives them all. The epoch digests `VERSION`, so moving it here stands for a release.
        from unittest import mock

        from evermatter.collection_store import runtime

        with mock.patch.object(scope_sets, "VERSION", scope_sets.VERSION + 1):
            moved = scope_sets.current_basis(stored).epoch
            while rederive.settle(stored, writer) == rederive.ADVANCED:
                pass
            with read.snapshot(stored) as snapshot:
                before = scope_row_counts(snapshot.connection, moved)
            assert before["rows"] and before["stale"] == before["rows"], before
            upgrade = timed_scope_pass(stored, writer)
            with read.snapshot(stored) as snapshot:
                after = scope_row_counts(snapshot.connection, moved)
        assert upgrade["covered"], upgrade
        assert after["stale"] == 0 and after["resolved"] == before["resolved"], (before, after)
        report["scope_sets"]["upgrade_pass"] = {
            "covered": upgrade["covered"], "rows_stale_before": before["stale"], "rows_resolved": after["resolved"],
            "batches": upgrade["batches"], "seconds": {"wall": upgrade["wall"], "cpu": upgrade["cpu"]},
            # What a service adds to the loop's own time: each batch waits for the foreground's grace when the
            # service is idle, and for the defer limit when foreground reads keep it busy. Both come from the runtime.
            "service_bound_seconds": {
                "idle": upgrade["batches"] * runtime.FOREGROUND_GRACE_SECONDS + upgrade["wall"],
                "busy": upgrade["batches"] * runtime.MAINTENANCE_DEFER_SECONDS,
            },
            "constants": {"FOREGROUND_GRACE_SECONDS": runtime.FOREGROUND_GRACE_SECONDS,
                          "MAINTENANCE_DEFER_SECONDS": runtime.MAINTENANCE_DEFER_SECONDS},
        }
    if profile_path := os.environ.get("EVERMATTER_ADMISSION_DRILL_PROFILE"):
        import cProfile
        import pstats

        named = [cell for cell in os.environ.get("EVERMATTER_ADMISSION_DRILL_PROFILE_CELLS", "").split(";") if cell]
        slowest = named or sorted(
            report["samples"],
            key=lambda cell: statistics.median(sample["ms"] for sample in report["samples"][cell]),
            reverse=True,
        )[:2]
        report["profiles"] = {}
        for index, cell in enumerate(slowest):
            caller, operation, state = cell.split("/")
            selector = '["cohort-0"]' if caller != "most withheld" else (
                '[' + ', '.join(f'"cohort-{i}"' for i in range(9)) + ']'
            )
            scope.write_text(scope.read_text().split("tags:")[0] + f"tags: {selector}\n")
            target = profile_path + f".{index}"
            if state in ("cold process", "cold service"):
                script = (
                    "import cProfile,json,pstats,sys; from pathlib import Path; "
                    "from test_vault_store_graph_readers import admission_sample, service_warm_up; "
                    "sys.argv[5] == 'service' and service_warm_up(Path(sys.argv[1])); "
                    "p=cProfile.Profile(); p.enable(); "
                    "sample=admission_sample(Path(sys.argv[1]),sys.argv[2],sys.argv[3]); "
                    "p.disable(); p.dump_stats(sys.argv[4]+'.pstats'); "
                    "out=open(sys.argv[4],'w'); "
                    "pstats.Stats(p,stream=out).sort_stats('cumulative').print_stats(65); "
                    "out.close(); print(json.dumps(sample))"
                )
                sample = drill_subprocess([script, str(stored), caller, operation, target, state.split()[1]])
            else:
                admission_sample(stored, caller, operation)
                if state == "first after commit":
                    write.commit(writer, put(EVIDENCE, PAGES[EVIDENCE].encode() + f"\nProfile {index}.\n".encode()))
                elif state == "first after policy change":
                    scope.write_text(scope.read_text().split("tags:")[0] + f"tags: {selector[:-1]}, \"edit-{index}\"]\n")
                elif state == "registry pass":
                    rederive.settle(stored, writer)
                membership.clear_memo()
                with cProfile.Profile() as profiler:
                    sample = admission_sample(stored, caller, operation)
                profiler.dump_stats(target + ".pstats")
                with Path(target).open("w") as output:
                    pstats.Stats(profiler, stream=output).sort_stats("cumulative").print_stats(65)
            report["profiles"][cell] = {"path": target, "sample": sample}
    report_path.write_text(json.dumps(report, indent=2))
    load_target = load_contract().references["store-load-drill"]
    verdicts = store_load_verdicts(report)
    report["budgets"] = {
        "target_reached": GENERATED >= load_target["pages_min"] and links >= load_target["hub_links_min"],
        "cells": verdicts,
    }
    report_path.write_text(json.dumps(report, indent=2))
    for name, row in verdicts.items():
        print(f"{row['verdict']}: {name} median {row['p50_ms']:.0f} ms of {row['samples']} against {row['ceiling_ms']}")
    print(f"target_reached: {report['budgets']['target_reached']}")
    # The workflow sets this; a local profile run reads the verdicts from the report instead.
    if os.environ.get("EVERMATTER_ADMISSION_DRILL_ASSERT_BUDGETS") == "1":
        assert_store_load_budgets(report["budgets"])


def test_dimension_membership_follows_both_stored_unit_endpoints_across_a_warm_edit(
    served, writer, encoder,  # noqa: F811
):
    """A relationship-only commit changes both eligible sets without changing either Markdown page."""
    from evermatter.vault_store import relationships

    paths = [f"Knowledge Base/Notes/{title}.md" for title in ("Bearing", "Compass")]
    puts = tuple(write.PagePut(path, (
        f"# Route {index}\n\n## Claim\n- id: point\n\nBeacon route {index}.\n\n"
        "## Claim\n- id: noise\n\nBeacon beacon beacon.\n"
    ).encode()) for index, path in enumerate(paths))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record the route.", puts=puts))
    catch_up(served)
    selected = {"unit.dimension": {"$eq": "provenance"}}

    def query(mode, filters):
        with library_scope():
            result = commands.op_ask_memory(
                served, query="beacon", scope="kb-only", mode=mode, result_level="unit",
                filters=filters, limit=2, graph=False,
            )
        return {(hit["parent_path"], hit["unit_ref"].split("#")[-1]) for hit in result["hits"]}

    assert not query("keyword", selected)
    vaults.batch_atomic_write(
        (), vault_root=served, _relationship_change=relationships.Change(
            actor="owner",
            identities=tuple(relationships.UnitIdentity(f"point-{i}", path, "point") for i, path in enumerate(paths)),
            added=(relationships.Relationship("route-edge", "point-0", "derived_from", "point-1"),),
            reason="Attribute the route to its evidence.",
        ),
    )
    catch_up(served)
    for search_mode in ("keyword", "hybrid", "vector"):
        assert query(search_mode, selected) == {(path, "point") for path in paths}
        assert query(search_mode, {"$not": selected}) == {(path, "noise") for path in paths}


def test_graph_context_serves_current_stored_links_from_both_ends(served, writer, tmp_path, monkeypatch):  # noqa: F811
    from test_vault_store_relationships import (
        SIGNAL,
        _claim_with_stored_links,
        reply_bytes,
        rows,
        store_without_extra_pages,
        stored_body,
    )

    from evermatter.vault_store import relationships

    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 2)
    visible = [f"Knowledge Base/Notes/Observations/Pier {index:02d}.md" for index in range(2)]
    withheld = "Knowledge Base/Notes/Observations/Pier 02.md"
    text = stored_body(served, SIGNAL).replace(
        b"- category: rule", f"- category: rule\n- relations: contradicts: [[{visible[0]}]]".encode(),
    )
    write.commit(writer, put(SIGNAL, text))
    control = store_without_extra_pages(served, tmp_path / "without-file")
    [(unit_id,)] = rows(served, "SELECT id FROM store_unit_ids WHERE parent_path=? AND anchor=?", SIGNAL, "lamp")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a separate pier.",
        puts=(write.PagePut(withheld, b"---\ntags: [secret]\n---\n\n# Pier\n"),),
        relationship_change=relationships.Change(
            actor="owner",
            added=(relationships.Relationship("pier-link", unit_id, "supports", target_page_path=withheld),),
        ),
    ))

    def links(reply):
        return [
            edge["metadata"]["bound_target_path"] for edge in reply["edges"]
            if edge["source_path"] == SIGNAL and edge.get("metadata", {}).get("stored_relationship")
        ]

    with library_scope():
        outgoing = commands.op_graph_context(served, path=SIGNAL)
        assert sorted(links(outgoing)) == [*visible, withheld]
        assert any(edge["relation_type"] == "contradicts" for edge in outgoing["edges"])
        for path in (*visible, withheld):
            assert links(commands.op_graph_context(served, path=path)) == [path]
    with request_scope(EXTERNAL):
        reply = commands.op_graph_context(served, path=SIGNAL)
        assert sorted(links(reply)) == visible
        assert reply_bytes(reply) == reply_bytes(commands.op_graph_context(control, path=SIGNAL))

    with monkeypatch.context() as parked:
        parked.setattr(derivation, "committed", lambda *_args, **_kwargs: None)
        write.commit(writer, put(SIGNAL, text.replace(b"Light the lamp", b"Check the lamp")))
    with library_scope():
        stale = commands.op_graph_context(served, path=visible[0])
    assert not links(stale)
    assert not any(edge["source_path"] == SIGNAL and edge["relation_type"] == "contradicts" for edge in stale["edges"])


def test_a_stored_link_shows_in_the_graph_only_between_fully_released_pages(served, writer, tmp_path):  # noqa: F811
    """Catches a graph that shows a stored link of a line on a page that its reader may read an excerpt of only, which
    the page read keeps back."""
    from test_vault_store_relationships import (
        SIGNAL,
        _claim_with_stored_links,
        reply_bytes,
        rows,
        store_without_extra_pages,
    )

    from evermatter.vault_store import relationships

    restrict_external(served, 'tags: ["secret"]')
    rule = policy_module.governance_root(served) / "rules" / "secret-external.yaml"
    rule.write_text(rule.read_text().replace("ceiling: 0", f"ceiling: {egress.LEVEL_EXCERPT}"))
    _claim_with_stored_links(served, writer, 1)
    pier = "Knowledge Base/Notes/Observations/Pier 00.md"
    excerpt = "Knowledge Base/Notes/Observations/Bounded chart.md"
    write.commit(writer, put(
        excerpt, b"---\ntype: insight\ntags: [secret]\n---\n\n# Chart\n\n- [rule] Use the chart. ^chart\n- [rule] Fold it. ^fold\n",
    ))
    control = store_without_extra_pages(served, tmp_path / "without-links")
    [(lamp,)] = rows(served, "SELECT id FROM store_unit_ids WHERE parent_path=? AND anchor=?", SIGNAL, "lamp")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Link the chart.", relationship_change=relationships.Change(
            actor="owner",
            identities=(
                relationships.UnitIdentity("chart", excerpt, "chart"), relationships.UnitIdentity("fold", excerpt, "fold"),
            ),
            added=(
                relationships.Relationship("to-the-line", lamp, "supports", "chart"),
                relationships.Relationship("from-the-line", "fold", "supports", target_page_path=pier),
            ),
        ),
    ))

    def stored_links(reply):
        return {edge["metadata"]["stored_relationship"] for edge in reply["edges"]
                if (edge.get("metadata") or {}).get("stored_relationship")}

    with library_scope():
        assert {"to-the-line", "from-the-line"} <= (
            stored_links(commands.op_graph_context(served, path=SIGNAL))
            | stored_links(commands.op_graph_context(served, path=pier))
        )
    with request_scope(EXTERNAL):
        assert egress.release_level_for(served, excerpt, record=False) == egress.LEVEL_EXCERPT
        assert "stored_links" not in commands.op_read_memory(served, path=excerpt)
        for options in ({}, {"max_edges": 1}):
            for path in (SIGNAL, pier, excerpt):
                assert reply_bytes(commands.op_graph_context(served, path=path, **options)) == reply_bytes(
                    commands.op_graph_context(control, path=path, **options)), (path, options)


def test_links_from_an_excerpt_take_no_place_in_a_topic_brief(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """Catches a brief that says it was cut because of links that its reader may not see."""
    from test_vault_store_relationships import (
        SIGNAL,
        _claim_with_stored_links,
        reply_bytes,
        rows,
        store_without_extra_pages,
    )

    from evermatter import topic_brief
    from evermatter.vault_store import relationships

    monkeypatch.setattr(topic_brief, "STEP_ROWS", 40)
    monkeypatch.setattr(topic_brief, "PAGE_ROWS_FLOOR", 10)
    restrict_external(served, 'tags: ["secret"]')
    rule = policy_module.governance_root(served) / "rules" / "secret-external.yaml"
    rule.write_text(rule.read_text().replace("ceiling: 0", f"ceiling: {egress.LEVEL_EXCERPT}"))
    _claim_with_stored_links(served, writer, 1)
    excerpt, count = "Knowledge Base/Notes/Observations/Bounded chart.md", 60
    lines = "".join(f"- [rule] Sounding {at}. ^m{at}\n" for at in range(count))
    write.commit(writer, put(excerpt, f"---\ntype: insight\ntags: [secret]\n---\n\n# Chart\n\n{lines}".encode()))
    control = store_without_extra_pages(served, tmp_path / "without-links")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Link the soundings.", relationship_change=relationships.Change(
            actor="owner",
            identities=tuple(relationships.UnitIdentity(f"m-{at:02}", excerpt, f"m{at}") for at in range(count)),
            added=tuple(
                relationships.Relationship(f"aa-{at:02}", f"m-{at:02}", "supports", target_page_path=SIGNAL)
                for at in range(count)
            ),
        ),
    ))
    assert not rows(served, "SELECT path FROM store_derivation_queue")

    with library_scope():
        assert commands.op_read_memory(served, path=SIGNAL, brief=True)["missing"]
    with request_scope(EXTERNAL):
        reply = commands.op_read_memory(served, path=SIGNAL, brief=True)
        bare = commands.op_read_memory(control, path=SIGNAL, brief=True)
    assert reply["missing"] == bare["missing"]
    assert reply_bytes(reply["items"]) == reply_bytes(bare["items"])


def test_an_edited_target_page_takes_its_stored_link_out_of_the_graph_at_once(served, writer, monkeypatch):  # noqa: F811
    """Catches an edge to a line that the target page no longer has, while that page still waits for its derivation."""
    from test_vault_store_relationships import SIGNAL, _claim_with_stored_links, rows, stored_body

    from evermatter.vault_store import relationships

    _claim_with_stored_links(served, writer, 1)
    pier = "Knowledge Base/Notes/Observations/Pier 00.md"
    chart = "Knowledge Base/Notes/Observations/Chart.md"
    [(lamp,)] = rows(served, "SELECT id FROM store_unit_ids WHERE parent_path=? AND anchor=?", SIGNAL, "lamp")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Record a chart.",
        puts=(write.PagePut(
            chart, b"---\ntype: insight\nexomem_id: 5b0c8d3e-6d0a-4a52-9f0e-2f1c7a94d011\n---\n\n"
                   b"# Chart\n\n- [rule] Use the chart. ^chart\n\nThe chart marks the pier.\n",
        ),),
        relationship_change=relationships.Change(
            actor="owner", identities=(relationships.UnitIdentity("chart", chart, "chart"),),
            added=(relationships.Relationship("to-the-line", lamp, "supports", "chart"),),
        ),
    ))

    def targets(path):
        return {edge["metadata"]["bound_target_path"] for edge in commands.op_graph_context(served, path=path)["edges"]
                if (edge.get("metadata") or {}).get("stored_relationship")}

    with library_scope():
        assert targets(SIGNAL) == {chart, pier}
        with monkeypatch.context() as parked:
            parked.setattr(derivation, "committed", lambda *_args, **_kwargs: None)
            write.commit(writer, put(chart, stored_body(served, chart).replace(b"- [rule] Use the chart. ^chart\n", b"")))
            # A link to a page as a whole does not hang on a line of it.
            write.commit(writer, put(pier, stored_body(served, pier) + b"\nThe pier is dry.\n"))
            # Parked for these reads too, because the store derives the page as soon as it can.
            assert targets(SIGNAL) == {pier}
            assert targets(chart) == set()


def test_rederiving_written_links_keeps_visible_stored_links(served, writer, tmp_path):  # noqa: F811
    from dataclasses import asdict

    import time_machine
    from test_vault_store_relationships import (
        SIGNAL,
        _claim_with_stored_links,
        reply_bytes,
        rows,
        store_without_extra_pages,
        stored_body,
    )

    from evermatter.collection_store import preview as store_preview
    from evermatter.vault_store import relationships

    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    withheld = "Knowledge Base/Notes/Observations/Private Marker.md"
    visible = "Knowledge Base/Notes/Observations/Pier 00.md"
    authored = "Knowledge Base/Notes/Observations/Public Marker.md"
    control = store_without_extra_pages(served, tmp_path / "without-withheld")
    extra_link = store_without_extra_pages(served, tmp_path / "with-withheld-link")
    text = stored_body(served, SIGNAL) + (
        f"\nSee [[{withheld.removesuffix('.md')}]] and [[Signal Marker]].\n"
    ).encode()
    common = (
        write.PagePut(SIGNAL, text),
        write.PagePut(authored, b"---\ntitle: Signal Marker\n---\n\n# Marker\n"),
    )
    hidden = write.PagePut(withheld, b"---\ntitle: Signal Marker\ntags: [secret]\n---\n\n# Marker\n")
    [(unit_id,)] = rows(served, "SELECT id FROM store_unit_ids WHERE parent_path=? AND anchor=?", SIGNAL, "lamp")
    link = relationships.Change(
        actor="owner",
        added=(relationships.Relationship("hidden-marker-link", unit_id, "supports", target_page_path=withheld),),
    )
    with time_machine.travel("2026-03-01T12:00:00Z", tick=False):
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record the markers.", puts=(*common, hidden)))
        for root, puts, change in ((control, common, None), (extra_link, (*common, hidden), link)):
            with store_writer(root) as bound, store_preview.offline_owner(root, bound, production=False):
                write.commit(bound, write.StoreChange(
                    write.Origin.GOVERNED, "Record the markers.", puts=puts, relationship_change=change,
                ))

        with library_scope():
            owner = commands.op_graph_context(served, path=SIGNAL)

        def replies(root):
            binding = contextlib.nullcontext(writer) if root == served else store_writer(root)
            with binding as bound, store_preview.offline_owner(root, bound, production=False):
                with library_scope():
                    find.recall_resolver_snapshot(root)
                return released_replies(root)

        def released_replies(root):
            with request_scope(EXTERNAL):
                connections = working_set.read_connections(
                    root, [SIGNAL],
                    by_path={path: SimpleNamespace(status="active", ref=path, title=Path(path).stem)
                             for path in (SIGNAL, visible, authored)},
                    visible=egress.restricted_release_filter(root), per_seed=5,
                )
                assert connections is not None
                return {
                    "graph": commands.op_graph_context(root, path=SIGNAL),
                    "brief": commands.op_read_memory(root, path=SIGNAL, brief=True),
                    "relation search": commands.op_find(
                        root, query="", relations=["supports"], relation_of=SIGNAL, mode="keyword", graph=False,
                    ),
                    "recall connections": {
                        seed: ([asdict(connection) for connection in listed], omitted)
                        for seed, (listed, omitted) in connections.items()
                    },
                    "map": commands.op_viewer_map(root),
                }

        baseline = replies(control)
        for root in (served, extra_link):
            answer = replies(root)
            for reader, reply in answer.items():
                assert reply == baseline[reader], reader
                assert reply_bytes(reply) == reply_bytes(baseline[reader]), reader
        edge_cap = len(baseline["graph"]["edges"])
        with request_scope(EXTERNAL):
            capped = commands.op_graph_context(extra_link, path=SIGNAL, max_edges=edge_cap)
        assert reply_bytes(capped) == reply_bytes(baseline["graph"])

    def targets(reply):
        return {edge["dst_key"] for edge in reply["edges"] if edge["source_path"] == SIGNAL}

    # The owner's ambiguous written link reaches no public marker. Its restored edge
    # in the restricted reply proves the caller's written links were derived again.
    assert epistemic_graph.file_node_key(authored) not in targets(owner)
    assert {epistemic_graph.file_node_key(path) for path in (authored, visible)} <= targets(baseline["graph"])
    assert baseline["graph"]["truncation"] == []
    assert baseline["brief"]["state"] == "ready"
    assert baseline["brief"]["seed"]["path"] == SIGNAL
    assert visible in {hit["path"] for hit in baseline["relation search"]}
    links, omitted = baseline["recall connections"][SIGNAL]
    assert visible in {link["target_path"] for link in links}
    assert omitted == 0
    assert baseline["map"]["state"] == "complete", baseline["map"]["truncation"]
    assert any(
        edge["src_key"] == epistemic_graph.file_node_key(SIGNAL)
        and edge["dst_key"] == epistemic_graph.file_node_key(visible)
        and edge["relation_type"] == "supports"
        for edge in baseline["map"]["edges"]
    )

"""Move a file-mode vault into store mode (OpenSpec make-vault-store-canonical D8, tasks 1.1, 1.3 and 1.4).

Migration runs offline, as the owner. It stages the vault's exact bytes, the lexical sidecar's current
rows and the graph, reference, inbound-link and admission rows that the owners derive from the files in
a private database, proves that the staged rows equal what the owners derive, and only then installs
everything in one writer transaction. A refusal or a kill leaves the pages in files. It undoes nothing that
ran before it: `default_migration` moves the collections into the store first, and they stay there.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .. import (
    __version__,
    cloud_cell,
    deferred_index,
    epistemic_graph,
    freshness,
    index_sync,
    lexstore,
    memory_refs,
    recall_policy,
    source_erasure,
    state_migration,
    state_paths,
    vault,
)
from ..cli_ops import OpError
from ..collection_store import admission, authority, capability, connection
from ..governance import page_admission, scope_sets
from . import (
    alias_portability,
    availability,
    block_names,
    canonicity,
    dependency_pass,
    derivation,
    derive,
    graph_state,
    marker,
    mode,
    name_mention_pass,
    ownership,
    path_keys,
    read,
    rederive,
    referrer_review,
    relationship_files,
    relationships,
    removal,
    sensitivity_lineage,
    unit_anchors,
    verify,
)
from .write import Origin, frontmatter_json

PRIVATE_MOVE_PREFLIGHT = (
    "Run `evermatter store-mode migrate --dry-run` in a private terminal, with the service's environment, for details."
)


class MigrationRefusal(OpError):
    """The owner sees full evidence and the service journal sees a content-free reason."""

    def __init__(self, code: str, message: str, remediation: str, *, journal_reason: str, details: dict | None = None):
        super().__init__(code, message, remediation, details=details)
        self.journal_reason = journal_reason


#: A migration's private directory beside the live store; a run that died leaves one, and the next migrate or rollback removes it.
STAGING_PREFIX = ".exomem-vault-store-migration-"
_COPY_BATCH = 5000
#: The longest that apply spends draining queued graph repair, checked between passes. A pass
#: clears at most `graph_drain.DRAIN_LIMIT` receipts and a whole-vault marker is one long pass,
#: so a deep queue takes many. Past it the apply goes on: the staged graph rows come from the
#: files, and the result counts what is left.
CATCH_UP_SECONDS = 600.0
#: Consecutive passes that clear nothing end the catch-up. What is left is receipts the drain declines; each pass
#: rotates declined ones behind the rest, so the stall rule steps past at most this many times `DRAIN_LIMIT` of them.
#: A deeper residue ends the catch-up early; the apply goes on and names what is left.
CATCH_UP_STALLED_PASSES = 3
CATCH_UP_RETRY_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class FileFact:
    """What one owned file holds: its bytes' hash and size, and the mtime it had when read."""

    sha256: str
    size: int
    mtime_ns: int


@dataclass(frozen=True, slots=True)
class SidecarDrift:
    """How a sidecar's rows differed from the derivation that staging took instead, or why they were not compared."""

    differences: tuple[verify.Difference, ...] = ()
    #: Why the sidecar was not compared. None means it was, so `differences` is what it held that the files do not give.
    not_checked: str | None = None


@dataclass(slots=True)
class Staged:
    """What staging loaded, and the objects the owners' schema created in the staged database."""

    pages: int = 0
    binaries: int = 0
    relation_files: dict[str, tuple[FileFact, int]] = field(default_factory=dict)
    projected_pages: dict[str, FileFact] = field(default_factory=dict)
    skipped: list[ownership.Skipped] = field(default_factory=list)
    #: The files of removed Sources that came back, which no table takes, with the keys of each (``removal.file_keys``).
    returned: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    #: The pages whose relationships block names the other end of a relationship as it no longer is.
    stale_blocks: dict[str, str] = field(default_factory=dict)
    #: Each object the lexical, the graph, the references, then the inbound-link owner created: name -> type, in creation order.
    objects: dict[str, str] = field(default_factory=dict)
    lexical_tables: list[str] = field(default_factory=list)
    graph_tables: list[str] = field(default_factory=list)
    refs_tables: list[str] = field(default_factory=list)
    #: The tables that no sidecar holds: the inbound-link, admission and block-name rows and the pass tables that start empty.
    link_tables: list[str] = field(default_factory=list)
    #: The link tables that the one derivation of the files fills, so staging copies their rows from it.
    derived_link_tables: list[str] = field(default_factory=list)
    #: How the graph sidecar's rows differed from the files' derivation, which staging took instead.
    graph_sidecar: SidecarDrift = field(default_factory=lambda: SidecarDrift(not_checked="staging did not compare it"))
    #: The same for the reference sidecar. Both name why they were not compared: staging takes no row from either.
    reference_sidecar: SidecarDrift = field(
        default_factory=lambda: SidecarDrift(not_checked="staging did not compare it")
    )
    timings: dict[str, float] = field(default_factory=dict)


def snapshot(
    vault_root: Path, on_skip=None
) -> Iterator[tuple[ownership.OwnedFile, FileFact, bytes | None]]:
    """Read each file the store owns once: its facts, and its bytes when it is a page."""
    for owned in ownership.iter_owned(vault_root, on_skip=on_skip, include_relations=True):
        path = Path(vault_root) / owned.rel
        if owned.ownership in (ownership.Ownership.PAGE, ownership.Ownership.RELATIONS):
            body = vault.read_disk_bytes_without_pinning(path)
            digest = hashlib.sha256(body).hexdigest()
        else:
            body = None
            with open(path, "rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
        yield (
            owned,
            FileFact(
                digest, owned.stat.st_size if body is None else len(body), owned.stat.st_mtime_ns
            ),
            body,
        )


def schema_objects(conn: sqlite3.Connection) -> dict[str, str]:
    """Every named object in the main schema: name -> table, virtual, shadow, index or trigger."""
    kinds = dict(conn.execute("SELECT name, type FROM pragma_table_list WHERE schema = 'main'"))
    return {
        name: kinds.get(name, kind) if kind == "table" else kind
        for name, kind in conn.execute(
            "SELECT name, type FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY rowid"
        )
    }


def create_owner_schema(
    conn: sqlite3.Connection,
) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str]]:
    """Create the lexical, graph, references, then inbound-link tables with their owners' DDL; return what each created.

    The lineage tables outside the owner object come first and are no part of what it returns: they survive a
    rollback, so a later migration finds them and must neither refuse nor drop them.
    """
    sensitivity_lineage.create_outside_tables(conn)
    before = schema_objects(conn)
    lexstore.create_catalogue_schema(conn)
    lexstore.create_browse_index(conn)  # store-only: a sidecar shares the catalogue DDL above
    middle = schema_objects(conn)
    # The store publishes nothing to independent readers, so it takes no capture tables or triggers.
    epistemic_graph.create_row_schema(conn, publication=False)
    graph_done = schema_objects(conn)
    memory_refs.create_identity_schema(conn)
    refs_done = schema_objects(conn)
    vault.create_inbound_schema(conn)
    page_admission.create_schema(conn)
    dependency_pass.create_schema(conn)
    name_mention_pass.create_schema(conn)
    unit_anchors.create_schema(conn)
    block_names.create_schema(conn)
    referrer_review.create_schema(conn)
    scope_sets.create_schema(conn)
    canonicity.create_schema(conn)
    sensitivity_lineage.create_schema(conn)
    after = schema_objects(conn)
    return (
        {n: t for n, t in middle.items() if n not in before},
        {n: t for n, t in graph_done.items() if n not in middle},
        {n: t for n, t in refs_done.items() if n not in graph_done},
        {n: t for n, t in after.items() if n not in refs_done},
    )


def stage(
    vault_root: Path, conn: sqlite3.Connection, expected: Path, *, revision: int = 1,
    live: sqlite3.Connection | None = None,
) -> Staged:
    """Load the exact bytes of every owned file into ``conn``, a staged store, and fill its tables.

    The one derivation of the files goes to a new database at ``expected``, which `verify_staged`
    compares with next. The graph, reference, inbound-link and admission tables are that derivation's
    rows; the lexical tables are the sidecar's rows, which `verify_staged` proves against it.

    ``live`` is the store that the rows will join. A file of a Source that was removed there is left out.
    """
    staged = Staged()
    if live is not None:
        removal.carry(live, conn)
    started = time.perf_counter()
    lexical, graph, refs, links = create_owner_schema(conn)
    staged.objects = {**lexical, **graph, **refs, **links}
    staged.lexical_tables = [n for n, t in lexical.items() if t in ("table", "virtual")]
    staged.graph_tables = [n for n, t in graph.items() if t in ("table", "virtual")]
    staged.refs_tables = [n for n, t in refs.items() if t in ("table", "virtual")]
    staged.link_tables = [n for n, t in links.items() if t in ("table", "virtual")]
    staged.derived_link_tables = _tables_created_by(
        vault.create_inbound_schema, page_admission.create_schema, scope_sets.create_schema
    )
    _load_files(vault_root, conn, staged, revision)
    # The files may have changed since the preflight walked them; the staged rows are what installs.
    refuse_case_twins(
        path for (path,) in conn.execute("SELECT path FROM store_pages UNION ALL SELECT path FROM store_binaries")
    )
    staged.timings["load_files_s"] = time.perf_counter() - started
    started = time.perf_counter()
    verify.derive_expected(vault_root, expected)
    staged.timings["derive_expected_s"] = time.perf_counter() - started
    started = time.perf_counter()
    staged.graph_sidecar = _graph_sidecar_drift(vault_root, expected, staged)
    staged.timings["graph_sidecar_s"] = time.perf_counter() - started
    started = time.perf_counter()
    staged.reference_sidecar = _reference_sidecar_drift(vault_root, expected, staged)
    staged.timings["reference_sidecar_s"] = time.perf_counter() - started
    started = time.perf_counter()
    _copy_sidecars(vault_root, conn, staged, expected)
    staged.timings["copy_sidecars_s"] = time.perf_counter() - started
    started = time.perf_counter()
    _derive_block_names(conn)
    if staged.projected_pages or staged.returned:
        _derive_from_stored_pages(vault_root, conn, expected, sorted({*staged.projected_pages, *staged.returned}))
    staged.timings["derive_links_s"] = time.perf_counter() - started
    return staged


def _tables_created_by(*creators: Callable[[sqlite3.Connection], None]) -> list[str]:
    """The tables and virtual tables that the owners' schema creators make, read from a scratch database."""
    with closing(sqlite3.connect(":memory:")) as scratch:
        for create in creators:
            create(scratch)
        return [n for n, t in schema_objects(scratch).items() if t in ("table", "virtual")]


def _derive_block_names(conn: sqlite3.Connection) -> None:
    """Derive the block-name rows from the staged catalogue; no sidecar holds them and no file is read."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        block_names.derive_catalogue(conn)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _derive_from_stored_pages(
    root: Path, staged: sqlite3.Connection, expected: Path, paths: list[str],
) -> None:
    """Replace affected projections on both sides using the same pinned canonical pages.

    A page with a relationships block loses the block's rows. A removed Source's file has no page and loses every row.
    """
    (filename,) = staged.execute("SELECT file FROM pragma_database_list WHERE name='main'").fetchone()
    with closing(sqlite3.connect(expected, isolation_level=None, uri=True)) as comparison:
        comparison.execute("ATTACH DATABASE ? AS canonical", (Path(filename).as_uri() + "?mode=ro",))
        for table in ("store_pages", removal.MARKERS, removal.KEYS):
            comparison.execute(f"CREATE TEMP VIEW {table} AS SELECT * FROM canonical.{table}")
        for target in (staged, comparison):
            target.execute("BEGIN IMMEDIATE" if target is staged else "BEGIN")
            try:
                # Lineage waits for the install, which derives it over every stored page and queues each
                # page that holds a class. Here only the staged side has its tables, so its queue entries
                # would be ones that the proof's side cannot derive.
                derive.rederive_pages(target, root, paths, include_relationships=False, include_lineage=False)
                target.execute("COMMIT")
            except BaseException:
                target.execute("ROLLBACK")
                raise


def _without_returned(vault_root: Path, conn: sqlite3.Connection, staged: Staged) -> Iterator[tuple]:
    """The vault's owned files without those of a removed Source, which ``staged.returned`` takes.

    Whether a relations file returned depends on its page, so such a file comes after every page.
    """
    files = snapshot(vault_root, staged.skipped.append)
    if not removal.present(conn):
        yield from files
        return
    relations = []
    for owned, fact, body in files:
        if owned.ownership is ownership.Ownership.RELATIONS:
            relations.append((owned, fact, body))
        elif removal.returned_file(conn, owned.rel, fact.sha256, body):
            staged.returned[owned.rel] = removal.file_keys(owned.rel, fact.sha256, body)
        else:
            yield owned, fact, body
    for owned, fact, body in relations:
        if removal.returned_file(conn, owned.rel, fact.sha256, body):
            staged.returned[owned.rel] = removal.file_keys(owned.rel, fact.sha256, body)
        else:
            yield owned, fact, body
    with recall_policy.held_pass(vault_root):
        unowned = [
            rel for path in lexstore.corpus_paths(vault_root)
            if ownership.classify(rel := vault.relative_posix(path, vault_root)) is ownership.Ownership.NONE
        ]
    for rel in unowned:
        try:
            body = vault.read_disk_bytes_without_pinning(vault_root / rel)
        except OSError:
            continue
        sha256 = hashlib.sha256(body).hexdigest()
        if removal.returned_file(conn, rel, sha256, body):
            staged.returned[rel] = removal.file_keys(rel, sha256, body)


def _refuse_unaccounted_blocks(vault_root: Path, paths: Iterable[str]) -> dict[str, str]:
    """Refuse a page whose relationships block the move could not take over, before anything is staged or stored.

    It returns the out-of-date pages and the paths that account for their blocks.
    Few file-mode vaults hold a block, so the relations files are read only when a page has one. Staging asks
    the same question of the bytes that it loads. A page that cannot be read here meets that step's own refusal.
    """
    blocks: dict[str, bytes] = {}
    for rel in paths:
        if ownership.is_markdown(rel):
            try:
                body = vault.read_disk_bytes_without_pinning(Path(vault_root) / rel)
            except OSError:
                continue
            _, rendered = relationship_files.authored_page(rel, body)
            if rendered:
                blocks[rel] = rendered
    return relationship_files.require_accounted(
        blocks, _portable_relationships(vault_root), lambda rel: (Path(vault_root) / rel).is_file())


def _pages_indexed_with_a_block(vault_root: Path) -> set[str]:
    """The pages whose text in the word index shows a relationships block, found without a read of any page.

    The index can be absent or behind, and it leaves out text that search does not read, so this can miss a page.
    """
    marker = relationship_files.BLOCK_MARKER.decode()
    try:
        with closing(sqlite3.connect(f"{lexstore.lexical_path(vault_root).as_uri()}?mode=ro", uri=True)) as sidecar:
            return {rel for (rel,) in sidecar.execute(
                "SELECT p.path FROM tri JOIN pages p ON p.rowid = tri.rowid WHERE tri MATCH ?", (f'"{marker}"',))}
    except sqlite3.Error:
        return set()


def _portable_relationships(vault_root: Path) -> Iterator[relationships.BoundRelationship]:
    for owned in ownership.iter_owned(vault_root, include_relations=True):
        if owned.ownership is ownership.Ownership.RELATIONS:
            decoded = relationship_files.parse(
                vault.read_disk_bytes_without_pinning(Path(vault_root) / owned.rel).splitlines(keepends=True))
            sources = {unit.id: unit for unit in decoded.units}
            targets = {unit.id: unit for unit in decoded.target_units}
            for edge in decoded.relationships:
                yield relationships.BoundRelationship(
                    edge, sources[edge.source_unit_id], targets.get(edge.target_unit_id or ""))


def _load_files(vault_root: Path, conn: sqlite3.Connection, staged: Staged, revision: int) -> None:
    page_witnesses: dict[str, str] = {}
    blocks: dict[str, bytes] = {}
    sources: list[str] = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        for owned, fact, body in _without_returned(vault_root, conn, staged):
            if owned.ownership is ownership.Ownership.RELATIONS:
                assert body is not None
                decoded = relationship_files.parse(body.splitlines(keepends=True))
                if ownership.relation_source(owned.rel) != decoded.source:
                    raise OpError("INVALID_RELATIONS_FILE", "a relations file names a different source")
                relationship_files.restore(conn, decoded, revision=revision)
                sources.append(decoded.source)
                staged.relation_files[owned.rel] = (fact, decoded.revision)
                if decoded.canonical_sha256 is not None:
                    page_witnesses[decoded.source] = decoded.canonical_sha256
                continue
            if body is not None:
                canonical, rendered = (
                    relationship_files.authored_page(owned.rel, body) if ownership.is_markdown(owned.rel)
                    else (body, b"")
                )
                if rendered:
                    blocks[owned.rel] = rendered
                if canonical != body:
                    staged.projected_pages[owned.rel] = fact
                sha256 = fact.sha256 if canonical == body else hashlib.sha256(canonical).hexdigest()
                conn.execute(
                    "INSERT INTO store_pages(path, body, sha256, size, frontmatter_json, revision, mtime_ns) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        owned.rel,
                        canonical,
                        sha256,
                        len(canonical),
                        frontmatter_json(canonical),
                        revision,
                        fact.mtime_ns,
                    ),
                )
                staged.pages += 1
            else:
                conn.execute(
                    "INSERT INTO store_binaries(path, sha256, size, revision) VALUES (?, ?, ?, ?)",
                    (owned.rel, fact.sha256, fact.size, revision),
                )
                staged.binaries += 1
        canonicity.converge(conn, origin="unknown")
        staged.stale_blocks = relationship_files.require_accounted(blocks, (
            bound for source in sources for bound in relationships.outgoing_on(conn, source)
        ), lambda rel: conn.execute("SELECT 1 FROM store_pages WHERE path = ?", (rel,)).fetchone() is not None)
        relationship_files.validate_restored_types(vault_root, conn)
        if staged.relation_files:
            paths = conn.execute(
                relationship_files.recovery_endpoints(conn)
                + "SELECT e.path, p.sha256 FROM endpoints e JOIN store_pages p ON p.path=e.path ORDER BY e.path"
            )
            while batch := paths.fetchmany(read.KEYS_PER_QUERY):
                relationship_files.validate_restored_projection(
                    conn,
                    [path for path, digest in batch
                     if ownership.is_markdown(path) and page_witnesses.get(path) != digest],
                    staged.projected_pages, page_witnesses,
                )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _graph_row_tables(staged: Staged) -> list[str]:
    """The graph tables whose rows derive from the files; the owner names the stamp table."""
    return [name for name in staged.graph_tables if name not in epistemic_graph.BUILD_STAMP_TABLES]


def _graph_sidecar_state(vault_root: Path) -> str | None:
    """Why the graph sidecar is not at this release's schema version, or None when it is."""
    return _sidecar_state(epistemic_graph.sidecar_path(vault_root), "graph_meta", epistemic_graph.SCHEMA_VERSION)


def _graph_sidecar_drift(vault_root: Path, expected: Path, staged: Staged) -> SidecarDrift:
    """How the graph sidecar's rows differ from the derivation in ``expected``, taken instead.

    Staging takes no graph row from that sidecar, so one that is absent, at another schema version or unreadable is
    reported as not compared and never refuses. A vault that moves inside an update always has the last release's.
    One that was not compared gives staging no stamp either, so this reads the stamps as well.
    """
    if (state := _graph_sidecar_state(vault_root)) is not None:
        return SidecarDrift(
            not_checked=f"the graph index is {state}, not at version {epistemic_graph.SCHEMA_VERSION}"
        )
    path = epistemic_graph.sidecar_path(vault_root)
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as sidecar:
            tables = _graph_row_tables(staged)
            # An older file-mode sidecar has no unit-link or unit-category projection. Stage those tables
            # from the fresh derivation and compare the graph rows the old sidecar holds.
            present = schema_objects(sidecar)
            for optional in ("graph_unit_links", epistemic_graph.UNIT_CATEGORIES):
                if optional not in present and optional in tables:
                    tables.remove(optional)
            for stamps in epistemic_graph.BUILD_STAMP_TABLES:
                sidecar.execute(f"SELECT key, value FROM {stamps}").fetchall()
            return SidecarDrift(verify.compare_tables(sidecar, expected, only=tables).differences)
    except sqlite3.Error as error:
        return SidecarDrift(not_checked=f"the graph index could not be read: {type(error).__name__}: {error}")


def _reference_sidecar_drift(vault_root: Path, expected: Path, staged: Staged) -> SidecarDrift:
    """How the reference sidecar's rows differ from the derivation in ``expected``, taken instead.

    Staging takes no row from that sidecar, so one that is absent, at another schema version or
    unreadable is reported as not compared and never refuses.
    """
    path = memory_refs.sidecar_path(vault_root)
    if (state := _sidecar_state(path, "ref_meta", memory_refs.SCHEMA_VERSION)) is not None:
        return SidecarDrift(
            not_checked=f"the reference index is {state}, not at version {memory_refs.SCHEMA_VERSION}"
        )
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as sidecar:
            return SidecarDrift(
                verify.compare_tables(sidecar, expected, only=staged.refs_tables).differences
            )
    except sqlite3.Error as error:
        return SidecarDrift(
            not_checked=f"the reference index could not be read: {type(error).__name__}: {error}"
        )


def _copy_sidecars(
    vault_root: Path, conn: sqlite3.Connection, staged: Staged, expected: Path
) -> None:
    """Copy each table's rows and row ids as they are into the staged database.

    The graph row tables come from the derivation, not the graph sidecar: the sidecar can keep an
    unchanged page's edges to a target that has since left the catalogue, when the path that removed
    the target did not derive its linkers again, and a copy would carry them into the store. The
    derivation's row ids keep a page's edges in the order of one write. The reference, inbound-link
    and admission rows come from the same derivation, so staging reads the files for rows once and
    needs no reference sidecar.
    """
    lexical_sidecar = lexstore.lexical_path(vault_root)
    graph_stamped = staged.graph_sidecar.not_checked is None
    sources = [
        (
            lexical_sidecar if lexical_sidecar.is_file() else expected,
            staged.lexical_tables,
        ),
        (expected, [*_graph_row_tables(staged), *staged.refs_tables, *staged.derived_link_tables]),
    ]
    if graph_stamped:
        sources.append((
            epistemic_graph.sidecar_path(vault_root),
            [name for name in staged.graph_tables if name in epistemic_graph.BUILD_STAMP_TABLES],
        ))
    sources = tuple(sources)

    def copy() -> None:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for path, tables in sources:
                # A read-only connection of its own: ATTACH would parse the graph sidecar's publication
                # triggers against this schema.
                with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as source:
                    for table in tables:
                        _copy_table(conn, source, table)
            if not lexical_sidecar.is_file():
                lexstore.stamp_catalogue_schema(conn)
            if not graph_stamped:
                conn.execute(
                    "INSERT OR REPLACE INTO main.graph_meta(key, value) VALUES ('schema_version', ?)",
                    (str(epistemic_graph.SCHEMA_VERSION),),
                )
            # The stamp table stays the sidecar's when a current one exists: the schema stamp and instance that
            # readers key on are no derivation's. Only the registry stamps move to the derivation of
            # the rows. A cold build seeds them from the files' own derivation context.
            for key, value in epistemic_graph.graph_registry_stamps(vault_root):
                conn.execute(
                    "INSERT OR REPLACE INTO main.graph_meta(key, value) VALUES (?, ?)", (key, value)
                )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    _copy_rows_without_triggers(conn, staged, copy)


def _copy_rows_without_triggers(conn: sqlite3.Connection, staged: Staged, copy) -> None:
    """Run ``copy`` with the owners' triggers dropped, then restore them with the owners' DDL and prove they match.

    A trigger would rewrite the revision and stamp rows that the copy carries.
    """
    for name, kind in staged.objects.items():
        if kind == "trigger":
            conn.execute(f'DROP TRIGGER "{name}"')
    copy()
    create_owner_schema(conn)
    if {n: t for n, t in schema_objects(conn).items() if n in staged.objects} != staged.objects:
        raise OpError(
            "VAULT_STORE_SCHEMA_DRIFT",
            "the owners' schema did not recreate the objects it first created",
        )


def _copy_table(conn: sqlite3.Connection, source: sqlite3.Connection, table: str) -> None:
    names = [f'"{row[1]}"' for row in conn.execute(f'PRAGMA main.table_info("{table}")')]
    (without_rowid,) = conn.execute(
        "SELECT wr FROM pragma_table_list WHERE schema='main' AND name=?", (table,),
    ).fetchone()
    if not without_rowid:
        names.insert(0, "rowid")
    columns = ", ".join(names)
    marks = ", ".join("?" * len(names))
    # The owners' DDL seeds a few stamp rows; the sidecar's own replace them.
    conn.execute(f'DELETE FROM main."{table}"')
    rows = source.execute(f'SELECT {columns} FROM "{table}"')
    while batch := rows.fetchmany(_COPY_BATCH):
        conn.executemany(f'INSERT INTO main."{table}"({columns}) VALUES ({marks})', batch)


def verify_staged(
    conn: sqlite3.Connection, expected: Path, work: Path
) -> tuple[verify.Comparison, list[str]]:
    """Compare each staged table with the derivation in ``expected``, then project the pages."""
    comparison = verify.compare_tables(conn, expected)
    expected.unlink()
    return comparison, verify.projection_differences(conn, work / "projection")


def preflight(
    vault_root: Path, *, cell_admitted: bool = False, creates_store: bool = False, while_serving: bool = False,
) -> dict:
    """Refuse a vault that cannot enter store mode; otherwise count what a migration would take. It takes no lease.

    Check platform support, the release capability, the lease, the store, the current
    mode, the vault marker and the sidecars before staging any changes. ``creates_store`` is for a
    caller that creates an absent collection store before it moves the pages, so its absence is no refusal.
    ``while_serving`` is for a plan that requests wait for: it reads only the pages whose indexed text shows a
    relationships block, and the move, which runs these checks again before it changes anything, reads each page.
    """
    admission.require_owner(vault_root, "store-mode migrate")
    if platform_refusal := capability.vault_store_migration_platform_refusal():
        raise OpError(
            platform_refusal,
            "store-mode migration is not yet supported on Windows",
            "Keep using this vault in file mode. Windows migration support follows NTFS acceptance.",
        )
    if not capability.vault_store_enabled():
        raise OpError(
            "VAULT_STORE_NOT_RELEASED",
            f"this release has not enabled {capability.VAULT_STORE_V1}, so no vault enters store mode",
            "Use a release that enables store mode.",
        )
    # A cell migrates only in cell-init, on its upgrade hold's key, and only where this build ships the Cloud step.
    if cloud_cell.cloud_mode_enabled() and not (cell_admitted and capability.vault_store_cloud_enabled()):
        raise OpError(
            "VAULT_STORE_CLOUD_CELL", "a Cloud cell does not enter store mode with this command"
        )
    availability.require_supported_lease()
    if reason := source_erasure.still_needed(vault_root):
        raise OpError(
            "VAULT_STORE_SOURCE_ERASURE_IN_USE",
            f"{reason}, and store mode cannot erase a captured Source yet, so the vault stays in file mode",
            "Finish each started erasure and leave EVERMATTER_SOURCE_ERASURE_POLICY without enabled systems, "
            "or keep this vault in file mode.",
        )
    if not creates_store and not connection.store_path(vault_root).is_file():
        raise OpError(
            "VAULT_STORE_NEEDS_COLLECTION_STORE",
            "this vault has no collection store, and the step that moves the pages creates none",
            "Run `evermatter store-mode migrate --apply` with a --why, which creates the store first.",
        )
    if mode.store_mode_active(vault_root):
        raise OpError("VAULT_STORE_ALREADY_ACTIVE", "this vault is already in store mode")
    # Its replica says another state root holds the store: a second migration would fork the pages.
    availability.require_no_store_elsewhere(vault_root)
    availability.require_no_governance_catalog(vault_root)
    cold_sidecars = _require_sidecars(vault_root)
    skipped: list[ownership.Skipped] = []
    listed = list(ownership.iter_owned(vault_root, on_skip=skipped.append))
    _refuse_partial_walk(skipped)
    owned = Counter(file.ownership for file in listed)
    refuse_case_twins(
        file.rel for file in listed
        if file.ownership in (ownership.Ownership.PAGE, ownership.Ownership.BINARY)
    )
    indexed = _pages_indexed_with_a_block(vault_root) if while_serving else None
    stale_blocks = _refuse_unaccounted_blocks(vault_root, (
        file.rel for file in listed
        if file.ownership is ownership.Ownership.PAGE and (indexed is None or file.rel in indexed)
    ))
    report = {
        "pages": owned[ownership.Ownership.PAGE],
        "binaries": owned[ownership.Ownership.BINARY],
        "skipped": _skipped_report(skipped),
    }
    if cold_sidecars:
        report["cold_build"] = {
            "sidecars": sorted(cold_sidecars),
            "apply": "derives these index rows from the files"
            + ("; unit revisions start fresh" if "lexical" in cold_sidecars else ""),
        }
    if stale_blocks:
        report["relations_blocks_out_of_date"] = _stale_blocks_report(stale_blocks)
    if waiting := file_collections_notice(vault_root):
        report["file_collections"] = waiting
    # The dry run derives nothing, so it cannot say how far the graph or reference sidecar trails the files.
    report["graph_sidecar"] = {
        "checked": False,
        "apply": "stages the graph tables from the files, so an absent, older or stale graph index does not refuse "
        "it, and reports how many rows it differed by, or that it was not checked",
    }
    report["reference_sidecar"] = {
        "checked": False,
        "apply": "stages the reference tables from the files, so an absent or stale reference index "
        "neither refuses nor fails it, and reports how many rows it differed by, or that it was not checked",
    }
    if queued := queued_graph_work(vault_root):
        # Not a refusal: apply drains this queue before it stages, so the dry run only says so.
        report["queued_graph_work"] = {
            **queued,
            "apply": "drains this queue for a bounded time before it stages, "
            "and goes on if it stops early",
        }
    return report


def refuse_case_twins(paths: Iterable[str]) -> None:
    """Refuse with ``CASE_COLLISION`` a vault whose paths hold a case twin: the first pairs, a count of the rest, the fix.

    The store keeps one spelling for each case key on every platform, so a vault that holds two
    spellings of one key cannot enter store mode. The names that two spellings share are the whole
    reason: ``Straße.md`` and ``STRASSE.md`` fold to one key although they are two names, and the
    store refuses them as it would ``a.md`` and ``A.md``. A pair in the trash counts too: the store
    holds trashed pages as pages, projects them, and recovers them to their old paths.
    """
    from ..vault_portability import case_twins

    twins = case_twins(paths)
    if not twins:
        return
    shown = "; ".join(
        f"{'folders' if twin.is_folder else 'files'} {' and '.join(repr(name) for name in twin.spellings)}"
        for twin in twins[:mode.CASE_TWINS_SHOWN]
    )
    more = f", and {len(twins) - mode.CASE_TWINS_SHOWN} more" if len(twins) > mode.CASE_TWINS_SHOWN else ""
    pairs = "pair" if len(twins) == 1 else "pairs"
    raise MigrationRefusal(
        "CASE_COLLISION",
        f"this vault holds {len(twins)} case twins that store mode cannot keep apart ({shown}{more})",
        "Merge each pair of folders with the path-variants preview and apply, and rename each pair of "
        "files by hand, since path-variants merges folders only. A pair under `_trash/` counts too: "
        "recover the entry you still need and rename it, or remove by hand the trash entry you no longer "
        "need. Then run the migration again. The vault stays in file mode.",
        journal_reason=(f"The vault has {len(twins)} {pairs} of names that differ only by case. "
                        f"{PRIVATE_MOVE_PREFLIGHT}"),
    )


def queued_graph_work(vault_root: Path) -> dict | None:
    """The graph repair that a stopped file-mode service left queued, or None. Read-only.

    A cold-started service holds graph repair in `.deferred-index.sqlite` until its startup proof
    clears, so a service that stops early leaves the sidecar behind the files with the work still owed.
    """
    receipts, oldest = deferred_index.graph_queue_age(vault_root)
    whole_vault = deferred_index.graph_full_rebuild_pending(vault_root) is not None
    if not receipts and not whole_vault:
        return None
    return {
        "receipts": receipts,
        "oldest_age_seconds": None if oldest is None else round(oldest, 1),
        "whole_vault_rebuild": whole_vault,
    }


def catch_up_graph_work(vault_root: Path) -> dict | None:
    """Drain the queued graph repair into the sidecar before staging, as far as it goes in time.

    Staging takes the graph rows from the files and a rollback rebuilds the graph, so nothing the
    drain misses reaches the store or the file mode a rollback restores. It never refuses: it only
    keeps queued work out of the graph sidecar drift that the apply reports, so that count names
    sync defects. The offline owner holds the writer lease and this process never set the service's
    startup gate, so the drain publishes. Passes repeat while any clears a receipt.
    """
    queued = queued_graph_work(vault_root)
    if queued is None:
        return None
    started = time.monotonic()
    passes: int | str
    try:
        passes, stopped = _drain_graph_work(vault_root, started)
    except Exception as error:  # noqa: BLE001 - the catch-up never refuses; the result names why it stopped, not a traceback
        passes, stopped = "unknown", f"the catch-up failed with {type(error).__name__}: {error}"
    return {
        **queued,
        "passes": passes,
        "left": _or_unknown(lambda: deferred_index.graph_queue_age(vault_root)[0]),
        "stopped": stopped,
        "graph_current": _or_unknown(lambda: graph_state.is_current(vault_root)),
        "seconds": round(time.monotonic() - started, 2),
    }


def _drain_graph_work(vault_root: Path, started: float) -> tuple[int, str]:
    """Drain passes until the queue empties, the time runs out or passes stop clearing receipts."""
    if not freshness.recall_is_live(vault_root, "vault"):
        # A fresh process has no live recall projection, and the drain declines every receipt
        # without one; a service's watcher is what makes it live, and this process runs none.
        epistemic_graph.EpistemicGraphIndex(vault_root).publish_recall_projection()
    passes = stalled = 0
    while deferred_index.graph_queue_pending(vault_root):
        if time.monotonic() - started >= CATCH_UP_SECONDS:
            return passes, f"{CATCH_UP_SECONDS:.0f} seconds passed"
        try:
            cleared = index_sync.drain_graph_work(vault_root)
        except Exception as error:  # noqa: BLE001 - a failed pass ends the catch-up; the result names its cause, not a traceback
            return passes, f"a pass failed with {type(error).__name__}: {error}"
        passes += 1
        stalled = 0 if cleared else stalled + 1
        if stalled >= CATCH_UP_STALLED_PASSES:
            return passes, f"{stalled} passes in a row cleared nothing"
        if stalled:
            time.sleep(CATCH_UP_RETRY_SECONDS)
    return passes, "the queue drained"


def _or_unknown(read: Callable[[], object]) -> object:
    """A report field that a failed read shows as "unknown", never as a value it did not read."""
    try:
        return read()
    except Exception:  # noqa: BLE001 - the field reports the failure as unknown; the catch-up never refuses
        return "unknown"


def _stale_blocks_report(matches: dict[str, str]) -> dict[str, object]:
    pages = list(matches)[:20]
    return {"count": len(matches), "pages": pages, "matched_paths": {page: matches[page] for page in pages}}


def _skipped_report(skipped: list[ownership.Skipped]) -> dict[str, int]:
    return dict(Counter(item.reason.value for item in skipped))


def file_collections_notice(vault_root: Path) -> dict | None:
    """The file collections that stay in files through the switch, and the operation that moves them after it.

    A notice, not a refusal: `collections migrate` moves every collection or none, so one blocked collection
    would keep the vault in file mode, and the service's import moves each one after the switch.
    """
    from ..collection_store import cutover
    from ..collection_store import preflight as collection_preflight

    after = f"After the switch, {cutover.FILE_COLLECTION_REMEDY}."
    try:
        _, pending, _ = collection_preflight.candidates(vault_root)
    except OpError as error:
        # Another state root's fence hides the ownership proof; the service's first start here takes it over.
        return {"outcome": "the file collections waiting in files are unknown", "checked": False,
                "reason": str(error), "next": after}
    if not pending:
        return None
    return {
        "outcome": f"{len(pending)} file collection(s) stay in files through the switch",
        "waiting": [manifest.path for manifest in pending],
        "next": after,
    }


def _require_sidecars(vault_root: Path) -> frozenset[str]:
    """Refuse an unusable present lexical sidecar; return the sidecars that staging builds cold.

    A fresh vault or an export moved to a fresh machine can have no prior index. The migration
    then derives those rows from the files, and lexical unit revisions start fresh. A lexical sidecar
    that exists but cannot be read or is at another schema still refuses, because silently
    discarding its unit revisions would rewrite references the owner cannot see. The graph sidecar
    holds nothing that the files do not give, so one in any such state is built cold.
    """
    cold = set() if _graph_sidecar_state(vault_root) is None else {"graph"}
    state = _sidecar_state(lexstore.lexical_path(vault_root), "meta", lexstore.SCHEMA_VERSION)
    if state == "missing":
        cold.add("lexical")
    elif state is not None:
        raise OpError(
            "VAULT_STORE_SIDECAR_NOT_READY",
            f"the lexical index is {state}, not at version {lexstore.SCHEMA_VERSION}",
            "Start the service once so that it builds the indexes, stop it, then run this command again.",
        )
    return frozenset(cold)


def _sidecar_state(path: Path, table: str, wanted: int) -> str | None:
    """Why a sidecar is not at its schema version (missing, unreadable, unstamped or at version N), or None when it is."""
    if not path.is_file():
        return "missing"
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as sidecar:
            row = sidecar.execute(
                f"SELECT value FROM {table} WHERE key = 'schema_version'"
            ).fetchone()
    except sqlite3.Error as error:
        return f"unreadable ({type(error).__name__}: {error})"
    if row is None:
        return "without a version stamp"
    if str(row[0]) == str(wanted):
        return None
    return f"at version {row[0]}"


def dry_run(vault_root: Path) -> dict:
    """What the owner's migration would do, from the preflight alone: no lease, no staging and nothing written."""
    root = Path(vault_root).resolve()
    creates = not connection.store_path(root).is_file()
    return {"status": "dry-run", **preflight(root, creates_store=creates), "creates_collection_store": creates}


def _sidecar_report(drift: SidecarDrift) -> dict:
    """What the apply says of a sidecar: the rows that differed and the first keys, or that it was not checked and why."""
    if drift.not_checked is not None:
        return {"checked": False, "reason": drift.not_checked}
    return {
        "checked": True,
        "differing_rows": sum(difference.rows for difference in drift.differences),
        "tables": {
            difference.table: {"rows": difference.rows, "keys": list(difference.keys)}
            for difference in drift.differences
        },
    }


def apply_route(
    vault_root: Path, *, why: str, aliases_from: Path | None = None, cell_admitted: bool = False,
) -> dict:
    """Move the vault's pages into the store as the offline owner, or refuse and leave them in files.

    ``cell_admitted`` is cell-init's admission: the cell's upgrade hold carries a migrate key.
    """
    if not isinstance(why, str) or not why.strip():
        raise ValueError("a store-mode migration needs a reason")
    root = Path(vault_root).resolve()
    notice = preflight(root, cell_admitted=cell_admitted).get("file_collections")
    result = admission.store_mode_route(
        root,
        "store-mode migrate",
        lambda session, token, writer: _cutover(root, session, token, writer, why=why, aliases_from=aliases_from),
    )
    refresh_review_advice(root, result)
    # What the replica says once the hand-back ran: "store" means that a file-mode start on another
    # state root now refuses.
    return {**result, "vault_marker": marker.read_replica(root).state,
            **({"file_collections": notice} if notice else {})}


def refresh_review_advice(root: Path, result: dict) -> None:
    """Refresh existing review state after an offline mode change, outside its mutation guard."""
    from .. import due_state
    from . import read

    started = time.monotonic()
    try:
        # Persisted review fingerprints must name the canonical owner after either mode change.
        # Recompute outside the mutation critical section, after the mode change commits.
        with read.request_snapshot(root):
            if (due_state.load(root) or {}).get("role_state"):
                due_state.reconcile(root)
    except Exception as error:  # noqa: BLE001 - advisory refresh cannot undo a committed mode change
        # The transition protocol fixes this outcome independently of the committed mode change.
        result["review_advice"] = {"state": "refresh_failed"}
        result.setdefault("warnings", []).append(
            "The mode change committed. Run maintain_memory(mode='reconcile') to refresh review advice."
        )
        result.setdefault("diagnostics", {})["review_advice"] = {
            "error": type(error).__name__, "reason": str(error),
        }
    result.setdefault("timings", {})["review_advice_s"] = round(time.monotonic() - started, 3)

def _cutover(root: Path, session, token, writer, *, why: str, aliases_from: Path | None = None) -> dict:
    """Stage, verify, then install under the lease; the report carries each phase's seconds."""
    state_dir = state_paths.ensure_vault_state_dir(root)
    remove_stale_staging(root)
    if authority.pending_create(writer.connection) is not None:
        raise OpError(
            "VAULT_STORE_COLLECTION_OPERATION_PENDING",
            "a collection store operation is still pending; finish it before entering store mode",
        )
    _require_no_other_claim(root, writer)
    # The report compares the graph sidecar with the files, so the repair that a stopped service
    # left queued goes in first, and the count names only what the sync missed.
    caught_up = catch_up_graph_work(root) if _graph_sidecar_state(root) is None else None
    # Only the word index holds the unit revisions, so staging copies its rows. The proof below refuses a vault whose
    # index is behind the files, as a stop right after a save leaves it, or holds rows of an earlier release without
    # their body offset. No operator repairs a hosted cell by hand, so both go in first. An absent index is built cold.
    # The index is opened anew: a handle that this process already holds can name the place of an earlier state root.
    if lexstore.lexical_path(root).is_file():
        lexstore.LexicalStore(root).refresh(repair_legacy_structure=True)
    revision = _next_revision(writer.connection)
    # An activation that died before its commit left the id and no mode row; this run records the id again and goes on.
    resumed = state_migration.VAULT_STORE_COMPATIBILITY_ID in (
        state_migration.recorded_descriptor_ids(root) or ()
    )
    timings: dict[str, float] = {}
    restored_aliases = 0
    with tempfile.TemporaryDirectory(prefix=STAGING_PREFIX, dir=state_dir) as scratch:
        work = Path(scratch)
        expected = work / "expected.sqlite"
        with connection.staging_store(work / "staged.sqlite") as conn:
            # Private to this run: `_install` copies the rows in one durable transaction, and
            # `remove_stale_staging` drops what a crash leaves. Syncing each DDL statement only costs time.
            conn.execute("PRAGMA synchronous=OFF")
            staged = stage(root, conn, expected, revision=revision, live=writer.connection)
            timings.update(staged.timings)
            _refuse_partial_walk(staged.skipped)
            started = time.perf_counter()
            comparison, unprojected = verify_staged(conn, expected, work)
            timings["verify_s"] = time.perf_counter() - started
            if aliases_from is not None and not comparison.differences and not unprojected:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    restored_aliases = alias_portability.restore(root, conn, aliases_from)
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
        if comparison.differences or unprojected:
            tables = ", ".join(difference.table for difference in comparison.differences)
            journal_reason = "The verification found differences. Nothing was installed."
            if tables:
                journal_reason += f" The differing tables are {tables}."
            if unprojected:
                journal_reason += f" The store could not reproduce {len(unprojected)} page(s)."
            raise MigrationRefusal(
                "VAULT_STORE_VERIFICATION_FAILED",
                "the staged rows do not equal what the files derive; nothing was installed. "
                + "; ".join(difference.describe() for difference in comparison.differences)
                + (
                    f"; {len(unprojected)} page(s) do not project to their bytes, e.g. {', '.join(unprojected[:5])}"
                    if unprojected
                    else ""
                ),
                (
                    "The search index is behind the files, as a service that "
                    "stopped early leaves it. Run `evermatter maintain --reconcile`, which rebuilds "
                    "the search index from the files, and run this command again once its result "
                    "shows lexical_status current."
                    if comparison.differences
                    else "The store cannot reproduce the named pages' bytes, so keep this vault "
                    "in file mode and report those pages."
                ),
                details={
                    "tables": [difference.describe() for difference in comparison.differences],
                    "unprojected": unprojected[: verify.KEYS_REPORTED],
                },
                journal_reason=journal_reason + " Run the owner's move in a private terminal for details.",
            )
        started = time.perf_counter()
        _install(
            root, session, token, writer, work / "staged.sqlite", staged, revision=revision, why=why
        )
        timings["install_s"] = time.perf_counter() - started
    return {
        "status": "migrated",
        "resumed_interrupted_activation": resumed,
        "revision": revision,
        "pages": staged.pages,
        "binaries": staged.binaries,
        **({"returned_files_of_removed_sources": len(staged.returned)} if staged.returned else {}),
        "skipped": _skipped_report(staged.skipped),
        "verified_tables": len(comparison.tables),
        **({"unit_aliases_restored": restored_aliases} if aliases_from is not None else {}),
        "graph_sidecar": _sidecar_report(staged.graph_sidecar),
        "reference_sidecar": _sidecar_report(staged.reference_sidecar),
        **({"relations_blocks_out_of_date": _stale_blocks_report(staged.stale_blocks)} if staged.stale_blocks else {}),
        **({"graph_catch_up": caught_up} if caught_up else {}),
        "timings": {name: round(seconds, 2) for name, seconds in timings.items()},
    }


def remove_stale_staging(root: Path) -> None:
    """Remove the private directories that a run killed in the middle left in the vault's state directory."""
    for leftover in state_paths.ensure_vault_state_dir(root).glob(f"{STAGING_PREFIX}*"):
        shutil.rmtree(leftover, ignore_errors=True)


def _next_revision(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
    return 1 if row is None else int(row[0]) + 1


def _refuse_partial_walk(skipped: Iterable[ownership.Skipped]) -> None:
    unreadable = [item.rel for item in skipped if item.reason is ownership.SkipReason.UNREADABLE]
    if unreadable:
        raise MigrationRefusal(
            "VAULT_STORE_WALK_INCOMPLETE",
            f"{len(unreadable)} path(s) could not be read, so the store would miss files, e.g. {', '.join(unreadable[:5])}",
            "Make them readable, then run this command again.",
            journal_reason=f"The move could not read {len(unreadable)} file(s). {PRIVATE_MOVE_PREFLIGHT}",
        )


def _install(
    root: Path,
    session,
    token,
    writer,
    staged_path: Path,
    staged: Staged,
    *,
    revision: int,
    why: str,
) -> None:
    """Install staged rows after recording the mode and schema required to read them.

    A refusal or a kill before the commit leaves the store without its mode row, which is file mode, whatever
    the id says. A failure that leaves no store-mode row withdraws the claim and, once the store
    holds no claim, drops the id, so the owner sees a clean refusal. A claim that could not be
    withdrawn keeps the id: the interrupted activation then names the rerun and the rollback, which
    drops it.
    """
    authority_check = lambda: session.require(token)  # noqa: E731 - the one closure both id calls share
    # A store already created on this schema may never have needed the upgrade guard.
    state_migration.record_collection_store_schema(root, authority_check=authority_check)
    state_migration.record_vault_store_compatibility(
        root, authority_check=authority_check, active=True
    )
    claimed = None
    before: dict[str, str] = {}
    try:
        before, claimed = _record_claim(root, writer)
        _require_published(root, session, token, writer, claimed)
        with closing(sqlite3.connect(f"{staged_path.as_uri()}?mode=ro", uri=True)) as source:
            with writer.handle.transaction() as conn:
                _install_rows(root, conn, source, staged, revision=revision, why=why)
    except BaseException:
        if not _store_row_says_store(writer.connection):
            if claimed is not None:
                with suppress(Exception):
                    _withdraw(root, writer, before, claimed)
            if _holds_no_claim(writer):
                with suppress(Exception):
                    state_migration.record_vault_store_compatibility(
                        root, authority_check=authority_check, active=False
                    )
        raise


def _holds_no_claim(writer) -> bool:
    """Whether this store carries no claim of this root: unreadable counts as carrying one."""
    try:
        return marker.CLAIM_KEY not in marker.read_meta(writer.connection)
    except sqlite3.Error:
        return False


def _require_no_other_claim(root: Path, writer) -> None:
    """Merge the replica under the lease and refuse while another root's store claim stands.

    The preflight's check is the fast refusal, before the lease. This one holds for two roots that
    both passed it: the lease serialises them, so the second merges the first's claim and refuses
    before it stages anything. A wrong refusal costs the owner the other root's rollback or release.
    """
    try:
        with writer.handle.transaction() as tx:
            marker.require_free(tx, root)
    except marker.HeldElsewhere as held:
        raise availability.elsewhere_error(held.order) from None


def _record_claim(root: Path, writer) -> tuple[dict[str, str], marker.Decision]:
    """Record this root's store claim in its own store; return the keys as they were, and the claim.

    A root that installs first and publishes at the hand-back can lose the race: another root that
    migrates meanwhile publishes its claim, and both then hold the vault's pages. So the claim goes
    first, in the transaction that merges the replica and refuses another root's claim.
    """
    try:
        with writer.handle.transaction() as tx:
            before = marker.read_meta(tx)
            return before, marker.record(tx, root)
    except marker.HeldElsewhere as held:
        raise availability.elsewhere_error(held.order) from None


def _require_published(root: Path, session, token, writer, claimed: marker.Decision) -> None:
    """Publish the claim and read it back from the replica; refuse before any row if it is absent.

    It prevents an install whose claim no other root can see: that root would migrate too and both
    would hold the pages. A wrong refusal costs the owner a rerun once the publication works.
    """
    published = admission.publish_current_epoch(session, writer, token)
    shown = marker.read_replica(root).order.decision
    if shown is None or shown.id != claimed.id:
        # A publication that finished but left no claim in the replica has no reason to report.
        cause = (
            "the publication finished, but the replica still does not show the claim"
            if published.status == "published"
            else f"the publication did not finish: {published.reason or published.status}"
        )
        raise OpError(
            "VAULT_STORE_CLAIM_NOT_PUBLISHED",
            f"the vault replica does not carry this root's store claim, so nothing was installed "
            f"({cause})",
            "Fix what the publication reports, then run this command again.",
        )


def _withdraw(root: Path, writer, before: dict[str, str], claimed: marker.Decision) -> None:
    """Take back a claim whose install failed, so a refused migration leaves no claim behind.

    A claim that no readable replica carries is undone as it was, and a replica that cannot be read
    counts as not carrying it: a ``file`` decision over a claim that nobody saw would outrank the
    claim that another root makes next. One that the replica carries is superseded by a ``file``
    decision, because another root may have merged it already.
    """
    shown = marker.read_replica(root)
    seen = shown.readable and (
        shown.order.decision is not None and shown.order.decision.id == claimed.id
    )
    with writer.handle.transaction() as tx:
        if seen:
            marker.clear(tx, root)
        else:
            marker.restore(tx, before)


def _install_rows(
    root: Path,
    conn: sqlite3.Connection,
    source: sqlite3.Connection,
    staged: Staged,
    *,
    revision: int,
    why: str,
) -> None:
    present = sorted(set(schema_objects(conn)) & set(staged.objects))
    if present:
        raise OpError(
            "VAULT_STORE_OBJECTS_EXIST",
            f"the store already holds {len(present)} of the tables store mode creates, e.g. {', '.join(present[:5])}",
        )
    lexical, graph, refs, links = create_owner_schema(conn)
    if {**lexical, **graph, **refs, **links} != staged.objects:
        raise OpError(
            "VAULT_STORE_SCHEMA_DRIFT",
            "the owners' schema differs from the one that was staged and proved",
        )

    def copy() -> None:
        for table in (
            *staged.lexical_tables,
            *staged.graph_tables,
            *staged.refs_tables,
            "store_pages",
            "store_binaries",
            "store_unit_ids",
            *staged.link_tables,
            "store_relationships",
            "store_relationship_history",
        ):
            _copy_table(conn, source, table)

    _copy_rows_without_triggers(conn, staged, copy)
    # The staged store has no keys of its own: the install keys the copied paths in the same transaction.
    path_keys.fill(conn)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    pages = _recheck_files(root, source, staged)
    conn.executemany(
        "INSERT INTO store_manifest(path, sha256, size, mtime_ns, revision) VALUES (?, ?, ?, ?, ?)",
        [(rel, fact.sha256, fact.size, fact.mtime_ns, revision) for rel, fact in pages],
    )
    if staged.projected_pages:
        conn.execute(
            "UPDATE store_manifest SET canonical_sha256 = p.sha256 FROM store_pages AS p "
            "WHERE store_manifest.path = p.path AND store_manifest.sha256 != p.sha256"
        )
    conn.executemany(
        "INSERT INTO store_manifest(path,sha256,size,mtime_ns,revision) VALUES (?,?,?,?,?)",
        [(rel, fact.sha256, fact.size, fact.mtime_ns, base)
         for rel, (fact, base) in staged.relation_files.items()],
    )
    conn.execute(
        relationship_files.recovery_endpoints(conn) +
        "INSERT INTO store_projection_queue(path,revision,operation,from_path,queued_at)"
        " SELECT e.path,?,'write',NULL,? FROM endpoints e"
        " JOIN store_pages p ON p.path=e.path", (revision, now),
    )
    conn.execute(
        relationship_files.recovery_endpoints(conn) +
        "INSERT INTO store_derivation_queue(path,revision,operation,queued_at)"
        " SELECT e.path,?,'derive',? FROM endpoints e"
        " JOIN store_pages p ON p.path=e.path", (revision, now),
    )
    derivation.fill_claims(conn)
    # The page's mtime is the manifest's: both come from the recheck, which is the last read before the commit.
    conn.execute(
        "UPDATE store_pages SET mtime_ns = "
        "(SELECT mtime_ns FROM store_manifest WHERE store_manifest.path = store_pages.path)"
    )
    conn.executemany(
        "INSERT INTO store_mode_objects(name, type) VALUES (?, ?)", list(staged.objects.items())
    )
    conn.execute(
        "INSERT INTO store_mode(id, mode, revision, changed_at, release) VALUES (1, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET mode = excluded.mode, revision = excluded.revision, "
        "changed_at = excluded.changed_at, release = excluded.release",
        (mode.STORE_MODE, revision, now, __version__),
    )
    conn.execute(
        "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) "
        "VALUES (?, NULL, 'migrate', ?, NULL, ?, ?)",
        (revision, Origin.MIGRATION.value, why, now),
    )
    rederive.record_derived_from_files(conn, revision)
    for keys in staged.returned.values():
        removal.note_returned(conn, keys)
    # Lineage is derived from the installed rows, so migration leaves it settled.
    sensitivity_lineage.rebuild(conn, root)


def _recheck_files(root: Path, source: sqlite3.Connection, staged: Staged) -> list[tuple[str, FileFact]]:
    """Read every owned file again and refuse when any differs from the staged bytes; return the pages' facts."""
    stored = dict(
        source.execute(
            "SELECT path, sha256 FROM store_pages UNION ALL SELECT path, sha256 FROM store_binaries"
        )
    )
    stored.update((rel, fact.sha256) for rel, fact in staged.projected_pages.items())
    stored.update((rel, fact.sha256) for rel, (fact, _) in staged.relation_files.items())
    changed, seen, pages = [], set(), []
    for owned, fact, _ in snapshot(root):
        seen.add(owned.rel)
        if (removal.PAGE, fact.sha256) in staged.returned.get(owned.rel, ()):
            continue
        if stored.get(owned.rel) != fact.sha256:
            changed.append(owned.rel)
        elif owned.ownership is ownership.Ownership.PAGE:
            pages.append((owned.rel, fact))
    changed.extend(sorted(set(stored) - seen))
    if changed:
        raise OpError(
            "VAULT_STORE_FILES_CHANGED",
            f"{len(changed)} file(s) changed after they were read, so nothing was installed, e.g. "
            f"{', '.join(changed[: verify.KEYS_REPORTED])}",
            "Run this command again once nothing writes to the vault.",
        )
    return pages


def _store_row_says_store(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("SELECT mode FROM store_mode WHERE id = 1").fetchone()
    except sqlite3.Error:
        return False
    return row is not None and row[0] == mode.STORE_MODE

"""Complete canonical collection ownership and whole-result read validation."""

from __future__ import annotations

import copy
import inspect
import json
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from itertools import zip_longest
from pathlib import Path
from types import MappingProxyType

from .. import collection_profiles, held_fs, request_budget, state_migration, state_paths, vault
from .. import structured_collections as collections
from ..kbdir import managed_join, managed_root_rel
from ..planning_values import PlanningValues
from . import authority, connection, legacy_originals, schema, tokens


def unavailable():
    from ..cli_ops import OpError

    return OpError("COLLECTION_STORE_UNAVAILABLE", "collection ownership is unavailable", "Retry shortly.")


def unadmitted():
    """The refusal of collections that this folder has only as a replica, on a host without a coordinator."""
    from ..cli_ops import OpError

    return OpError(
        "COLLECTION_STORE_UNAVAILABLE",
        "This folder is a copy, so its Records and Plans are not open on this computer yet.",
        "Set the lease settings if this vault has a configured coordinator. Otherwise run "
        "`evermatter store-mode release --dry-run`, which names the command that opens them here.")


def _manager(root):
    from ..writer_lease import active_manager, get_manager
    from .runtime import _SERVED, _SERVING

    runtime = _SERVING.get(Path(root).resolve())
    return active_manager() or (runtime.manager if runtime is not None else _SERVED.get(Path(root).resolve())) or get_manager()


def layer_folders():
    """The vault-relative folder of each profile's placement layer: what lies below one is the collection store's."""
    return tuple(managed_join(profile.placement_layer) for profile in collection_profiles.PROFILES.values())


#: The portable keys of `layer_folders`, with the folder name and the profiles object they were read from.
_LAYER_ROOTS: tuple[str, object, tuple[str, ...]] = ("", None, ())


def _layer_roots():
    """`layer_folders` as portable keys, read again only when the folder name or the profiles change.

    The profiles are an immutable mapping of frozen profiles, so their identity names their value.
    """
    global _LAYER_ROOTS
    kb, profiles = managed_root_rel(), collection_profiles.PROFILES
    cached = _LAYER_ROOTS
    if cached[0] != kb or cached[1] is not profiles:
        cached = (kb, profiles, tuple(collections._portable_path_key(folder) for folder in layer_folders()))
        _LAYER_ROOTS = cached
    return cached[2]


def relevant(path, *, ancestors=False):
    """Profile placement proves disjoint knowledge without consulting collection SQL."""
    if path is None:
        return True
    key = collections._portable_path_key(str(path).replace("\\", "/").strip("/"))
    return any(key == root or key.startswith(root + "/") or ancestors and
               (not key or root.startswith(key + "/")) for root in _layer_roots())


def enrollment(root):
    """Trusted host placement and enrollment, never a generated declaration."""
    directory = state_paths.vault_state_dir(root)
    manifest = state_migration._load_manifest(directory, vault_root=root)
    if manifest is not None and state_migration.manifest_status(manifest) != "complete":
        raise unavailable()
    recorded = frozenset() if manifest is None else frozenset(manifest["descriptors"])
    owned = recorded & state_migration._store_owned_ids()
    return (str(Path(root).resolve()), str(directory), tuple(sorted(owned))), owned


@dataclass(frozen=True)
class TitleIndex:
    names: tuple[str, ...]
    matches: Mapping[str, tuple[str, ...]]
    revisions: tuple[tuple[str, ...], ...]
    #: Records collections by the vault's title key (NFC and case-folded as a page title is): (id, manifest path, title).
    #: SQL matches by `casefold` above; a pack's collision check reads this one, which follows how the vault names a page.
    records: Mapping[str, tuple[tuple[str, str, str], ...]] = field(default_factory=lambda: MappingProxyType({}))
    #: Each Records collection's top-level link fields by collection id, from the same parse, so routing can tell a
    #: query that shows a link value before its read starts (`runtime.records_snapshot_exit`).
    records_links: Mapping[str, frozenset[str]] = field(default_factory=lambda: MappingProxyType({}))


# These keys identify the canonical snapshot, including a replica newly adopted at the same head.
_TITLE_STAMP = (schema.META_STORE_ID, schema.META_INSTANCE_ID, schema.META_STORE_HEAD_HASH)
_DECLARATION_IDS = "c.collection_id,c.manifest_path,c.source_path,c.layout,m.manifest_hash"
_DECLARATION_ROWS = ("FROM collections c LEFT JOIN collection_manifests m ON m.collection_id=c.collection_id "
                     "AND m.manifest_version=c.manifest_version ORDER BY c.collection_id")


@dataclass(frozen=True)
class Proof:
    binding: tuple
    marker: dict | None
    admitted: frozenset[str] = frozenset()
    titles: TitleIndex | None = field(default=None, compare=False, repr=False)
    title_stamp: tuple[str | None, ...] = field(default=(), compare=False, repr=False)

    def titled_records(self, title):
        """Records collections by exact title from the declarations that this proof already parsed."""
        return () if self.titles is None else self.titles.records.get(vault.title_key(title), ())

    def unadmitted_titled(self, title) -> tuple[dict, ...]:
        """The entries that carry ``title`` but are not admitted, as while a create or an import has not finished."""
        if self.titles is None or len(self.admitted) == len(self.entries):
            return ()
        key = vault.title_key(title)
        carried = {row[0] for row, name in zip(self.titles.revisions, self.titles.names, strict=True)
                   if vault.title_key(name) == key}
        return tuple(entry for entry in self.entries
                     if entry["collection_id"] in carried - self.admitted)

    def titles_at(self, conn, *, check) -> TitleIndex | None:
        """The title index of this reader's declarations, including after a row-only commit."""
        if self.titles is None:
            return None
        current = dict(conn.execute("SELECT key,value FROM store_meta WHERE key IN (?,?,?)", _TITLE_STAMP))
        stamp = tuple(current.get(key) for key in _TITLE_STAMP)
        # Without a transaction head, only the declaration revisions prove reuse.
        if stamp == self.title_stamp and stamp[-1] is not None:
            return self.titles
        if stamp[:2] != self.title_stamp[:2]:
            return None
        revisions = conn.execute(f"SELECT {_DECLARATION_IDS} {_DECLARATION_ROWS}")
        for expected, actual in zip_longest(self.titles.revisions, revisions):
            check()
            if expected != actual:
                return None
        return self.titles

    @property
    def entries(self):
        return () if self.marker is None else self.marker["collections"]

    def selected(self, root, selector):
        return None if self.marker is None else authority.selected_entry(root, self.marker, selector)

    def records_link_fields(self, collection_id) -> frozenset[str] | None:
        """The top-level link fields of the Records collection this proof parsed; None when it parsed no such one."""
        return None if self.titles is None else self.titles.records_links.get(collection_id)

    def owner(self, root, path, *, ancestors=False):
        if self.marker is None:
            return None
        reference = collections._reference_key(Path(root), path)
        path = reference or path
        if not relevant(path, ancestors=ancestors):
            return None
        # An unkeyed path takes the public route, which refuses it exactly as before.
        owner = (authority._owned_entry_for_key(self.marker, reference) if reference
                 else authority.owned_entry(root, self.marker, path))
        if owner is None and ancestors:
            key = collections._portable_path_key(path).rstrip("/")
            owner = next((entry for entry in self.entries if any(
                collections._portable_path_key(region).startswith(key + "/") or not key
                for region, _ in authority._owned_regions(entry))), None)
        return owner


#: The parse of each unchanged declaration namespace, newest last. A vault holds one live namespace per
#: fence generation, so sixteen slots also cover a revision in flight and the staging roots that
#: portability reads; a miss costs one parse.
_PARSED_MAX = 16
_PARSED: OrderedDict = OrderedDict()
_PARSED_LOCK = threading.Lock()


def declarations(root, conn, *, generation=1, check=None):
    """Validate the complete immutable declaration namespace, also at verified ingestion boundaries."""
    marker, declared, _titles = _indexed_declarations(root, conn, generation=generation, check=check)
    return marker, declared


def _indexed_declarations(root, conn, *, generation=1, check=None):
    sid = conn.execute("SELECT value FROM store_meta WHERE key=?", (schema.META_STORE_ID,)).fetchone()[0]
    if check is not None:
        check()
        if conn.execute("SELECT 1 FROM collections ORDER BY collection_id LIMIT 1 OFFSET ?",
                        (collections._MAX_DISCOVERY_CANDIDATES,)).fetchone() is not None:
            # A retry cannot shrink the catalogue, so this bound has the code discovery's own bound uses.
            raise collections.CollectionError("COLLECTION_DISCOVERY_LIMIT", "too many collection manifests to inspect")
    candidates = conn.execute(f"SELECT {_DECLARATION_IDS},m.manifest_text {_DECLARATION_ROWS}")
    rows = candidates.fetchall() if check is None else _bounded_rows(candidates, check)
    if any(text is None or tokens.manifest_hash(text) != digest for _cid, _path, _source, _layout, digest, text in rows):
        raise unavailable()
    # Every call rereads and rechecks the rows, so a re-proof still sees any change; only the parse of
    # text that matched its hash is reused, across requests. Each caller gets its own marker. A Planning
    # manifest's parse reads the vocabulary overlay, so a hit also needs the overlay it read to be current.
    revisions = tuple(row[:-1] for row in rows)  # Keep the identities and hashes, without retaining manifest bodies.
    key = (str(root), managed_root_rel(), sid, generation, revisions)
    planning_values = PlanningValues(root, server_side=True)
    with _PARSED_LOCK:
        cached = _PARSED.get(key)
        if cached is not None:
            _PARSED.move_to_end(key)
    if cached is not None and planning_values.matches(cached[2]):
        marker, declared, _overlay, titles = cached
    else:
        marker, declared, titles = _declarations(root, sid, rows, revisions, generation, planning_values, check=check)
        with _PARSED_LOCK:
            _PARSED[key] = (marker, declared, planning_values.dependency, titles)
            _PARSED.move_to_end(key)
            while len(_PARSED) > _PARSED_MAX:
                _PARSED.popitem(last=False)
    return copy.deepcopy(marker), declared, titles


def _bounded_rows(candidates, check):
    from ..query_engine.runtime import PROFILES

    max_bytes = PROFILES["records"]["max_temp_bytes"]
    rows, size = [], 0
    for row in candidates:
        check()
        text = row[-1]
        length = len(text.encode()) if text is not None else 0
        size += length
        if length > collections._MAX_MANIFEST_BYTES or size > max_bytes:
            raise unavailable()
        rows.append(row)
    return rows


def _declarations(root, sid, rows, revisions, generation, planning_values, *, check=None):
    entries, declarations = [], []
    names, matches, records, records_links = [], {}, {}, {}
    # Ownership is caller-independent; vocabulary admission can itself require this unfinished proof.
    for cid, path, source, layout, _digest, text in rows:
        if check is not None:
            check()
        manifest = collections.parse_manifest_bytes(root, path, text.encode(), planning_values=planning_values)
        if (manifest.collection_id, manifest.storage.source,
                authority.store_layout(manifest.storage.strategy)) != (cid, source, layout):
            raise unavailable()
        entries.append(authority.marker_entry(cid, path, sid, manifest.semantic_profile, source, layout))
        names.append(manifest.title)
        matches.setdefault(manifest.title.casefold(), []).append(cid)
        if manifest.semantic_profile == collection_profiles.RECORDS_PROFILE.name:
            records.setdefault(vault.title_key(manifest.title), []).append((cid, path, manifest.title))
            records_links[cid] = frozenset(link.path[0] for link in collections.declared_links(manifest.schema))
        # Row saves advance the manifest's audit head without changing namespace ownership.
        declarations.append((cid, path, source, layout, manifest.semantic_profile))
    marker = authority.parse_marker(root, json.dumps({
        "version": 2, "mode": "store", "default_authority": "file", "store_id": sid,
        "authority_epoch": 1, "collection_store_fence": {"capability": "collections-store-v1",
        "generation": generation}, "collections": entries,
    }), check=check)
    titles = TitleIndex(tuple(names), MappingProxyType({title: tuple(ids) for title, ids in matches.items()}), revisions,
                        MappingProxyType({key: tuple(found) for key, found in records.items()}),
                        MappingProxyType(records_links))
    return marker, tuple(declarations), titles


_MUTATION_FENCES: ContextVar[dict | None] = ContextVar("collection_ownership_mutation_fences", default=None)


@contextmanager
def mutation_fence_scope():
    """Reuse coordinator fences for one invocation, while local ownership decisions stay live."""
    # A fence transition revokes the token that commit validates live; declarations cannot use this cache.
    token = _MUTATION_FENCES.set({})
    try:
        yield
    finally:
        _MUTATION_FENCES.reset(token)


def _coordinator_fence(client):
    cached = _MUTATION_FENCES.get()
    if cached is None:
        return client.collection_store_fence()
    if client not in cached:
        cached[client] = client.collection_store_fence()
    return cached[client]


def _canonical(root, conn, placement, recorded, *, private=False, restored=None, manager=None, status=None,
               check=None, empty_only=False):
    if check is not None:
        check()
    intent = None
    if check is not None or empty_only:
        if conn.execute("SELECT 1 FROM store_meta WHERE key=?", (authority.PENDING_CREATE,)).fetchone():
            if empty_only:
                return None
            intent = authority.pending_create(conn)
            if intent["kind"] != authority.CREATE:
                # A migration or an export moves collections between authorities, which a bounded read cannot prove.
                raise unavailable()
    if empty_only and (private or recorded):
        # A nonempty store keeps per-path admission. It needs no declaration scan for this shortcut.
        if conn.execute("SELECT 1 FROM collections LIMIT 1").fetchone():
            return None
    if empty_only:
        # The preflight needs the binding and lineage, even on an empty enrolled store.
        meta = dict(conn.execute(
            "SELECT key,value FROM store_meta WHERE key IN (?, ?, ?, ?)",
            (schema.META_STORE_ID, schema.META_INSTANCE_ID, schema.META_COMMIT_SEQ, schema.META_LINEAGE),
        ))
    else:
        meta = legacy_originals.metadata(conn)
    sid, instance = meta[schema.META_STORE_ID], meta[schema.META_INSTANCE_ID]
    if check is None and not empty_only:
        intent = authority.pending_create(conn)
    active = False
    fence = None
    required = None
    if (recorded or restored is not None
            or intent is not None and (intent["kind"] == authority.EXPORT and intent.get("verified")
                                      or intent["kind"] == authority.MIGRATE and not private)):
        from ..writer_lease import CollectionStoreFenceState
        from . import admission, snapshot

        manager = manager or _manager(root)
        if manager.client is None:
            raise unavailable() if restored is None else unadmitted()
        if private:
            fence = _coordinator_fence(manager.client)
        else:
            # Status replaces the fence read; its coordinator transaction can contend briefly.
            status = manager.client.status() if status is None else status
            required = status.collection_store_head
            if required is not None:
                fence = CollectionStoreFenceState(status.required_collection_store_capability, True,
                                                  required.store_id, status.collection_store_fence_generation)
            else:
                fence = _coordinator_fence(manager.client)
                if ((status.required_collection_store_capability is not None
                     and status.required_collection_store_capability != fence.capability)
                        or (status.collection_store_fence_generation is not None
                            and status.collection_store_fence_generation != fence.generation)
                        or not fence.enrolled and status.required_collection_store_capability is not None):
                    raise unavailable()
        active = fence.enrolled and fence.store_id == sid
        if not fence.enrolled:
            if empty_only and fence.generation:
                # Proving retirement reads the export. Leave it to the path checks.
                return None
            from .export import completed_retirement_binding

            completed = completed_retirement_binding(root, manager.client, sid, fence=fence)
            if completed is not None:
                return Proof((placement, sid, instance, "exported", completed), None)
            if not private and intent is not None and intent["kind"] == authority.EXPORT:
                retired = manager.client.retired_collection_store_fence()
                expected = authority.parse_marker(root, intent["expected_marker"])
                if (retired.store_id != sid or retired.generation != fence.generation
                        or expected["store_id"] != sid
                        or expected["collection_store_fence"]["generation"] != fence.generation):
                    raise unavailable()
                required = retired.collection_store_head
        if fence.enrolled and not active:
            raise unavailable()
        if required is not None and not admission.holds_head(
                conn, required, sid, instance, lineage=snapshot.validated_lineage(meta)):
            # Stale recovery declarations must not release a later collection as an ordinary file.
            # Readers retry relevant reads until sufficient recovery state arrives.
            raise unavailable()
    if not active and not private and intent is None and not recorded and restored is None:
        # An incidental dark preview database cannot enroll a file-only vault.
        return Proof((placement, None), None)
    marker, declared, titles = _indexed_declarations(
        root, conn, generation=1 if fence is None else max(1, fence.generation), check=check)
    if marker is None:
        if active or intent is not None:
            raise unavailable()
        return Proof((placement, None), None)
    entries = marker["collections"]
    if (not entries and not active and intent is None and restored is None
            and not (recorded & state_migration._COLLECTION_STORE_COMPATIBILITY_IDS)):
        # Only a collection-store enrolment backs an empty store; the page store's enrolment does not,
        # and a private read of an incidental empty file stays file-only.
        return Proof((placement, None), None)
    admitted = {entry["collection_id"] for entry in entries} if active or private else set()
    transition = None
    if intent is not None:
        authority.require_intent_binding(conn, intent)
        participants = authority.intent_collection_ids(intent)
        by_id = {entry["collection_id"]: entry for entry in entries}
        if participants - by_id.keys():
            raise unavailable()
        if intent["kind"] == authority.EXPORT:
            # Export retires the whole store; structural evidence admits none of its rows.
            admitted.clear()
        expected = authority.parse_marker(root, intent["expected_marker"]) if intent["expected_marker"] else None
        target = expected if intent["kind"] == authority.EXPORT else authority.parse_marker(root, intent["target_marker"])
        if target["store_id"] != sid:
            raise unavailable()
        for entry in target["collections"]:
            authority.require_declaration(target, entry, by_id.get(entry["collection_id"]))
        for item in intent["collections"]:
            entry = by_id.get(item["collection_id"])
            if entry is None or (entry["manifest_path"], entry["source_path"]) != (item["manifest_path"], item["source_path"]):
                raise unavailable()
        status = authority.intent_status(root, conn, intent)
        if status != "marker_admitted":
            admitted -= participants
        transition = (json.dumps(intent, sort_keys=True, separators=(",", ":")), status)
        if intent["kind"] == authority.MIGRATE and not private and not active:
            # Only an unchanged first pre-cut import leaves files authoritative; a wrong refusal costs a retry.
            if (not recorded and restored is None and expected is None
                    and participants == {entry["collection_id"] for entry in entries}
                    and "base_head" not in intent and "supersedes" not in intent and status == "pending"
                    and fence is not None and not fence.enrolled and required is None
                    and target["collection_store_fence"]["generation"] == fence.generation + 1):
                return Proof((placement, sid, instance, (fence.enrolled, fence.generation), declared, transition), None)
            raise unavailable()
    if restored is not None and not private and not active and not (
            intent is not None and intent["kind"] == authority.EXPORT and required is not None):
        # An unadmitted backup cannot grant file authority; relevant readers must retry adoption.
        raise unavailable()
    # An empty enrolled store records its head only after its first transaction.
    title_stamp = tuple(meta.get(key) for key in _TITLE_STAMP)
    return Proof((placement, sid, instance, None if fence is None else (fence.enrolled, fence.generation),
                  declared, transition), marker, frozenset(admitted), titles, title_stamp)


def _read_guard(manager, root, operation):
    """Every ownership read and its release hold the boundary as a request-driven collection read."""
    return manager.consistency_guard(root, operation=operation, holder_kind="collection-read")


@contextmanager
def read_snapshot(root):
    """Keep canonical data and its production ownership proof in the same read-only snapshot."""
    root = Path(root).resolve()
    with ExitStack() as stack:
        manager = _manager(root)
        stack.enter_context(_read_guard(manager, root, "collection_ownership_read"))
        try:
            placement, recorded = enrollment(root)
            path = connection.store_path(root)
            placement = (*placement, str(path.resolve()))
            restored = None
            if path.exists():
                reader = stack.enter_context(connection.reader_snapshot(path))
            else:
                from ..vault_portability import _checked_collection_replica_structure
                from . import replica

                verified = stack.enter_context(_checked_collection_replica_structure(
                    root, source_path=replica.replica_path(root)
                ))
                reader = verified.connection
                restored = legacy_originals.metadata(reader)
            proof = _canonical(root, reader, placement, recorded, restored=restored, manager=manager)
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError,
                collections.CollectionError, connection.CollectionStoreError, held_fs.HeldFsError, RuntimeError):
            raise unavailable() from None
        yield reader, proof


def resolve(root, *, conn=None, private=False, path=None, manager=None, check=None, empty_only=False):
    """Prove ownership before filtering candidates. With `empty_only`, decline if a bounded proof cannot settle it."""
    root = Path(root).resolve()
    try:
        placement, recorded = enrollment(root)
        path = connection.store_path(root) if path is None else Path(path)
        placement = (*placement, str(path.resolve()))
        if conn is not None:
            starts_snapshot = (check is not None or empty_only) and not conn.in_transaction
            if starts_snapshot:
                conn.execute("BEGIN")
            try:
                return _canonical(root, conn, placement, recorded, private=private, manager=manager, check=check,
                                  empty_only=empty_only)
            finally:
                if starts_snapshot:
                    conn.execute("ROLLBACK")
        if not path.exists():
            if check is not None:
                raise unavailable()
            from ..vault_portability import _checked_collection_replica_structure
            from . import replica

            source = replica.replica_path(root)
            if recorded:
                if empty_only:
                    # A restore or export can require verifying every declaration, outside the preflight's budget.
                    return None
                from .export import completed_retirement_binding

                manager = manager or _manager(root)
                if manager.client is None:
                    raise unavailable()
                completed = completed_retirement_binding(root, manager.client)
                if completed is not None:
                    return Proof((placement, "exported", completed), None)
            if source.is_file():
                if empty_only:
                    return None
                with _checked_collection_replica_structure(root, source_path=source) as verified:
                    reader = verified.connection
                    # Only the existing verifier's private snapshot reaches this restore admission assessment.
                    metadata = legacy_originals.metadata(reader)
                    return _canonical(root, reader, placement, recorded, restored=metadata, manager=manager)
            if recorded or authority.read_marker(root) is not None:
                raise unavailable()
            return Proof((placement, None), None)
        from .runtime import reader_pool

        status = None
        if recorded and not private:
            # A head is published only after its commit, so a snapshot that starts after this read holds it.
            manager = manager or _manager(root)
            if manager.client is None:
                raise unavailable()
            status = manager.client.status()
        # Ownership declarations use the unchanged metadata wire; payload reads still require the current schema.
        with connection.ownership_reader(path, reader_pool(root, path)) as reader:
            reader.execute("BEGIN")
            return _canonical(root, reader, placement, recorded, private=private, manager=manager, status=status,
                              check=check, empty_only=empty_only)
    except collections.CollectionError as error:
        if error.code == "COLLECTION_DISCOVERY_LIMIT":
            raise  # Only a request-bounded `check` read raises it, and no retry clears it.
        raise unavailable() from None
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError,
            connection.CollectionStoreError, held_fs.HeldFsError, RuntimeError):
        raise unavailable() from None


_READ: ContextVar[ReadScope | None] = ContextVar("collection_ownership_read", default=None)


class ReadScope:
    def __init__(self, root, *, initial=None, check=None, verify=None, records_snapshot=None,
                 snapshot_release=None, release_drain=None):
        # A decision set's resolution scope resolves the root once; `finish` proves it again.
        self.root = state_paths.resolved_vault_path(root, expanduser=False)
        # A proof the caller made earlier skips this scope's own; `finish` still proves again and compares.
        self.initial = initial
        self.check = check
        self.verify = verify
        self.records_snapshot = records_snapshot
        self.snapshot_release = snapshot_release
        # A snapshot read's wait for a store settlement, which its release runs before the receipt
        # append.
        self.release_drain = release_drain
        self.store_enrolled = False
        self.finished = False
        self._release_checked = False
        self._empty_only = False

    def proof(self, *, empty_only=False):
        if self.finished:
            raise unavailable()
        if self.initial is None:
            from .preview import bound_writer, production_bound

            if empty_only and self._empty_only:
                # The earlier probe left no proof, so this scope keeps the ordinary per-path decision.
                return None
            self._empty_only = empty_only
            writer = bound_writer(self.root)
            # A reader snapshot needs no boundary: `finish` re-proves the binding, and a torn or changed read
            # differs there. A bound writer's connection is shared with its transactions, so it keeps the guard.
            guard = (_read_guard(_manager(self.root), self.root, "collection_ownership_read")
                     if writer is not None and not isinstance(writer.handle, connection.SnapshotHandle)
                     else nullcontext())
            with guard:
                self.initial = resolve(self.root, conn=None if writer is None else writer.connection,
                    private=writer is not None and not production_bound(self.root),
                    path=writer.handle.path if writer is not None and not production_bound(self.root) else None,
                    check=self.check, empty_only=empty_only)
        return self.initial

    def prove_afresh(self):
        """Drop the proof made before a write that this call dispatched, so its answer is checked against the store
        as that write left it: a collection that the write created is a change of this call's own."""
        self.initial = None
        self.store_enrolled = False
        self._empty_only = False

    def finish(self):
        if self.finished:
            return
        self.finished = True
        self.require_release_current()

    def require_release_current(self):
        """Recheck the binding once, before a detached reader checks its contributors.

        A scope that never proved a binding has none to compare, and still runs its `verify`: a snapshot read's
        check that the lease did not move holds for a read that never asked who owns a path.
        """
        if self._release_checked or (self.initial is None and self.verify is None):
            return
        self._release_checked = True
        from .preview import bound_writer, production_bound

        check = self.records_snapshot.release_checkpoint() if self.records_snapshot is not None else None
        refusal = unavailable()
        try:
            # A lend starts with no transaction, and fresh placement bypasses the body's resolution memo,
            # so neither this proof nor the body's WAL snapshot is reused. The binding changes only under the
            # transition guards and each component is written atomically, so an equal re-read is an unchanged
            # binding: the equality check, not exclusion, is the proof, and an unrelated holder never refuses it.
            budget = request_budget.checking(check) if check is not None else nullcontext()
            with budget, state_paths.outside_resolution_scope(), state_paths.resolution_scope():
                if check is not None:
                    check()
                writer = bound_writer(self.root)
                private = writer is not None and not production_bound(self.root)
                current = None if self.initial is None else resolve(
                    self.root, private=private, path=writer.handle.path if private else None, check=self.check,
                    empty_only=self._empty_only,
                )
                unchanged = self.initial is None or (current is not None and current.binding == self.initial.binding)
                if unchanged and (self.verify is None or self.verify()):
                    if check is not None:
                        check()
                    return
                if not unchanged and self.verify is not None:
                    from .governance import _StaleQueryHistoryProjection

                    # A snapshot read whose binding moved, a new collection included, reads once
                    # more from a fresh pin under a fresh routing proof (`fresh_proof`), as for any
                    # changed release source. The old payload is withheld either way.
                    refusal = _StaleQueryHistoryProjection(
                        "COLLECTION_NOT_FOUND", "collection was not found",
                    )
        except request_budget.ReadBudgetExhausted:
            if check is None:
                raise
        except Exception as error:  # noqa: BLE001 - an unresolved final binding cannot release the earlier payload
            from .governance import _StaleQueryHistoryProjection

            # A move of the lease is its own retryable refusal, and a coordinator that did not answer names
            # itself; any other failure leaves the binding unproved.
            if (isinstance(error, _StaleQueryHistoryProjection)
                    or getattr(error, "code", None) in ("COLLECTION_STORE_BUSY", "QUERY_RELEASE_CHANGED",
                                                        "WRITER_COORDINATOR_UNAVAILABLE")):
                refusal = error
        writer = bound_writer(self.root)
        if writer is not None:
            # A projection decision kept in this scope, here or for the tenure's other readers, rests on the
            # binding that it could not prove again.
            writer.handle.release_cache.forget_projections()
        from ..governance import egress

        collector = egress._collector()
        if collector is not None:
            collector.discard_release_outcomes()
        raise refusal


@contextmanager
def read_scope(root, *, finalize=False, initial=None, check=None, verify=None, records_snapshot=None,
               snapshot_release=None, release_drain=None, own=False):
    """The ownership read scope of ``root``, reusing an enclosing one of the same vault.

    ``own`` opens a scope even inside an enclosing one: a store read on its own snapshot
    proves and finishes its own scope, and a reused scope would spend the enclosing
    command's one release recheck.
    """
    previous = _READ.get()
    if (not own and previous is not None
            and previous.root == state_paths.resolved_vault_path(root, expanduser=False)):
        if check is None or previous.check is not None:
            yield previous
            return
        # A scope nested in a snapshot read's (the title lookup asks for a `check` of its own)
        # keeps that read's lease check.
        verify = verify or previous.verify
        snapshot_release = snapshot_release or previous.snapshot_release
        release_drain = release_drain or previous.release_drain
    scope = ReadScope(root, initial=initial, check=check, verify=verify, records_snapshot=records_snapshot,
                      snapshot_release=snapshot_release, release_drain=release_drain)
    token = _READ.set(scope)
    try:
        yield scope
    finally:
        try:
            if finalize:
                scope.finish()
        finally:
            _READ.reset(token)


@contextmanager
def outside_read_scope():
    """Run a dispatched call as a request of its own, without the enclosing call's ownership read scope.

    A call that holds no writer boundary and dispatches its own keyed writes (`commands.invocation_dispatches_write`)
    reads ownership once, at its own preflight. A collection that one of its writes creates is not in that proof, so
    each dispatched call proves ownership afresh, as a direct call does.
    """
    token = _READ.set(None)
    try:
        with state_paths.outside_resolution_scope():
            yield
    finally:
        _READ.reset(token)


def fresh_proof(root):
    """Prove the binding again outside any read scope and resolution memo, to route a fresh try."""
    with state_paths.outside_resolution_scope(), state_paths.resolution_scope():
        return ReadScope(root).proof()


def current(root, *, conn=None, private=False):
    scope = _READ.get()
    if scope is not None and scope.root == state_paths.resolved_vault_path(root, expanduser=False):
        return scope.proof()
    if conn is None and not private:
        return ReadScope(root).proof()
    with _read_guard(_manager(root), root, "collection_ownership_read"):
        return resolve(root, conn=conn, private=private)


def owned(root, path, *, ancestors=False):
    if not relevant(path, ancestors=ancestors):
        return None
    return current(root).owner(root, path, ancestors=ancestors)


def file_only(root):
    """The global empty-policy shortcut requires a complete negative, recorded by the enclosing read."""
    try:
        scope = _READ.get()
        if scope is not None and scope.root != state_paths.resolved_vault_path(root, expanduser=False):
            scope = None
        if scope is not None and scope.initial is not None:
            return scope.initial.marker is None
        if scope is not None and scope.store_enrolled:
            return False
        _, recorded = enrollment(root)
        if recorded & state_migration._COLLECTION_STORE_COMPATIBILITY_IDS:
            if scope is not None:
                # False keeps the ordinary per-path decision, so the scope can keep it without a proof.
                scope.store_enrolled = True
            return False
        return current(root).marker is None
    except Exception:  # noqa: BLE001 - uncertainty retains the ordinary per-path decision
        return False


def routes_no_path(root):
    """Prove that every path keeps its file answer without reading the full declaration namespace."""
    try:
        with read_scope(root) as scope:
            proof = scope.proof(empty_only=True)
            return proof is not None and not proof.entries
    except Exception:  # noqa: BLE001 - uncertainty retains the ordinary per-path decision
        return False


def finish_read(root):
    scope = _READ.get()
    if scope is not None and scope.root == Path(root).resolve():
        scope.finish()


def reader(function=None, *, vault_root=None):
    """Own a whole-result scope only when the caller has no enclosing consumer scope."""
    if function is None:
        return lambda function: reader(function, vault_root=vault_root)
    first = next(iter(inspect.signature(function).parameters), None)

    @wraps(function)
    def read(*args, **kwargs):
        if vault_root is None and not args and first not in kwargs:
            return function(*args, **kwargs)
        root = vault_root if vault_root is not None else args[0] if args else kwargs[first]
        if root is None:
            return function(*args, **kwargs)
        previous = _READ.get()
        if previous is not None and previous.root == state_paths.resolved_vault_path(root, expanduser=False):
            return function(*args, **kwargs)
        with read_scope(root) as scope:
            try:
                result = function(*args, **kwargs)
            except BaseException:
                scope.finish()
                raise
            scope.finish()
            return result
    return read

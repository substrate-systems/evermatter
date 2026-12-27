"""Keep what this process states of the vault to the save core with each save, and state a part again when it is stale.

The core plans a save by what Python's registries, projections, files and decisions say, and it sees none of them change.
A part that is stated once too often costs time; a part that is stale gives another answer than Python would. So each
part has a basis here, the marks of all that it is read from, and a part whose marks moved is read again before the next
save. How a part is read stands with its form: `save_state_rows`, `save_state_entity_names`,
`save_state_notes`, `save_state_sources`, `save_state_evidence`.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import deque
from collections.abc import Callable, Collection, Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .vault_store.read import StoreSnapshot


#: Where a view keeps the files that the request walked.
_WALKED = ("save_state", "files")


def walk(root: Path) -> object:
    """Every Markdown file that the store does not own, with its stat; a value of its own when the tree has an alias."""
    from . import semantic_contract

    census = semantic_contract._disk_page_census(root)
    return object() if census is None else census


def _files(root: Path, view: StoreSnapshot) -> object:
    if _WALKED not in view.memo:
        view.memo[_WALKED] = walk(root)
    return view.memo[_WALKED]


def _collections(view: StoreSnapshot) -> tuple[object, ...]:
    """The collections of the store and their manifests. A commit that changes only rows moves nothing here."""
    return tuple(view.connection.execute(
        "SELECT c.collection_id, c.manifest_path, c.source_path, c.layout, m.manifest_hash FROM collections c"
        " JOIN collection_manifests m ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version"
        " ORDER BY c.collection_id"))


class _Declared:
    """The collections that declare which pages are theirs, and the marks of what says so.

    That is their manifests, which of them the due-state projection holds as they are now, whether one is still being
    set up, who may see them, and the pages that say how to write a row. A save moves none of it, so the marks name the
    store's last commit only while a collection could not be read or shown, or while there is no projection: the cause
    may be gone with any commit then.
    """

    def __init__(self) -> None:
        from . import save_state_notes as notes

        self._last = notes.Declared([], (), is_whole=False)

    def basis(self, root: Path, view: StoreSnapshot) -> tuple[object, ...]:
        from . import access, capture_method, kbdir
        from . import save_state_notes as notes
        from .collection_store import authority
        from .governance import policy
        from .vault_store import sensitivity_lineage
        from .vocabulary import registry

        collections, rows = _collections(view), notes.claims(root)
        stored = {manifest for _, manifest, *_ in collections}
        methods = {named: capture_method.locate(root, named) for named in self._last.methods}
        return (
            collections,
            rows and tuple((path, row.get("manifest_hash"), row.get("complete")) for path, row in rows.items()),
            None if rows is None or stored.issuperset(rows) else _files(root, view),
            authority.pending_create(view.connection) is None,
            policy.load(root).fingerprint, access._policy_state(root)[0],
            sensitivity_lineage.stamp(view.connection, sensitivity_lineage.PAGES_STAMP),
            tuple((named, path, path and _file(root, view, path)) for named, path in methods.items()),
            kbdir.managed_state(), registry.generation(),
            self._last.is_whole or (view.audit_point(), tuple(view.connection.execute(
                "SELECT collection_id, generation, updated_txn, audit_head FROM collections ORDER BY collection_id"))),
        )

    def read(self, root: Path, store: sqlite3.Connection) -> dict[str, object]:
        from . import save_state_notes as notes

        self._last = notes.declared(root)
        return notes.route(self._last.targets, notes.manifests(store))


def _filed(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """Which rows cite a page. The due-state projection says so, which follows a commit late, for Python's own answer
    too. A row that is kept in a file stands while the file does."""
    from . import due_state

    return due_state._projection_token(root), _collections(view), _files(root, view)


def _reviewed(root: Path, _view: StoreSnapshot) -> tuple[object, ...]:
    """What the owner decided about whole families of findings."""
    from . import due_state, review_state

    return (due_state._file_token(review_state.state_path(root)),)


def _editor(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """The files that an editor lists though no link leads to them, and which folder it opens."""
    from . import vault

    return vault._machinery_on_disk(root), vault._stored_machinery().at(root, view), vault.obsidian_uses_kb_root(root)


def _file(root: Path, view: StoreSnapshot, path: str) -> object:
    """The marks of one file: its row in the store, and its stat for a vault that keeps it on the disk."""
    from . import due_state
    from .governance import trusted_views

    stored = trusted_views.source(view.connection, "store_pages")
    row = view.connection.execute(f"SELECT sha256 FROM {stored} WHERE path = ?", (path,)).fetchone()  # noqa: S608
    return row, due_state._file_token(root / path)


def _new(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """Where and under which name a new page goes, and which Sources it may cite.

    A new folder takes the spelling of one that is there, so the names beside it are marks too.
    """
    from . import homes
    from . import save_state_notes as notes
    from .governance import policy

    held = homes.load(root)
    return (
        held.content_hash, held.findings, policy.load(root).fingerprint,
        tuple(notes.names_in(root, view, folder) for folder in notes.siblings(root)),
        notes.corrected(root), *_registries(root, view),
    )


def _listing(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """What the index pages say, and which pages they count."""
    from . import homes

    held = homes.load(root)
    return held.content_hash, held.findings, view.audit_point(), _files(root, view), *_registries(root, view)


class _Loose:
    """The pages that a link may name and that have no row: a file outside the store, or a stored page without one.

    To find those stored pages takes every page of the vault. Only a write to a page or to its row makes or ends one;
    the store's log names the first and the catalogue's change journal the second. So this keeps what it found, and
    looks again at the pages that the two name since. Where one of them does not reach that far, it looks at all.
    """

    def __init__(self) -> None:
        self._point: int = 0
        self._journal: Any = None
        self._found: dict[str, str] = {}

    def basis(self, root: Path, view: StoreSnapshot) -> tuple[object, ...]:
        from . import kbdir

        return _files(root, view), kbdir.managed_state(), tuple(sorted(self._stored(view).items()))

    def beside(self, root: Path, view: StoreSnapshot) -> tuple[object, ...]:
        return *_editor(root, view), *self.basis(root, view)

    def _stored(self, view: StoreSnapshot) -> dict[str, str]:
        from . import lexstore

        point, journal = view.audit_point(), lexstore._journal_position(view.connection)
        changed = self._changed(view, journal)
        if changed is None:
            self._found = self._among(view, None)
        else:
            kept = {path: digest for path, digest in self._found.items() if path not in changed}
            self._found = {**kept, **self._among(view, changed)}
        self._point, self._journal = point, journal
        return self._found

    def _changed(self, view: StoreSnapshot, journal: Any) -> frozenset[str] | None:
        from . import lexstore

        if journal is None or self._journal is None:
            return None
        pages, rows = view.pages_changed_since(self._point), lexstore._changed_paths(view.connection, self._journal, journal)
        return None if pages is None or rows is None else pages[1].union(rows)

    @staticmethod
    def _among(view: StoreSnapshot, paths: Collection[str] | None) -> dict[str, str]:
        """The stored pages without a row, with their digests: all of them, or those among ``paths``."""
        from .governance import trusted_views

        stored, rows = (trusted_views.source(view.connection, table) for table in ("store_pages", "pages"))
        within, bounds = ("", ()) if paths is None else (
            " AND path IN (SELECT value FROM json_each(?))", (json.dumps(sorted(paths)),))
        return dict(view.connection.execute(
            f"SELECT path, sha256 FROM {stored} AS page WHERE path LIKE '%.md'{within}"  # noqa: S608 - the store's own names
            f" AND NOT EXISTS (SELECT 1 FROM {rows} AS held WHERE held.path = page.path AND held.in_vault = 1)", bounds))


def _boundary(root: Path) -> str:
    """Which vocabulary a page of the vault belongs to, as text, since dicts are no marks."""
    from .governance import connector_boundary

    return json.dumps(connector_boundary.read_requirement(root), sort_keys=True)


def _registries(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """The vault's own vocabularies and projects and which pages have others, how its folders and its access policy are
    set, and which folder an editor opens."""
    from . import (
        access,
        kbdir,
        memory_schema,
        note_types,
        project_keys,
        relation_registry,
        semantic_language_registry,
        sensitivity_classes,
        source_taxonomy,
        vault,
        vocabulary_authority,
    )
    from .vocabulary import registry

    return (
        semantic_language_registry.load_registry(root),
        relation_registry.load_registry(root),
        source_taxonomy.load_taxonomy(root),
        note_types.Basis(root).keys(lambda _type: True),
        frozenset(sensitivity_classes.held_keys(root)),
        vocabulary_authority.VocabularyAuthority(root).runtime_status().mode,
        bool(memory_schema.load_saved_contracts(root)),
        access._policy_state(root)[0],
        kbdir.managed_state(),
        vault.obsidian_uses_kb_root(root),
        _file(root, view, project_keys.registry_relpath(root)),
        _boundary(root),
        registry.generation(),  # last, since each load above may move it
    )


def _scopes(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """The governance policy, and the instances of the registries that its scopes are bound to."""
    from .governance import connector_boundary, policy, scope_sets
    from .vocabulary import registry

    compiled = policy.load(root)
    basis = scope_sets.current_basis(root, compiled)
    return compiled.fingerprint, basis and (basis.epoch, basis.blocked), connector_boundary.read_requirement(root), registry.generation()


def _entities(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    from . import save_state_rows
    from .governance import trusted_views
    from .vocabulary import registry

    below, bounds = save_state_rows.entity_pages()
    stored = trusted_views.source(view.connection, "store_pages")
    pages = view.connection.execute(f"SELECT path, sha256 FROM {stored} WHERE {below}", bounds)  # noqa: S608 - its own names
    return tuple(pages), registry.generation()


def _entity_types(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """The types of Entities, the folder that they stand below, and which vocabulary a page of the vault belongs to."""
    from . import entity_types, kbdir
    from .vocabulary.registry import RegistryError

    try:
        # The types themselves: the registries' generation moves only once somebody loads them.
        types = entity_types.load_entity_types(root).fingerprint_value
    except RegistryError:
        types = None  # `save_state_entity_names.stated` then states none
    return types, kbdir.managed_state(), _boundary(root)


def _outside(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    return (_files(root, view),)


def _sources(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """The registries, and the policy, under which the answer about a page with classes says more than their names."""
    from .governance import policy

    return policy.load(root).fingerprint, *_registries(root, view)


def _source_folders(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    from . import save_state_sources

    return tuple(save_state_sources.on_disk(root))


def _listings(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """The pages below the folders of notes and entities, the index pages that list them, and how they are listed."""
    from . import entity_types, homes, indexes, save_state_sources

    # As text, since dicts are no marks.
    counted = json.dumps(save_state_sources.counted(root, view), sort_keys=True)
    owners = indexes._notes_owners(homes.load(root), root)
    return counted, _files(root, view), owners, entity_types.load_entity_types(root).fingerprint_value


def _evidence(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """The registries, the access policy, and where an original's bytes go."""
    from . import save_state_evidence

    return *save_state_evidence.marks(root), *_registries(root, view)


@dataclass(frozen=True)
class _Part:
    """One part of the state: under which name the core reads it, the marks of what it is read from, and how it is read."""

    owner: str
    name: str | None
    basis: Callable[[Path, StoreSnapshot], tuple[object, ...]]
    read: Callable[[Path, sqlite3.Connection], Any]
    #: The name by which a caller asks for it, where not each command that reads ``owner`` needs it.
    only_for: str | None = None


def _parts() -> tuple[_Part, ...]:
    from . import save_state_entity_names as names
    from . import save_state_evidence as evidence
    from . import save_state_notes as notes
    from . import save_state_originals as originals
    from . import save_state_rows as rows
    from . import save_state_sources as sources

    declared, loose = _Declared(), _Loose()
    return (
        _Part("inputs", None, _registries, lambda root, _store: rows.rules(root)),
        _Part("inputs", "policy", _scopes, lambda root, _store: rows.policy_scopes(root)),
        _Part("inputs", "entity_names", _entities, rows.entity_names),
        _Part("inputs", "entity_types", _entity_types, lambda root, _store: names.stated(root)),
        _Part("inputs", "loose_files", _outside, rows.loose_files),
        _Part("note", None, _registries, lambda root, _store: notes.rules(root)),
        _Part("note", "editor", _editor, lambda root, _store: notes.editor(root)),
        _Part("note", "loose", loose.basis, notes.loose),
        _Part("note", "has_torn_file", _outside, notes.has_torn_file),
        _Part("note", "routing", declared.basis, declared.read),
        _Part("note", "filed", _filed, notes.filed),
        _Part("note", "is_routing_off", _reviewed, lambda root, _store: notes.is_routing_off(root)),
        _Part("note", "new", _new, lambda root, _store: notes.new(root), only_for="new_page"),
        _Part("note", "listing", _listing, notes.listing, only_for="new_page"),
        _Part("source", None, _sources, lambda root, _store: sources.state(root)),
        _Part("source", "corrected", lambda root, _view: tuple(notes.corrected(root)),
              lambda root, _store: notes.corrected(root)),
        _Part("source", "others", loose.beside, sources.others),
        _Part("source", "on_disk", _source_folders, lambda root, _store: sources.on_disk(root)),
        _Part("source", "listed", _listings, sources.listed),
        _Part("source", "originals", originals.basis, lambda root, _store: originals.state(root)),
        _Part("evidence", None, _evidence, lambda root, _store: evidence.state(root)),
    )


#: The names of all parts.
OWNERS = ("inputs", "note", "new_page", "source", "evidence")


class Kept:
    """The state of one vault, each part of it as it was read when its marks last moved."""

    def __init__(self, vault_root: Path) -> None:
        from . import save_state_rows

        self._root = Path(vault_root)
        self._parts = _parts()
        self._held: dict[_Part, tuple[tuple[object, ...], Any]] = {}
        self._places = save_state_rows.Places(self._root)
        self._placed_by: object = None
        #: The pages that the core has asked for since the last state, which the next one is to have the places of.
        self._named: deque[str] = deque(maxlen=save_state_rows.Places.KEPT)
        self._lock = threading.Lock()

    def at(
        self, view: StoreSnapshot, owners: Collection[str] = OWNERS, asked: Iterable[str] = (), files: object = None,
    ) -> dict[str, dict[str, Any]]:
        """What the core reads under each of the names ``owners``, as the vault says it now.

        With ``new_page``, what makes a page and keeps the index pages goes with ``note``: it is read again after each
        commit, and a save of a remark reads none of it. ``asked`` are the pages whose places the core named as missing.
        ``files`` is what `walk` found for this save, where the save has asked already.
        Call it for a save, and after one, so that the next save waits less. What it returns stays as it is: a part that
        is read again later is a new value.
        """
        from . import save_state_notes, save_state_rows
        from .collection_store import connection
        from .vault_store import read

        if files is not None:
            view.memo[_WALKED] = files
        parts = [part for part in self._parts if (part.only_for or part.owner) in owners]
        stated: dict[str, dict[str, Any]] = {part.owner: {} for part in parts}
        store_path = connection.store_path(self._root)
        # Pinned, so that a part is read from the view that its marks are of, and opens the store no second time.
        with (
            self._lock, closing(connection.open_reader(store_path, governed=False)) as store,
            read.pinned(self._root, view),
        ):
            bases: dict[object, tuple[object, ...]] = {}
            for part in parts:
                # The marks first: what moves while the part is read then has it read again.
                if part.basis not in bases:
                    bases[part.basis] = part.basis(self._root, view)
                basis = bases[part.basis]
                if part not in self._held or self._held[part][0] != basis:
                    self._held[part] = basis, part.read(self._root, store)
                value = self._held[part][1]
                stated[part.owner].update(value if part.name is None else {part.name: value})
            if "note" in stated:
                stated["note"].update(save_state_notes.missing())
            if "inputs" in stated:
                if self._placed_by != bases[_registries]:
                    self._places.forget()
                    self._placed_by = bases[_registries]
                named = [self._named.popleft() for _ in range(len(self._named))]
                stated["inputs"]["places"] = self._places.at(store, [*named, *asked])
                # The marks are of ``view``, so a change that it does not have may be missing in any part.
                stated["inputs"]["trail"] = save_state_rows.trail(self._root, view.audit_point())
                stated["inputs"]["relayouts"] = save_state_rows.relayouts(self._root, store)
        return stated

    def places(self, view: StoreSnapshot, paths: Iterable[str]) -> dict[str, Any]:
        """The places of the pages that the core asks for within a save. None of them once a registry or the policy, which
        decide the places, is another than in the last state. It waits for no state that is being read, for the core holds
        the store when it asks for the pages that its commit reaches."""
        from . import save_state_rows

        if self._placed_by != _registries(self._root, view):
            return {}
        found = save_state_rows.places(self._root, paths)
        self._named.extend(found)
        return found

    def with_places(
        self, view: StoreSnapshot, stated: dict[str, Any], asked: Iterable[str],
    ) -> dict[str, Any] | None:
        """``stated``, which `at` returned for a save, with the places of the pages ``asked`` too. None where the vault
        has moved since then, so that all of it is to be read again: at a commit, or with a registry or the policy,
        which decide the places."""
        from .collection_store import connection

        inputs = stated["inputs"]
        if inputs["trail"]["after"] != view.audit_point():
            return None
        with self._lock, closing(connection.open_reader(connection.store_path(self._root), governed=False)) as store:
            if self._placed_by != _registries(self._root, view):
                return None
            return {**stated, "inputs": {**inputs, "places": self._places.at(store, asked)}}

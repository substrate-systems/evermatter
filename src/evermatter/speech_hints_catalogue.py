"""The serving process's name catalogue for speech hints.

One JSON snapshot in the vault's state root holds every candidate a claimed speech job can
rank: the declared Records vocabularies' valid terms (the newest of each, at most the hints
policy's `vocabulary_rows` rows, each term with the disclosure key of its row) and the channel
prior's data (each Entity's title and, for every note that links it, the note's disclosure key
and the family tags and project of the Sources the note cites).

The serving process publishes the snapshot as one file with a digest (`publish`); a worker keeps
the last complete catalogue until a new file lands whole (`load`, `SnapshotCache`). Builds run
only in the serving process's background (`start`'s maintainer thread): a full build at start, then
updates that touch only what changed. A vocabulary the collection store holds is read through the
store the process serves, as its other background readers read it (`_served`), and its change is
seen by its collection version, which every row write, manifest edit, rename and delete moves; a
file vocabulary's change is seen by the paths the vault's change feed names. A changed page is
applied to the channel prior as a note, a Source and an Entity page, so an update reads only the
notes and Entities that page reaches. A moved policy stamp recomputes every stored disclosure
key. The consumer checkpoint lives in a sibling file, so the published catalogue, and the worker's
read of it, moves only when relevant content does. Nothing here runs on a request path.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_SNAPSHOT_FILENAME = "speech-hints-catalogue.json"
_CHECKPOINT_FILENAME = "speech-hints-catalogue.checkpoint"
_FORMAT = 1
_SCOPE = "vault"

#: The `channel` mark of a catalogue built while the graph could not be read.
_CHANNEL_UNAVAILABLE = "unavailable"
#: How often the maintainer asks the event index whether anything moved: one integer read.
_POLL_SECONDS = 5.0
#: Every this many polls the maintainer sweeps again: a whole build while the event feed is dead, else
#: an update that finds the vocabularies again, which catches a store vocabulary created since the
#: last build (no version names it yet) and a file vocabulary whose source the feed does not report.
_RESWEEP_POLLS = 60
#: Paths per `IN (...)` probe of the graph: each probe stays one short indexed lookup, far below
#: SQLite's bound-parameter limit.
_GRAPH_CHUNK = 500


def snapshot_path(vault_root: Path) -> Path:
    """The state-root file the serving process publishes and the worker reads."""
    from . import state_paths

    return state_paths.vault_state_dir(vault_root) / _SNAPSHOT_FILENAME


def _checkpoint_path(vault_root: Path) -> Path:
    from . import state_paths

    return state_paths.vault_state_dir(vault_root) / _CHECKPOINT_FILENAME


def disclosure_key(vault_root: Path, rel: str) -> str | None:
    """The canonical form of `transcript_links.disclosure_of`, or None when readers cannot be named.

    Two paths whose keys compare equal are read by the same readers; a None key matches nothing,
    so an unreadable candidate is withheld rather than offered. The builder stores this key per
    candidate; the worker computes it once per claim for the recording's own sidecar.

    `disclosure_of` carries `access_tier`, which names how the owner's tools may write the page —
    Sources and Evidence are append-only where notes and records are read-write — not who reads
    it: every non-`excluded` page has the same readers. Only the excluded boundary decides
    readership, so the key keeps `excluded`-ness rather than the tier; the scopes, raw-protection
    mark and container stay exact, as the rule's conservatism intends.
    """
    from . import access, transcript_links

    found = transcript_links.disclosure_of(vault_root, rel)
    if found is None:
        return None
    scopes, tier, marked, container = found
    return json.dumps(
        [sorted(scopes), tier == access.TIER_EXCLUDED, marked, list(container) if container else None],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _mtime_ns(vault_root: Path, rel: str) -> int | None:
    try:
        return (Path(vault_root) / rel).stat().st_mtime_ns
    except OSError:
        return None


# --- build ---------------------------------------------------------------------


def build(vault_root: Path, published: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The whole catalogue document from current vault state.

    A store-held vocabulary the store will not serve now keeps its entry from `published`, rather than
    leaving the catalogue until the store admits a writer. A candidate layer the hints policy switches
    off (`layers_off`) is not read and leaves an empty section — and a vocabulary whose kind is off
    keeps no entry — so no off-layer name is published.
    """
    from . import speech_hints

    off = speech_hints.layers_off()
    held = (published or {}).get("vocabularies") or ()
    # Whole: a held entry stands in only for a refused read, so a new bound applies at the next start.
    vocabularies, store_unread = (
        ([], False)
        if speech_hints.VOCABULARY_LAYERS <= off
        else _vocabulary_section(vault_root, held, by_version=False, off=off)
    )
    doc: dict[str, Any] = {
        "format": _FORMAT,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
        # Taken before any disclosure key is read: a policy change mid-build then shows at the next poll.
        "policy": policy_stamp(vault_root),
        "vocabularies": vocabularies,
        **(
            {"entities": []}
            if speech_hints.LAYER_CHANNEL in off
            else _channel_section(vault_root)
        ),
    }
    if off:
        doc["layers_off"] = [layer for layer in speech_hints.HINT_LAYERS if layer in off]
    if store_unread:
        doc["store_unread"] = True
    doc["digest"] = _digest(doc)
    return doc


def policy_stamp(vault_root: Path) -> str:
    """The identity of the policies that decide every stored disclosure key.

    The access policy (`excluded`) and the governance scopes live in YAML, which the freshness
    event feed (Markdown only) never names, so a change to either is seen by this stamp and not
    by a changed-path delta. Both fingerprints are cached on file signatures: one stat each.
    """
    from . import access
    from .governance import policy as governance_policy

    return f"{access.policy_fingerprint(vault_root)}:{governance_policy.load(vault_root).fingerprint}"


def _digest(doc: Mapping[str, Any]) -> str:
    """The content identity a worker compares catalogues by; covers every field but itself."""
    body = {key: value for key, value in doc.items() if key != "digest"}
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class _StoreRefused(Exception):
    """The collection store refused a background read now (no admitted writer yet, or busy)."""


def _served(vault_root: Path, work: Callable[[], Any]) -> Any:
    """Run read-only `work` over the store this process serves, as its other background readers do.

    Raises `_StoreRefused` where the store refuses the read now; a vault without a store runs `work` as it is.
    """
    from .cli_ops import OpError
    from .collection_store import runtime
    from .collection_store.connection import CollectionStoreError
    from .governance.principal import library_scope

    try:
        with library_scope():
            return runtime.read_served(vault_root, work)
    except (CollectionStoreError, OpError) as error:
        raise _StoreRefused from error


def _store_versions(vault_root: Path, collection_ids: Iterable[str]) -> dict[str, str | None] | None:
    """Each store-held vocabulary's collection version, one cheap read each and never a row read.

    The version is the collection's container hash, which every row write, manifest edit and rename
    moves; a collection that is gone or cannot be read reads as None. None for the whole map when the
    store refused the read now.
    """
    from .collection_store.preview import bound_writer

    wanted = sorted(collection_ids)

    def work() -> dict[str, str | None]:
        writer = bound_writer(vault_root)
        found: dict[str, str | None] = {}
        for collection_id in wanted:
            try:
                found[collection_id] = writer.current_guards(collection_id)[0] if writer is not None else None
            except Exception:  # noqa: BLE001 - a deleted or unreadable collection has no version; its re-read decides
                found[collection_id] = None
        return found

    try:
        return _served(vault_root, work)
    except _StoreRefused:
        return None


def _held_store_versions(doc: Mapping[str, Any] | None) -> dict[str, str | None]:
    """The version a catalogue holds for each store-held vocabulary."""
    return {
        str(entry.get("collection")): entry.get("version")
        for entry in (doc or {}).get("vocabularies") or ()
        if entry.get("store")
    }


def _vocabulary_section(
    vault_root: Path,
    held: Sequence[Mapping[str, Any]] = (),
    *,
    by_version: bool = True,
    off: frozenset[str] = frozenset(),
) -> tuple[list[dict[str, Any]], bool]:
    """Every declared speech vocabulary whose kind the hints policy leaves on, and whether a store-held
    one could not be read now.

    With `by_version`, a store-held vocabulary whose version equals its `held` entry's keeps that
    entry without a row read. Where the store refuses the read, the files are read as they are and
    each store-held vocabulary keeps its `held` entry; the maintainer reads again once the store
    admits a writer. A vocabulary whose kind `off` names is not read and publishes no entry: the
    section then holds only the kind still on.
    """
    from . import speech_hints

    if speech_hints.VOCABULARY_LAYERS <= off:
        return [], False  # neither kind reaches prompts: no manifest is read at all
    try:
        return _served(vault_root, lambda: _read_vocabularies(vault_root, held, by_version, off))
    except _StoreRefused:
        log.debug("speech hints catalogue: the collection store could not be read now", exc_info=True)
        return _read_vocabularies(vault_root, held, by_version, off)


def _read_vocabularies(
    vault_root: Path, held: Sequence[Mapping[str, Any]], by_version: bool, off: frozenset[str]
) -> tuple[list[dict[str, Any]], bool]:
    from . import record_formats, speech_hints, structured_collections
    from .cli_ops import OpError
    from .collection_store.connection import CollectionStoreError
    from .collection_store.reader import StoreAdapter

    rows_read = speech_hints.hints_policy().vocabulary_rows
    by_collection = {entry.get("collection"): entry for entry in held}
    by_manifest = {entry.get("manifest"): entry for entry in held}
    key_for = _disclosure_keys(vault_root)
    out: list[dict[str, Any]] = []
    unread = False
    try:
        manifests, unreadable = structured_collections.discover_collections_with_errors(vault_root)
    except (CollectionStoreError, OpError):
        raise  # the store refused this sweep: the caller reads the files and keeps the store's entries
    except Exception:  # noqa: BLE001 - a sweep failure yields no vocabularies, not a broken snapshot
        log.warning("speech hints catalogue: collection discovery failed", exc_info=True)
        return out, False
    for row in unreadable:
        if row.code == structured_collections.STORE_UNAVAILABLE:
            unread = True
            if (
                (kept := by_manifest.get(row.path)) is not None
                and kept.get("store")
                and speech_hints.vocabulary_layer(kept.get("match")) not in off
            ):
                out.append(dict(kept))
    for manifest in manifests:
        declaration = manifest.speech_hints
        if declaration is None or speech_hints.vocabulary_layer(declaration.match) in off:
            continue
        entry: dict[str, Any] = {
            "collection": manifest.collection_id,
            "title": manifest.title,
            "manifest": manifest.path,
            "match": (
                {key: list(values) for key, values in declaration.match.items()}
                if declaration.match
                else None
            ),
            "terms": [],
            "skipped": 0,
        }
        try:
            adapter = record_formats.load_adapter(vault_root, manifest)
            if isinstance(adapter, StoreAdapter):
                entry["store"] = True
                # Read before the rows: a write in between moves the version past what was read.
                entry["version"] = adapter.writer.current_guards(manifest.collection_id)[0]
                kept = by_collection.get(manifest.collection_id) if by_version else None
                if kept is not None and kept.get("version") == entry["version"] and not kept.get("unreadable"):
                    out.append(dict(kept))
                    continue
                records = _store_rows(adapter, rows_read)
            else:
                snapshot = adapter.read()
                entry["version"] = snapshot.snapshot
                records = _newest_file_rows(vault_root, snapshot.records)[:rows_read]
        except (CollectionStoreError, OpError) as error:
            log.debug("speech hints catalogue: vocabulary %s was refused now", manifest.collection_id, exc_info=True)
            unread = True
            out.append(_refused_entry(entry, by_collection.get(manifest.collection_id), error))
            continue
        except Exception as error:  # noqa: BLE001 - one unreadable collection leaves the rest served
            log.warning(
                "speech hints catalogue: vocabulary %s could not be read (%s)",
                manifest.collection_id,
                type(error).__name__,
            )
            out.append(_refused_entry(entry, by_collection.get(manifest.collection_id), error))
            continue
        # Invalid rows are counted over the rows read, which is what the status reports them against.
        entry["rows_read"] = len(records)
        for record in records:
            value = record.values.get(declaration.term)
            if speech_hints.term_error(value) is not None:
                entry["skipped"] += 1
                continue
            entry["terms"].append({"term": value, "row": record.source.path, "d": key_for(record.source.path)})
        out.append(entry)
    return out, unread


def _refused_entry(entry: dict[str, Any], kept: Mapping[str, Any] | None, error: BaseException) -> dict[str, Any]:
    """The entry a vocabulary keeps while its read is refused or fails: marked `unreadable` with the reason.

    A held entry's last published terms stay: a refused read must not remove names that already
    reach prompts. A vocabulary never read before is `unreadable` with no terms.
    """
    if kept is not None:
        for key in ("store", "version", "terms", "skipped", "rows_read"):
            if key in kept:
                entry[key] = kept[key]
    entry["unreadable"] = getattr(error, "code", None) or type(error).__name__
    return entry


def _store_rows(adapter: Any, rows: int) -> list[Any]:
    """The `rows` records of a store-held collection created last, newest first, within one Records bound.

    The store walks its current-row index from the newest row, so the cost follows `rows`, not the
    collection's size. A row rewritten in place keeps the place of its first write.
    """
    adapter.begin_query()
    with adapter.selecting() as store:
        if store is not None:
            return list(store.records(store.newest_row_ids(rows)).records)
    # Only the whole read answers this collection (its rows are derived or kept in an older layout).
    return list(adapter.read().records)[:rows]


def _newest_file_rows(vault_root: Path, records: Sequence[Any]) -> list[Any]:
    """A file collection's records newest first: the newest item file, then the newest position inside a shared log."""
    mtimes = {rel: _mtime_ns(vault_root, rel) for rel in {record.source.path for record in records}}
    order = sorted(
        range(len(records)),
        key=lambda index: (mtimes.get(records[index].source.path) or -1, index),
        reverse=True,
    )
    return [records[index] for index in order]


def _disclosure_keys(vault_root: Path) -> Callable[[str], str | None]:
    """`disclosure_key` for one build or update, each path computed once."""
    found: dict[str, str | None] = {}

    def key_for(rel: str) -> str | None:
        if rel not in found:
            found[rel] = disclosure_key(vault_root, rel)
        return found[rel]

    return key_for


# --- the channel prior ----------------------------------------------------------------


class _Graph:
    """One read transaction over the graph's trusted tables: whole for a full build, by path for an update."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        from . import epistemic_graph

        self.conn = conn
        nodes = epistemic_graph.trusted_source(conn, "graph_nodes")
        edges = epistemic_graph.trusted_source(conn, "graph_edges")
        self._nodes = (
            "SELECT path, title, page_type, tags_json, project, origin_date, updated_date "
            f"FROM {nodes} WHERE kind = 'file'"
        )
        self._edges = f"SELECT source_path, dst_page_key, origin, relation_type FROM {edges}"

    def nodes(self, paths: Collection[str] | None = None) -> dict[str, tuple]:
        """The file nodes at `paths`, or every file node."""
        if paths is None:
            return {row[0]: row for row in self.conn.execute(self._nodes)}
        return {row[0]: row for row in self._probe(f"{self._nodes} AND path IN", paths)}

    def edges_from(self, paths: Collection[str] | None = None) -> list[tuple]:
        """The edges that the pages at `paths` write, or every edge."""
        if paths is None:
            return self.conn.execute(self._edges).fetchall()
        return self._probe(f"{self._edges} WHERE source_path IN", paths)

    def edges_to(self, paths: Collection[str]) -> list[tuple]:
        """The edges that reach the pages at `paths`."""
        return self._probe(f"{self._edges} WHERE dst_page_key IN", ["file:" + path for path in paths])

    def _probe(self, head: str, values: Collection[str]) -> list[tuple]:
        ordered = sorted(values)
        out: list[tuple] = []
        for start in range(0, len(ordered), _GRAPH_CHUNK):
            chunk = ordered[start : start + _GRAPH_CHUNK]
            out.extend(self.conn.execute(f"{head} ({','.join('?' * len(chunk))})", chunk))
        return out


@contextmanager
def _graph(vault_root: Path) -> Iterator[_Graph | None]:
    """The graph's read transaction, or None while the graph is not current."""
    from . import epistemic_graph

    index = epistemic_graph.EpistemicGraphIndex(vault_root)
    conn = index._open_read_snapshot()  # noqa: SLF001 - the graph's read transaction, opened as its other readers open it
    if conn is None:
        yield None
        return
    try:
        yield _Graph(conn)
    finally:
        conn.close()


def _target(dst_page_key: str) -> str | None:
    return dst_page_key[5:] if dst_page_key.startswith("file:") else None


def _is_entity(path: str, node: tuple) -> bool:
    from . import working_set_index

    return working_set_index.is_entity_page(path, {"type": node[2]})


def _links(edges: Iterable[tuple], entities: Collection[str]) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Each note's linked Entities and each note's cited Sources, from the edges it writes.

    A note qualifies only when it cites a Source through a `sources`-behaviour relation: the note is
    "compiled from earlier Sources".
    """
    from . import relation_registry

    written = relation_registry.WRITTEN_ORIGINS
    source_kinds = relation_registry.core_registry().keys_with("sources")
    links: dict[str, set[str]] = {}
    cited: dict[str, set[str]] = {}
    for source_path, dst_page_key, origin, relation_type in edges:
        target = _target(dst_page_key)
        if target is None:
            continue
        if origin in written and target in entities and source_path != target:
            links.setdefault(source_path, set()).add(target)
        if origin == "frontmatter" and relation_type in source_kinds:
            cited.setdefault(source_path, set()).add(target)
    return links, cited


def _note_entry(
    note: str, sources: Collection[str] | None, nodes: Mapping[str, tuple], key_for: Callable[[str], str | None]
) -> dict[str, Any] | None:
    """One linking note as the prior hears it, or None when no Source it cites has a family tag or project."""
    tags: set[str] = set()
    projects: set[str] = set()
    for source in sorted(sources or ()):
        row = nodes.get(source)
        if row is None:
            continue
        tags.update(str(tag) for tag in _json_list(row[3]))
        if row[4]:
            projects.add(str(row[4]))
    if not tags and not projects:
        return None  # not compiled from an earlier Source with a channel: the prior does not hear it
    note_row = nodes.get(note)
    return {
        "path": note,
        "d": key_for(note),
        "at": (note_row[6] or note_row[5]) if note_row is not None else None,
        "channels": {"tags": sorted(tags), "project": sorted(projects)},
    }


def _entity_entry(
    vault_root: Path, entity: str, node: tuple, notes: list[dict[str, Any]], key_for: Callable[[str], str | None]
) -> dict[str, Any] | None:
    """One Entity's entry, or None when no note qualifies or the owner keeps its names out."""
    from . import entity_types

    if not notes:
        return None
    frontmatter = _entity_frontmatter(vault_root, entity)
    if frontmatter is not None and (
        frontmatter.get(entity_types.NAME_MENTIONS_FIELD) == entity_types.NAME_MENTIONS_SKIP
    ):
        return None  # the owner keeps this Entity's names out
    return {"path": entity, "title": node[1] or Path(entity).stem, "d": key_for(entity), "notes": notes}


def _channel_section(vault_root: Path) -> dict[str, Any]:
    """The channel prior's data, read whole: each Entity's title and every note that links it.

    Each citation carries its Source's family tags and project as the channels the prior matches
    against a recording's sidecar.
    """
    try:
        with _graph(vault_root) as graph:
            if graph is None:
                return {"entities": [], "channel": _CHANNEL_UNAVAILABLE}
            nodes = graph.nodes()
            edges = graph.edges_from()
    except sqlite3.Error:
        log.warning("speech hints catalogue: the graph could not be read", exc_info=True)
        return {"entities": [], "channel": _CHANNEL_UNAVAILABLE}
    entities = {path for path, row in nodes.items() if _is_entity(path, row)}
    links, cited = _links(edges, entities)
    linking: dict[str, set[str]] = {}
    for note, targets in links.items():
        for entity in targets:
            linking.setdefault(entity, set()).add(note)
    key_for = _disclosure_keys(vault_root)
    heard: dict[str, dict[str, Any] | None] = {}
    out: list[dict[str, Any]] = []
    for entity in sorted(linking):
        notes = []
        for note in sorted(linking[entity]):
            if note not in heard:
                heard[note] = _note_entry(note, cited.get(note), nodes, key_for)
            if heard[note] is not None:
                notes.append(dict(heard[note]))
        if (entry := _entity_entry(vault_root, entity, nodes[entity], notes, key_for)) is not None:
            out.append(entry)
    return {"entities": out}


def _patched_channel(
    vault_root: Path, held: Sequence[Mapping[str, Any]], touched: Collection[str]
) -> list[dict[str, Any]] | None:
    """The held channel entries with the `touched` pages applied; None while the graph cannot be read.

    Each touched page is applied in every role it can play. As a note, its entry moves under the
    Entities it links now and leaves the ones it no longer links. As a Source, the notes that cite it
    hear its tags and project again. As an Entity page, its entry is read whole, as is an Entity
    that gains its first qualifying note. No other note or Entity is read.
    """
    try:
        with _graph(vault_root) as graph:
            if graph is None:
                return None
            return _apply(vault_root, graph, held, touched)
    except sqlite3.Error:
        log.warning("speech hints catalogue: the graph could not be read", exc_info=True)
        return None


def _apply(
    vault_root: Path, graph: _Graph, held: Sequence[Mapping[str, Any]], touched: Collection[str]
) -> list[dict[str, Any]]:
    from . import relation_registry

    source_kinds = relation_registry.core_registry().keys_with("sources")
    entries = {str(entry["path"]): dict(entry) for entry in held}
    listed: dict[str, set[str]] = {}  # note -> the Entities whose held entry lists it
    for entity, entry in entries.items():
        for note in entry.get("notes") or ():
            listed.setdefault(str(note.get("path")), set()).add(entity)
    notes = set(touched) | {
        source_path
        for source_path, _key, origin, relation_type in graph.edges_to(touched)
        if origin == "frontmatter" and relation_type in source_kinds
    }
    edges = graph.edges_from(notes)
    nodes = graph.nodes(notes | {target for edge in edges if (target := _target(edge[1]))})
    entities = {path for path, row in nodes.items() if _is_entity(path, row)}
    links, cited = _links(edges, entities)
    key_for = _disclosure_keys(vault_root)
    whole = {path for path in touched if path in entities or path in entries}
    for note in notes:
        heard = _note_entry(note, cited.get(note), nodes, key_for)
        now = links.get(note, set()) if heard is not None else set()
        for entity in listed.get(note, set()) - now:
            entries[entity]["notes"] = [kept for kept in entries[entity]["notes"] if kept.get("path") != note]
        for entity in now:
            if entity not in entries:
                whole.add(entity)
                continue
            kept = [entry for entry in entries[entity]["notes"] if entry.get("path") != note]
            entries[entity]["notes"] = sorted([*kept, dict(heard)], key=lambda entry: str(entry.get("path")))
    for entity, entry in _whole_entities(vault_root, graph, whole, key_for).items():
        if entry is None:
            entries.pop(entity, None)
        else:
            entries[entity] = entry
    return [entries[path] for path in sorted(entries) if entries[path].get("notes")]


def _whole_entities(
    vault_root: Path, graph: _Graph, wanted: Collection[str], key_for: Callable[[str], str | None]
) -> dict[str, dict[str, Any] | None]:
    """The entries of the `wanted` Entities read whole from the graph; None for one that has none now."""
    from . import relation_registry

    if not wanted:
        return {}
    written = relation_registry.WRITTEN_ORIGINS
    linking: dict[str, set[str]] = {}
    for source_path, dst_page_key, origin, _relation in graph.edges_to(wanted):
        target = _target(dst_page_key)
        if origin in written and target in wanted and source_path != target:
            linking.setdefault(target, set()).add(source_path)
    notes = set().union(*linking.values()) if linking else set()
    _links_unused, cited = _links(graph.edges_from(notes), ())
    nodes = graph.nodes({*wanted, *notes, *(source for sources in cited.values() for source in sources)})
    out: dict[str, dict[str, Any] | None] = {}
    for entity in wanted:
        node = nodes.get(entity)
        if node is None or not _is_entity(entity, node):
            out[entity] = None
            continue
        heard = [
            entry
            for note in sorted(linking.get(entity, ()))
            if (entry := _note_entry(note, cited.get(note), nodes, key_for)) is not None
        ]
        out[entity] = _entity_entry(vault_root, entity, node, heard, key_for)
    return out


def _json_list(raw: Any) -> list[Any]:
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            return []
        return value if isinstance(value, list) else []
    return list(raw) if isinstance(raw, Sequence) and not isinstance(raw, str) else []


def _entity_frontmatter(vault_root: Path, rel: str) -> dict[str, Any] | None:
    """The Entity page's frontmatter, or None when it cannot be read."""
    from . import vault

    try:
        text, _guard = vault.read_guarded_text(vault_root, Path(vault_root) / rel)
        frontmatter, _body, _block = vault.parse_frontmatter(text)
    except Exception:  # noqa: BLE001 - an unreadable Entity simply offers no names here
        return None
    return frontmatter if isinstance(frontmatter, dict) else None


# --- publish / load ---------------------------------------------------------------


def publish(vault_root: Path, doc: Mapping[str, Any]) -> str:
    """Write the catalogue as one whole file under a new digest; returns the digest.

    A reader either opens the previous file or the complete new one: the payload goes to a
    sibling temp file first and lands by rename.
    """
    path = snapshot_path(vault_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(doc, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return str(doc.get("digest") or _digest(doc))


def load(vault_root: Path) -> dict[str, Any] | None:
    """The published catalogue, or None when the file is absent or not a complete document."""
    try:
        raw = snapshot_path(vault_root).read_bytes()
    except OSError:
        return None
    return load_document(raw)


def load_document(raw: bytes) -> dict[str, Any] | None:
    """One published payload as a document; None for anything that is not a whole catalogue."""
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(doc, dict) or doc.get("format") != _FORMAT:
        return None
    for key in ("vocabularies", "entities", "digest"):
        if key not in doc:
            return None
    return doc


def _read_checkpoint(vault_root: Path) -> Any:
    from . import freshness

    try:
        data = json.loads(_checkpoint_path(vault_root).read_text(encoding="utf-8"))
        triple = data.get("triple")
        return freshness.FreshnessCheckpoint(
            str(data.get("instance") or ""),
            int(data.get("generation") or 0),
            tuple(triple) if triple else None,
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _write_checkpoint(vault_root: Path, checkpoint: Any) -> None:
    path = _checkpoint_path(vault_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "instance": checkpoint.instance_id,
            "generation": checkpoint.generation,
            "triple": list(checkpoint.triple) if checkpoint.triple else None,
        }
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError:
        log.warning("speech hints catalogue: the consumer checkpoint could not be written")


class SnapshotCache:
    """A worker's held catalogue: re-read only when the published file's identity changed.

    The file's `(path, mtime_ns, size)` is the cheap probe; a changed probe re-reads and re-parses.
    An absent or unparsable file is the `vocabulary_unreadable` state, never an exception —
    a snapshot that cannot be read must not stop transcription.
    """

    def __init__(self) -> None:
        self._probe: tuple[str, int, int] | None = None
        self._doc: dict[str, Any] | None = None

    def current(self, vault_root: Path) -> dict[str, Any] | None:
        path = snapshot_path(vault_root)
        try:
            info = path.stat()
        except OSError:
            self._probe, self._doc = None, None
            return None
        # The path is part of the identity: one process-wide cache must never hand one vault's catalogue to another.
        probe = (str(path), info.st_mtime_ns, info.st_size)
        if probe != self._probe:
            try:
                self._doc, self._probe = load_document(path.read_bytes()), probe
            except OSError:
                self._doc, self._probe = None, None  # unreadable now; the next claim tries again
        return self._doc


# --- resolve --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HintTerm:
    """One applied term and where it came from — the source `asr_hints` records (H2)."""

    term: str
    source: str  #: "recording" | "vocabulary_scoped" | "vocabulary_unscoped" | "channel"
    #: The vocabulary's collection id or the Entity's vault-relative path; None for the recording's own.
    origin: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedHints:
    """What a claimed speech job decodes with, before the engine packs it (H2)."""

    #: The ranked, deduplicated candidate terms.
    terms: tuple[HintTerm, ...]
    #: Catalogue names the disclosure rule withheld for this recording.
    withheld: int
    #: `ok`, or `vocabulary_unreadable` when no complete catalogue could be read.
    state: str = "ok"
    #: The digest of the catalogue read, for `asr_hints_vocabulary`.
    digest: str | None = None
    #: The candidate layers the hints policy had switched off, in `HINT_LAYERS` order.
    layers_off: tuple[str, ...] = ()

    @property
    def strings(self) -> tuple[str, ...]:
        return tuple(entry.term for entry in self.terms)


def resolve(
    doc: Mapping[str, Any] | None,
    frontmatter: Mapping[str, Any],
    recording_key: str | None,
) -> ResolvedHints:
    """Rank the catalogue's terms for one recording's sidecar frontmatter.

    Candidate order: the sidecar's own `speech_hints`, each vocabulary whose `match` holds
    against the sidecar, the channel prior, then vocabularies without `match`. Every name that
    is not the recording's own passes the disclosure rule — its row, Entity page or linking
    note must name the recording's readers — and each withheld name counts. A layer the hints
    policy switches off is not a candidate at all: it contributes no terms and withholds none.
    """
    from . import collection_claims, speech_hints

    off = speech_hints.layers_off()
    off_listed = tuple(layer for layer in speech_hints.HINT_LAYERS if layer in off)
    if doc is None:
        # An unreadable catalogue is a fault only when a catalogue layer was still wanted.
        wanted = (speech_hints.VOCABULARY_LAYERS | {speech_hints.LAYER_CHANNEL}) - off
        state = "vocabulary_unreadable" if wanted else "ok"
        if speech_hints.LAYER_RECORDING in off:
            return ResolvedHints((), 0, state=state, layers_off=off_listed)
        return _recording_only(frontmatter, state=state, layers_off=off_listed)
    facets = collection_claims.normalize_match(frontmatter)
    terms: list[HintTerm] = []
    withheld = 0
    seen: set[str] = set()

    def take(term: object, source: str, origin: object = None) -> None:
        if isinstance(term, str) and term.casefold() not in seen:
            seen.add(term.casefold())
            terms.append(HintTerm(term, source, str(origin) if origin else None))

    if speech_hints.LAYER_RECORDING not in off:
        for term in _recording_terms(frontmatter):
            take(term, speech_hints.LAYER_RECORDING)

    if speech_hints.LAYER_VOCABULARY_SCOPED not in off:
        for entry in doc.get("vocabularies") or ():
            # `unreadable` marks the read state, never the terms: an entry keeps serving what it last published.
            declared = collection_claims.normalize_match(entry.get("match"))
            if not declared:
                continue  # a vocabulary without `match` ranks after the channel prior
            if not _match_holds(declared, facets):
                continue  # a `match` that fails excludes the whole vocabulary
            for row in entry.get("terms") or ():
                if recording_key is None or row.get("d") != recording_key:
                    withheld += 1  # its readers cannot be shown to be the recording's
                    continue
                take(row.get("term"), speech_hints.LAYER_VOCABULARY_SCOPED, entry.get("collection"))

    if speech_hints.LAYER_CHANNEL not in off:
        channel_terms, channel_withheld = _channel_terms(doc, facets, recording_key)
        withheld += channel_withheld
        for term, origin in channel_terms:
            take(term, speech_hints.LAYER_CHANNEL, origin)

    if speech_hints.LAYER_VOCABULARY_UNSCOPED not in off:
        for entry in doc.get("vocabularies") or ():
            if entry.get("match"):
                continue  # unscoped: applies to every recording, after the channel prior
            for row in entry.get("terms") or ():
                if recording_key is None or row.get("d") != recording_key:
                    withheld += 1
                    continue
                take(row.get("term"), speech_hints.LAYER_VOCABULARY_UNSCOPED, entry.get("collection"))

    return ResolvedHints(
        tuple(terms), withheld, digest=str(doc.get("digest") or "") or None, layers_off=off_listed
    )


def _recording_terms(frontmatter: Mapping[str, Any]) -> list[str]:
    """The sidecar's own declaration; invalid hand-edited values drop out, never fail the job."""
    from . import speech_hints

    raw = frontmatter.get("speech_hints")
    if not isinstance(raw, Sequence) or isinstance(raw, str):
        return []
    return [item for item in raw if speech_hints.term_error(item) is None]


def _recording_only(
    frontmatter: Mapping[str, Any], *, state: str, layers_off: tuple[str, ...] = ()
) -> ResolvedHints:
    from . import speech_hints

    out: list[HintTerm] = []
    seen: set[str] = set()
    for term in _recording_terms(frontmatter):
        if term.casefold() not in seen:
            seen.add(term.casefold())
            out.append(HintTerm(term, speech_hints.LAYER_RECORDING))
    return ResolvedHints(tuple(out), 0, state=state, layers_off=layers_off)


def _match_holds(
    declared: Mapping[str, frozenset[str]], facets: Mapping[str, frozenset[str]]
) -> bool:
    """Whether a vocabulary's `match` holds for the sidecar's facets, by the `claims.match` evaluator."""
    from . import collection_claims

    target = collection_claims.RoutingTarget(
        collection="", title="", claims=frozenset(), natural_key=(), match=declared
    )
    return collection_claims.matched_predicates(target, facets) is not None


def _channel_terms(
    doc: Mapping[str, Any],
    facets: Mapping[str, frozenset[str]],
    recording_key: str | None,
) -> tuple[list[tuple[str, str]], int]:
    """The channel prior: Entity titles of notes that share a family tag or the project.

    An Entity qualifies through at least one linking note that both shares a channel with the
    recording and names the recording's readers; the Entity's own page must name them too.
    Entities rank by distinct qualifying notes, newest note first; each entry is
    `(title, entity path)` for the `channel` source's `asr_hints` origin.
    """
    recording_tags = {str(tag).casefold() for tag in facets.get("tags", frozenset())}
    recording_projects = {str(p).casefold() for p in facets.get("project", frozenset())}
    ranked: list[tuple[int, str, str, str]] = []
    withheld = 0
    for entry in doc.get("entities") or ():
        channel_notes = []
        for note in entry.get("notes") or ():
            channels = note.get("channels") or {}
            note_tags = {str(tag).casefold() for tag in channels.get("tags") or ()}
            note_projects = {str(p).casefold() for p in channels.get("project") or ()}
            if note_tags & recording_tags or note_projects & recording_projects:
                channel_notes.append(note)
        if not channel_notes:
            continue  # no shared channel: not a candidate, not withheld
        qualifying = [
            note
            for note in channel_notes
            if recording_key is not None and note.get("d") == recording_key
        ]
        if recording_key is None or entry.get("d") != recording_key or not qualifying:
            withheld += 1  # a candidate whose page or linking note has other readers
            continue
        newest = max(str(note.get("at") or "") for note in qualifying)
        ranked.append((len(qualifying), newest, str(entry.get("title") or ""), str(entry.get("path") or "")))
    # Stable sorts, primary key last: count desc, then newest note desc, then title.
    ranked.sort(key=lambda item: item[2].casefold())
    ranked.sort(key=lambda item: item[1], reverse=True)
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [(title, path) for _count, _newest, title, path in ranked], withheld


# --- the serving-process maintainer ------------------------------------------------


def status_section(doc: Mapping[str, Any] | None) -> dict[str, Any]:
    """The `process_media status` view of the catalogue: skipped counts with vocabulary titles.

    A vocabulary's skipped count covers only the rows the catalogue read from it (`rows_read`, at most
    the hints policy's `vocabulary_rows`), never the whole collection.
    """
    if doc is None:
        return {"state": "unavailable"}
    out = {
        "state": "current",
        "digest": doc.get("digest"),
        "built_at": doc.get("built_at"),
        "vocabularies": len(doc.get("vocabularies") or ()),
        "channel_prior": len(doc.get("entities") or ()),
        "channel_state": "unavailable" if doc.get("channel") == _CHANNEL_UNAVAILABLE else "current",
        "skipped_terms": [
            {
                "collection": entry.get("collection"),
                "title": entry.get("title"),
                "skipped": entry.get("skipped", 0),
                "rows_read": entry.get("rows_read"),
            }
            for entry in doc.get("vocabularies") or ()
            if entry.get("skipped")
        ],
    }
    if doc.get("layers_off"):
        out["layers_off"] = list(doc["layers_off"])
    return out


def rebuild(vault_root: Path) -> dict[str, Any] | None:
    """Build the whole catalogue and publish it; returns it, or None when the build failed.

    A failed build leaves the previous catalogue serving.
    """
    from . import freshness

    try:
        # The checkpoint is taken before the build reads, so a change mid-build lands inside
        # the span the next consumer delta reports rather than being silently adopted.
        checkpoint = freshness.consumer_checkpoint(vault_root, _SCOPE)
        doc = build(vault_root, load(vault_root))
        publish(vault_root, doc)
        if checkpoint is not None:
            _write_checkpoint(vault_root, checkpoint)
        return doc
    except Exception:  # noqa: BLE001 - a failed build leaves the previous catalogue serving
        log.warning("speech hints catalogue build failed", exc_info=True)
        return None


def update(vault_root: Path, *, resweep: bool = False) -> dict[str, Any] | None:
    """Apply what changed since the last publication; returns the catalogue now published, or None on failure.

    Changed Markdown paths name the file vocabularies to read again and the pages to apply to the
    channel prior; a store-held vocabulary is read again when its collection version moved; a moved
    policy stamp recomputes every stored disclosure key. A `resweep` also finds the vocabularies again,
    which catches a store vocabulary created since the last build. A missing catalogue or checkpoint,
    or a delta the event feed cannot bridge, means a full build. A hint layer the policy switched off
    since the last publication empties its section — a vocabulary whose kind switched off keeps no
    entry, while the kind still on stays served; switched on again, the section is read whole.
    """
    from . import freshness, speech_hints

    held = load(vault_root)
    checkpoint = _read_checkpoint(vault_root)
    if held is None or checkpoint is None:
        return rebuild(vault_root)
    delta = freshness.delta_since(vault_root, _SCOPE, checkpoint)
    if not delta.complete:
        return rebuild(vault_root)
    off = speech_hints.layers_off()
    was_off = frozenset(held.get("layers_off") or ())
    vocab_roots = _collection_roots(vault_root)
    sections: set[str] = set()
    touched: set[str] = set()
    for path in (*delta.changed, *delta.deleted):
        rel = _rel(vault_root, path)
        kind = _classify(rel, vocab_roots)
        if kind is not None:
            sections.add(kind)
        if kind == "channel":
            touched.add(rel)
    if resweep or held.get("store_unread"):
        sections.add("vocab")
    elif "vocab" not in sections and (versions := _held_store_versions(held)):
        current = _store_versions(vault_root, versions)
        if current is not None and current != versions:
            sections.add("vocab")
    stamp = policy_stamp(vault_root)
    if stamp != held.get("policy"):
        sections.add("policy")
    if held.get("channel") == _CHANNEL_UNAVAILABLE:
        sections.add("channel")  # the graph was unreadable at the last build: read it again now
    # A layer that stays off publishes nothing for its changes: its section is empty by definition,
    # or holds only the vocabulary kind still on — a changed path cannot tell the kinds apart, so one
    # off kind still republishes the section it shares.
    if speech_hints.VOCABULARY_LAYERS <= off:
        sections.discard("vocab")
    if speech_hints.LAYER_CHANNEL in off:
        sections.discard("channel")
    if was_off != off:  # a switch moved: republish, so the flipped sections empty or read again
        for layer in was_off | off:
            if layer in speech_hints.VOCABULARY_LAYERS:
                sections.add("vocab")
            elif layer == speech_hints.LAYER_CHANNEL:
                sections.add("channel")
        sections.add("layers")
    if not sections:
        _write_checkpoint(vault_root, delta.to)
        return held
    if "policy" in sections:
        held["policy"] = stamp
        _refresh_disclosures(vault_root, held)
    if "vocab" in sections:
        # The section filters by kind: a vocabulary whose kind is off keeps no entry and is not read.
        held["vocabularies"], store_unread = _vocabulary_section(
            vault_root, held.get("vocabularies") or (), off=off
        )
        if store_unread:
            held["store_unread"] = True
        else:
            held.pop("store_unread", None)
    if "channel" in sections:
        if speech_hints.LAYER_CHANNEL in off:
            held["entities"] = []
            held.pop("channel", None)
        elif held.get("channel") == _CHANNEL_UNAVAILABLE or speech_hints.LAYER_CHANNEL in was_off:
            channel = _channel_section(vault_root)
            # A graph that cannot be read right now keeps the names already known rather than erasing them.
            if channel.get("channel") != _CHANNEL_UNAVAILABLE or not held.get("entities"):
                held.pop("channel", None)
                held.update(channel)
        elif (patched := _patched_channel(vault_root, held.get("entities") or (), touched)) is not None:
            held["entities"] = patched
        else:
            # The names already known stay served; the next update reads the channel whole.
            held["channel"] = _CHANNEL_UNAVAILABLE
    if off:
        held["layers_off"] = [layer for layer in speech_hints.HINT_LAYERS if layer in off]
    else:
        held.pop("layers_off", None)
    held["built_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
    held["digest"] = _digest(held)
    try:
        publish(vault_root, held)
        _write_checkpoint(vault_root, delta.to)
    except OSError:
        log.warning("speech hints catalogue publish failed", exc_info=True)
        return None
    return held


def _rel(vault_root: Path, path: str) -> str:
    try:
        return Path(path).resolve().relative_to(Path(vault_root).resolve()).as_posix()
    except ValueError:
        return ""


def _collection_roots(vault_root: Path) -> set[str]:
    """The directories or files whose change means a vocabulary may have changed."""
    from . import structured_collections

    roots: set[str] = set()
    try:
        for manifest in structured_collections.discover_collections(vault_root):
            roots.add(manifest.path)
            source = getattr(manifest.storage, "source", None)
            if source:
                roots.add(str(source))
    except Exception:  # noqa: BLE001 - missing roots only widen the rebuild below
        roots.add("")
    return roots


def _classify(rel: str, vocab_roots: set[str]) -> str | None:
    """Which section a changed vault path can reach, or None."""
    if not rel:
        return None
    if rel.rpartition("/")[2] == "_collection.md" or any(
        rel == root or rel.startswith(root.rstrip("/") + "/") for root in vocab_roots
    ):
        return "vocab"
    from . import kbdir

    if rel.endswith(".md") and kbdir.is_in_managed_root(rel):
        return "channel"
    return None


def _refresh_disclosures(vault_root: Path, doc: dict[str, Any]) -> None:
    """Recompute every stored disclosure key after a governance policy change."""
    for entry in doc.get("vocabularies") or ():
        for row in entry.get("terms") or ():
            row["d"] = disclosure_key(vault_root, str(row.get("row") or ""))
    for entry in doc.get("entities") or ():
        entry["d"] = disclosure_key(vault_root, str(entry.get("path") or ""))
        for note in entry.get("notes") or ():
            note["d"] = disclosure_key(vault_root, str(note.get("path") or ""))


class _Maintainer:
    """The serving process's loop: a full build at start, then `update` when the vault's generation,
    the policy stamp or a store-held vocabulary's version moves."""

    def __init__(self, vault_root: Path, stop: threading.Event) -> None:
        self.vault_root = Path(vault_root)
        self.stop = stop
        self.polls = 0
        #: The published catalogue's store-held vocabularies and their versions.
        self.store_versions: dict[str, str | None] = {}
        #: Whether the published catalogue could not read a store-held collection.
        self.store_unread = False

    def run(self) -> None:
        from .foreground_activity import background_scope
        from .governance.principal import library_scope

        # Bound as the product's other background readers are: a background scan, as the owner's library.
        with background_scope(self.vault_root), library_scope():
            self._run()

    def _run(self) -> None:
        from . import freshness

        self._published(rebuild(self.vault_root))
        last_generation = freshness.generation(self.vault_root, _SCOPE)
        last_stamp = self._stamp()
        while not self.stop.wait(_POLL_SECONDS):
            self.polls += 1
            try:
                generation = freshness.generation(self.vault_root, _SCOPE)
                stamp = self._stamp()
                resweep = self.polls % _RESWEEP_POLLS == 0
                moved = self._store_moved()
                if generation is None:
                    if resweep or stamp != last_stamp or moved:
                        self._published(rebuild(self.vault_root))
                elif generation != last_generation or stamp != last_stamp or resweep or moved:
                    self._published(update(self.vault_root, resweep=resweep))
                last_generation, last_stamp = generation, stamp
            except Exception:  # noqa: BLE001 - one failed poll must not end the loop that keeps hints current
                log.warning("speech hints catalogue poll failed", exc_info=True)

    def _published(self, doc: Mapping[str, Any] | None) -> None:
        if doc is not None:
            self.store_versions = _held_store_versions(doc)
            self.store_unread = bool(doc.get("store_unread"))

    def _store_moved(self) -> bool:
        """Whether a store-held vocabulary's version moved, or a store read the catalogue missed can run now."""
        from .collection_store import runtime

        if not self.store_versions and not self.store_unread:
            return False
        # Without an admitted writer no row write lands, and a background read would be refused.
        if not runtime.writer_admitted(self.vault_root):
            return False
        if self.store_unread:
            return True
        current = _store_versions(self.vault_root, self.store_versions)
        return current is not None and current != self.store_versions

    def _stamp(self) -> str | None:
        try:
            return policy_stamp(self.vault_root)
        except Exception:  # noqa: BLE001 - an unreadable policy is seen again at the next poll
            log.warning("speech hints catalogue could not read the policy stamp", exc_info=True)
            return None


_thread: threading.Thread | None = None
_thread_lock = threading.Lock()
_stop_event = threading.Event()


def start(vault_root: Path) -> threading.Thread:
    """Start the serving process's catalogue maintainer; idempotent."""
    global _thread, _stop_event
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return _thread
        _stop_event = threading.Event()
        maintainer = _Maintainer(vault_root, _stop_event)
        _thread = threading.Thread(
            target=maintainer.run, name="exomem-speech-hints-catalogue", daemon=True
        )
        _thread.start()
        return _thread


def stop(timeout: float = 2.0) -> None:
    """Stop the maintainer thread; a build in flight is abandoned at its next unit."""
    global _thread
    with _thread_lock:
        _stop_event.set()
        thread = _thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=timeout)
    with _thread_lock:
        if _thread is thread and (thread is None or not thread.is_alive()):
            _thread = None

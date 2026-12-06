"""The serving process's name catalogue for speech hints.

One JSON snapshot in the vault's state root holds every candidate a claimed speech job can
rank: the declared Records vocabularies' valid terms (newest row first, each with the disclosure
key of its row) and the channel prior's data (each Entity's title and, for every note that links
it, the note's disclosure key and the family tags and project of the Sources the note cites).

The serving process publishes the snapshot as one file with a digest (`publish`); a worker keeps
the last complete catalogue until a new file lands whole (`load`, `SnapshotCache`). Builds run
only in the serving process's background (`start`'s maintainer thread): a full build at start, then
on each vault generation change the sections the changed paths can reach — collection trees and
manifests for `vocabularies`, any other managed page for `entities`, `_Governance` for every
stored disclosure key. The consumer checkpoint lives in a sibling file, so the published
catalogue — and the worker's read of it — moves only when relevant content does. Nothing here
runs on a request path.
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
from collections.abc import Mapping, Sequence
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
#: Every this many polls the maintainer rebuilds whole: the catch-all for a dead event feed,
#: an unbridgeable delta and store-mode writes that file events do not name.
_RESWEEP_POLLS = 60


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


def build(vault_root: Path) -> dict[str, Any]:
    """The whole catalogue document from current vault state."""
    doc: dict[str, Any] = {
        "format": _FORMAT,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
        # Taken before any disclosure key is read: a policy change mid-build then shows at the next poll.
        "policy": policy_stamp(vault_root),
        "vocabularies": _vocabulary_section(vault_root),
        **_channel_section(vault_root),
    }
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


def _vocabulary_section(vault_root: Path) -> list[dict[str, Any]]:
    """Every declared speech vocabulary: terms newest row first, invalid rows counted."""
    from . import record_formats, speech_hints, structured_collections

    disclosures: dict[str, str | None] = {}

    def key_for(rel: str) -> str | None:
        if rel not in disclosures:
            disclosures[rel] = disclosure_key(vault_root, rel)
        return disclosures[rel]

    out: list[dict[str, Any]] = []
    try:
        manifests = structured_collections.discover_collections(vault_root)
    except Exception:  # noqa: BLE001 - a sweep failure yields no vocabularies, not a broken snapshot
        log.warning("speech hints catalogue: collection discovery failed", exc_info=True)
        return out
    for manifest in manifests:
        declaration = manifest.speech_hints
        if declaration is None:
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
            snapshot = record_formats.load_adapter(vault_root, manifest).read()
        except Exception as error:  # noqa: BLE001 - one unreadable collection leaves the rest served
            log.warning(
                "speech hints catalogue: vocabulary %s could not be read (%s)",
                manifest.collection_id,
                type(error).__name__,
            )
            entry["unreadable"] = True
            out.append(entry)
            continue
        entry["version"] = snapshot.snapshot
        rows = list(snapshot.records)
        # Newest row first: the newest item file, then the newest position inside a shared log.
        mtimes = {rel: _mtime_ns(vault_root, rel) for rel in {r.source.path for r in rows}}
        order = sorted(
            range(len(rows)),
            key=lambda index: (mtimes.get(rows[index].source.path) or -1, index),
            reverse=True,
        )
        for index in order:
            record = rows[index]
            value = record.values.get(declaration.term)
            if speech_hints.term_error(value) is not None:
                entry["skipped"] += 1
                continue
            entry["terms"].append(
                {"term": value, "row": record.source.path, "d": key_for(record.source.path)}
            )
        out.append(entry)
    return out


def _channel_section(vault_root: Path) -> dict[str, Any]:
    """The channel prior's data: each Entity's title and every note that links it.

    A note qualifies only when it cites a Source through a `sources`-behaviour relation — the
    note is "compiled from earlier Sources" — and each citation carries that Source's family
    tags and project as the channels the prior matches against a recording's sidecar.
    """
    from . import entity_types, epistemic_graph, relation_registry, working_set_index

    index = epistemic_graph.EpistemicGraphIndex(vault_root)
    conn = index._open_read_snapshot()  # noqa: SLF001 - the graph's read transaction, opened as its other readers open it
    if conn is None:
        return {"entities": [], "channel": _CHANNEL_UNAVAILABLE}
    try:
        nodes_table = epistemic_graph.trusted_source(conn, "graph_nodes")
        edges_table = epistemic_graph.trusted_source(conn, "graph_edges")
        node_rows = conn.execute(
            f"SELECT path, title, page_type, tags_json, project, origin_date, updated_date "
            f"FROM {nodes_table} WHERE kind = 'file'"
        ).fetchall()
        edge_rows = conn.execute(
            f"SELECT source_path, dst_page_key, origin, relation_type FROM {edges_table}"
        ).fetchall()
    except sqlite3.Error:
        log.warning("speech hints catalogue: the graph could not be read", exc_info=True)
        return {"entities": [], "channel": _CHANNEL_UNAVAILABLE}
    finally:
        conn.close()

    nodes = {row[0]: row for row in node_rows}
    entities = {
        path
        for path, row in nodes.items()
        if working_set_index.is_entity_page(path, {"type": row[2]})
    }
    if not entities:
        return {"entities": []}

    written = relation_registry.WRITTEN_ORIGINS
    source_kinds = relation_registry.core_registry().keys_with("sources")
    # note path -> entity paths it links; note path -> source pages it cites
    links: dict[str, set[str]] = {}
    cited: dict[str, set[str]] = {}
    for source_path, dst_page_key, origin, relation_type in edge_rows:
        target = dst_page_key[5:] if dst_page_key.startswith("file:") else None
        if target is None:
            continue
        if origin in written and target in entities and source_path != target:
            links.setdefault(source_path, set()).add(target)
        if origin == "frontmatter" and relation_type in source_kinds:
            cited.setdefault(source_path, set()).add(target)

    disclosures: dict[str, str | None] = {}

    def key_for(rel: str) -> str | None:
        if rel not in disclosures:
            disclosures[rel] = disclosure_key(vault_root, rel)
        return disclosures[rel]

    out: list[dict[str, Any]] = []
    for entity in sorted(entities):
        frontmatter = _entity_frontmatter(vault_root, entity)
        if frontmatter is not None and (
            frontmatter.get(entity_types.NAME_MENTIONS_FIELD) == entity_types.NAME_MENTIONS_SKIP
        ):
            continue  # the owner keeps this Entity's names out
        node = nodes[entity]
        notes = []
        for note in sorted(n for n, targets in links.items() if entity in targets):
            sources = cited.get(note)
            if not sources:
                continue  # not compiled from an earlier Source: the prior does not hear it
            channels = {"tags": set(), "project": set()}
            for source in sorted(sources):
                row = nodes.get(source)
                if row is None:
                    continue
                channels["tags"].update(str(tag) for tag in _json_list(row[3]))
                if row[4]:
                    channels["project"].add(str(row[4]))
            if not channels["tags"] and not channels["project"]:
                continue
            note_row = nodes.get(note)
            notes.append(
                {
                    "path": note,
                    "d": key_for(note),
                    "at": (note_row[6] or note_row[5]) if note_row is not None else None,
                    "channels": {
                        "tags": sorted(channels["tags"]),
                        "project": sorted(channels["project"]),
                    },
                }
            )
        if not notes:
            continue
        out.append(
            {
                "path": entity,
                "title": node[1] or Path(entity).stem,
                "d": key_for(entity),
                "notes": notes,
            }
        )
    return {"entities": out}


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
    source: str  #: "recording" | "vocabulary" | "channel"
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
    note must name the recording's readers — and each withheld name counts.
    """
    from . import collection_claims

    if doc is None:
        return _recording_only(frontmatter, state="vocabulary_unreadable")
    facets = collection_claims.normalize_match(frontmatter)
    terms: list[HintTerm] = []
    withheld = 0
    seen: set[str] = set()

    def take(term: object, source: str, origin: object = None) -> None:
        if isinstance(term, str) and term.casefold() not in seen:
            seen.add(term.casefold())
            terms.append(HintTerm(term, source, str(origin) if origin else None))

    for term in _recording_terms(frontmatter):
        take(term, "recording")

    for entry in doc.get("vocabularies") or ():
        if entry.get("unreadable"):
            continue
        declared = collection_claims.normalize_match(entry.get("match"))
        if not declared:
            continue  # a vocabulary without `match` ranks after the channel prior
        if not _match_holds(declared, facets):
            continue  # a `match` that fails excludes the whole vocabulary
        for row in entry.get("terms") or ():
            if recording_key is None or row.get("d") != recording_key:
                withheld += 1  # its readers cannot be shown to be the recording's
                continue
            take(row.get("term"), "vocabulary", entry.get("collection"))

    channel_terms, channel_withheld = _channel_terms(doc, facets, recording_key)
    withheld += channel_withheld
    for term, origin in channel_terms:
        take(term, "channel", origin)

    for entry in doc.get("vocabularies") or ():
        if entry.get("unreadable") or entry.get("match"):
            continue  # unscoped: applies to every recording, after the channel prior
        for row in entry.get("terms") or ():
            if recording_key is None or row.get("d") != recording_key:
                withheld += 1
                continue
            take(row.get("term"), "vocabulary", entry.get("collection"))

    return ResolvedHints(tuple(terms), withheld, digest=str(doc.get("digest") or "") or None)


def _recording_terms(frontmatter: Mapping[str, Any]) -> list[str]:
    """The sidecar's own declaration; invalid hand-edited values drop out, never fail the job."""
    from . import speech_hints

    raw = frontmatter.get("speech_hints")
    if not isinstance(raw, Sequence) or isinstance(raw, str):
        return []
    return [item for item in raw if speech_hints.term_error(item) is None]


def _recording_only(frontmatter: Mapping[str, Any], *, state: str) -> ResolvedHints:
    out: list[HintTerm] = []
    seen: set[str] = set()
    for term in _recording_terms(frontmatter):
        if term.casefold() not in seen:
            seen.add(term.casefold())
            out.append(HintTerm(term, "recording"))
    return ResolvedHints(tuple(out), 0, state=state)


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
    """The `process_media status` view of the catalogue: skipped counts with vocabulary titles."""
    if doc is None:
        return {"state": "unavailable"}
    return {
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
            }
            for entry in doc.get("vocabularies") or ()
            if entry.get("skipped")
        ],
    }


def rebuild(vault_root: Path) -> None:
    """Build the whole catalogue and publish it; a failed build leaves the previous catalogue serving."""
    from . import freshness

    try:
        # The checkpoint is taken before the build reads, so a change mid-build lands inside
        # the span the next consumer delta reports rather than being silently adopted.
        checkpoint = freshness.consumer_checkpoint(vault_root, _SCOPE)
        publish(vault_root, build(vault_root))
        if checkpoint is not None:
            _write_checkpoint(vault_root, checkpoint)
    except Exception:  # noqa: BLE001 - a failed build leaves the previous catalogue serving
        log.warning("speech hints catalogue build failed", exc_info=True)


def update(vault_root: Path) -> None:
    """Rebuild only what the vault changes since the last publication can reach.

    Changed Markdown paths name the vocabulary and Entity sections to rebuild; a moved policy stamp
    recomputes every stored disclosure key. A missing catalogue or checkpoint, or a delta the event
    feed cannot bridge, means a full build.
    """
    from . import freshness

    held = load(vault_root)
    checkpoint = _read_checkpoint(vault_root)
    if held is None or checkpoint is None:
        rebuild(vault_root)
        return
    delta = freshness.delta_since(vault_root, _SCOPE, checkpoint)
    if not delta.complete:
        rebuild(vault_root)
        return
    vocab_roots = _collection_roots(vault_root)
    sections = {
        kind
        for path in (*delta.changed, *delta.deleted)
        if (kind := _classify(_rel(vault_root, path), vocab_roots)) is not None
    }
    stamp = policy_stamp(vault_root)
    if stamp != held.get("policy"):
        sections.add("policy")
    if held.get("channel") == _CHANNEL_UNAVAILABLE:
        sections.add("channel")  # the graph was unreadable at the last build: read it again now
    if not sections:
        _write_checkpoint(vault_root, delta.to)
        return
    if "policy" in sections:
        held["policy"] = stamp
        _refresh_disclosures(vault_root, held)
    if "vocab" in sections:
        held["vocabularies"] = _vocabulary_section(vault_root)
    if "channel" in sections:
        channel = _channel_section(vault_root)
        # A graph that cannot be read right now keeps the names already known rather than erasing them.
        if channel.get("channel") != _CHANNEL_UNAVAILABLE or not held.get("entities"):
            held.pop("channel", None)
            held.update(channel)
    held["built_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime())
    held["digest"] = _digest(held)
    try:
        publish(vault_root, held)
        _write_checkpoint(vault_root, delta.to)
    except OSError:
        log.warning("speech hints catalogue publish failed", exc_info=True)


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
    """The serving process's loop: a full build at start, then `update` when the vault's generation or the policy stamp moves."""

    def __init__(self, vault_root: Path, stop: threading.Event) -> None:
        self.vault_root = Path(vault_root)
        self.stop = stop
        self.polls = 0

    def run(self) -> None:
        from . import freshness

        rebuild(self.vault_root)
        last_generation = freshness.generation(self.vault_root, _SCOPE)
        last_stamp = self._stamp()
        while not self.stop.wait(_POLL_SECONDS):
            self.polls += 1
            try:
                generation = freshness.generation(self.vault_root, _SCOPE)
                stamp = self._stamp()
                resweep = self.polls % _RESWEEP_POLLS == 0
                if generation is None:
                    if resweep or stamp != last_stamp:
                        rebuild(self.vault_root)
                elif generation != last_generation or stamp != last_stamp or resweep:
                    update(self.vault_root)
                last_generation, last_stamp = generation, stamp
            except Exception:  # noqa: BLE001 - one failed poll must not end the loop that keeps hints current
                log.warning("speech hints catalogue poll failed", exc_info=True)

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

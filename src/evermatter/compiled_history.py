"""Prior Markdown interpretations, retained atomically by the semantic writer.

The episode recorder keeps the same entries for the one page of a recap. A recap
Source is the only Source whose text is revised, and only that recorder revises
it (`plan_episode_entry`), so a revision never loses its previous text. The recap
fold (`episode_fold`) writes the same kind of entry, operation `episode_fold`, for a
superseded revision file of an earlier layout that it then retires from the Sources
tree. That entry is published alone (`plan_fold_entry`, `publish_fold_entry`), because
the head page it belongs to does not change.

One entry keeps one before image as read. History stays outside ordinary reads
and indexing; this owner admits every retained image before serving its fields.
It reuses the held history reader and Records' page bounds and continuation, without
registry history's rotation policy. Its envelope differs from Records': `status` is
`retained`, `incomplete` or `unavailable`, `coverage` is always `unverified`, an
optional `lookup` names stale name-resolution evidence, and no field claims a total. Each change costs one full before image. Only a returned
page of independently admitted text stays in memory.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from . import (
    context_refs,
    held_fs,
    memory_refs,
    origin_bindings,
    provenance,
    recap_folder,
    record_history,
    registry_history,
    request_budget,
    retained_inputs,
    semantic_index,
    source_closure,
    source_taxonomy,
    vault,
)
from .governance.principal import OWNER_AUDIENCE, effective_principal
from .kbdir import managed_join
from .vault_store import mode as store_mode
from .vault_store import read as store_read

if TYPE_CHECKING:
    from . import semantic_contract

ENTRY_VERSION = 1
#: The `operation` an episode revision's entry carries; the semantic writer names its own.
EPISODE_OPERATION = "episode_revision"
#: The `operation` of the entry that the recap fold writes for a revision it retires from the Sources tree.
FOLD_OPERATION = "episode_fold"
_DESCRIPTOR_ID = "compiled-history"  # The registry family of the history tree (`reserved_paths._REGISTRY`).


def history_root() -> str:
    """The canonical reserved tree owned only by compiled history."""
    return managed_join("_Compiled/history")


def history_dir(parent_ref: str) -> str:
    # Hashed in the stored spelling, so a page keeps its history when the emitted scheme changes.
    digest = hashlib.sha256(context_refs.stored(parent_ref).encode()).hexdigest()
    return f"{history_root()}/{digest}"


def _read_kept(root: Path, directory: str, name: str) -> str | None:
    try:
        stored = store_read.owned_page(root, f"{directory}/{name}")
    except FileNotFoundError:
        return None
    if stored is None:
        return registry_history.read_kept(root, directory, name)
    return _decode_kept(stored.body)


def _decode_kept(body: bytes) -> str | None:
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _kept_entries(
    root: Path, directory: str, names: Sequence[str], view: store_read.StoreSnapshot | None,
    *, after: str | None, window: int,
) -> Iterator[tuple[str, str | None]]:
    if view is None:
        for name in names:
            version = name.removesuffix(".json")
            if after is None or version < after:
                yield version, _read_kept(root, directory, name)
        return

    prefix = f"{directory}/"
    before = None
    if after is not None:
        # VERSION_RE accepts a final newline. In that case the canonical version is older.
        version = after.removesuffix("\n")
        before = prefix + version + ".json"
        if version != after:
            before += "\x00"
    while True:
        request_budget.checkpoint()
        count = 0
        for path, body in view.page_bodies_before(prefix, before=before, limit=window):
            request_budget.checkpoint()
            count += 1
            before = path
            name = path[len(prefix):]
            if "/" not in name and name.endswith(".json"):
                version = name.removesuffix(".json")
                if after is None or version < after:
                    yield version, _decode_kept(body)
        if count < window:
            return


def validate_new_write(write: Any, *, path: str) -> None:
    """Keep the bound history exception create-only at every planned admission."""
    guard = getattr(write, "guard", None)
    if (
        not write.create_only or not isinstance(guard, vault.PathGuard)
        or not guard.expects_absence or guard.target != path
    ):
        raise ValueError("VOCABULARY_AUXILIARY_GUARD_INVALID")


def validate_new_entry(
    root: Path, *, path: str, raw: bytes, primary_path: str,
    before_source: str, after_source: str,
) -> None:
    """Bind a new history leaf to the exact images its producer read and wrote."""
    try:
        entry = json.loads(raw)
        # Both images are hashed as stored, so a CRLF page chains entry to entry.
        parent_ref = semantic_index.build_parent_index_state(
            root, primary_path, source=before_source
        ).document.parent_ref
        moment = dt.datetime.fromisoformat(entry["at"].replace("Z", "+00:00"))
        name = registry_history.version_id(moment, entry["transition_id"]) + ".json"
        if (
            type(entry["version"]) is not int or entry["version"] != ENTRY_VERSION
            or parent_ref is None
            or context_refs.stored(entry["parent_ref"]) != context_refs.stored(parent_ref)
            or path != f"{history_dir(parent_ref)}/{name}"
            or entry["path"] != primary_path
            or entry["prior"]["source"] != before_source
            or entry["before_hash"] != vault.content_hash(before_source)
            or entry["after_hash"] != vault.content_hash(after_source)
        ):
            raise ValueError("compiled history does not match its primary")
        if entry["operation"] == EPISODE_OPERATION:
            # `plan_entry` leaves every Source out; only a recap page of the episode folders keeps one.
            fields = vault.parse_frontmatter(before_source, strict=True)[0]
            if (
                not recap_folder.under(recap_folder.recap_folders(root), primary_path)
                or fields.get("source_type") != source_taxonomy.EPISODE_KIND
            ):
                raise ValueError("an episode revision keeps only a recap page")
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ValueError("VOCABULARY_AUXILIARY_CHANGED") from error


def plan_entry(
    root: Path, *, preflight: Any, token: dict, reason: str | None,
    stored_before: Sequence[semantic_contract.RelationFact] = (),
    stored_after: Sequence[semantic_contract.RelationFact] = (),
) -> vault.PlannedWrite | None:
    """Keep one changed interpretation before the lifecycle auxiliary hash seals it."""
    if (
        source_closure._eligible_path(preflight.path)
        or preflight.before.document.parent_ref is None
    ):
        return None
    parent_ref = preflight.before.document.parent_ref
    moment = dt.datetime.fromisoformat(token["history_at"].replace("Z", "+00:00"))
    name = registry_history.version_id(moment, token["transition_id"]) + ".json"
    path = root / history_dir(parent_ref) / name
    if preflight.committed_replay:
        previous = _read_kept(root, history_dir(parent_ref), name)
        if previous is None:
            return None
        entry = json.loads(previous)
        if (
            entry.get("transition_id") != token["transition_id"]
            or entry.get("before_hash") != token["before_hash"]
            or entry.get("after_hash") != token["after_hash"]
            or entry.get("reason") != reason
        ):
            raise ValueError("LIFECYCLE_TRANSITION_MISMATCH: history does not match the transition")
        return vault.PlannedWrite(path, previous)
    before_fm, before_body, _ = vault.parse_frontmatter(preflight.before_source, strict=True)
    after_fm, after_body, _ = vault.parse_frontmatter(preflight.after_source, strict=True)
    # `updated` is the writer's clock, not an interpretation change.
    if {k: v for k, v in before_fm.items() if k != "updated"} == {
        k: v for k, v in after_fm.items() if k != "updated"
    } and before_body == after_body:
        return None
    who = effective_principal()
    parent_ref = preflight.before.document.parent_ref
    before_units = {
        unit.unit_ref: unit for unit in preflight.before.document.units if unit.unit_ref is not None
    }
    after_units = {
        unit.unit_ref: unit for unit in preflight.after.document.units if unit.unit_ref is not None
    }
    # A unit a same-page `supersedes` edge names is affected even when its own
    # bytes stand unchanged: the transition changed its derived superseded
    # state, which is exactly what the entry must answer for later.
    supersession_touched = _supersession_touched_refs(
        preflight.before, preflight.after, preflight.path, stored_before, stored_after,
    )
    affected = [
        {
            "unit_ref": ref,
            "before_fingerprint": getattr(before_units.get(ref), "fingerprint", None),
            "after_fingerprint": getattr(after_units.get(ref), "fingerprint", None),
        }
        for ref in sorted(before_units.keys() | after_units.keys())
        if getattr(before_units.get(ref), "fingerprint", None)
        != getattr(after_units.get(ref), "fingerprint", None)
        or ref in supersession_touched
    ]
    metadata = provenance.parse_origin(preflight.before_source, managed=True)
    entry = {
        "version": ENTRY_VERSION,
        "parent_ref": parent_ref,
        "path": preflight.path,
        "at": token["history_at"],
        "operation": preflight.operation,
        "transition_id": token["transition_id"],
        "before_hash": preflight.before_hash,
        "after_hash": preflight.after.source_hash,
        "affected_units": affected,
        "reason": reason,
        "actor": {"audience": who.audience_id, "surface": who.surface},
        "prior": {"source": preflight.exact_before_source},
        "binding": metadata.payload,
    }
    # The release that planned the transition, taken from the token so an exact
    # retry re-plans identical bytes; a token minted before this field lacks it.
    if "exomem_version" in token:
        entry["exomem_version"] = token["exomem_version"]
    return _new_entry_write(root, path, entry)


def _superseded_refs(state: Any, path: str, stored: Sequence[Any]) -> set[str]:
    """The unit_refs a page's own units mark superseded, read in the page's selected relation registry."""
    from . import relation_registry, unit_edges, working_set_currency

    registry = (
        state.definitions.snapshots["relations"].typed
        if state.definitions is not None
        else relation_registry.core_registry()
    )
    return {
        target.unit_ref
        for _successor, target in working_set_currency.same_page_supersessions(
            state.document, path, registry, unit_edges.planned_supersessions(stored, path, registry),
        )
        if target.unit_ref
    }


def _supersession_touched_refs(
    before: Any, after: Any, path: str, before_edges: Sequence[Any], after_edges: Sequence[Any],
) -> set[str]:
    """Units whose derived superseded state the transition changed."""
    return _superseded_refs(before, path, before_edges) ^ _superseded_refs(after, path, after_edges)


def plan_episode_entry(
    root: Path, *, path: str, before_source: str, after_source: str
) -> vault.PlannedWrite:
    """Keep the exact previous bytes of an episode page that the recorder revises.

    The recorder is the only caller. Unlike `plan_entry` it plans for a Source,
    which that function leaves out, and it mints its own transition: a recap
    revision has no semantic preflight to take one from.
    """
    from . import __version__

    parent_ref = memory_refs.ref_from_markdown(before_source) or context_refs.vault_ref(path)
    moment = dt.datetime.now(dt.UTC)
    transition_id = uuid.uuid4().hex
    who = effective_principal()
    entry = {
        "version": ENTRY_VERSION,
        "parent_ref": parent_ref,
        "path": path,
        "at": moment.isoformat().replace("+00:00", "Z"),
        "operation": EPISODE_OPERATION,
        "transition_id": transition_id,
        "before_hash": vault.content_hash(before_source),
        "after_hash": vault.content_hash(after_source),
        "affected_units": [],
        "reason": None,
        "actor": {"audience": who.audience_id, "surface": who.surface},
        "prior": {"source": before_source},
        "binding": provenance.parse_origin(before_source, managed=True).payload,
        "exomem_version": __version__,
    }
    name = registry_history.version_id(moment, transition_id) + ".json"
    return _new_entry_write(root, root / history_dir(parent_ref) / name, entry)


def plan_fold_entry(
    root: Path, *, head_path: str, head_source: str, revision_path: str, revision_source: str,
    at: dt.datetime, actor: dict[str, Any], exomem_version: str,
) -> tuple[str, str]:
    """The vault-relative path and exact text of the entry that keeps one folded recap revision.

    The entry is a pure function of its inputs, so a fold that resumes plans the same
    bytes and finds an entry it already wrote; the fold seals `actor` and `exomem_version`
    at proposal, so an upgrade or another caller between proposal and apply cannot change them.
    Its parent is the episode's head, which the fold leaves unchanged: `after_hash` is the
    head's hash and `before_hash` the revision's.
    """
    parent_ref = memory_refs.ref_from_markdown(head_source) or context_refs.vault_ref(head_path)
    transition_id = hashlib.sha256(
        f"{revision_path}\n{vault.content_hash(revision_source)}".encode()
    ).hexdigest()[:32]
    entry = {
        "version": ENTRY_VERSION,
        "parent_ref": parent_ref,
        "path": revision_path,
        "at": at.isoformat().replace("+00:00", "Z"),
        "operation": FOLD_OPERATION,
        "transition_id": transition_id,
        "before_hash": vault.content_hash(revision_source),
        "after_hash": vault.content_hash(head_source),
        "affected_units": [],
        "reason": None,
        "actor": actor,
        "prior": {"source": revision_source},
        "binding": provenance.parse_origin(revision_source, managed=True).payload,
        "exomem_version": exomem_version,
    }
    name = registry_history.version_id(at, transition_id) + ".json"
    return f"{history_dir(parent_ref)}/{name}", _entry_text(entry)


def publish_fold_entry(root: Path, *, path: str, text: str) -> bool:
    """Create one fold entry; False when the same bytes already stood there.

    A fold has no changed primary page to seal an auxiliary write against, so the entry is
    published through the history owner's own held write, under its own scope. The owner write
    replaces, so this reads the leaf first and never publishes over bytes that differ from `text`.
    """
    from . import reserved_paths

    directory, _, name = path.rpartition("/")
    kept = registry_history.read_kept(root, directory, name)
    if kept == text:
        return False
    if kept is not None:
        raise ValueError("VOCABULARY_AUXILIARY_CHANGED: a history entry with other bytes stands there")
    with reserved_paths._subsystem_authority_scope("compiled_history"):  # noqa: SLF001 - the store's own scope
        reserved_paths._publish_owner_bytes(  # noqa: SLF001 - the owner seam every private store writes through
            root, root / path, _DESCRIPTOR_ID, text.encode("utf-8")
        )
    return True


def retire_fold_entry(root: Path, *, path: str, trash_path: str) -> None:
    """Move one fold entry to its sealed trash identity; the undo of a fold is its only caller.

    The caller has proved that the revision's own file is back in place, so the bytes that
    the entry holds stay held. The owner seam has no rename, so the entry's exact bytes are
    created at `trash_path` first, then the entry is removed: a stop between the two leaves
    both, and a repeat finishes the removal. Other bytes at `trash_path` are never replaced.
    """
    from . import reserved_paths

    text = read_entry(root, path=path)
    if text is None:
        raise ValueError("NOT_FOUND: the history entry to retire is missing or unreadable")
    try:
        trashed, _guard = vault.read_guarded_text(root, root / trash_path)
    except FileNotFoundError:
        reserved_paths.publish_generic_bytes(root, trash_path, text.encode("utf-8"), expected_identity=None)
    else:
        if trashed != text:
            raise ValueError("VOCABULARY_AUXILIARY_CHANGED: other bytes stand at the trash identity")
    with reserved_paths._subsystem_authority_scope("compiled_history"):  # noqa: SLF001 - the store's own scope
        reserved_paths._remove_owner_file(root, root / path, _DESCRIPTOR_ID)  # noqa: SLF001 - the owner seam
    _remove_if_empty(root, path.rpartition("/")[0])


def _remove_if_empty(root: Path, directory: str) -> None:
    """Remove the history directory a fold created once its last entry is gone. A directory that holds anything stays.

    The fold's undo is the only caller. Best effort: an empty directory left behind changes no byte of the vault.
    """
    acquired = held_fs.acquire(root)
    if not acquired.ok:
        return
    with acquired.require() as filesystem:
        found = filesystem.parent(directory, access="mutate")
        if found.ok:
            with found.require() as held:
                filesystem.unlink_directory(held)


def read_entry(root: Path, *, path: str) -> str | None:
    """The text of one entry as stored, or None when it is missing or unreadable."""
    directory, _, name = path.rpartition("/")
    return _read_kept(root, directory, name)


def _entry_text(entry: dict) -> str:
    return json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"


def _new_entry_write(root: Path, path: Path, entry: dict) -> vault.PlannedWrite:
    guard = vault.PathGuard.capture(root, path.relative_to(root).as_posix(), leaf_policy="absent")
    return vault.PlannedWrite(path, _entry_text(entry), create_only=True, guard=guard)


def _folded_revision(root: Path, source: str, path: str, head_episode: Any) -> bool:
    """Whether `source` is a recap revision of the head's episode, held in a recap folder."""
    fields = vault.parse_frontmatter(source, strict=True)[0]
    return (
        isinstance(head_episode, str)
        and fields.get("episode") == head_episode
        and fields.get("source_type") == source_taxonomy.EPISODE_KIND
        and recap_folder.under(recap_folder.recap_folders(root), path)
    )


def _folded_siblings(
    root: Path, entries: Iterator[tuple[str, str | None]], head: str, head_episode: Any,
) -> Callable[[str], tuple[str, ...]]:
    """Answer, for a wikilink name, `head` when it names a revision that the fold of `head` moved to trash.

    The revision's own page is gone, so the gate cannot decide it. It is the head's history, and the caller
    has read the head, so the name resolves to the head and is decided under the head's own admission. Only a
    revision that `_folded_revision` binds to the head's episode counts, as in `_admitted_entry`. The name
    resolves as every wikilink in the vault does, over the folded paths alone, so it needs no list of spellings.
    """
    revisions: list[tuple[str, str | None]] = []
    for _version, text in entries:
        try:
            entry = json.loads(text or "")
            revision = entry["path"] if entry.get("operation") == FOLD_OPERATION else None
            if not isinstance(revision, str) or not _folded_revision(root, entry["prior"]["source"], revision, head_episode):
                continue
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        revisions.append((revision, None))
    resolver = vault.WikilinkResolver.from_entries(root, revisions)

    def resolve(target: str) -> tuple[str, ...]:
        resolved, warning = vault.normalize_wikilink(target, root, resolver=resolver)
        return (head,) if warning is None and vault.split_wikilink_target(resolved)[0] in resolver.full_paths else ()

    return resolve


def _admit_markdown(root: Path, historical_path: str, source: str) -> None:
    registry_history._require_snapshot_admission(
        root, historical_path, source.encode("utf-8"), markdown=True,
    )
    metadata = provenance.parse_origin(source, managed=True, strict=True)
    if metadata.payload is not None:
        for binding in metadata.payload["inputs"].values():
            origin_bindings.resolve_origin_input(root, binding, disclosure=True)


def _admitted_entry(
    root: Path, text: str | None, *, path: str, parent_ref: str, head_episode: Any = None,
    siblings: Callable[[], Callable[[str], tuple[str, ...]]] | None = None,
) -> dict | None:
    try:
        entry = json.loads(text) if text is not None else None
        if (
            not isinstance(entry, dict)
            or entry.get("version") != ENTRY_VERSION
            # The entry may hold the page's reference in either scheme.
            or context_refs.stored(entry.get("parent_ref")) != context_refs.stored(parent_ref)
        ):
            return None
        historical_path = entry.get("path")
        if not isinstance(historical_path, str):
            return None
        vault.resolve_under_vault(root, historical_path)
        if (
            not isinstance(entry.get("actor"), dict)
            or not isinstance(entry.get("affected_units"), list)
            or any(not isinstance(unit, dict) for unit in entry["affected_units"])
        ):
            return None
        source = entry["prior"]["source"]
        if not isinstance(source, str) or vault.content_hash(source) != entry["before_hash"]:
            return None
        if entry.get("operation") == FOLD_OPERATION:
            # A folded revision keeps its own identity, so it binds to the head by episode, not by ref.
            if not _folded_revision(root, source, historical_path, head_episode):
                return None
        elif (
            memory_refs.ref_from_markdown(source) or context_refs.vault_ref(historical_path)
        ) != parent_ref:
            return None
        # Current-page admission cannot authorize bytes removed from that page.
        _admit_markdown(root, historical_path, source)
        shown = json.dumps(entry, ensure_ascii=False)
        # A revision names its siblings, which the same fold moved to trash, so the index no longer lists them.
        # Under the head's own admission a sibling that this history keeps counts as resolved.
        if not retained_inputs.exact_text_visible(root, shown, local_page=path) and not (
            entry.get("operation") == FOLD_OPERATION
            and siblings is not None
            and retained_inputs.exact_text_visible(root, shown, resolved_here=siblings(), local_page=path)
        ):
            return None
    except (KeyError, TypeError, ValueError, provenance.OriginError):
        return None
    return entry


def _scan_cap(size: int) -> int:
    # A unit read opens entries that may not touch its unit; twice a page's lookahead
    # keeps one call near the cost of a page read, and the caller pages on.
    return 2 * (size + 1)


def _audit_second(value: str) -> str:
    """Canonical spelling also makes UTC cutoff comparisons order preserving."""
    from . import temporal

    moment = temporal.parse(value)
    if moment is not None and value == temporal.stamp(moment.instant or moment.day):
        return value if moment.instant is not None else f"{value}T23:59:59Z"
    raise ValueError("INVALID_KNOWN_AT: use YYYY-MM-DD or a UTC second such as 2026-05-01T12:00:00Z")


def _past_cutoff(value: str) -> str:
    """A caller's cutoff. Memory cannot have recorded anything later than now."""
    from . import temporal

    cutoff = _audit_second(value)
    moment = temporal.parse(value)
    assert moment is not None  # _audit_second refused every value that does not parse
    if moment.instant is not None and moment.instant > temporal.now():
        raise ValueError(f"INVALID_KNOWN_AT: {value} has not happened yet. Ask about a time up to now.")
    if moment.instant is None and moment.day > temporal.latest_day():
        raise ValueError(f"INVALID_KNOWN_AT: {value} has not begun anywhere yet. Ask about a day up to today.")
    return cutoff


class _Write(NamedTuple):
    revision: int
    at: str
    sha: str


def _recorded_chain(view: store_read.StoreSnapshot, path: str, cutoff: str, cap: int) -> list[_Write] | None:
    from .vault_store import write

    conn = view.connection
    reset = conn.execute(
        f"SELECT revision FROM store_audit WHERE {write.RESETS_EVERY_LIFE} ORDER BY revision DESC LIMIT 1"
    ).fetchone()
    trail = conn.execute(
        f"SELECT revision, at, sha256, {write.BEGINS_A_LIFE}, {write.ENDS_A_LIFE}, from_path "
        "FROM store_audit WHERE path = ? AND revision > ? ORDER BY revision DESC, seq DESC LIMIT ?",
        (path, reset[0] if reset else -1, cap + 1),
    )
    chain: list[_Write] = []
    for index, (revision, at, sha, wrote, ended, moved_from) in enumerate(trail):
        request_budget.checkpoint()
        if index == cap:
            return chain if chain and chain[-1].at <= cutoff else None
        if ended:
            break
        if not wrote:
            continue
        # Check the adjacent audit second too. A reversed clock can masquerade as an early head.
        if chain and (at > chain[-1].at or revision >= chain[-1].revision):
            return []
        if chain and chain[-1].at <= cutoff:
            return chain
        if not sha or _audit_second(at) != at:
            return []
        chain.append(_Write(revision, at, sha))
        if moved_from is not None:
            break
    return chain if chain and chain[-1].at <= cutoff else []


def _recorded_image(
    root: Path, view: store_read.StoreSnapshot, path: str, parent_ref: str, chain: list[_Write], cap: int,
) -> tuple[str, str | None]:
    from itertools import pairwise

    wanted = {new.revision: (old.sha, new.sha) for new, old in pairwise(chain)}
    directory = history_dir(parent_ref)
    selected = None
    # History names reflect preview time. Only the revision of the retained leaf binds it to a write.
    for index, (leaf, body) in enumerate(view.page_bodies_before(f"{directory}/", before=None, limit=cap + 1)):
        request_budget.checkpoint()
        if index == cap:
            return "incomplete", None
        meta = view.page_meta(leaf)
        if meta is None or meta.revision not in wanted:
            continue
        if not leaf.endswith(".json") or "/" in leaf[len(directory) + 1:] or hashlib.sha256(body).hexdigest() != meta.sha256:
            continue
        entry = _admitted_entry(root, _decode_kept(body), path=path, parent_ref=parent_ref)
        if entry is None or entry["path"] != path or entry.get("operation") == FOLD_OPERATION:
            continue
        if (entry["before_hash"], entry.get("after_hash")) != wanted[meta.revision]:
            continue
        if meta.revision == chain[-2].revision:
            selected = entry["prior"]["source"]
        del wanted[meta.revision]
        if not wanted:
            return "available", selected
    return "unavailable", None


def recorded(root: Path, *, path: str, known_at: str) -> dict[str, Any]:
    """Select one interpretation in the current path life, without resolving links against today's pages."""
    from . import commands, find
    from . import temporal as temporal_module
    from .cli_ops import OpError
    from .collection_store.connection import CollectionStoreError, CollectionStoreUnavailable
    from .governance import egress

    cutoff = _past_cutoff(known_at)
    base = {
        "known_at": known_at, "coverage": "unverified", "time_basis": "transaction_audit",
        "limitation": "This page only. A transaction timestamp cannot prove visibility at the cutoff.",
    }
    def unanswered(status: str, reason: str, action: str) -> dict[str, Any]:
        return {**base, "status": status, "next_action": action, "diagnostics": {"reason": reason}}

    behind = ("pending", "store_behind", "The store is catching up with a recent edit; retry in a minute.")
    capped = (
        "incomplete", "history_scan_capped",
        "The page has too many recorded edits to scan in one read; say the recorded version is unknown.",
    )
    cap = _scan_cap(record_history.PAGE_MAX)
    try:
        if egress.caller_restricted(root):
            # A restricted caller must not tell a missing page from a withheld one.
            return {**base, "status": "unavailable"}
        def current_page() -> dict[str, Any]:
            try:
                return commands.read_memory_stored(root, path=path, follow_corrections=False)
            except ValueError as missing:
                # An owner gets the same NOT_FOUND as a plain read, never a history gap for a typo.
                raise _PlainReadError(missing) from missing

        if not store_mode.store_mode_for_reads(root):
            current_page()
            return unanswered(
                "unavailable", "no_store_history",
                "This vault keeps no recorded versions; read the current page, or its edit history with part=history.",
            )
        with store_read.request_snapshot(root, holder="recorded"), store_read.snapshot(root) as view:
            current = current_page()
            if not isinstance(current.get("content_hash"), str):
                return unanswered("unavailable", "not_a_note", "known_at reads notes only; read this file without it.")
            path = current["path"]
            page = view.page(path)
            if page is None or current.get("content_hash") != page.meta.sha256:
                return unanswered(*behind)
            chain = _recorded_chain(view, path, cutoff, cap)
            if chain is None:
                return unanswered(*capped)
            if not chain:
                # The path's life began later, it moved, or its audit trail cannot be ordered.
                return unanswered(
                    "unavailable", "no_recorded_version",
                    "Memory has no trustworthy recorded version of this page at that time; say that version is unknown.",
                )
            if (chain[0].revision, chain[0].sha) != (page.meta.revision, page.meta.sha256):
                return unanswered(*behind)
            source = page.body.decode("utf-8")
            if vault.content_hash(source) != page.meta.sha256:
                return unanswered(*behind)
            identity = memory_refs.read_identity(current["frontmatter"]).id
            parent_ref = memory_refs.memory_ref(identity) if identity else context_refs.vault_ref(path)
            if len(chain) > 1:
                status, prior = _recorded_image(root, view, path, parent_ref, chain, cap)
                if prior is None:
                    if status == "incomplete":
                        return unanswered(*capped)
                    # Not kept and refused by the scrubber end the same way here, so claim neither.
                    return unanswered(
                        "unavailable", "no_servable_version",
                        "Memory cannot return the page as it was then; say the earlier version is unknown.",
                    )
                source = prior
            else:
                _admit_markdown(root, path, source)
                # The credential scrubber refuses owners too, so this answer needs a reason.
                verdict = retained_inputs.exact_text_verdict(root, source, local_page=path)
                if verdict == egress.TEXT_LOOKUP_STALE:
                    return unanswered(*behind)
                if verdict != egress.TEXT_RELEASED:
                    return unanswered(
                        "unavailable", "text_withheld",
                        "Memory holds this version but will not return its text; say it cannot be shown.",
                    )
            revision, at, _ = chain[-1]
            # A day's cutoff is its last UTC second. Until then later writes that day can still land.
            still_open = cutoff > temporal_module.stamp(temporal_module.now())
            return {
                **base, **({"cutoff_open": True} if still_open else {}), "status": "available", "revision": revision, "recorded_at": at,
                "parent_ref": parent_ref, "source": egress.prose_for_caller(root, source, owner_path=path),
            }
    except _PlainReadError as missing:
        raise missing.error from None
    except request_budget.ReadBudgetExhausted:
        return unanswered("incomplete", "read_budget_exhausted", "The read ran out of time; retry once, then say it is unknown.")
    except find.RetrievalIndexWarming:
        raise
    except (
        ValueError, provenance.OriginError, OSError, sqlite3.Error, OpError,
        CollectionStoreError, CollectionStoreUnavailable,
    ):
        return unanswered("unavailable", "read_failed", "Retry once; if it fails again, say this read is unavailable.")


class _PlainReadError(Exception):
    """Carries a plain read's own error past the handler that turns store faults into `unavailable`."""

    def __init__(self, error: ValueError) -> None:
        super().__init__(str(error))
        self.error = error


def _scan(
    root: Path, path: str, parent_ref: str, head_episode: Any, *,
    size: int, after: str | None, unit_ref: str | None,
) -> tuple[list[tuple[str, dict[str, Any]]], str | None, bool]:
    directory = history_dir(parent_ref)
    stored = store_mode.store_mode_for_reads(root)
    cap = _scan_cap(size)
    page: list[tuple[str, dict[str, Any]]] = []
    consumed = None  # The last admitted version this read finished with, touching or not.
    examined = 0
    try:
        with ExitStack() as scope:
            view = None
            names: Sequence[str] = ()
            if stored:
                scope.enter_context(request_budget.bound_to(None))
                scope.enter_context(request_budget.checking(request_budget.nearest_checkpoint()))
                view = scope.enter_context(store_read.snapshot(root))
            else:
                names = registry_history.kept_names(root, directory, suffix=".json") or []

            def entries(position: str | None) -> Iterator[tuple[str, str | None]]:
                return _kept_entries(root, directory, names, view, after=position, window=size + 1)

            folded: Callable[[str], tuple[str, ...]] | None = None

            def siblings() -> Callable[[str], tuple[str, ...]]:
                nonlocal folded
                if folded is None:
                    folded = _folded_siblings(root, entries(None), path, head_episode)
                return folded

            for version, text in entries(after):
                entry = _admitted_entry(
                    root, text, path=path, parent_ref=parent_ref,
                    head_episode=head_episode, siblings=siblings,
                )
                if stored:
                    request_budget.checkpoint()
                if entry is None:
                    continue
                if unit_ref is None or any(u.get("unit_ref") == unit_ref for u in entry["affected_units"]):
                    if len(page) == size:
                        return page, consumed, True  # One further admitted entry proves more exist.
                    page.append((version, entry))
                consumed = version
                examined += 1
                if examined == cap:
                    return page, consumed, True  # Only the admitted cap can advance the cursor.
            if stored:
                request_budget.checkpoint()
    except request_budget.ReadBudgetExhausted:
        if not stored:
            raise
        # An expired scan cannot say whether unexamined or withheld entries exist.
        return [], None, False
    return page, consumed, False


def read(
    root: Path,
    *,
    path: str,
    unit_ref: str | None = None,
    limit: int | None = None,
    continuation: str | None = None,
) -> dict[str, Any]:
    """Return a bounded page of independently admitted prior interpretations.

    One call examines a bounded number of admitted entries, so a unit-scoped page can
    be short or empty while `truncated` is true; the continuation then names the last
    admitted entry examined, never an unavailable one. Such an empty page reports
    `incomplete`, not `unavailable`.

    `lookup` appears when prose names could not be checked against current lookup
    evidence, so a name-linked entry may have been refused for that alone. A
    `stale` read schedules the stamped build; repeating the same call, not paging
    on, can then admit what this one refused.
    """
    from . import commands, working_set_runtime
    from .governance import egress

    size, after = record_history._page_bounds(limit, continuation)
    with store_read.request_snapshot(root, holder="compiled_history"):
        current = commands.read_memory_stored(root, path=path)
        if not isinstance(current.get("content_hash"), str):
            raise ValueError("NOT_FOUND: page is unavailable")
        # Only admission that resolves prose names depends on lookup currency.
        scan_start = working_set_runtime.name_lookup(root) if egress.name_lookup_required(root) else None
        if scan_start is not None:
            working_set_runtime.request_lookup_refresh(root, scan_start)
        canonical = current["path"]
        # The current read establishes the parent identity, never prior disclosure.
        identity = memory_refs.read_identity(current["frontmatter"]).id
        parent_ref = memory_refs.memory_ref(identity) if identity else context_refs.vault_ref(canonical)
        page, consumed, truncated = _scan(
            root, canonical, parent_ref, current["frontmatter"].get("episode"),
            size=size, after=after, unit_ref=unit_ref,
        )
    revisions = []
    who = effective_principal()
    for version, entry in page:
        prior = dict(entry["prior"])
        if unit_ref is not None:
            neutral = semantic_index.build_parent_index_state(
                root, entry["path"], source=prior["source"]
            )
            selected = semantic_index.selected_parent_index_state(
                root, entry["path"], state=neutral, bind_references=False,
            )
            resolution = selected.document.resolve_unit(unit_ref)
            prior["unit"] = resolution.unit.to_dict() if resolution.unit is not None else None
            prior["unit_status"] = (
                "unavailable"
                if selected.definitions_unavailable and resolution.status == "missing"
                else resolution.status
            )
        actor = entry["actor"]
        if who.audience_id not in {OWNER_AUDIENCE, actor.get("audience")}:
            actor = {"surface": actor.get("surface")}
        revisions.append(
            {**entry, "version": version, "status": "available", "prior": prior, "actor": actor}
        )
    result = {
        "parent_ref": parent_ref,
        "unit_ref": unit_ref,
        # These protocol outcomes describe admitted snapshots, never complete retention.
        # An empty truncated page means the examination bound ended the read, not absence.
        "status": "retained" if revisions else "incomplete" if truncated else "unavailable",
        "coverage": "unverified",
        "returned": len(revisions),
        "truncated": truncated,
        "continuation": consumed if truncated else None,
        "revisions": revisions,
    }
    if scan_start is not None:
        scan_end = working_set_runtime.name_lookup(root)
        # A write during the scan leaves the end stale; its build is owed too.
        working_set_runtime.request_lookup_refresh(root, scan_end)
        marker = _lookup_marker(root, scan_start, scan_end)
        if marker is not None:
            result["lookup"] = marker
    return result


def revision(root: Path, *, path: str, version: str) -> dict[str, Any] | None:
    """The admitted revision `version` of a page, as `read` lists it, or None when the page keeps none by that name.

    The version is checked against the kept-name format before it names a file, so a crafted one reads nothing
    outside the page's own history.
    """
    from . import commands

    if not isinstance(version, str) or registry_history.VERSION_RE.fullmatch(version) is None:
        return None
    with store_read.request_snapshot(root, holder="compiled_history"):
        current = commands.read_memory_stored(root, path=path)
        if not isinstance(current.get("content_hash"), str):
            return None
        identity = memory_refs.read_identity(current["frontmatter"]).id
        if identity is None:
            return None  # A page without an id records no history (`plan_entry`).
        parent_ref = memory_refs.memory_ref(identity)
        text = _read_kept(root, history_dir(parent_ref), f"{version}.json")
        entry = _admitted_entry(
            root, text, path=current["path"], parent_ref=parent_ref, head_episode=current["frontmatter"].get("episode"),
        )
    return None if entry is None else {**entry, "version": version}


def _lookup_marker(root: Path, scan_start: Any, scan_end: Any) -> str | None:
    """Name the lookup state when it alone may have refused name-linked entries.

    Both readings bracket the scan (`working_set_runtime.lookup_settled`). The state is
    vault-wide and says nothing about this page's entries, but it flips on any
    write, withheld pages included, so a restricted caller does not receive it,
    as recall withholds its vault generation.
    """
    from . import working_set_runtime as runtime
    from .governance import egress

    if runtime.lookup_settled(scan_start, scan_end):
        return None
    if egress.caller_restricted(root):
        return None
    if runtime.LOOKUP_UNAVAILABLE in (scan_start.state, scan_end.state):
        return runtime.LOOKUP_UNAVAILABLE
    return runtime.LOOKUP_STALE

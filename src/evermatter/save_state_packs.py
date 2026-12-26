"""What a door states of the vault with a switch of a pack's skills, as `src/packs/switch.rs` and `src/packs/disable.rs`
read it, and with an export of a pack, as `src/packs/export.rs` reads it.

It names no status in the engine's code: the one that switches a skill off comes from the registry of statuses, and so
does the class by which a status that somebody set by hand leaves a skill on or off. No command of `save_route` asks for
this state yet, because the core commits once for a save and Python commits a switch in several steps.

An export's state names what Python knows beside the store: the entries of the selected registries, the collections that
the store owns, the names of the vault as its published index has them, and the sentence that says what no check covers.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import closing
from dataclasses import fields
from pathlib import Path
from typing import Any

from . import (
    access,
    activation_conventions,
    cloud_cell,
    context_catalogue,
    context_refs,
    entity_recurrence,
    epistemic_graph,
    freshness,
    kbdir,
    lifecycle_statuses,
    memory_refs,
    owner_identity,
    read_engine_unit_state,
    relation_registry,
    reserved_paths,
    semantic_contract,
    skill_block,
    skill_files,
    trash_metadata,
    upload_stage,
    vault,
    vault_skills,
    working_set_index,
    working_set_runtime,
)
from . import vocabulary as vocabularies
from .cli_ops import OpError
from .collection_store.connection import CollectionStoreError
from .domain_packs import canonical, collisions, export_checks, operations, record, source, switch
from .domain_packs import format as pack_format
from .governance import lifecycle, policy
from .read_engine_packs_state import packs_frame_state
from .structured_collections import CollectionError
from .vocabulary import registry

#: The most names of pages that one export states. The state of a larger vault costs more than the export itself.
_MAX_NAMES = 50_000


def state(vault_root: Path) -> dict[str, Any]:
    """The packs' own part, as the reads of packs have it, and what the switch reads beside it."""
    return {"packs": packs_frame_state(), "switch": {
        "part_fields": [item.name for item in fields(record.PartRecord)],
        "off": switch.off_status(),
        "field": canonical.STATUS_KEY,
        "trash": kbdir.managed_join(trash_metadata.TRASH_SUBPATH) + "/",
        "skills": _skills(Path(vault_root)),
        "names": _live_names(),
    }}


def _live_names() -> dict[str, Any]:
    """What `collisions.live_skill_names` asks the catalogue with."""
    return {
        "built": context_catalogue._built_basis(),
        "limit": collisions._MAX_MATCHES,
        "live": [key for key in (None, *sorted(lifecycle_statuses.CLASSES)) if not vault_skills.switched_off(key)],
    }


def _skills(root: Path) -> dict[str, Any]:
    """`skill::Rules`, as the frame of a read has them."""
    return {
        "follow": skill_block.FOLLOW,
        "linked_explicit": skill_block.LINKED_EXPLICIT_ONLY,
        "explicit_only": skill_block.EXPLICIT_ONLY,
        "switched_off": skill_block.SWITCHED_OFF,
        "mode_change": skill_block.MODE_CHANGE,
        "modes": {
            "default": vault_skills.MODE_DEFAULT,
            "explicit": vault_skills.MODE_EXPLICIT_ONLY,
            "agent": vault_skills.MODE_AGENT_ONLY,
            "disabled": vault_skills.MODE_DISABLED,
        },
        "model_key": vault_skills.DISABLE_MODEL_INVOCATION,
        "user_key": vault_skills.USER_INVOCABLE,
        "status_key": vault_skills.STATUS,
        "statuses": read_engine_unit_state.statuses(root),
        "links": skill_block.MAX_LINKS,
        "files": {
            "listed": skill_files.BLOCK_FILES,
            "scanned": skill_files.SCAN_MAX,
            "sniffed": skill_files.SNIFF_BYTES,
            "relations": reserved_paths.RELATIONS_FILE_SUFFIX,
        },
    }


def export_state(vault_root: Path, call: Mapping[str, Any]) -> dict[str, Any]:
    """What an export reads beside the store (`export::Stated`)."""
    root = Path(vault_root)
    arguments = call.get("arguments")
    selection = arguments.get("selection") if isinstance(arguments, Mapping) else None
    selection = selection if isinstance(selection, Mapping) else {}
    if not _is_open(root):
        return {"is_open": False, "facts": None}
    rests_on: dict[str, str | None] = {}
    names = _names(root, rests_on)
    vocabulary = _vocabulary(root, selection.get("vocabulary"), rests_on)
    vault_only = sorted(key for key, entry in _overlay(root, relation_registry.SPEC, rests_on).items() if entry.origin == "vault")
    if names is None:
        return {"is_open": True, "facts": None}
    return {"is_open": True, "facts": {
        "vault": str(root),
        "is_local": operations._surface() == source.LOCAL,  # noqa: SLF001
        "unicode": unicodedata.unidata_version,
        "operation": operations.OPERATION,
        "roots": {"managed": kbdir.managed_join(""), "roots": sorted({str(root), str(root.resolve())})},
        "schemes": {
            "memory": _schemes("memory/"), "vault": _schemes("vault/"), "source": _schemes("source/"),
        },
        "identity_keys": list(memory_refs.IDENTITY_KEYS),
        "system_keys": sorted(pack_format.SYSTEM_KEYS),
        "storage_key": pack_format.STORAGE_KEY,
        "status_key": pack_format.STATUS_KEY,
        "skill": vault_skills.SKILL_FILE,
        "profile": "records",
        "captured": [f"{prefix}{name}/" for prefix in ("", kbdir.managed_join("")) for name in vault.APPEND_ONLY_KB_SUBPATHS],
        "exports": record.export_rel("", "").rpartition("/")[0],
        "stage": str(upload_stage.stage_root(root)),
        "format": packs_frame_state()["format"],
        "not_covered": list(export_checks.NOT_COVERED),
        "collections": _owned(root, selection.get("collections")),
        "vocabulary": vocabulary,
        "relations": {"name": relation_registry.SPEC.name, "vault_only": vault_only},
        "names": names,
        # The pages of the store that this state was read from, as they were then.
        "rests_on": sorted(rests_on.items()),
    }}


def _is_open(root: Path) -> bool:
    """Whether this vault exports packs at all, and no rule of access has to judge a page of one."""
    _fingerprint, tiers, is_blocked = access._policy_state(root)  # noqa: SLF001
    return (
        not cloud_cell.cloud_mode_enabled()
        and policy.load(root).empty
        and not lifecycle.tombstoned_paths(root)
        and not is_blocked
        and not any(tiers.values())
    )


def _schemes(space: str) -> list[str]:
    """The start of a reference in this space, in each scheme that a reference may carry."""
    return [f"{scheme}://{space}" for scheme in context_refs.SCHEMES]


def _owned(root: Path, selected: Any) -> list[dict[str, str] | None]:
    """The id and the manifest of each selected collection that the store owns, in the order of the call."""
    if not isinstance(selected, Sequence) or isinstance(selected, str) or not selected:
        return []
    references = [item.get("ref") if isinstance(item, Mapping) else item for item in selected]
    try:
        proof = collisions.Inventory(root).proof
        entries = [proof.selected(root, ref) if isinstance(ref, str) and ref.strip() else None for ref in references]
    except (OSError, ValueError, OpError, CollectionStoreError, CollectionError):
        return [None] * len(references)
    return [None if entry is None else {"id": entry["collection_id"], "manifest": entry["manifest_path"]} for entry in entries]


def _overlay(root: Path, spec: registry.RegistrySpec, rests_on: dict[str, str | None]) -> Mapping[str, registry.Entry]:
    """The entries of a registry, whose overlay the state then rests on."""
    snapshot = registry.load(spec, root)
    text = snapshot.overlay_text
    path = spec.overlay(root).relative_to(root).as_posix()
    rests_on[path] = None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()
    return snapshot.entries


def _vocabulary(root: Path, selected: Any, rests_on: dict[str, str | None]) -> list[dict[str, Any]] | None:
    """The entries that each selected registry gives a pack, as JSON, since a frame does not keep the order of a mapping.

    None for a selection that Python refuses, and it words that refusal itself.
    """
    if selected is None:
        return []
    if not isinstance(selected, Mapping):
        return None
    found = []
    try:
        for name, keys in selected.items():
            entries = _overlay(root, vocabularies.registry_spec(name), rests_on)
            chosen = {key: entries[key] for key in keys}
            if any(entry.origin != "vault" or entry.status != "active" for entry in chosen.values()):
                return None
            rows = {key: {item: value for item, value in entry.as_dict().items() if item not in ("key", "status", "origin", "replaced_by")}
                    for key, entry in chosen.items()}
            found.append({"registry": name, "entries": json.dumps(rows, ensure_ascii=False, separators=(",", ":"))})
    except (registry.RegistryError, KeyError, TypeError, ValueError):
        return None
    return found


def _names(root: Path, rests_on: dict[str, str | None]) -> dict[str, Any] | None:
    """Whom `export_checks` looks for: the owner, and the Entities to which the published index leads from a first word.

    None for a vault with more names than a state may hold.
    """
    # Without a text the check says what does not depend on one.
    asked = export_checks.name_check(root, [])
    if asked.owner_path is not None:
        data, _ = vault.read_guarded_bytes(root, root / asked.owner_path)
        rests_on[asked.owner_path] = hashlib.sha256(data).hexdigest()
    own = asked.owner_index
    index: dict[str, Any] | None = None
    if asked.index is not None:
        rows = _published(root)
        if len(rows) > _MAX_NAMES:
            return None
        words, crowded = _first_words(rows)
        held = _spellings(root, {path for paths in words.values() for path in paths})
        places = {path: at for at, (path, _names) in enumerate(held or ())}
        unread = sorted({path for paths in words.values() for path in paths} - places.keys())
        places.update({path: len(places) + at for at, path in enumerate(unread)})
        index = {
            "is_complete": asked.index_complete,
            "is_graph_read": held is not None,
            "words": {word: [places[path] for path in paths] for word, paths in words.items()},
            "crowded": sorted(crowded),
            "pages": [*(held or ()), *((path, None) for path in unread)],
        }
    return {
        "owner": {
            "state": asked.owner_state, "is_identified": asked.owner_state == owner_identity.IDENTIFIED, "path": asked.owner_path,
            # In the order in which the check looks for them. A name of one word has its written forms.
            "names": [spelling for key in own.owners for spelling in ([key] if " " in key else sorted(own.forms[key]))],
        },
        "index": index,
    }


def _published(root: Path) -> list[tuple[str, str]]:
    """Each name with its page in the published name map, or nothing while the map is of an older state
    (`working_set_index.WorkingSetIndex.paths_for_name_prefixes`)."""
    checkpoint = freshness.live_recall_checkpoint(root, "kb")
    path = working_set_index.WorkingSetIndex(root).path
    if checkpoint is None or working_set_index.disabled() or not path.is_file():
        return []
    wanted = (working_set_runtime.name_lookup_stamp(checkpoint), activation_conventions.load_conventions(root).conventions_hash)
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=0)) as conn:
            conn.execute("BEGIN")
            stated = conn.execute(
                "SELECT (SELECT value FROM index_meta WHERE key = 'freshness_key'), "
                "(SELECT value FROM meta WHERE key = 'conventions_hash')").fetchone()
            if stated != wanted:
                return []
            return conn.execute("SELECT name, path FROM page_names ORDER BY name, path LIMIT ?", (_MAX_NAMES + 1,)).fetchall()
    except sqlite3.Error:
        return []


#: What may follow a first word in the name map: the end of the name or one of these intervals.
_AFTER_A_WORD = (0x85, 0x1680, 0x2028, 0x2029)


def _first_words(rows: Iterable[tuple[str, str]]) -> tuple[dict[str, list[str]], set[str]]:
    """The Entity pages that a lookup of each first word reads, and the words with more pages than it reads."""
    limit = export_checks._MAX_PATHS_PER_PREFIX  # noqa: SLF001
    entities = entity_recurrence.entities_prefix()
    seen: dict[tuple[str, int], int] = defaultdict(int)
    words: dict[str, dict[str, None]] = {}
    crowded: set[str] = set()
    for name, path in rows:
        for end in range(1, len(name) + 1):
            if name[end - 1].isspace():
                break
            follows = 0 if end == len(name) or name[end] < "!" else ord(name[end])
            if follows and follows not in _AFTER_A_WORD:
                continue
            word = name[:end]
            seen[word, follows] += 1
            if seen[word, follows] > limit:
                crowded.add(word)
            elif path.startswith(entities):
                words.setdefault(word, {})[path] = None
    return {word: [*paths] for word, paths in words.items()}, crowded


def _spellings(root: Path, paths: Iterable[str]) -> list[tuple[str, list[str] | None]] | None:
    """The names that the graph has of each page, in the order in which `epistemic_graph.published_entity_name_index`
    reads them, or None when it cannot be read."""
    types = semantic_contract.entity_type_registry(root)
    conn = epistemic_graph.EpistemicGraphIndex(root)._open_read_snapshot(prove=False, live_only=True)  # noqa: SLF001
    if conn is None:
        return None
    try:
        rows = conn.execute(
            "SELECT path, json_extract(metadata, ?), json_extract(metadata, '$.entity_type_raw') "
            f"FROM {epistemic_graph.trusted_source(conn, 'graph_node_rows')} "
            "WHERE node_key IN (SELECT value FROM json_each(?))",
            (f"$.{epistemic_graph.STRUCTURAL_METADATA}.{epistemic_graph._ENTITY_MENTION_NAMES}",  # noqa: SLF001
             json.dumps([epistemic_graph.page_file_key(path) for path in sorted(paths)])),
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return [(path, json.loads(spellings) if spellings is not None and types.carries_self_mark(str(kind or "")) else None)
            for path, spellings, kind in rows]

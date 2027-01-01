"""The vault layout: where the managed root sits, and where each page goes in the root layout.

A vault has either of two layouts. In `nested`, the managed root is a folder inside a larger
vault and compiled notes sit under a `Notes/` parent. In `root`, the managed root is the
vault root and each compiled area is a top-level folder. This module holds what depends on
that choice and on no other state:

- `resolve` reads which layout a vault has, from its layout record, and `of` and `managed_of` answer
  (the layout, and with it the unmanaged entries) from a cache that a change to the record or to a
  schema folder invalidates;
- `area_folder`, `home_folder` and `translate_path` say where an area, a home or an authored
  path selector sits in a layout;
- `place` maps a single page of a `nested` vault to its folder and name class in `root`;
- `corrected_title_name`, `fit_filename` and `allocate` make the file names of derived pages:
  a corrected title, cut to the byte cap, unique across the vault.

No area or folder name is spelled here. Areas come from the note-type and home registries,
the collection profiles and the managed-root helpers in `kbdir`. Vault resolution and service
start call `of`, so a vault that cannot say its layout refuses to start; the read-only relayout
plan and `layout_report`, which feeds status and doctor, call the same `inspect` function.
`declared_folders` is read by a write into a folder split.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections.abc import Iterable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Protocol

import yaml

from . import bounded_yaml, collection_profiles, homes, kbdir, note_types, reserved_paths, vault
from .cli_ops import OpError
from .freshness import signature_from_stat
from .held_fs import vault_name_key
from .kbdir import Layout, Managed
from .vault import corrected_title_name, fit_filename, free_name_key
from .vocabulary import registry as vocabulary_registry


class LayoutError(OpError):
    """The layout of a vault cannot be read from its record and folders."""


# --------------------------------------------------------------------------- #
# The layout record
# --------------------------------------------------------------------------- #

#: The record's file name inside the managed root's schema folder. The reserved-path registry owns the name, so that no generic write can replace the record.
RECORD_NAME = reserved_paths.LAYOUT_RECORD_NAME
RELAYOUT_PENDING = ".exomem/relayout_pending.json"
_RELAYOUT_RECOVERY: ContextVar[Path | None] = ContextVar("relayout_recovery", default=None)


@dataclass(frozen=True, slots=True)
class LayoutRecord:
    """A vault's record: its layout and the top-level entries that sit outside Evermatter's care.

    `path` is where the record was read, relative to the vault root.
    """

    layout: Layout
    unmanaged: tuple[str, ...] = ()
    path: str = ""


def _schema_folders() -> tuple[str, str]:
    """The two places a schema folder can be, relative to the vault root: the vault root, then the wrapper folder.

    The wrapper is spelled `nested` on purpose: reading a layout record is what decides the layout,
    so the places it can be read from cannot depend on the layout that the process has bound.
    """
    return vault.SCHEMA_OVERLAY_DIRNAME, kbdir.managed_join(vault.SCHEMA_OVERLAY_DIRNAME, layout=Layout.NESTED)


def schema_folder(layout: Layout | str) -> str:
    """The schema folder of `layout`, relative to the vault root: where that layout's record belongs."""
    root_folder, wrapper_folder = _schema_folders()
    return root_folder if Layout(layout) is Layout.ROOT else wrapper_folder


def schema_relpath(vault_root: Path, name: str) -> str:
    """The vault-relative path of the schema file `name` in the vault at `vault_root`: where its layout keeps the schema folder.

    The vault this process serves answers from its binding, which every operation takes once when it
    resolves the vault: a request reads the registries many times, and each `of` costs a fingerprint.
    Any other vault answers from `of`.
    """
    served = _SERVED
    if served is not None and served[0] is kbdir.bound() and served[1] == Path(vault_root):
        return f"{schema_folder(served[0].layout)}/{name}"
    return f"{schema_folder(of(vault_root))}/{name}"


def _record_rels() -> tuple[str, str]:
    """The two places a record can live, in reading order: a `root` vault's, then a `nested` vault's."""
    root_folder, wrapper_folder = _schema_folders()
    return f"{root_folder}/{RECORD_NAME}", f"{wrapper_folder}/{RECORD_NAME}"


def product_names(vault_root: Path | None) -> frozenset[str]:
    """The top-level names that the product owns at the managed root of a `root` vault, as comparison keys (`vault_name_key`).

    They are the names `init` creates, the collection layers, the machinery folders, the access file
    and the folders that the reserved-path registry gives vault-canonical families. A folder of the
    vault that holds any of these cannot be listed as unmanaged: the product would write into it, or
    refuse its own feature there. None reads no vault and leaves out the areas of its own registries.
    """
    from . import access, init

    names = set(init.created_names(vault_root))
    names.update(profile.placement_layer for profile in collection_profiles.PROFILES.values())
    names.update(vault.CORPUS_EXCLUDED_DIR_NAMES)
    names.add(access.ACCESS_FILENAME)
    for family in reserved_paths.internal_state_registry():
        if family.placement is reserved_paths.StatePlacement.VAULT_CANONICAL:
            names.update(tree.partition("/")[0] for tree in family.trees)
    return frozenset(vault_name_key(name) for name in names)


@lru_cache(maxsize=1)
def _shipped_names() -> frozenset[str]:
    return product_names(None)


def _parse_record(text: str, where: str, vault_root: Path) -> LayoutRecord:
    try:
        value = bounded_yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise LayoutError(
            "LAYOUT_RECORD_INVALID",
            f"{where} is not valid YAML.",
            f"Rewrite {where} as a mapping with the key `layout` (nested or root).",
        ) from error
    layout = value.get("layout") if isinstance(value, dict) else None
    unmanaged = value.get("unmanaged", []) if isinstance(value, dict) else None
    if (
        layout not in tuple(Layout)
        or not isinstance(unmanaged, list)
        or not all(isinstance(entry, str) for entry in unmanaged)
    ):
        raise LayoutError(
            "LAYOUT_RECORD_INVALID",
            f"{where} needs `layout` set to nested or root, and `unmanaged` as a list of names.",
            f"Fix {where}: set `layout`, and list each top-level entry that sits outside the managed root under `unmanaged`.",
        )
    for entry in unmanaged:
        # An entry is matched against top-level names only: a path, a dot name or an empty value matches nothing,
        # so the folder that the owner meant to keep out would be managed with no word.
        if not entry.strip() or "/" in entry or entry.startswith("."):
            raise LayoutError(
                "LAYOUT_RECORD_INVALID",
                f"{where} lists {entry!r} under `unmanaged`, which is not a single top-level folder or file name.",
                f"Fix {where}: write {entry!r} as a single top-level name with no `/` and no leading dot, such as `Reference`, or remove it.",
            )
    return LayoutRecord(Layout(layout), tuple(unmanaged), where)


def _read_record_at(root: Path, rel: str) -> LayoutRecord | None:
    """The record at `rel` below `root`, or None when nothing is there.

    A store-mode vault keeps the record as a stored page whose file may be absent, so the
    store answers first for a path it serves, as `vault._is_vault` does for its sentinel.
    """
    from .vault_store import read

    try:
        stored = read.owned_bytes(root, rel)
    except FileNotFoundError:
        return None  # the store serves this path and holds no page
    if stored is None:
        try:
            stored = (root / rel).read_bytes()
        except FileNotFoundError:
            return None
        except OSError as error:
            raise LayoutError(
                "LAYOUT_RECORD_UNREADABLE",
                f"{rel} cannot be read: {error.strerror or error}.",
                # Never offer removal: init would write a new record without the old one's unmanaged entries.
                f"Make {rel} readable again: restore it from a backup, or correct the permissions of the file "
                "and of the folders that hold it.",
            ) from error
    return _parse_record(stored.decode("utf-8", errors="replace"), rel, root)


def read_record(vault_root: Path) -> LayoutRecord | None:
    """The layout record of the vault at `vault_root`, or None when the vault has none.

    The record sits in the managed root's schema folder: at the vault root for a `root`
    vault, inside the wrapper for a `nested` vault. The vault root is read first, then the wrapper.
    """
    root = Path(vault_root)
    for rel in _record_rels():
        record = _read_record_at(root, rel)
        if record is not None:
            return record
    return None


def write_record(
    vault_root: Path, vault_layout: Layout | str, unmanaged: Iterable[str] = ()
) -> str:
    """Create the layout record of a vault that has none, and return its vault-relative path.

    The record goes in the schema folder of `vault_layout`. It refuses to replace a record that
    exists, so a vault never changes layout through this call: the relayout is the only writer
    that moves a vault. A `nested` vault lists no unmanaged entries, since its wrapper is the boundary.
    """
    chosen = Layout(vault_layout)
    root = Path(vault_root)
    rel = f"{schema_folder(chosen)}/{RECORD_NAME}"
    if read_record(root) is not None:
        raise LayoutError(
            "LAYOUT_RECORD_EXISTS",
            f"{root} already has a layout record.",
            "Leave the record as it is: only the relayout changes a vault's layout.",
        )
    text = record_text(chosen, unmanaged)
    guard = vault.PathGuard.capture(root, rel, leaf_policy="absent")
    vault.batch_atomic_write([vault.PlannedWrite(root / rel, text, guard=guard)], vault_root=root)
    return rel


def record_text(chosen: Layout, unmanaged: Iterable[str] = ()) -> str:
    """The layout record shared by vault creation and a store relayout."""
    names = sorted(unmanaged) if chosen is Layout.ROOT else []
    return yaml.safe_dump({"layout": chosen.value, "unmanaged": names}, sort_keys=False)


@dataclass(frozen=True, slots=True)
class Resolved:
    """A vault's layout, with the schema folders that its record leaves unused.

    `leftover_schema_folders` lists the schema folders, relative to the vault root, other than
    the folder that holds the record (with no record, other than the wrapper's). A plan reports
    them; they never change the layout.
    """

    layout: Layout
    record: LayoutRecord | None = None
    leftover_schema_folders: tuple[str, ...] = ()


def require_no_pending_relayout(vault_root: Path) -> None:
    """Keep readers and service startup out until the offline owner finishes the pending move."""
    recovery = _RELAYOUT_RECOVERY.get()
    if recovery is not None and vault_root.resolve() == recovery:
        return
    try:
        (vault_root / RELAYOUT_PENDING).lstat()
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as error:
        raise LayoutError(
            "RELAYOUT_MARKER_UNREADABLE", "The relayout marker cannot be checked.",
            "Make the marker readable before opening the vault.",
        ) from error
    raise LayoutError(
        "RELAYOUT_PENDING", "A relayout still needs to finish.",
        "With the service stopped, resume with store-mode relayout --apply or undo with --revert.",
    )


@contextmanager
def relayout_recovery(vault_root: Path) -> Iterator[None]:
    """Let the relayout entry point read its own pending vault while it acquires offline custody."""
    token = _RELAYOUT_RECOVERY.set(vault_root.resolve())
    try:
        yield
    finally:
        _RELAYOUT_RECOVERY.reset(token)


def inspect(vault_root: Path) -> Resolved:
    """The layout of the vault at `vault_root`, and what the folders add to it.

    A record decides, and a second schema folder beside it is reported, never refused. Without
    a record, a schema folder only inside the managed root (or none at all) means `nested`, as
    for every vault that exists today. Where a wrapper schema folder and a vault-root one both
    exist, the vault reads as `nested` and the vault-root folder is the leftover: a relayout that
    is still pending has its own marker refusal, and a `root` vault always has its record, so a
    folder pair with no record is a stray folder beside a `nested` vault. A schema folder at the
    vault root alone, with no record, is refused: reading it as `nested` would hide every page and
    write a new wrapper.
    """
    root = Path(vault_root)
    require_no_pending_relayout(root)
    present = tuple(folder for folder in _schema_folders() if (root / folder).is_dir())
    record = read_record(root)
    if record is not None:
        holder = record.path.rpartition("/")[0]
        return Resolved(
            record.layout, record, tuple(folder for folder in present if folder != holder)
        )
    root_folder, wrapper_folder = _schema_folders()
    root_record, _wrapper_record = _record_rels()
    if root_folder in present and wrapper_folder in present:
        return Resolved(Layout.NESTED, None, (root_folder,))
    if root_folder in present:
        raise LayoutError(
            "LAYOUT_RECORD_MISSING",
            f"{root_folder}/ sits at the vault root and the vault has no layout record.",
            f"Write {root_record} with `layout: root`: a schema folder only at the vault root "
            "means the vault root is the managed root.",
        )
    return Resolved(Layout.NESTED)


def resolve(vault_root: Path) -> Layout:
    """The layout of the vault at `vault_root`; see `inspect` for the rules and for what else they find."""
    return inspect(vault_root).layout


#: What `managed_of` answered, by vault root and managed-root name, with the fingerprint it answered under.
_ANSWERS: dict[tuple[str, str], tuple[tuple, Managed]] = {}
_ANSWERS_LOCK = threading.Lock()
#: A process serves a few vault roots. Past this the cache clears and refills, as `vault_store.mode` does.
_ANSWERS_LIMIT = 256


def _held(root: Path, rel: str, *, stored: bool) -> tuple:
    """How the vault holds the file `rel`: a stored page (its revision and hash) or a file (its stat signature
    and inode). The second item is None when the vault holds none."""
    from .vault_store import read

    if stored:
        try:
            meta = read.owned_meta(root, rel)
        except FileNotFoundError:
            return "stored", None  # the store serves this path and holds no page
        if meta is not None:
            return "stored", meta.revision, meta.sha256
    try:
        found = os.stat(f"{os.fspath(root)}/{rel}")
    except (FileNotFoundError, NotADirectoryError):
        return "file", None
    return "file", signature_from_stat(found), found.st_ino


def _relayout_record(root: Path, *, stored: bool) -> tuple:
    """How a `root` vault holds its relayout record (`_held`)."""
    return _held(root, f"{schema_folder(Layout.ROOT)}/{reserved_paths.RELAYOUT_RECORD_NAME}", stored=stored)


def was_moved(root: Path) -> bool:
    """Whether a relayout made the vault at `root` a `root` vault: it then holds a relayout record.

    A record that cannot be read counts as one, because a vault that never moved has none to fail on.
    """
    from .vault_store import mode

    try:
        return _relayout_record(root, stored=mode.store_mode_for_reads(root))[1] is not None
    except Exception:  # noqa: BLE001 - the doubt withholds (`at_former_place`); `inspect` names a store that fails
        return True


def _fingerprint(root: Path) -> tuple | None:
    """What `inspect` and `was_moved` read, as it stands now, in a few stats and no walk; None when it cannot be taken.

    Each schema folder counts as present or absent. A record that an editor rewrites in place
    within a single clock tick and at its old size is not seen; every Evermatter writer replaces the file.
    """
    from .vault_store import mode

    base = os.fspath(root)
    try:
        stored = mode.store_mode_for_reads(root)  # read once: it holds until the manifest changes
        taken: list[object] = [_held(root, rel, stored=stored) for rel in _record_rels()]
        if taken[0][1] is not None:  # a `root` vault's record
            taken.append(_relayout_record(root, stored=stored))
        taken.extend(os.path.isdir(f"{base}/{folder}") for folder in _schema_folders())
    except Exception:  # noqa: BLE001 - what cannot be fingerprinted is read afresh, and `inspect` names the failure
        return None
    return tuple(taken)


def managed_of(vault_root: Path) -> Managed:
    """The layout of the vault at `vault_root` and its unmanaged entries, read once and kept until its record or schema folders change.

    Vault resolution, service start and the writers call this on every operation, so the answer
    comes from a cache keyed by vault root and managed-root name. A call takes the fingerprint of
    the record and folders first (a few stats) and reads them again only when it differs from the
    fingerprint that the cached answer was read under. A refusal and a failed read are never
    cached, so writing the record that a refusal asks for takes effect on the next call, without
    a restart. Raises what `inspect` raises.
    """
    root = Path(vault_root)
    require_no_pending_relayout(root)
    key = (os.fspath(root), kbdir.managed_root_rel(layout=Layout.NESTED))  # the wrapper name, as `_schema_folders`
    fingerprint = _fingerprint(root)
    with _ANSWERS_LOCK:
        cached = _ANSWERS.get(key)
    if fingerprint is not None and cached is not None and cached[0] == fingerprint:
        return cached[1]
    resolved = inspect(root)
    former = vault_name_key(key[1]) if resolved.layout is Layout.ROOT and was_moved(root) else ""
    answer = Managed(resolved.layout, resolved.record.unmanaged if resolved.record else (), former)
    if fingerprint is not None:
        with _ANSWERS_LOCK:
            if len(_ANSWERS) >= _ANSWERS_LIMIT:
                _ANSWERS.clear()
            _ANSWERS[key] = (fingerprint, answer)
    return answer


def of(vault_root: Path) -> Layout:
    """The layout of the vault at `vault_root`, from the cache that `managed_of` keeps."""
    return managed_of(vault_root).layout


def bind(vault_root: Path) -> Managed:
    """Resolve the layout of the vault at `vault_root` and bind it as the managed root of this process.

    Vault resolution and service start call it, so the `kbdir` helpers that get no layout of their
    own follow the vault that the process serves. `of` and `managed_of` bind nothing: a caller that
    reads another vault's layout (an import, a planner) must not move the process's own.
    Raises what `inspect` raises, and binds nothing then.
    """
    global _SERVED, _AREAS
    managed = managed_of(vault_root)
    kbdir.bind(managed)
    _SERVED = (managed, Path(vault_root))
    _AREAS = None
    return managed


# --------------------------------------------------------------------------- #
# Areas, homes and path selectors
# --------------------------------------------------------------------------- #


def _compiled_folder(folder: str, layout: Layout) -> str:
    """A compiled folder under `layout`; `folder` is read with or without its `Notes/` parent."""
    if layout is Layout.ROOT:
        return "/".join(note_types.folder_below_notes(folder))
    return note_types.nested_folder(folder)


def area_folder(note_type: note_types.NoteType, layout: Layout | str) -> str | None:
    """The folder a note type's pages sit in under `layout`, relative to the managed root.

    None when the type declares no folder. A compiled type's folder is an area below the
    `Notes/` parent in `nested` and a top-level folder in `root`. A source, evidence or entity
    type sits at the managed root in both layouts, whichever way its value spells the area.
    """
    if note_type.folder is None:
        return None
    if not note_types.compiled(note_type):
        return "/".join(note_types.folder_below_notes(note_type.folder))
    return _compiled_folder(note_type.folder, Layout(layout))


def example_note_path(area: str, leaf: str) -> str:
    """The vault path of a sample compiled page in `area`, laid out as the served vault lays it.

    For an example inside a tool's contract or message, where a literal `<managed root>/Notes/...`
    would name a wrapper folder that a `root` vault does not have.
    """
    return kbdir.managed_join(f"{_compiled_folder(area, kbdir.bound().layout)}/{leaf}")


def home_folder(home: homes.Home, layout: Layout | str) -> str:
    """The folder of a home under `layout`, relative to the managed root."""
    return _compiled_folder(home.folder, Layout(layout))


def area_holder(
    vault_root: Path,
    area: str,
    *,
    types: Mapping[str, note_types.NoteType],
    own_key: str,
    role: str | None,
    deep: bool = False,
) -> str | None:
    """What holds the top-level folder `area` against the entry `own_key`, as a phrase, or None when it is free.

    A `root` vault has no `Notes/` level between its compiled areas, its homes and its group folders
    (`Sources/`, `Entities/`, `Evidence/` and the collection layers), so they share a single namespace and
    a folder cannot serve two of them. `nested` keeps them apart, so it always answers None.
    `types` are the note types whose areas count. `role` is the touched type's role, and None for a
    home. A type collides with the area of a type of another role, since two types of a single role may
    share a group folder and two compiled types are refused by the registry itself. A home collides
    with any type area, except that a home `deep` below a compiled area is a subfolder of it.
    """
    if managed_of(vault_root).layout is not Layout.ROOT:
        return None
    if in_collection_layer(area, folder=True):
        return "a collection layer"
    wanted = vault_name_key(area)
    for key, note_type in types.items():
        folder = None if key == own_key or note_type.folder is None else area_folder(note_type, Layout.ROOT)
        held = PurePosixPath(folder).parts[:1] if folder else ()
        if not held or vault_name_key(held[0]) != wanted:
            continue
        if role is None and deep and note_types.compiled(note_type):
            continue
        if role is None or note_type.role != role:
            return f"the area of note type {key}, whose role is {note_type.role}"
    return None


def typed_folders(vault_root: Path) -> list[tuple[str, str, bool]]:
    """Every folder a registry gives a type or placement: `(folder below the managed root, owner, split by project)`."""
    from . import entity_recurrence, entity_types
    from .vocabulary import registry

    out: list[tuple[str, str, bool]] = []
    lay = of(vault_root)
    # The effective registries, shipped plus overlay: an overlay type owns a folder as well.
    snapshot = registry.load(note_types.SPEC, vault_root)
    for note_type in snapshot.typed.types.values():
        if note_type.folder:
            out.append((area_folder(note_type, lay), f"note type {note_type.key}", note_type.partition == "project"))
    entities = kbdir.managed_relative(entity_recurrence.entities_prefix()).rstrip("/")
    for definition in entity_types.load_entity_types(vault_root).active_definitions:
        out.append((str(PurePosixPath(entities, definition.folder)), f"entity type {definition.id}", False))
    for home in homes.load(vault_root).homes:
        out.append((home_folder(home, lay), f"home {home.key}", False))
    return out


def declared_folders(vault_root: Path) -> frozenset[str]:
    """The exact vault-relative spelling of every folder the layout declares, with its ancestors.

    These are the managed root, the scaffold's folders in it, and each folder a registry gives a
    type or placement (`typed_folders`). Code reads these folders by their exact spelling, so a
    write into a folder split converges on a declared spelling first (`vault.canonical_variant`).
    """
    from .init import scaffold_folders

    declared: set[str] = set()
    for folder in (*scaffold_folders(), *(row[0] for row in typed_folders(vault_root))):
        parts = PurePosixPath(kbdir.managed_join(folder)).parts
        declared.update("/".join(parts[:index]) for index in range(1, len(parts) + 1))
    return frozenset(declared)


def _area_name(folder: str) -> str:
    """The first folder below the `Notes/` parent of a compiled folder, or "" when there is none."""
    parts = PurePosixPath(_compiled_folder(folder, Layout.ROOT)).parts
    return parts[0] if parts else ""


@dataclass(eq=False)
class Registry:
    """What the layout reads from the vault's registries, loaded once for a plan.

    `areas` holds the exact spelling of the first folder below `Notes/` for every compiled
    note type and every home. `group_depths` maps an area's vault name key to the number
    of directory segments it keeps. `findings` names a registry whose areas could not be read.
    """

    basis: note_types.Basis
    areas: frozenset[str]
    group_depths: Mapping[str, int]
    findings: tuple[str, ...] = ()
    _folded: frozenset[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._folded = frozenset(name.casefold() for name in self.areas)

    def has_area(self, name: str, *, exact: bool = False) -> bool:
        """Whether `name` is a registered area; `exact` compares the spelling, else letter case is ignored."""
        return name in self.areas if exact else name.casefold() in self._folded

    def note_type(self, value: object) -> note_types.NoteType | None:
        """The registered type that a page's authored `type:` value names, or None."""
        from . import activation  # imported here so activation can use this module later

        return self.basis.resolve(activation.normalized_page_type(value)).note_type


def load_registry(vault_root: Path) -> Registry:
    """Read the note-type and home registries of the vault, as its owner."""
    root = Path(vault_root)
    basis = note_types.Basis(root, owner_local=True)
    compiled = [basis.resolve(key).note_type for key in basis.keys(note_types.compiled)]
    areas = {
        _area_name(note_type.folder) for note_type in compiled if note_type and note_type.folder
    }
    findings: list[str] = []
    if basis.dependency[0] != "effective":
        findings.append("note_types_overlay_unavailable")
    home_set = homes.load(root)
    if home_set.findings:
        findings.append("homes_overlay_invalid")
    areas.update(_area_name(home.folder) for home in home_set.homes)
    areas.discard("")
    depths = {vault_name_key(area): 1 for area in areas}
    # Roles fix the folder levels; the registries supply every area and group name.
    role_depths = {"entity": 2, "source": 2, "evidence": 3}
    for key in basis.keys(lambda note_type: note_type.role in role_depths):
        note_type = basis.resolve(key).note_type
        if note_type is not None and (folder := area_folder(note_type, Layout.ROOT)):
            depths[vault_name_key(folder.split("/", 1)[0])] = role_depths[note_type.role]
    depths.update({vault_name_key(profile.placement_layer): 2 for profile in collection_profiles.PROFILES.values()})
    return Registry(basis, frozenset(areas), depths, tuple(findings))


def registry_read_error(vault_root: Path) -> LayoutError:
    """The error for a vault whose note-type or home registry `load_registry` could not read, naming the files to fix.

    A registry read refuses a file that is a link, has a second name or cannot be opened. Each registry is
    read again on its own, so the error names only the files that fail; when neither fails alone, it names both.
    """
    root = Path(vault_root)
    named: list[tuple[str, str]] = []
    failed: list[tuple[str, str]] = []
    for spec, pack, located, holds in (
        (note_types.SPEC, note_types.PACK, note_types.overlay_path, "note types"),
        (homes.SPEC, homes.PACK, homes.registry_path, "homes"),
    ):
        try:
            name = f"`{located(root).relative_to(root).as_posix()}`"
        except Exception:  # noqa: BLE001 - the error still names the file when its own lookup fails
            name = f"the schema folder's `{pack}`"
        named.append((name, holds))
        try:
            vocabulary_registry.load(spec, root)
        except vault.PathGuardError:
            failed.append((name, holds))
        except Exception:  # noqa: BLE001 - status and doctor build this error; another failure names no file
            pass
    files = failed or named
    listed = " and ".join(name for name, _holds in files)
    if len(files) == 1:
        message = f"{listed} cannot be read as a regular file."
        remedy = (
            f"Make {listed} a regular, readable file: replace a link with the file it points to, or fix its "
            f"permissions. Keep the file, which holds your own {files[0][1]}."
        )
    else:
        message = f"{listed} cannot be read as regular files."
        remedy = (
            f"Make {listed} each a regular, readable file: replace a link with the file it points to, or fix "
            "its permissions. Keep each file, which holds your own note types or homes."
        )
    return LayoutError("LAYOUT_REGISTRY_UNREADABLE", message, remedy)


class AreaLookup(Protocol):
    """What `translate_path` asks of the registered areas: whether a name is one."""

    def has_area(self, name: str, *, exact: bool = False) -> bool: ...


def translate_path(value: str, target: Layout | str, registry: AreaLookup) -> str:
    """An authored path selector, read in the `target` layout.

    In `root`, a leading managed-root segment drops, and `Notes/<Area>/...` reads as
    `<Area>/...` for a registered area or home. A value whose area slot is a glob, or names
    no registered area, stays as written: the member set of the selector is the proof of a
    translation, not the text. In `nested` the value is returned as it is. Spellings compare
    exactly, because a selector matches letter case exactly.
    """
    if Layout(target) is Layout.NESTED:
        return value
    inside = kbdir.managed_split(value, layout=Layout.NESTED)  # a selector is authored against the wrapper
    rest = value if inside is None else inside
    head, separator, tail = rest.partition("/")
    area, _, _ = tail.partition("/")
    if separator and head == note_types.NOTES_FOLDER and registry.has_area(area, exact=True):
        return tail
    return rest


def entry_places(value: str, target: Layout | str, registry: AreaLookup) -> tuple[str, ...]:
    """The folders that one entry of an `_access.yaml` tier holds, read in the `target` layout.

    A tool can change a registry, and an entry holds its folder all the same. So in `root` an entry `Notes/<X>/...`
    holds the place as written and `<X>/...`, whether or not `<X>` is an area now. A name that the product owns is no
    home, so `Notes/Sources` holds nothing in `Sources/`. In `nested` an entry holds the place as written.
    """
    written = translate_path(value, target, Areas())
    places = [written, translate_path(value, target, registry)]
    head, _, tail = written.partition("/")
    if (Layout(target) is Layout.ROOT and tail and head == note_types.NOTES_FOLDER
            and vault_name_key(tail.partition("/")[0]) not in _shipped_names()):
        places.append(tail)
    return tuple(dict.fromkeys(places))


# --------------------------------------------------------------------------- #
# Path selectors read in the served layout
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Areas:
    """The registered area names, as `translate_path` asks for them, held for one read of the registries.

    Equal area sets compare equal, so a memo that keys by an `Areas` value keeps its entries
    while the registries still name the same areas.
    """

    names: frozenset[str] = frozenset()

    def has_area(self, name: str, *, exact: bool = False) -> bool:
        return name in self.names if exact else name.casefold() in {item.casefold() for item in self.names}


@dataclass(frozen=True, slots=True)
class Reading:
    """The layout that authored path selectors are read in, and the areas that it reads below `Notes/`.

    A planner names both for each side of a move. Every other reader leaves them out and reads the served vault's.
    """

    layout: Layout
    areas: Areas


#: The managed root that `bind` made current, with the vault root it was read from. A selector
#: reads the registries of that vault, so the pair stays together: a managed root that something
#: else bound (a test or a helper that calls `kbdir.bind` itself) has no vault to read.
_SERVED: tuple[Managed, Path] | None = None
#: `(registry generation, vault root, areas)` of the last read.
_AREAS: tuple[int, Path, Areas] | None = None
_READING = threading.local()


def selector_areas() -> Areas | None:
    """The areas that an authored path selector reads below `Notes/` in the vault this process serves.

    None in `nested`: a selector is read as written there. In `root` the areas come from the
    note-type and home registries, read once and read again only when a cached registry changes
    (`vocabulary_registry.generation`). A caller that keys a memo by a selector's answer keys it by
    this value.

    Reading the registries is itself an admitted read, and admission evaluates path selectors, so
    a read that starts here and reaches this function again must not read twice. It gets the areas
    of the last read, else none. That answer only misses a `Notes/<Area>/` selector, and the page
    under admission is a registry file that no such selector names.
    """
    global _AREAS
    managed = kbdir.bound()
    if managed.layout is not Layout.ROOT:
        return None
    served = _SERVED
    if served is None or served[0] is not managed:
        return Areas()
    root = served[1]
    kept = _AREAS
    generation = vocabulary_registry.generation()
    if kept is not None and kept[1] == root and kept[0] == generation:
        return kept[2]
    if getattr(_READING, "active", False):
        return kept[2] if kept is not None and kept[1] == root else Areas()
    _READING.active = True
    try:
        areas = _read_areas(root, kept[2] if kept is not None and kept[1] == root else None)
    finally:
        _READING.active = False
    if kept is not None and kept[1] == root and kept[2] == areas:
        areas = kept[2]  # the same object, so a memo keyed by it stays valid
    _AREAS = (generation, root, areas)
    return areas


def at_former_place(rel: str) -> bool:
    """Whether `rel` lies in the folder that a relayout moved this vault out of, so that nothing proves its scopes.

    A page that comes back there (from a device that was offline, from the trash) keeps the path that the policy
    named before the move, and no selector names that path now. A vault that never moved has no such place.
    """
    former = kbdir.bound().former
    if not former or vault_name_key(rel.replace("\\", "/").strip("/").partition("/")[0]) != former:
        return False
    return bool(former_folder())


def former_folder() -> str:
    """The folder, as a comparison key, that a relayout moved the served vault out of; empty when old places are unknown.

    When the product uses that name at the root too, one path is an old place and a new one, so the answer is empty.
    `--apply` refuses such a name now, but an earlier release did not, and a registry can add the name after a move.
    """
    former = kbdir.bound().former
    if not former or former in _shipped_names():
        return ""
    try:
        areas = selector_areas()
    except LayoutError:
        return former  # the registries cannot be read: the doubt withholds
    return "" if areas is not None and former in {vault_name_key(name) for name in areas.names} else former


def in_former_folder(rel: str) -> bool:
    """Whether `rel`, spelled as an `_access.yaml` tier compares it, lies in the folder that a relayout moved this vault
    out of. Unlike `at_former_place` it asks no registry: a tool can give the folder's name to a home."""
    former = kbdir.bound().former
    return bool(former) and vault_name_key(rel.partition("/")[0]) in (
        former, vault_name_key(reserved_paths.name_key(former)))


def tier_places(rel: str) -> tuple[str, ...]:
    """The paths whose `_access.yaml` tiers all hold for `rel`: its own and, in the folder that a relayout moved the
    vault out of, each place of the old path (`entry_places`). The strictest tier wins, so a further path can only
    restrict."""
    if not in_former_folder(rel):
        return (rel,)
    old = kbdir.managed_join(rel.partition("/")[2], layout=Layout.NESTED)
    return rel, *entry_places(old, Layout.ROOT, selector_areas() or Areas())


def former_places(rel: str) -> tuple[str, ...]:
    """The places that `rel` had below the folder that a relayout moved this vault out of (`entry_places`); none elsewhere.

    It asks no registry whether that folder's name is in use now: a tool can give the name to a home, and a rule for a
    page that stayed behind still holds.
    """
    rel = rel.replace("\\", "/").strip("/")
    below = rel.partition("/")[2]
    if not below or not in_former_folder(rel):
        return ()
    return entry_places(kbdir.managed_join(below, layout=Layout.NESTED), Layout.ROOT, selector_areas() or Areas())


def _read_areas(root: Path, previous: Areas | None) -> Areas:
    """The areas that the registries of `root` name, read as the owner.

    The areas are shared state that every audience reads through: a caller's own view of the
    registries must not decide which selector a page falls under. A registry that cannot be read in
    full keeps the areas of the last read, so a selector that named any of them keeps selecting. With
    no earlier read the read raises: no areas would leave every `Notes/<Area>/` selector selecting
    nothing, and a scope written in that form would release its pages.
    """
    from .governance.principal import owner_local_producer

    try:
        with owner_local_producer(root, "selector_areas"):
            registry = load_registry(root)
    except (vocabulary_registry.RegistryError, vault.PathGuardError, OSError) as error:
        if previous is not None:
            return previous
        raise LayoutError(
            "LAYOUT_AREAS_UNREADABLE",
            f"The note-type and home registries of {root} cannot be read ({type(error).__name__}), so no "
            "path selector can be matched and the request is refused.",
            "Run `evermatter doctor` to see which registry file is damaged, repair it, then retry.",
        ) from error
    names = registry.areas
    if registry.findings and previous is not None:
        names = names | previous.names
    return Areas(frozenset(names))


def area_registry_stamps(root: Path) -> tuple:
    """The stats, following links, of the two registries that name the areas: the note-type overlay and the
    home registry. A release compares them at fixed cost to prove that the areas it read under still hold.
    A registry that is absent, or whose path or stat cannot be read, has a value of its own."""

    def stamp(path_of):
        try:
            status = Path(path_of(root)).stat()
        except FileNotFoundError:
            return "absent"
        except (OSError, vocabulary_registry.RegistryError) as error:
            return f"unreadable:{type(error).__name__}"
        return status.st_dev, status.st_ino, status.st_mtime_ns, status.st_ctime_ns, status.st_size

    return stamp(note_types.overlay_path), stamp(homes.registry_path)


@lru_cache(maxsize=256)
def _read_selectors(values: tuple[str, ...], areas: Areas) -> tuple[str, ...]:
    return tuple(translate_path(value, Layout.ROOT, areas) for value in values)


def areas_of(folders: Iterable[str]) -> Areas:
    """The areas that the `folders` of compiled note types and homes make."""
    return Areas(frozenset(_area_name(folder) for folder in folders) - {""})


def reading_areas(reading: Reading | None = None) -> Areas | None:
    """The areas that `reading` reads selectors with, or those of the served vault; None where they are read as written."""
    if reading is None:
        return selector_areas()
    return reading.areas if reading.layout is Layout.ROOT else None


def read_selectors(values: tuple[str, ...], reading: Reading | None = None) -> tuple[str, ...]:
    """Authored path selector values, read in the layout that this process serves, or as `reading` says.

    Every reader that matches a page by an authored path (a governance `paths` or `refs` value,
    an instance binding, a topic carrier) reads it through this function, and an entry of
    `_access.yaml` through `tier_selectors`; no file is rewritten. In `nested` the values come
    back as they are. In `root` each value goes through `translate_path` with the areas of the
    served vault; the result is cached by the values and the areas, so a policy or registry read
    translates once, not once per page.
    """
    areas = reading_areas(reading)
    return values if areas is None else _read_selectors(values, areas)


def read_selector(value: str) -> str:
    """One authored path selector value, read in the layout that this process serves."""
    return read_selectors((value,))[0]


@lru_cache(maxsize=256)
def _other_places(values: tuple[str, ...], areas: Areas) -> tuple[str, ...]:
    places = []
    for value in values:
        written = translate_path(value, Layout.ROOT, Areas())
        head, _, tail = written.partition("/")
        name, below, _ = tail.partition("/")
        if (
            head != note_types.NOTES_FOLDER or not name
            or any(mark in name for mark in "*?[")
            or not below and name.lower().endswith(".md")  # a page of `Notes/` itself, which is no area
        ):
            continue
        if areas.has_area(name, exact=True):
            places.append(written)
        elif vault_name_key(name) not in _shipped_names():
            places.append(tail)
    return tuple(dict.fromkeys(places))


def other_places(values: tuple[str, ...], reading: Reading | None = None) -> tuple[str, ...]:
    """The place that `read_selectors` leaves out for each value `Notes/<X>/...` of a `root` vault; none in `nested`.

    A tool can change a registry, and a rule holds until its owner changes it. So a scope also takes in what lies in
    `<X>/` while no registry names `<X>`, and in `Notes/<X>/` while one does. A glob in the place of `<X>` names no
    area. A product folder that is no area, such as `Records/`, is no other place: `Notes/Records/` never named it.
    """
    areas = reading_areas(reading)
    return () if areas is None else _other_places(values, areas)


@lru_cache(maxsize=256)
def _tier_selectors(values: tuple[str, ...], areas: Areas) -> tuple[str, ...]:
    return tuple(dict.fromkeys(place for value in values for place in entry_places(value, Layout.ROOT, areas)))


def tier_selectors(values: tuple[str, ...]) -> tuple[str, ...]:
    """The folders that the entries of one `_access.yaml` tier hold in the layout that this process serves (`entry_places`)."""
    areas = selector_areas()
    return values if areas is None else _tier_selectors(values, areas)


@lru_cache(maxsize=256)
def _bound_to(fingerprint: str, areas: Areas, former: str) -> str:
    names = "\0".join(sorted(areas.names))
    bound = f"{fingerprint}\0{names}" + (f"\0{former}/" if former else "")
    return hashlib.sha256(bound.encode()).hexdigest()


def fold_selector_identity(fingerprint: str) -> str:
    """`fingerprint` of a live file that holds authored selectors, bound to the areas that read them.

    In `root` a `Notes/<Area>/` selector selects the area's folder only while `<Area>` is registered,
    so the same file bytes name other pages once a registry save adds an area. Every index, cache and
    recall checkpoint that follows such a fingerprint must therefore follow the area set too, and
    the folder that a relayout moved the vault out of (`at_former_place`). In
    `nested` a selector is read as written, so the fingerprint comes back as it is and no stored
    state of a `nested` vault is invalidated.

    Fold a fingerprint that is a pure function of live files (`_access.yaml`) and is rebuilt when it
    moves. Do not fold the governance `Policy.fingerprint`: a stored policy generation is verified by
    recompiling its stored document bytes, so a fingerprint that carried the area set would stop
    matching its own generation at the first registry save.
    """
    areas = selector_areas()
    return fingerprint if areas is None else _bound_to(fingerprint, areas, former_folder())


# --------------------------------------------------------------------------- #
# Names
# --------------------------------------------------------------------------- #

# A date prefix is a field format, not a meaning: four digits, a month and optionally a day.
_DAY_PREFIX = re.compile(r"(\d{4})-(\d{2})-(\d{2})-", re.ASCII)
_MONTH_PREFIX = re.compile(r"(\d{4})-(\d{2})-", re.ASCII)


def date_prefix(stem: str) -> str:
    """The `YYYY-MM-DD-` or `YYYY-MM-` that starts `stem` when it parses as a date, else ""."""
    for pattern in (_DAY_PREFIX, _MONTH_PREFIX):
        found = pattern.match(stem)
        if found is None:
            continue
        year, month, *day = (int(part) for part in found.groups())
        try:
            date(year, month, day[0] if day else 1)
        except ValueError:
            continue
        return found.group(0)
    return ""


# --------------------------------------------------------------------------- #
# The per-page mapping
# --------------------------------------------------------------------------- #


class NameClass(StrEnum):
    """Whether a page's file name follows its title (derived) or stays as it is (fixed)."""

    DERIVED = "derived"
    FIXED = "fixed"


class FixedBecause(StrEnum):
    """Why a page keeps its name. The closed reasons `place` can give, for a plan to count."""

    NOT_MARKDOWN = "not_markdown"
    MACHINERY = "machinery_folder"
    NAVIGATION = "navigation_page"
    COLLECTION = "collection_page"
    UNTYPED = "no_registered_type"
    ROLE_KEEPS_NAME = "role_keeps_name"
    OUTSIDE_AREA = "outside_registered_area"
    NO_TITLE = "no_frontmatter_title"
    NO_USABLE_NAME = "no_usable_name"
    EXTRACTION_PART = "extraction_part"
    # The writer, the access kernel and the backfills bind a page named `<file>.md` to the file beside it by that name.
    FILE_SIDECAR = "sidecar_of_a_file"
    RAW_PROTECTED = "raw_protection_marker"


@dataclass(frozen=True, slots=True)
class Placement:
    """Where a single page of a `nested` vault goes in `root`, before names are made unique.

    `stem` is the corrected title name of a derived page and the current stem of a fixed page.
    `holds_name` says whether the page takes part in vault-wide name uniqueness: a Markdown
    page outside the machinery folders.
    """

    current_path: str
    new_dir: str
    name_class: NameClass
    stem: str
    extension: str
    date_prefix: str = ""
    holds_name: bool = True
    corrections: tuple[str, ...] = ()
    fixed_because: FixedBecause | None = None
    #: The `<X>` of a `Notes/<X>` folder that names no registered area: its pages keep the `Notes/` level.
    unregistered_folder: str | None = None


def _area_below_notes(folders: list[str], registry: Registry) -> tuple[bool, str | None]:
    """Whether the folders lead into a registered area below `Notes/`, and else the unregistered `Notes/<X>` they enter."""
    if len(folders) < 2 or folders[0].casefold() != note_types.NOTES_FOLDER.casefold():
        return False, None
    return (True, None) if registry.has_area(folders[1]) else (False, folders[1])


def in_collection_layer(managed_relative: str, *, folder: bool = False) -> bool:
    """Whether a path below the managed root lies in a collection layer, the folders that the collection store owns.

    The layer folder itself is no path below it, unless `folder` counts it.
    """
    head, separator, _rest = managed_relative.partition("/")
    return (bool(separator) or folder) and vault_name_key(head) in {
        vault_name_key(profile.placement_layer) for profile in collection_profiles.PROFILES.values()
    }


def _placement_directory(
    path: str, folders: list[str], registry: Registry, *, registered_note: bool, exempt: bool,
) -> str:
    segments = folders[1:] if registered_note else folders
    depth = registry.group_depths.get(vault_name_key(segments[0])) if segments and not exempt else None
    if depth is None or depth >= len(segments):
        return "/".join(segments)
    # Retain product-owned child folders with their original while dropping surrounding partitions.
    from . import document_containers, extraction_parts, scene_frames

    if (
        segments[-1].endswith(scene_frames.FRAMES_DIR_SUFFIX)
        or document_containers.container_of(path) is not None
        or extraction_parts.source_page_for(PurePosixPath(path)) is not None
    ):
        return "/".join([*segments[:depth], segments[-1]])
    return "/".join(segments[:depth])


def place(
    current_path: str,
    *,
    type_value: object,
    title: object,
    registry: Registry,
    files: AbstractSet[str],
) -> Placement | None:
    """Where the page at `current_path` goes in `root`, or None when it is outside the managed root.

    `type_value` and `title` are the page's frontmatter values, or None for a file with no
    frontmatter. The managed root and the `Notes/` prefix drop before a registered area.
    The folder keeps its declared group levels and drops the partitions below them.
    A `Notes/<X>` folder with no registered area keeps its
    level and is named in `unregistered_folder`. The name class follows the page's note type,
    and the first rule that keeps a name wins. `files` holds the vault path key of every file
    the plan lists, so a name-bound original and its sidecar can keep their names together.
    """
    from . import semantic_contract
    from .governance import raw_protection
    from .vault_store import ownership

    below = kbdir.managed_split(current_path, layout=Layout.NESTED)  # the planner's source is a `nested` vault
    if not below:
        return None
    *folders, filename = below.split("/")
    in_area, unregistered = _area_below_notes(folders, registry)
    markdown = ownership.is_markdown(filename)
    # The write gate's own list of generated navigation names; a bare Markdown name matches no folder.
    navigation = markdown and semantic_contract.compiled_route_exempt(filename)
    # A page directly in `Notes/` moves to the managed root, as no `Notes/` level exists in `root`. The
    # nested Notes hub stays: at the root it would take the top index's name, and `root` never refreshes it.
    loose_in_notes = (
        len(folders) == 1 and folders[0].casefold() == note_types.NOTES_FOLDER.casefold() and not navigation
    )
    machinery = vault.in_excluded_scan_dir(current_path)
    collection = in_collection_layer(below)
    new_dir = _placement_directory(
        # A collection's subfolders can have their own manifests and ownership.
        current_path, folders, registry, registered_note=in_area or loose_in_notes,
        exempt=machinery or collection or unregistered is not None,
    )
    if raw_protection.marked("/".join(folders)):
        # A marked partition carries protection for every file below it, even if a companion is missing.
        new_dir = "/".join(folders[1:] if in_area or loose_in_notes else folders)
    stem, extension = (
        (filename[: -len(".md")], filename[-len(".md") :]) if markdown else (filename, "")
    )

    def keep(because: FixedBecause) -> Placement:
        return Placement(
            current_path,
            new_dir,
            NameClass.FIXED,
            stem,
            extension,
            # A part page is named by its position and shares that name with the parts of every other page.
            holds_name=markdown and not machinery and because is not FixedBecause.EXTRACTION_PART,
            fixed_because=because,
            unregistered_folder=unregistered,
        )

    if not markdown:
        return keep(FixedBecause.NOT_MARKDOWN)
    if machinery:
        return keep(FixedBecause.MACHINERY)
    # Deferred: extraction_parts reaches preserve and the audit, and this module loads under governance.
    from . import extraction_parts, preserve

    if extraction_parts.source_page_for(PurePosixPath(current_path)) is not None:
        return keep(FixedBecause.EXTRACTION_PART)
    if preserve.has_sidecar_pair(current_path, files):
        return keep(FixedBecause.FILE_SIDECAR)
    if raw_protection.marked(filename):
        return keep(FixedBecause.RAW_PROTECTED)
    if navigation:
        return keep(FixedBecause.NAVIGATION)
    if collection:
        return keep(FixedBecause.COLLECTION)
    note_type = registry.note_type(type_value)
    if note_type is None:
        return keep(FixedBecause.UNTYPED)
    if not note_types.titled_name(note_type):
        return keep(FixedBecause.ROLE_KEEPS_NAME)
    if note_types.compiled(note_type) and not in_area:
        return keep(FixedBecause.OUTSIDE_AREA)
    if not isinstance(title, str) or not title.strip():
        return keep(FixedBecause.NO_TITLE)
    corrected = corrected_title_name(title)
    if not corrected.name:
        return keep(FixedBecause.NO_USABLE_NAME)
    # A source is named by its capture date, and the pack declares no stem for it yet.
    dated = (
        note_type.stem == "dated"
        or note_type.stem == "started"
        or note_types.captured_source(note_type)
    )
    return Placement(
        current_path,
        new_dir,
        NameClass.DERIVED,
        corrected.name,
        extension,
        date_prefix=date_prefix(stem) if dated else "",
        corrections=corrected.corrections,
        unregistered_folder=unregistered,
    )


# --------------------------------------------------------------------------- #
# Vault-wide uniqueness
# --------------------------------------------------------------------------- #

UNMAPPABLE_SAME_PATH = "same_new_path"
UNMAPPABLE_NO_NAME_FITS = "no_name_fits"


@dataclass(frozen=True, slots=True)
class Allocation:
    """The final path of a page in `root`. `number` is 1 for the plain name, else the suffix ` (<number>)`."""

    current_path: str
    new_path: str
    number: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class Unmappable:
    """A page that cannot be given its own new path, with the other pages that want its path."""

    current_path: str
    reason: str
    also: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Allocations:
    """The outcome of `allocate`: placed pages and unmappable pages, each sorted by current path."""

    placed: tuple[Allocation, ...]
    unmappable: tuple[Unmappable, ...]


def _join(new_dir: str, filename: str) -> str:
    return f"{new_dir}/{filename}" if new_dir else filename


def new_place(path: str, recorded: Mapping[str, str], registry: Registry) -> tuple[str, str]:
    """The old place of a file at the former place `path`, as the relayout spelled it, and its place at the root.

    That is the `recorded` one, else the folder that `place` gives it, where the file keeps its name.
    """
    old = kbdir.managed_join(path.partition("/")[2], layout=Layout.NESTED)
    if (new := recorded.get(old)) is None:
        placed = place(old, type_value=None, title=None, registry=registry, files=frozenset())
        new = _join(placed.new_dir, old.rpartition("/")[2])
    return old, new


def allocate(placements: Iterable[Placement]) -> Allocations:
    """Give every page a final path, with derived names unique across the vault.

    Names compare under `free_name_key` (NFKC, then casefold), the key by which a path finds its page.
    Pages that hold a name, fixed and derived alike, share a single namespace. A fixed name never changes, so a derived name that equals it takes a
    suffix whatever the order. Among derived names that collide, the first by current path
    keeps the plain name, and each later page takes the lowest ` (n)` that no page holds, from
    ` (2)`. A page that keeps its plain name is never pushed off it by another page's suffix.
    Two pages that would take the same new path, and a derived page whose name leaves no room
    under the byte cap, are unmappable. The result depends only on the input set.
    """
    ordered = sorted(placements, key=lambda placement: placement.current_path)
    taken = {
        free_name_key(placement.stem)
        for placement in ordered
        if placement.name_class is NameClass.FIXED and placement.holds_name
    }
    chosen: dict[str, Allocation] = {}
    unmappable: list[Unmappable] = []
    later: list[tuple[Placement, str]] = []
    plain_names: set[str] = set()
    for placement in ordered:
        if placement.name_class is NameClass.FIXED:
            chosen[placement.current_path] = Allocation(
                placement.current_path,
                _join(placement.new_dir, placement.stem + placement.extension),
                1,
                False,
            )
            continue
        fitted = fit_filename(
            placement.stem, date_prefix=placement.date_prefix, extension=placement.extension
        )
        if fitted is None:
            unmappable.append(Unmappable(placement.current_path, UNMAPPABLE_NO_NAME_FITS))
            continue
        key = free_name_key(fitted[0])
        if key in taken or key in plain_names:
            later.append((placement, key))
            continue
        plain_names.add(key)
        chosen[placement.current_path] = Allocation(
            placement.current_path,
            _join(placement.new_dir, fitted[0] + placement.extension),
            1,
            fitted[1],
        )
    # Every plain name is held before any suffix is chosen, so a suffix never takes a name that a page keeps.
    taken |= plain_names
    next_number: dict[str, int] = {}
    for placement, key in later:
        number = next_number.get(key, 2)
        while True:
            fitted = fit_filename(
                placement.stem,
                date_prefix=placement.date_prefix,
                number=number,
                extension=placement.extension,
            )
            if fitted is None:
                unmappable.append(Unmappable(placement.current_path, UNMAPPABLE_NO_NAME_FITS))
                break
            if free_name_key(fitted[0]) not in taken:
                taken.add(free_name_key(fitted[0]))
                next_number[key] = number + 1
                chosen[placement.current_path] = Allocation(
                    placement.current_path,
                    _join(placement.new_dir, fitted[0] + placement.extension),
                    number,
                    fitted[1],
                )
                break
            number += 1
    by_path: dict[tuple[str, str], list[str]] = {}
    for allocation in chosen.values():
        parent, _, filename = allocation.new_path.rpartition("/")
        # Compatibility punctuation can distinguish folders. Only filenames share the NFKC lookup key.
        key = vault_name_key(parent), free_name_key(filename)
        by_path.setdefault(key, []).append(allocation.current_path)
    for group in by_path.values():
        if len(group) > 1:
            unmappable.extend(
                Unmappable(
                    path,
                    UNMAPPABLE_SAME_PATH,
                    tuple(sorted(other for other in group if other != path)),
                )
                for path in group
            )
    clashing = {item.current_path for item in unmappable}
    return Allocations(
        tuple(chosen[path] for path in sorted(chosen) if path not in clashing),
        tuple(sorted(unmappable, key=lambda item: item.current_path)),
    )


def final_paths(placements: Iterable[Placement], allocations: Allocations) -> dict[str, str]:
    """The new path of every placed file. A part page follows its source page's new folder, never its own."""
    # Deferred for the same import-cycle reason as in the placement rule above.
    from . import extraction_parts

    moved = {allocation.current_path: allocation.new_path for allocation in allocations.placed}
    for placement in placements:
        if placement.fixed_because is not FixedBecause.EXTRACTION_PART:
            continue
        if placement.current_path not in moved:
            continue
        source = extraction_parts.source_page_for(PurePosixPath(placement.current_path))
        new_source = moved.get(source.as_posix()) if source is not None else None
        if new_source is not None:
            folder = extraction_parts.folder_for(PurePosixPath(new_source))
            moved[placement.current_path] = (
                folder / PurePosixPath(placement.current_path).name
            ).as_posix()
    return moved

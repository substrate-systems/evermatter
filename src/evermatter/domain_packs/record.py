"""One guarded document per installed pack. Guidance selection can be rewritten without losing provenance."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, fields
from itertools import islice
from pathlib import Path
from typing import Any

from .. import held_fs, kbdir, knowledge_packs, vault
from .errors import PackError
from .format import KIND_COLLECTION, KIND_SKILL

RECORDS_DIR = "installed"
SOURCES_DIR = "sources"
EXPORTS_DIR = "exports"
RECORD_VERSION = 1

# The four states of a pack's life that design D4 names: a closed set the record format fixes.
INSTALLING, INSTALLED, UPGRADING, DISABLED = "installing", "installed", "upgrading", "disabled"
STATES = (INSTALLING, INSTALLED, UPGRADING, DISABLED)  # nosemgrep: ep-word-set -- the record format's closed pack states.
DISABLE_ACTION, ENABLE_ACTION = "disable", "enable"
# How a part reached the vault: created by the pack, mapped onto an existing part, or skipped by the caller.
CREATED, MAPPED, SKIPPED = "created", "mapped", "skipped"

# The confirmed plan's action vocabulary. A collision remains a preview state and cannot be saved.
CREATE, MAP_ACTION, SKIP_ACTION, PRESENT, RESOLVE = "create", "map", "skip", "present", "resolve"
KEEP, APPLY, REBASE, HOLD, LEAVE_DELETED, GONE = "keep", "apply", "rebase", "hold", "leave_deleted", "gone"
INSTALL_PART_ACTIONS = frozenset({CREATE, MAP_ACTION, SKIP_ACTION, PRESENT})
UPGRADE_PART_ACTIONS = INSTALL_PART_ACTIONS | {KEEP, APPLY, REBASE, HOLD, LEAVE_DELETED, RESOLVE, GONE}


@dataclass(slots=True)
class PartRecord:
    """One part that landed (or was mapped or skipped), with what a later operation compares against."""

    id: str
    kind: str
    disposition: str
    #: A collection identity, a skill's vault path, or a registry name; None for a skipped part.
    target: str | None = None
    #: The canonical hash of the pack's part as installed, and the version whose kept source holds that text.
    base_hash: str | None = None
    base_version: str | None = None
    #: Expected manifest after an in-progress guarded revision that closes a reference cycle.
    closing_hash: str | None = None
    #: A skill's status as its pack file declares it (None: no status), and the status a pack operation last wrote.
    declared_status: str | None = None
    written_status: str | None = None
    #: The installed skill still belongs to the pack if the owner moves its page.
    skill_identity: str | None = None
    #: The fields that the confirmed skill base owns. Older records preserve fields with unknown ownership.
    skill_base_fields: list[str] = field(default_factory=list)
    #: A base keeps the paths its skill symbols resolved to, even after those skills move.
    base_skill_paths: dict[str, str] = field(default_factory=dict)
    #: Old references must resolve even after their collection leaves the active pack.
    base_collections: dict[str, dict[str, str]] = field(default_factory=dict)
    #: A file-mode batch can stop between the record and the skill. This binds the skill's original bytes.
    switch_before_hash: str | None = None
    #: Vocabulary keys that this pack added, each with its canonical entry hash.
    keys: dict[str, str] = field(default_factory=dict)
    #: A key the previous version offered may have been present before install, then deleted by the owner.
    declared_keys: list[str] = field(default_factory=list)
    #: Why the part awaits review, or None. ``{"reason": ..., "differences": [...], "proposed": {...}}``.
    held: dict[str, Any] | None = None
    #: Differences the user accepted for a mapped collection, bound to both field definitions.
    accepted_differences: list[str] = field(default_factory=list)
    in_pack: bool = True

    @classmethod
    def from_dict(cls, raw: Any) -> PartRecord:
        if not isinstance(raw, dict) or (raw.get("held") is not None and not isinstance(raw["held"], dict)):
            raise ValueError("pack parts must be keyed records")
        paths = raw.get("base_skill_paths", {})
        if not isinstance(paths, dict) or any(not isinstance(path, str) for path in paths.values()):
            raise ValueError("base skill paths must be text")
        targets = raw.get("base_collections", {})
        if not isinstance(targets, dict) or not all(isinstance(item, dict) and isinstance(item.get("id"), str)
                                                   and isinstance(item.get("page"), str) for item in targets.values()):
            raise ValueError("base collection bindings need a collection id and page")
        names = {item.name for item in fields(cls)}
        return cls(**{name: value for name, value in raw.items() if name in names})


@dataclass(slots=True)
class PackRecord:
    id: str
    version: str
    state: str
    plan_id: str
    #: The confirmed plan, as install recorded it before writing anything.
    plan: dict[str, Any]
    capabilities: list[dict[str, Any]]
    #: Vault-relative path of the kept source zip.
    source: str
    parts: dict[str, PartRecord] = field(default_factory=dict)
    #: Reserve identities before creating pages. A retry must distinguish our write from an identical owner page.
    creation_ids: dict[str, str] = field(default_factory=dict)
    initial_status: str | None = None
    #: The install or upgrade that settled the parts and still needs to finish switching skills.
    switch_pending: str | None = None
    #: "install" or "upgrade" when pack.disable dropped an unfinished one: the parts that landed stay, the pack is not complete, and pack.enable refuses.
    dropped: str | None = None
    #: The confirmed digests of previous source versions named by part bases.
    earlier_sources: dict[str, str] = field(default_factory=dict)

    title: str | None = None
    #: One confirmed replacement can land before its completion reaches the record.
    taking: dict[str, str] = field(default_factory=dict)
    #: A retry must reach the next part even if rechecking earlier decisions would exhaust the request.
    completed: dict[str, str] = field(default_factory=dict)

    def source_digest(self, version: str) -> str | None:
        return self.plan.get("source_digest") if version == self.version else self.earlier_sources.get(version)

    def part_pages(self) -> dict[str, str]:
        """The landing paths recorded in the confirmed plan, keyed by part id."""
        return {part["id"]: part["page"] for part in self.plan.get("parts", []) if part.get("page")}

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, part_id: str | None = None) -> PackRecord:
        raw = pack_document(raw)
        raw_parts = part_documents(raw)
        if part_id is not None:
            raw_parts = {part_id: raw_parts[part_id]} if part_id in raw_parts else {}
        parts = {key: PartRecord.from_dict(part) for key, part in raw_parts.items()}
        return cls(**{**{key: value for key, value in raw.items() if key != "parts"}, "parts": parts})


@dataclass(slots=True)
class Record:
    """One pack, bound to its destination even when the file is absent."""

    id: str
    entry: PackRecord | None
    guard: vault.PathGuard

    def installed(self) -> PackRecord:
        if self.entry is None:
            raise unreadable(record_rel(self.id))
        return self.entry


def directory() -> str:
    return kbdir.managed_join(f"{knowledge_packs.PACK_SELECTION_DIR}/{RECORDS_DIR}")


def record_key(pack_id: str) -> str:
    return hashlib.sha256(pack_id.encode()).hexdigest()


def _relative(key: str) -> str:
    # Two digest bytes spread records over small folders. A cursor can skip earlier folders without opening them.
    return f"{directory()}/{key[:2]}/{key[2:4]}/{key[4:]}.json"


def record_rel(pack_id: str) -> str:
    return _relative(record_key(pack_id))


# One shared scan budget, including packs without a hold in the requested review state.
PAGE_SIZE = 16


def page_keys(root: Path, start: str = "") -> tuple[list[str], str | None]:
    """The continuation names the first unread record. Finding it opens no additional record."""
    if start and not re.fullmatch("[0-9a-f]{64}", start):
        raise ValueError("Invalid pack cursor. Restart the list without a cursor.")
    keys = list(islice(_keys(root, start), PAGE_SIZE + 1))
    return keys[:PAGE_SIZE], keys[PAGE_SIZE] if len(keys) > PAGE_SIZE else None


def _keys(root: Path, start: str = "") -> Iterator[str]:
    """Visit records in digest order. A continuation never depends on local directory iteration order."""
    if not os.path.lexists(root / directory()):
        return

    def visit(fs: held_fs.HeldFilesystem, relative: str, prefix: str) -> Iterator[str]:
        with fs.parent(relative).require() as folder:
            names = sorted(fs.iter_names(folder))
        for name in names:
            if len(prefix) == 4:
                if re.fullmatch(r"[a-f0-9]{60}\.json", name) and (key := prefix + name[:-5]) >= start:
                    yield key
            elif re.fullmatch("[a-f0-9]{2}", name) and (branch := prefix + name) >= start[:len(prefix) + 2]:
                yield from visit(fs, f"{relative}/{name}", branch)

    try:
        with held_fs.acquire(root).require() as fs:
            yield from visit(fs, directory(), "")
    except (OSError, held_fs.HeldFsError) as error:
        raise unreadable() from error


def source_rel(pack_id: str, version: str) -> str:
    # A bounded lowercase leaf preserves exact version identity on case-insensitive filesystems.
    key = hashlib.sha256(f"{pack_id}\0{version}".encode()).hexdigest()
    return kbdir.managed_join(f"{knowledge_packs.PACK_SELECTION_DIR}/{SOURCES_DIR}/{key}.zip")


def export_rel(pack_id: str, version: str) -> str:
    """Where an export of ``pack_id`` at ``version`` lands, apart from the kept sources."""
    return kbdir.managed_join(f"{knowledge_packs.PACK_SELECTION_DIR}/{EXPORTS_DIR}/{pack_id}-{version}.zip")


def is_pack_state_path(rel: str) -> bool:
    """Whether ``rel`` is a file a domain pack operation keeps under ``_Packs``: the record, the kept sources and the export ZIPs.

    The guidance-pack selection file beside them is not pack state and stays readable. The egress gate refuses these paths to
    every caller that lacks whole-corpus access: a ZIP and a kept source hold text copied from pages that governance may
    withhold, and the record names pages that it may withhold.
    """
    folded = rel.replace("\\", "/").casefold()
    if f"{knowledge_packs.PACK_SELECTION_DIR}/".casefold() not in folded:  # the hot gate: most paths stop here
        return False
    base = kbdir.managed_join(knowledge_packs.PACK_SELECTION_DIR).casefold() + "/"
    if not folded.startswith(base):
        return False
    rest = folded[len(base):]
    return rest.startswith((f"{RECORDS_DIR}/", f"{SOURCES_DIR}/", f"{EXPORTS_DIR}/"))


def read(root: Path, pack_id: str) -> Record:
    relative = record_rel(pack_id)
    if not os.path.lexists(root / relative):
        return Record(pack_id, None, vault.PathGuard.capture(root, relative, leaf_policy="absent"))
    raw, guard = read_document(root, record_key(pack_id))
    return Record(pack_id, parse(raw), guard)


def parse(raw: dict[str, Any]) -> PackRecord:
    try:
        return PackRecord.from_dict(raw)
    except (ValueError, KeyError, TypeError) as error:
        raise unreadable() from error


def read_document(root: Path, key: str, *, limit: int | None = None) -> tuple[dict[str, Any], vault.PathGuard]:
    """Read a single guarded document without constructing unrelated parts."""
    relative = _relative(key)
    try:
        if limit is None:
            data, guard = vault.read_guarded_bytes(root, root / relative)
        else:
            data, guard = vault.read_bounded_guarded_bytes(root, relative, limit=limit)
        raw = json.loads(data)
        if not isinstance(raw, dict) or raw.get("record_version") != RECORD_VERSION:
            raise ValueError("unrecognised pack record version")
        document = pack_document(raw["pack"])
        if record_key(document["id"]) != key:
            raise ValueError("the pack identity differs from its record path")
        return document, guard
    except (ValueError, KeyError, TypeError, RecursionError, OSError, vault.VaultPathError) as error:
        raise unreadable(relative) from error


def unreadable(relative: str | None = None) -> PackError:
    return PackError("PACK_RECORD_UNREADABLE", "an installed pack record is not valid.",
                     f"Restore {relative or directory()} from a backup before using the affected pack.")


def part_documents(pack: Any) -> dict[str, Any]:
    parts = pack.get("parts", {}) if isinstance(pack, dict) else None
    if not isinstance(parts, dict):
        raise ValueError("pack parts must be keyed records")
    return parts


def plan_fingerprint(document: dict[str, Any]) -> str:
    """The canonical digest shared by preview, publication and resume."""
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def pack_document(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not all(isinstance(raw.get(key), str) for key in ("id", "version", "state", "plan_id", "source")):
        raise ValueError("a pack record must name its identity, state, plan and source")
    if raw["state"] not in STATES or not isinstance(raw.get("capabilities"), list) or not all(isinstance(item, dict) for item in raw["capabilities"]):
        raise ValueError("the pack must have a known state and a list of capabilities")
    if not isinstance(raw.get("plan"), dict) or not isinstance(raw.get("earlier_sources", {}), dict):
        raise ValueError("pack provenance must hold a plan and keyed source digests")
    identities = raw.get("creation_ids", {})
    if not isinstance(identities, dict) or not all(isinstance(value, str) and value for value in identities.values()):
        raise ValueError("a creation identity must be text")
    completed = raw.get("completed", {})
    if not isinstance(completed, dict) or not all(isinstance(value, str) for value in completed.values()):
        raise ValueError("pack progress must contain the outcome of each completed part")
    plan = raw["plan"]
    parts = plan.get("parts", [])
    if not isinstance(parts, list) or any(not _valid_plan_part(part) for part in parts):
        raise ValueError("a pack plan must hold the action and destination of each part")
    if len({part["id"] for part in parts}) != len(parts):
        raise ValueError("a pack plan must name each part once")
    if raw.get("dropped") not in (None, "install", "upgrade"):
        raise ValueError("a dropped marker names the install or the upgrade")
    taking = raw.get("taking", {})
    if not isinstance(taking, dict) or (taking and not all(isinstance(taking.get(k), str) for k in ("id", "after", "base"))):
        raise ValueError("a pending replacement needs its part and both result hashes")
    pending = raw.get("switch_pending")
    if raw["state"] in (INSTALLING, UPGRADING) or pending in ("install", "upgrade"):
        if any(part["action"] == CREATE and part["kind"] in (KIND_SKILL, KIND_COLLECTION) and part["id"] not in identities
               for part in parts):
            raise ValueError("the confirmed page creation lacks its reserved identity")
        resolutions = plan.get("resolutions")
        if not (parts and isinstance(plan.get("strategy"), str) and isinstance(plan.get("source_digest"), str)
                and isinstance(plan.get("observed_digest"), str) and isinstance(resolutions, dict)
                and all(isinstance(value, dict) and len(value) == 1 for value in resolutions.values())):
            raise ValueError("an unfinished pack must hold a confirmed plan that can resume")
    if "observed_digest" in plan and plan_fingerprint(plan) != raw["plan_id"]:
        raise ValueError("the saved plan differs from the plan the owner confirmed")
    return raw


def _valid_plan_part(part: Any) -> bool:
    return (
        isinstance(part, dict)
        and all(isinstance(part.get(key), str) for key in ("id", "kind", "action"))
        and part["action"] in UPGRADE_PART_ACTIONS
        and all(key in part and (part[key] is None or isinstance(part[key], str)) for key in ("target", "page"))
        and all(isinstance(part.get(key, []), list) and all(isinstance(item, str) for item in part.get(key, []))
                for key in ("adds", "accepted", "optional_fields"))
        and (part.get("before_hash") is None or isinstance(part["before_hash"], str))
    )


def render(record: Record) -> str:
    try:
        document = record.installed().as_dict()
        if document["id"] != record.id:
            raise ValueError("the destination belongs to another pack")
        PackRecord.from_dict(document)
        return json.dumps({"record_version": RECORD_VERSION, "pack": document}, ensure_ascii=False, sort_keys=True) + "\n"
    except (ValueError, KeyError, TypeError) as error:
        raise PackError("PACK_RECORD_UPDATE_INVALID", "the proposed pack record is invalid. The update was not written.",
                        "Report this operation and its error code to the Evermatter maintainer.") from error


def planned_write(root: Path, record: Record) -> vault.PlannedWrite:
    """The write of ``record`` as it now stands, bound to the bytes that ``read`` returned."""
    path = Path(root) / record_rel(record.id)
    return vault.PlannedWrite(path, render(record), guard=record.guard, ensure_directories=(path.parent,))


# nosemgrep: ep-word-set -- the batch writer's own closed codes for bytes that moved under a guard
_GUARD_CHANGED = frozenset({"PATH_GUARD_CHANGED", "PATH_GUARD_CONTENT"})


def write(root: Path, record: Record, *also: vault.PlannedWrite) -> Record:
    """Write the record and any ``also`` writes in one batch, or refuse when another operation changed the record since ``read``.

    Returns the record as written.
    """
    try:
        # A file-mode batch can stop between members. Keep its source before publishing the plan that refers to it.
        vault.batch_atomic_write([*also, planned_write(root, record)], vault_root=Path(root))
    except vault.PathGuardError as error:
        if getattr(error, "code", "") not in _GUARD_CHANGED:
            raise
        raise PackError("PACK_RECORD_CHANGED", "another pack operation changed the record of installed packs.",
                        "Run the operation again; it reads the record afresh.") from error
    return read(root, record.id)


def rebind_written(root: Path, record: Record) -> None:
    """Rebind a record committed alongside a governed skill status write."""
    content = render(record)
    digest = vault.content_hash(content)
    record.guard = vault.PathGuard.capture(root, record_rel(record.id), leaf_policy="content", expected_content_hash=digest)


def source_write(root: Path, pack_id: str, version: str, data: bytes) -> vault.PlannedWrite:
    """The kept source zip. A zip is no ``SKILL.md`` page, so a kept source exposes no skill."""
    return zip_write(root, source_rel(pack_id, version), data)


def zip_write(root: Path, rel: str, data: bytes) -> vault.PlannedWrite:
    """A create-only write of a zip at ``rel``, which must not exist."""
    path = Path(root) / rel
    content = vault.PreparedBinaryContent(io.BytesIO(data), len(data), hashlib.sha256(data).hexdigest())
    # A binary batch member must be a create-only write of a missing file; a kept source is never overwritten.
    return vault.PlannedWrite(path, content, create_only=True, expected_hash=vault.MISSING_CONTENT_HASH, ensure_directories=(path.parent,))

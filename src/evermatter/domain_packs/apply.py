"""Applying a pack's new version to the part the vault holds (design D9): a skill is edited in place, a collection is revised.

Upgrade and a held part's resolution both end here, so one rule decides what each kind of part receives. A skill's edit
never touches its status, and a collection changes only through the guarded revise after that revise's own dry run
accepts the new manifest against the rows the collection holds now.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .. import edit, record_memory, vault, writer_lease
from ..cli_ops import OpError
from ..save_answer import BUSY_CODE
from ..set_frontmatter_field import set_frontmatter_field
from ..structured_collections import CollectionError
from . import build, canonical
from . import record as record_mod
from .errors import PackError
from .format import KIND_SKILL, SYSTEM_KEYS, Pack, Part

#: The records module's own refusal of a revision that would move a collection's natural key, storage or schema version.
REPRESENTATION_CODE = "IMMUTABLE_COLLECTION_REPRESENTATION"


@dataclass(frozen=True, slots=True)
class Bindings:
    """What each symbol of a pack part resolves to in this vault: collection identities, method links and prose links."""

    identities: Mapping[str, str]
    methods: Mapping[str, str]
    links: Mapping[str, str]


def bindings_from_record(root: Path, pack: Pack, entry: record_mod.PackRecord) -> Bindings:
    return Bindings(*build.symbols_from_record(root, pack, entry))


@dataclass(frozen=True, slots=True)
class Refused:
    """A collection change that the guarded revise's dry run does not accept, with the reason it gave."""

    code: str
    reason: str

    @property
    def needs_new_collection(self) -> bool:
        return self.code == REPRESENTATION_CODE


def exists(root: Path, landed: record_mod.PartRecord) -> bool:
    """Whether the page or the collection that a created or mapped part stands on is still in the vault."""
    if landed.target is None:
        return False
    if landed.kind == KIND_SKILL:
        return (Path(root) / landed.target).is_file()
    try:
        record_memory.collection_manifest(Path(root), landed.target)
    except (CollectionError, OpError):
        return False
    return True


def require_resolvable(root: Path, landed: record_mod.PartRecord, verb: str, take_pack: str) -> None:
    """Refuse a resolution that its commit would refuse, so a preview never offers one: ``take_pack`` has no part to replace, or no way to apply."""
    if verb != take_pack:
        return
    if landed.disposition == record_mod.MAPPED and landed.kind == KIND_SKILL:
        raise PackError("PACK_RESOLUTION_INVALID", f"take_pack never changes a skill that you mapped, which {landed.id!r} is.",
                        "Use keep_mine to record the pack's new text as the base and keep your skill.", part=landed.id)
    if landed.disposition == record_mod.CREATED and not exists(root, landed):
        raise PackError("PACK_RESOLUTION_INVALID", f"take_pack has nothing to replace, because you deleted {landed.id!r}.",
                        "Use keep_mine to leave it deleted, or restore the part and preview again.", part=landed.id)


def part_content_hash(root: Path, landed: record_mod.PartRecord) -> str | None:
    if landed.target is None:
        return None
    try:
        if landed.kind == KIND_SKILL:
            return vault.read_guarded_text(root, root / landed.target)[1].expected_content_hash
        return vault.content_hash(record_memory.collection_manifest(root, landed.target)[1])
    except (OSError, UnicodeError, vault.VaultPathError, vault.PathGuardError, OpError, CollectionError):
        return None


def edit_skill(root: Path, page: str, part: Part, bindings: Bindings, *, why: str, expected_hash: str | None = None) -> str:
    """Edit the skill page in place to the pack's text and return the canonical hash of the page as the vault now stores it.

    The page keeps its identity, created time and status: only the body and the keys that the pack's file declares change.
    A key that the new text no longer declares stays on the page, because the page writer has no way to remove one.
    """
    root = Path(root)
    path = root / page
    text, guard = vault.read_guarded_text(root, path)
    if expected_hash is not None and guard.expected_content_hash != expected_hash:
        raise PackError("PACK_PLAN_CHANGED", f"{page} changed since the pack was previewed.",
                        "Preview the resolution again.")
    front, body = build.page_parts(text)
    expected_hash = guard.expected_content_hash
    wanted_front, wanted_body = build.skill_content(part, bindings.links, status=None)
    if _trimmed(body) not in {_trimmed(text) for text in build.body_spellings(root, wanted_body)}:
        result = edit.edit(root, path=page, new_body=wanted_body, why=why, expected_hash=expected_hash)
        expected_hash = result.semantic["after_hash"]
    for key, value in wanted_front.items():
        if key not in SYSTEM_KEYS and front.get(key) != value:
            result = set_frontmatter_field(root, path=page, field=key, value=value, why=why, expected_hash=expected_hash)
            expected_hash = result.semantic["after_hash"]
    return canonical.skill(*build.page_parts(vault.read_guarded_text(root, path)[0]))


def _trimmed(text: str) -> str:
    return "\n".join(text.replace("\r\n", "\n").strip("\n").splitlines())


def revise_collection(root: Path, collection_id: str, part: Part, bindings: Bindings, *, step: str, why: str) -> Refused | None:
    """Revise the collection to the pack's manifest when the revise's dry run accepts it, else return the refusal and change nothing."""
    _manifest, text = record_memory.collection_manifest(root, collection_id)
    try:
        revised = build.revision_text(part, text, identities=bindings.identities, methods=bindings.methods, links=bindings.links)
        checked = record_memory.record_memory(root, action="validate", collection=collection_id, manifest_text=revised)
    except CollectionError as refusal:
        return Refused(refusal.code, refusal.reason)
    except OpError as refusal:
        # The records facade renders the dry run's refusal as an OpError; a busy store is not a refusal of the manifest.
        if refusal.code == BUSY_CODE:
            raise
        return Refused(refusal.code, refusal.message)
    try:
        with writer_lease.mutation_step(step):
            record_memory.record_memory(root, action="revise", collection=collection_id, manifest_text=revised, why=why,
                                        **checked["lifecycle_guards"])
    except CollectionError as refusal:
        # The rows or the manifest moved between the dry run and the revise: the part is held, never half applied.
        return Refused(refusal.code, refusal.reason)
    except OpError as refusal:
        if refusal.code == BUSY_CODE:
            raise
        return Refused(refusal.code, refusal.message)
    return None


def stored_collection_hash(root: Path, collection_id: str) -> str:
    """The canonical hash of the collection's manifest as the store holds it now."""
    return canonical.collection(*build.page_parts(record_memory.collection_manifest(root, collection_id)[1]))

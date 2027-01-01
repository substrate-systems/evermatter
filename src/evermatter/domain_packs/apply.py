"""Applying a pack's new version to the part the vault holds (design D9): a skill is edited in place, a collection is revised.

Upgrade and a held part's resolution both end here, so one rule decides what each kind of part receives. A skill's edit
never touches its status, and a collection changes only through the guarded revise after that revise's own dry run
accepts the new manifest against the rows the collection holds now.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .. import (
    automatic_collection,
    edit,
    memory_refs,
    project_keys,
    record_memory,
    semantic_contract,
    semantic_writes,
    temporal,
    vault,
    writer_lease,
)
from ..cli_ops import OpError
from ..record_formats import FrontmatterSpliceError, splice_frontmatter_fields
from ..save_answer import BUSY_CODE
from ..set_frontmatter_field import (
    SetFrontmatterError,
    plan_field_project_keys,
    prepare_field_value,
)
from ..structured_collections import CollectionError
from . import build, canonical, collisions, mapped
from . import record as record_mod
from .errors import PackError, raise_if_busy
from .format import KIND_COLLECTION, KIND_SKILL, Pack, Part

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


def bind_base(landed: record_mod.PartRecord, part: Part, entry: record_mod.PackRecord) -> None:
    pages = entry.part_pages()
    landed.base_skill_paths = {}
    landed.base_collections = {}
    for key in part.depends_on:
        target = entry.parts.get(key)
        if target is None or not target.target:
            continue
        if target.kind == KIND_SKILL:
            landed.base_skill_paths[key] = target.target
        elif target.kind == KIND_COLLECTION and key in pages:
            landed.base_collections[key] = {"id": target.target, "page": pages[key]}


def base_bindings(landed: record_mod.PartRecord, bindings: Bindings) -> Bindings:
    old_links = {key: build.link_target(path) for key, path in landed.base_skill_paths.items()}
    old_methods = {key: f"[[{link}]]" for key, link in old_links.items()}
    old_ids = {key: target["id"] for key, target in landed.base_collections.items()}
    old_links.update({key: build.link_target(target["page"]) for key, target in landed.base_collections.items()})
    return Bindings({**bindings.identities, **old_ids}, {**bindings.methods, **old_methods}, {**bindings.links, **old_links})


@dataclass(frozen=True, slots=True)
class Refused:
    """A collection change that the guarded revise's dry run does not accept, with the reason it gave."""

    code: str
    reason: str

    @property
    def needs_new_collection(self) -> bool:
        return self.code == REPRESENTATION_CODE


def part_content_hash(root: Path, landed: record_mod.PartRecord, *, inventory: collisions.Inventory | None = None,
                      page: str | None = None, canonical_manifest: bool = False) -> str | None:
    if landed.target is None:
        return None
    try:
        if landed.kind == KIND_SKILL:
            text, _ = vault.read_guarded_text(root, root / landed.target)
            return canonical.skill(*build.page_parts(text)) if matches_skill_identity(landed, text) else None
        resolve = (inventory or collisions.Inventory(root)).resolve
        text = resolve(landed.target, recorded_page=page)[1]
        return canonical.collection(*build.page_parts(text)) if canonical_manifest else vault.content_hash(text)
    except (OpError, CollectionError) as error:
        raise_if_busy(error)
        return None
    except (OSError, UnicodeError, vault.VaultPathError, vault.PathGuardError):
        return None


def matches_skill_identity(landed: record_mod.PartRecord, text: str) -> bool:
    return landed.skill_identity is None or memory_refs.identity_from_markdown(text) == landed.skill_identity


def edit_skill(root: Path, landed: record_mod.PartRecord, part: Part, bindings: Bindings, *,
               why: str, expected_content: str | None = None, remember: Callable[[str, str], None] | None = None) -> str:
    """Land the new body and pack-owned fields in one guarded edit of the skill page."""
    page = str(landed.target)
    try:
        return _edit_skill(root, landed, part, bindings, why, expected_content, remember)
    except edit.EditError as error:
        if error.code == "STALE_EDIT":
            raise PackError("PACK_PLAN_CHANGED", f"{page} changed since the pack was checked.", "Preview the pack again.") from error
        raise PackError(error.code, error.reason, f"Review the skill at {page}, then repeat the pack operation.") from error
    except (SetFrontmatterError, FrontmatterSpliceError, semantic_writes.SemanticWriteError) as error:
        raise PackError(error.code, error.reason, f"Review the skill at {page}, then repeat the pack operation.") from error


def _edit_skill(root: Path, landed: record_mod.PartRecord, part: Part, bindings: Bindings,
                why: str, expected_content: str | None, remember: Callable[[str, str], None] | None) -> str:
    editable = edit.load_editable(root, str(landed.target), expected_hash=None)
    if not matches_skill_identity(landed, editable.original_text):
        raise edit.EditError("STALE_EDIT", ["path"], f"{editable.rel_path} no longer holds the installed skill.")
    front, body = build.page_parts(editable.original_text)
    current = canonical.skill(front, body)
    if expected_content is not None and current != expected_content:
        raise edit.EditError("STALE_EDIT", ["path"], f"{editable.rel_path} changed since the upgrade assessed it.")
    wanted_front, wanted_body = build.skill_content(part, bindings.links, status=None)
    removed = tuple(key for key in landed.skill_base_fields if key in front and key not in wanted_front)
    # Python equality treats True and 1 as the same field value, including inside lists and mappings.
    changes = {key: value for key, value in wanted_front.items()
               if key not in front or canonical.encoded(front[key]) != canonical.encoded(value)}
    body_changed = _trimmed(body) not in {_trimmed(text) for text in build.body_spellings(root, wanted_body)}
    if not (body_changed or changes or removed):
        return canonical.skill({key: front[key] for key in wanted_front}, body)
    if (changes or removed) and vault.in_curated_tree(editable.rel_path):
        raise SetFrontmatterError("CURATED_PROTECTED", f"{editable.rel_path} is in a curated tree.")

    prepared = {
        key: prepare_field_value(root, editable.rel_path, front, key, value)
        for key, value in {**changes, **dict.fromkeys(removed)}.items()
    }
    values = {key: prepared[key].value for key in changes}
    projects = plan_field_project_keys(root, values)
    auxiliary = (*projects.writes, *(write for field in prepared.values() for write in field.writes))
    warnings = [warning for field in prepared.values() for warning in field.warnings]
    warnings.extend(project_keys.missing_list_warnings(projects))
    date_iso = semantic_writes.resolve_reviewed_date_iso(None, temporal.now())
    fields = splice_frontmatter_fields(editable.fm_text + "\n", {**values, "updated": date_iso}, delete_fields=removed)
    changed = [*changes, *removed]
    if body_changed:
        body, link_warnings = vault.normalize_body_wikilinks(wanted_body, root, resolver=semantic_contract.save_resolver(root))
        warnings.extend(link_warnings)
        changed.append("body")
    new_text = edit.render_editable(editable, body, fields.removesuffix("\n"))
    if remember is not None:
        final, final_body = build.page_parts(new_text)
        remember(canonical.skill(final, final_body), canonical.skill({k: final[k] for k in wanted_front if k in final}, final_body))
    edit.commit_edit(root, abs_path=editable.abs_path, rel_path=editable.rel_path, new_text=new_text,
                     date_iso=date_iso, why=why, changed=changed, extra_warnings=warnings,
                     expected_before_hash=editable.raw_hash, auxiliary_writes=auxiliary)
    for field in prepared.values():
        field.record_promotions(root)
    stored, stored_body = build.page_parts(vault.read_guarded_text(root, editable.abs_path)[0])
    # Owner-only fields stay different from the pack's base after a confirmed resolution.
    return canonical.skill({key: stored[key] for key in wanted_front if key in stored}, stored_body)


def _trimmed(text: str) -> str:
    return "\n".join(text.replace("\r\n", "\n").strip("\n").splitlines())


def revise_collection(root: Path, collection_id: str, part: Part, bindings: Bindings, *, page: str | None, step: str, why: str,
                      expected_content: str | None = None, expected_hash: str | None = None,
                      optional_fields: list[str] | None = None,
                      remember: Callable[[str, str], None] | None = None) -> Refused | str:
    """Return the landed hash or the refusal. Use the same verified page for the checks, write and readback."""
    try:
        manifest, text = collisions.Inventory(root).resolve(collection_id, recorded_page=page)
        if ((expected_content is not None and canonical.collection(*build.page_parts(text)) != expected_content)
                or (expected_hash is not None and vault.content_hash(text) != expected_hash)):
            return Refused("PACK_PART_CHANGED", "the collection changed after the pack checked it")
        if optional_fields is not None:
            # The resolved front, as preview showed it: a raw pack definition would carry its symbols into the owner's manifest.
            front = build.resolved_front(part, bindings.identities, bindings.methods, bindings.links)
            revised = automatic_collection.with_added_fields(text, mapped.confirmed_fields(front, optional_fields))
        else:
            revised = build.revision_text(part, text, identities=bindings.identities, methods=bindings.methods, links=bindings.links)
        checked = record_memory.record_memory(root, action="validate", collection=manifest.path, manifest_text=revised)
        if remember is not None:
            after = canonical.collection(*build.page_parts(revised))
            remember(after, after)
        with writer_lease.mutation_step(step):
            record_memory.record_memory(root, action="revise", collection=manifest.path, manifest_text=revised, why=why,
                                        expected_manifest_hash=manifest.manifest_version.hash,
                                        expected_container_hash=checked["lifecycle_guards"]["expected_container_hash"])
    except CollectionError as refusal:
        # The rows or the manifest moved between the dry run and the revise: the part is held, never half applied.
        return Refused(refusal.code, refusal.reason)
    except OpError as refusal:
        if refusal.code == BUSY_CODE:
            raise
        return Refused(refusal.code, refusal.message)
    return stored_collection_hash(root, manifest.path, collection_id)


def stored_collection_hash(root: Path, page: str, collection_id: str) -> str:
    """Use the verified destination without discovering other file collections."""
    manifest, text = record_memory.collection_manifest(root, page)
    if manifest.collection_id != collection_id:
        raise PackError("PACK_PART_CHANGED", f"The collection at {page} changed during the operation.",
                        "Restore the original collection at its path, then repeat the pack operation.")
    return canonical.collection(*build.page_parts(text))

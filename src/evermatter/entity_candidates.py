"""Read-only exact entity identity resolution over the active registry."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import access, find_corpus, memory_refs, note_types
from .entity_types import EntityTypeRegistry, load_entity_types
from .kbdir import managed_join
from .vault import (
    PathGuardError,
    in_excluded_scan_dir,
    kb_root,
    parse_frontmatter,
    read_guarded_text,
)

log = logging.getLogger(__name__)


def identity_key(value: object) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(normalized.casefold().split())


_identity_key = identity_key


def candidate_fingerprint(
    *, name: str, entity_type: str, resolution: Mapping[str, object]
) -> str:
    """Bind a shared-name decision to exactly the candidates it was made against.

    Covers the requested name and type, each returned candidate's identity,
    path, type and match kind, and the omitted count, so any change to what
    the name resolves to makes an earlier decision stale.
    """
    candidates = resolution.get("candidates") or []
    payload = {
        "name": identity_key(name),
        "entity_type": entity_type,
        "candidates": sorted(
            [
                str(item.get("ref") or ""),
                str(item.get("path") or ""),
                str(item.get("entity_type") or ""),
                str(item.get("matched_by") or ""),
            ]
            for item in candidates
            if isinstance(item, Mapping)
        ),
        "omitted": int(resolution.get("omitted_candidate_count") or 0),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def alias_claim_fingerprint(
    vault_root: Path, alias: str, *, exclude_path: str | None = None
) -> str:
    """The fingerprint a `distinct` decision on an alias claim must carry.

    Bound to the claimants the guard refuses on: every page `claimed_names`
    reports for this alias (notes, stems and the apostrophe, hyphen and
    soft-hyphen folds included, not just entities), each as its path and the
    hash of its current text, together with the alias's own folds. A new
    claimant or a claimant's edit therefore makes an older decision stale, and
    the value cannot be computed without a claimant. For a caller other than
    the owner the claimants are the ones it may see, so a withheld page
    neither enters the value nor moves it. A distinct entity-type marker keeps
    a title decision from ever authorizing an alias.
    """
    from . import working_set_index
    from .vault import content_hash

    claimants = claimed_names(vault_root, [alias], exclude_path=exclude_path).get(alias, ())
    versions: list[list[str]] = []
    for path in claimants:
        try:
            source, _guard = read_guarded_text(vault_root, vault_root / path)
            digest = content_hash(source)
        except (OSError, UnicodeError, PathGuardError):
            digest = ""
        versions.append([path, digest])
    payload = {
        "kind": "alias_claim",
        "folds": sorted({working_set_index.normalize(alias), identity_key(alias)} - {""}),
        "claimants": sorted(versions),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def claim_set_fingerprint(
    vault_root: Path,
    aliases: list[str] | tuple[str, ...],
    *,
    exclude_path: str | None = None,
    title_resolution: Mapping[str, object] | None = None,
) -> str:
    """The one fingerprint a write's `distinct` decision binds to.

    A write can claim a title and several aliases at once, and one decision
    has to decide all of them. The value is the union of every claimant the
    guard refuses on: each alias's `alias_claim_fingerprint` (its claimants and
    their content versions) and, for a create, the title's own candidates
    (identity, path, type, match kind and the omitted count, not the spelling
    of the title). A claimant appearing, changing or disappearing for any name
    in the write makes an older decision stale, and a decision made for a
    subset of the names never matches.
    """
    title: object = None
    if title_resolution is not None and (
        title_resolution.get("candidates") or title_resolution.get("omitted_candidate_count")
    ):
        title = {
            "candidates": sorted(
                [
                    str(item.get("ref") or ""),
                    str(item.get("path") or ""),
                    str(item.get("entity_type") or ""),
                    str(item.get("matched_by") or ""),
                ]
                for item in (title_resolution.get("candidates") or [])
                if isinstance(item, Mapping)
            ),
            "omitted": int(title_resolution.get("omitted_candidate_count") or 0),
        }
    payload = {
        "kind": "claim_set",
        "title": title,
        "aliases": sorted(
            alias_claim_fingerprint(vault_root, alias, exclude_path=exclude_path)
            for alias in aliases
        ),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _aliases(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    # A page state's frozen frontmatter holds a list as a tuple, so both shapes are the same list.
    if isinstance(value, (list, tuple)):
        return tuple(item for item in value if isinstance(item, str))
    return ()


def _live_frontmatter(vault_root: Path, rel: str) -> Mapping[str, Any] | None:
    """The frontmatter of the page that stands at `rel` now, or None when none does."""
    try:
        source, _guard = read_guarded_text(vault_root, vault_root / rel)
        return parse_frontmatter(source.replace("\r\n", "\n").replace("\r", "\n"))[0]
    except (OSError, UnicodeError, ValueError):
        return None


def _title_and_aliases(rel: str, frontmatter: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    stem = rel.rpartition("/")[2].removesuffix(".md")
    return str(frontmatter.get("title") or stem).strip(), _aliases(frontmatter.get("aliases"))


def _indexed_paths(vault_root: Path, names: Iterable[str]) -> set[str] | None:
    """The pages that may answer to one of `names`, from the name index of a store and its change log.

    A page that a commit changed after the index was built counts too, whatever its name. None when the
    files are the vault, or when no index can answer: the caller then reads the folders.
    """
    from . import working_set_index
    from .vault_store import mode

    if not mode.store_mode_for_reads(Path(vault_root)):
        return None
    index = working_set_index.WorkingSetIndex(vault_root)
    try:
        # Read first: an index that is built in between holds more, never less.
        behind = index.pages_behind() if index.names_built() else None
        forms = [form for name in names for form in (name, " ".join(str(name).split()))]
        return None if behind is None else behind.union(*index.resolve_names(forms).values())
    except (working_set_index.WorkingSetIndexUnavailable, sqlite3.Error):
        return None
    finally:
        index.close()


def _entity_paths(vault_root: Path, registry: EntityTypeRegistry, names: Iterable[str]) -> Iterator[str]:
    """The entity pages that may answer to one of `names`, by their type and then by their file name."""
    indexed = _indexed_paths(vault_root, names)
    for definition in registry.active_definitions:
        folder = kb_root(vault_root) / "Entities" / definition.folder
        folder_rel = folder.relative_to(vault_root).as_posix()
        if indexed is not None:
            files = [rel.rpartition("/")[2] for rel in indexed if rel.rpartition("/")[0] == folder_rel]
        else:
            files = [path.name for path in folder.glob("*.md")] if folder.is_dir() else []
        for name in sorted(files, key=str.casefold):
            if name.casefold() != "index.md":
                yield f"{folder_rel}/{name}"


def resolve_entity_candidate(
    vault_root: Path,
    *,
    name: str,
    entity_type: str | None = None,
    entity_family: str | None = None,
    limit: int = 8,
) -> dict[str, object]:
    """Return an exact active title/alias match, no match, or bounded ambiguity.

    For a caller other than the owner, each matched entity is decided before
    the status and counts are computed, so an identity only a withheld entity
    holds answers exactly as `no_match`. (A write that creates such an entity
    then proceeds; reconciling the duplicate is the owner's work.)
    """
    from .entity_types import SPEC
    from .governance import egress
    from .vocabulary.contract import selected_admission_refusal

    # Private registry aliases and folders cannot influence public resolution;
    # this operation is unavailable until the whole selected registry is admitted.
    if selected_admission_refusal(vault_root, SPEC) is not None:
        raise ValueError("GOVERNANCE_OPERATION_UNAVAILABLE: registry observation is unavailable")

    needle = identity_key(name)
    if not needle:
        return {"status": "no_match", "candidates": [], "omitted_candidate_count": 0}
    registry = load_entity_types(vault_root)
    kind_filter = None
    if entity_type is not None:
        kind = registry.resolve(entity_type)
        if kind is None:
            raise ValueError(
                f"ENTITY_TYPE_UNKNOWN: entity_type {entity_type!r} is not active. "
                f"Active ids: {list(registry.active_ids)}"
            )
        kind_filter = kind.id
    family_filter = None
    if entity_family is not None:
        family_filter = registry.family_of(entity_family)
        if family_filter is None:
            raise ValueError(
                f"ENTITY_FAMILY_UNKNOWN: entity_family {entity_family!r} is not active. "
                f"Active families: {list(registry.families)}"
            )

    visible = access.outside_excluded(vault_root, egress.restricted_release_filter(vault_root))
    matches: list[dict[str, str]] = []
    for rel_path in _entity_paths(vault_root, registry, [name]):
        if visible is not None and not visible(rel_path):
            continue
        frontmatter = _live_frontmatter(vault_root, rel_path)
        if (
            frontmatter is None
            or not note_types.entity_hub(frontmatter.get("type"))
            or str(frontmatter.get("status") or "").casefold() != "active"
        ):
            continue
        registered = registry.resolve(str(frontmatter.get("entity_type") or ""))
        if registered is None or (
            kind_filter is not None and registered.id != kind_filter
        ) or (
            family_filter is not None
            and not registry.matches_family(registered.id, family_filter)
        ):
            continue
        title, aliases = _title_and_aliases(rel_path, frontmatter)
        title_matches = needle == identity_key(title)
        if not title_matches and not any(needle == identity_key(alias) for alias in aliases):
            continue
        candidate = {
            "path": rel_path,
            "title": title,
            "entity_type": registered.id,
            "entity_family": registry.family_of(registered.id) or registered.id,
            "matched_by": "title" if title_matches else "alias",
        }
        if (identity := memory_refs.read_identity(frontmatter).id) is not None:
            candidate["ref"] = memory_refs.memory_ref(identity)
        matches.append(candidate)

    bounded_limit = max(1, min(int(limit), 16))
    candidates = matches[:bounded_limit]
    status = "no_match" if not matches else "match" if len(matches) == 1 else "ambiguous"
    return {
        "status": status,
        "candidates": candidates,
        "omitted_candidate_count": max(0, len(matches) - len(candidates)),
        "scope": managed_join("Entities"),
    }


def claimed_names(
    vault_root: Path,
    names: list[str] | tuple[str, ...],
    *,
    exclude_path: str | None = None,
) -> dict[str, tuple[str, ...]]:
    """`{name: paths}` for each of `names` another visible page already answers to.

    An alias is a name the page answers to, and activation, wikilinks and the
    egress name map match EVERY indexed page's title, stem and aliases through
    `working_set_index.normalize`, which also folds typographic apostrophes and
    hyphens and drops soft hyphens. So the lookup is that index's own
    `resolve_names`, plus one pass over the Entities tree for an entity the
    index has not caught up with yet (compared by `identity_key` and
    `normalize` both). `exclude_path` (a page rewriting its own aliases) is
    never a collision. For a caller other than the owner, a page it may not
    see is filtered out first, so it reads exactly as absent.
    """
    from . import working_set_index
    from .governance import egress

    wanted: dict[str, str] = {}
    for name in names:
        for key in (working_set_index.normalize(name), identity_key(name)):
            if key:
                wanted.setdefault(key, name)
    if not wanted:
        return {}
    found: dict[str, set[str]] = {}
    try:
        resolved = working_set_index.WorkingSetIndex(vault_root).resolve_names(list(names))
    except working_set_index.WorkingSetIndexUnavailable:
        # Integrity, not disclosure: the Entities pass below still answers.
        resolved = {}
    for rel_path in {path for paths in resolved.values() for path in paths}:
        # The index keeps an archived page's names for the egress guard, and may trail a move.
        page = None if in_excluded_scan_dir(rel_path) else find_corpus.CACHE.get(vault_root / rel_path, vault_root)
        for key in working_set_index.page_spellings(rel_path, page) if page is not None else ():
            if key in wanted:
                found.setdefault(wanted[key], set()).add(rel_path)
    for rel_path in _entity_paths(vault_root, load_entity_types(vault_root), names):
        frontmatter = _live_frontmatter(vault_root, rel_path)
        if frontmatter is None or not note_types.entity_hub(frontmatter.get("type")):
            continue
        title, aliases = _title_and_aliases(rel_path, frontmatter)
        for spelling in (title, *aliases):
            for key in (working_set_index.normalize(spelling), identity_key(spelling)):
                if key in wanted:
                    found.setdefault(wanted[key], set()).add(rel_path)

    visible = access.outside_excluded(vault_root, egress.restricted_release_filter(vault_root))
    out: dict[str, tuple[str, ...]] = {}
    for name, paths in found.items():
        kept = sorted(
            path
            for path in paths
            if path != exclude_path and (visible is None or visible(path))
        )
        if kept:
            out[name] = tuple(kept)
    return out


class AliasClaimError(ValueError):
    """An alias that another page already answers to; the message leads with its code."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def alias_fields() -> tuple[str, ...]:
    """The frontmatter keys that hold names a page answers to: its aliases and its learned ones."""
    from . import working_set_index

    return ("aliases", working_set_index.LEARNED_ALIASES_FIELD)


def learned_alias_verdicts(
    vault_root: Path, value: object
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]] | None:
    """Use the index's admission rules for both claim checks and write advice."""
    from . import activation_conventions, working_set_index

    try:
        conventions = activation_conventions.load_conventions(vault_root).conventions
        return working_set_index.learned_alias_verdicts(
            value,
            stopwords=conventions.stopwords,
            filler=activation_conventions.shipped_conventions().conventions.referential_filler,
        )
    except Exception:  # noqa: BLE001 - unavailable advice cannot disable the claim guard
        log.debug("learned_aliases verdict unavailable", exc_info=True)
        return None


def refuse_claimed_aliases(
    vault_root: Path,
    path: str,
    field: str,
    value: object,
    identity_decision: dict | None = None,
    *,
    decidable: bool = True,
) -> None:
    """Refuse an owner or learned alias naming what another page already answers to.

    The guard `create-entity` and `edit_note` run (`claimed_names`): an alias another page holds
    would make a turn naming it resolve both. The page's own title and current aliases are never a
    collision. A genuinely shared name is admitted by an explicit `distinct` `identity_decision`
    bound to that alias's candidate fingerprint; a page the caller may not see never claims an
    alias, so a restricted caller is neither refused nor asked. `field` is the key that holds
    `value`; a write that accepts no decision passes `decidable=False`, and its refusal offers none.
    """
    from . import link, working_set_index

    if field == working_set_index.LEARNED_ALIASES_FIELD:
        verdicts = learned_alias_verdicts(vault_root, value)
        if verdicts is not None:
            value = list(verdicts[0])
    names = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    aliases = [str(item).strip() for item in names if isinstance(item, str) and str(item).strip()]
    if not aliases:
        return
    rel = path if path.endswith(".md") else f"{path}.md"
    claimed = claimed_names(vault_root, aliases, exclude_path=rel)
    if not claimed:
        return
    fingerprint = claim_set_fingerprint(vault_root, list(claimed), exclude_path=rel)
    if identity_decision is None:
        alias, paths = next(iter(claimed.items()))
        reason = (
            f"another page already answers to the alias {alias!r} ({', '.join(paths)}); "
            "pick a name only this page answers to"
        )
        if decidable:
            reason += (
                ", or pass identity_decision {outcome: distinct} with this candidate_fingerprint "
                f"if it is a different identity (candidate_fingerprint: {fingerprint})"
            )
        raise AliasClaimError("ENTITY_EXISTS", reason)
    try:
        decision = link._identity_decision(identity_decision)  # noqa: SLF001
    except link.LinkError as error:
        raise AliasClaimError(error.code, error.reason) from error
    if decision["candidate_fingerprint"] != fingerprint:
        raise AliasClaimError(
            "STALE_IDENTITY_DECISION",
            "what these aliases resolve to changed since the decision, or the decision was made "
            f"for other names; decide again (candidate_fingerprint: {fingerprint})",
        )

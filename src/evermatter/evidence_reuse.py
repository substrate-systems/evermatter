"""Identical Evidence bytes are stored once: the lookup a door makes under its boundary, and the family addition.

An Evidence page lists every `(scope, category)` family its original belongs to. The page never moves and
its folder family comes first; a page written before this capability carries no list, and its folder family
stands for it until the first addition writes both. A hand-over into another family adds that one pair to
the page through a content-hash-guarded write of the page's frontmatter, and writes no original and no page.
"""

from __future__ import annotations

import mimetypes
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from . import (
    duplicates,
    frontmatter_update,
    preserve,
    sensitivity_classes,
    source_taxonomy,
    vocabulary_resolution,
)
from .preserve import DuplicateArtifact
from .vault import folder_lookalike_key, kb_root, with_newline

Family = tuple[str, str]


@dataclass(frozen=True, slots=True)
class EvidenceLookup:
    """What a door learns before it stores Evidence. `available` False means the index could not answer."""

    duplicate: DuplicateArtifact | None = None
    available: bool = True


def same_family(left: Family, right: Family) -> bool:
    # Folder identity, as writes steer it: `garden_tools` and `garden-tools` are one family.
    return tuple(map(folder_lookalike_key, left)) == tuple(map(folder_lookalike_key, right))


def folder_family(vault_root: Path, rel: str) -> Family | None:
    """The `(scope, category)` folder that the Evidence page at `rel` lives in, or None when it lives elsewhere."""
    parts = [part for part in rel.replace("\\", "/").split("/") if part]
    root = kb_root(vault_root).relative_to(vault_root).parts
    if tuple(parts[: len(root)]) != root:
        return None
    parts = parts[len(root):]
    if len(parts) != 4 or parts[0].casefold() != duplicates.EVIDENCE.casefold():
        return None
    return parts[1], parts[2]


def listed_families(frontmatter: Mapping[str, object], home: Family) -> tuple[Family, ...] | None:
    """The families a page lists, its folder family `home` first. None when its `families` value is malformed."""
    if "families" not in frontmatter:
        return (home,)
    value = frontmatter["families"]
    if not isinstance(value, list):
        return None
    listed: list[Family] = []
    for item in value:
        if not isinstance(item, Mapping) or set(item) != {"scope", "category"}:  # nosemgrep: ep-word-set -- the two field names of a family pair, a closed record shape.
            return None
        scope, category = item["scope"], item["category"]
        if not (isinstance(scope, str) and scope and isinstance(category, str) and category):
            return None
        listed.append((scope, category))
    return (home, *(pair for pair in listed if not same_family(pair, home)))


def _add_family(vault_root: Path, page: str, families: tuple[Family, ...], added: Family) -> bool:
    """Write `families` and the added family's tags to the page at `page`. False when it did not land."""
    return frontmatter_update.update_page_frontmatter(
        vault_root,
        page,
        {"families": [{"scope": scope, "category": category} for scope, category in families]},
        appended={"tags": preserve.family_tags(*added)},
    )


def _find(vault_root: Path, *, scope: str, category: str, sha256: str, protected: bool):
    """The lookup both entry points share: the page, its families (None when malformed), the requested family."""
    preserve.admit_destination(vault_root, preserve.evidence_folder(vault_root, scope, category), directory=True)
    wanted = preserve.evidence_family(vault_root, scope, category)

    def listed(hit: duplicates.Duplicate) -> bool:
        home = folder_family(vault_root, hit.path)
        families = None if home is None else listed_families(hit.payload.frontmatter, home)
        return families is not None and any(same_family(pair, wanted) for pair in families)

    lookup = duplicates.find_duplicate(
        vault_root, sha256=sha256, lane=duplicates.EVIDENCE, protected=protected, prefer=listed
    )
    hit = lookup.hit
    if hit is None:
        return lookup, None, None, wanted
    home = folder_family(vault_root, hit.path)
    return lookup, hit, None if home is None else listed_families(hit.payload.frontmatter, home), wanted


def already_in_family(vault_root: Path, *, scope: str, category: str, sha256: str, protected: bool) -> bool:
    """True when the caller can read an Evidence page with these bytes that already lists the requested family.

    A read-only check for a door that refuses a repeat hand-over into the same family and writes nothing itself.
    """
    _lookup, hit, families, wanted = _find(vault_root, scope=scope, category=category, sha256=sha256, protected=protected)
    return hit is not None and families is not None and any(same_family(pair, wanted) for pair in families)


def holds(vault_root: Path, *, scope: str, category: str, sha256: str, protected: bool) -> bool | None:
    """Whether an Evidence page the caller can read holds these bytes in any family; None where the index cannot say.

    A read-only check. `reuse` finds nothing to reuse where this answers False, so a door that refuses a taken
    name before it stores asks this first: the same bytes elsewhere are reused, never refused.
    """
    lookup, hit, _families, _wanted = _find(vault_root, scope=scope, category=category, sha256=sha256, protected=protected)
    if hit is not None:
        return True
    return False if lookup.available else None


def _stored_description(text: str, sent: str | None) -> str | None:
    """The caption that the page's description section holds, or None when it has none.

    A caption can hold a heading of its own, so the section is `sent` where the page has it whole there. Otherwise it
    ends at the next section.
    """
    marker = f"\n{preserve.DESCRIPTION_HEADING}\n\n"
    _before, found, section = with_newline(text, "\n").partition(marker)
    if not found:
        return None
    if sent is not None and section.startswith(sent):
        rest = section[len(sent):]
        if not rest.strip() or rest.startswith("\n") and rest.lstrip("\n").startswith("## "):
            return sent
    return section.partition("\n## ")[0].strip() or None


def fields_left_out(
    vault_root: Path, hit: duplicates.Duplicate, *, filename: str, description: str | None,
    sensitivity: Sequence[str] | None = None, title: str | None = None, domain: str | None = None,
    belongs_to: Sequence[str] | None = None,
) -> tuple[dict[str, str | None], ...]:
    """The caller-provided fields that the earlier page does not hold, in the shape capture reuse names them.

    A field the caller omitted, or that equals the kept value, is not listed. The scope and category are
    applied: the page lists that family. Classes read as a comma-separated list, or `none` for an empty one.
    """
    from . import file_belonging

    kept_name = PurePosixPath(hit.payload.artifact_path or "").name
    provided_name = preserve._sanitize_filename(filename)  # noqa: SLF001 - the stored name's own derivation
    caption = with_newline(description.strip(), "\n") if description and description.strip() else None
    kept_classes = sensitivity_classes.classes_of(hit.payload.frontmatter)
    classes_differ = sensitivity is not None and set(sensitivity) != set(kept_classes)
    kept_title = str(hit.payload.frontmatter.get("title") or "").strip()
    topics = hit.payload.frontmatter.get("topics") or ()
    topics = [topics] if isinstance(topics, str) else [str(topic) for topic in topics]
    if domain is not None:
        taxonomy = source_taxonomy.load_taxonomy(vault_root)
        resolved = vocabulary_resolution.resolve_topics(taxonomy, (domain,)).resolved or (domain,)
        if set(resolved) & {*topics, *vocabulary_resolution.resolve_topics(taxonomy, tuple(topics)).resolved}:
            domain = None
    return tuple(file_belonging.differences(vault_root, belongs_to, hit.payload.frontmatter)) + tuple(
        {"field": name, "provided": provided, "kept": kept}
        for name, provided, kept in (
            ("filename", provided_name or None, kept_name or None),
            ("description", caption, _stored_description(hit.payload.text, caption)),
            ("sensitivity", (", ".join(sensitivity or ()) or "none") if classes_differ else None,
             ", ".join(kept_classes) or "none"),
            # As a stored page records it: without card numbers and credentials.
            ("title", preserve.redacted_title(" ".join(title.split()))[0] or None if title is not None else None,
             kept_title or None),
            ("domain", domain, ", ".join(topics) or None),
        )
        if provided is not None and provided != kept
    )


def _page_duplicate(
    vault_root: Path, hit: duplicates.Duplicate, *, families: tuple[Family, ...], sha256: str, filename: str,
    description: str | None, sensitivity: Sequence[str] | None = None, title: str | None = None, domain: str | None = None,
    belongs_to: Sequence[str] | None = None,
) -> DuplicateArtifact:
    """The reuse receipt's artifact view of a found page: where the bytes live, and what the page did not take."""
    return DuplicateArtifact(
        hash=sha256, path=hit.payload.artifact_path or "", sidecar_path=hit.path, ref=hit.ref, families=families,
        fields_not_applied=fields_left_out(
            vault_root, hit, filename=filename, description=description, sensitivity=sensitivity, title=title, domain=domain,
            belongs_to=belongs_to,
        ),
    )


def reuse(
    vault_root: Path, *, scope: str, category: str, sha256: str, protected: bool, filename: str,
    description: str | None = None, sensitivity: Sequence[str] | None = None,
    title: str | None = None, domain: str | None = None,
    belongs_to: Sequence[str] | None = None,
) -> EvidenceLookup:
    """The Evidence page that already holds these bytes, with the requested family listed on it.

    Called under the door's mutation boundary hold, which also covers the store that follows a miss. The
    requested destination is decided for the caller first, so a refusal never depends on what the vault holds.
    A hit counts only when the caller can read the page in full (`duplicates.find_duplicate`). Adding a family
    also needs the caller's write admission on that page, and a protected page is never rewritten: its release
    grants bind to the page's content hash, so a rewrite would silently revoke them. Both cases return a miss, so
    the door stores its own copy in the requested family.
    """
    from .governance import connector_boundary

    lookup, hit, families, wanted = _find(vault_root, scope=scope, category=category, sha256=sha256, protected=protected)
    if hit is None:
        return EvidenceLookup(available=lookup.available)
    if families is None:
        return EvidenceLookup()
    same = any(same_family(pair, wanted) for pair in families)
    if not same and (protected or not connector_boundary.effect_admission(vault_root)(hit.path)):
        return EvidenceLookup()
    duplicate = _page_duplicate(
        vault_root, hit, families=families, sha256=sha256, filename=filename, description=description,
        sensitivity=sensitivity, title=title, domain=domain, belongs_to=belongs_to,
    )
    if same:
        return EvidenceLookup(duplicate)
    extended = (*families, wanted)
    if not _add_family(vault_root, hit.path, extended, wanted):
        return EvidenceLookup()
    return EvidenceLookup(replace(duplicate, families=extended, family_added=True))


def reuse_receipt(
    vault_root: Path, *, scope: str, category: str, sha256: str, protected: bool, filename: str,
    description: str | None = None, size: int | None = None, content_type: str | None = None,
) -> dict | None:
    """The `already_stored` receipt a committed save's hand-over left on an earlier page, or None.

    Read-only: a recovery asks what a save did, so it adds no family and writes nothing. The
    listed destination family proves the hand-over; whether the commit wrote it or found it
    listed already cannot be told apart after the fact, so `family_added` reads the listing.
    """
    _lookup, hit, families, wanted = _find(
        vault_root, scope=scope, category=category, sha256=sha256, protected=protected,
    )
    if hit is None:
        return None
    listed = families if families is not None else ()
    duplicate = replace(
        _page_duplicate(vault_root, hit, families=listed, sha256=sha256, filename=filename, description=description),
        family_added=any(same_family(pair, wanted) for pair in listed),
    )
    return duplicate.receipt(size=size, content_type=content_type or mimetypes.guess_type(duplicate.path)[0])

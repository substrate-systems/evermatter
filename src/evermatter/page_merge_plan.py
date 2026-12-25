"""Decide whether `files.move` may merge two pages, or take a merge back, and plan the one commit for it.

`page_merge` says what the two texts become. This module reads the vault for it: which two pages the call
means, whether they are of one kind, which sensitivity classes and readers they have, and which merge must be
undone first. Every refusal comes from here, before anything is written, and says what to change. `move_file`
commits the plan: it moves the one page and writes the other in the same commit.

A plan changes no third page, and the state of a page that links one of the two never stops it.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from . import (
    access,
    capabilities,
    memory_refs,
    note_types,
    page_lineage,
    page_merge,
    page_names,
    pointer_write,
    prior_claims,
    relayout_record,
    semantic_contract,
    semantic_index,
    sensitivity_classes,
    vault,
)
from .governance import name_disclosure, raw_protection
from .governance import policy as policy_module
from .page_merge import Page, PageMergeError
from .vault_store import read as store_read
from .vault_store import targets as store_targets
from .vocabulary import registry

#: The keys of an entry's `prior` and `added` that record sensitivity classes: those that the merged page had, and
#: those that the merge gave the kept page. They tell the undo which class a page did not have before.
CLASSES_KEY = sensitivity_classes.FIELD


@dataclass(frozen=True, slots=True)
class Plan:
    """One commit that joins two pages or parts them: the page that moves, and the text of both."""

    undo: bool
    old_rel: str
    new_rel: str
    source: str
    moved: str
    kept_rel: str
    kept_source: str
    kept: str
    kept_guard: vault.PathGuard
    merged_title: str
    kept_title: str
    #: Sentences that the reply adds to its first one.
    notes: tuple[str, ...] = ()
    #: Each class that a page got, with the call that removes it.
    classes: tuple[dict[str, Any], ...] = ()

    def content(self, text: str) -> str:
        """What the moved page's bytes become; a text that this plan did not read stays as it is."""
        return self.moved if text == self.source else text

    def kept_write(self, vault_root: Path) -> vault.PlannedWrite:
        return vault.PlannedWrite(path=vault_root / self.kept_rel, content=self.kept, guard=self.kept_guard)

    def bound(self) -> dict[str, Any]:
        """What a preview's digest binds besides the move: the other page, and the bytes of both as they were read."""
        return {
            "merged_into": self.kept_rel,
            "sources": [vault.content_hash(self.source), vault.content_hash(self.kept_source)],
        }

    def reply(self, *, done: bool) -> dict[str, Any]:
        """The first fields of the answer: the sentence that the assistant can repeat as it is, and the way back."""
        one, two = _quoted(self.merged_title), _quoted(self.kept_title)
        if self.undo:
            first = f"{one} {'is' if done else 'would be'} a page of its own again, apart from {two}."
        else:
            first = f"{one} {'is now' if done else 'would become'} part of {two}."
        kept = "Nothing was deleted" if done else "Nothing was changed yet. Nothing would be deleted"
        back = "" if self.undo else f", and the old page {'can' if done else 'could'} be brought back"
        answer: dict[str, Any] = {
            "outcome": " ".join((first, f"{kept}{back}.", *self.notes)),
            page_lineage.MERGE_KEY: "taken_back" if self.undo else "made",
        }
        if self.classes:
            answer["classes_added"] = list(self.classes)
        if not self.undo:
            answer["way_back"] = way_back(self.new_rel, self.old_rel)
        return answer


def _quoted(title: str) -> str:
    return f"\u201c{title}\u201d"


def _listed(names: Iterable[str]) -> str:
    names = [_quoted(name) for name in names]
    return " and ".join((", ".join(names[:-1]), names[-1])) if len(names) > 1 else names[0]


def way_back(archived: str, path: str) -> str:
    """The call that brings a merged page back, spelled for the surface that serves this call."""
    return capabilities.active_call_text(
        "manage_memory_file", {"operation": "move", "old_path": archived, "new_path": path}
    )


# ------------------------------------------------------------------------------------------------ the two pages


def _read(root: Path, rel: str) -> tuple[Page, vault.PathGuard]:
    try:
        text, guard = vault.read_guarded_text(root, root / rel)
        page = Page(rel, text)
    except PageMergeError as error:
        raise PageMergeError(error.code, f"{rel}: {error.reason}") from error
    except UnicodeDecodeError as error:
        raise PageMergeError("INVALID_FRONTMATTER", f"{rel} is not UTF-8 text") from error
    except (vault.PathGuardError, vault.ContentHashMismatchError, OSError) as error:
        raise PageMergeError("SOURCE_CHANGED", f"{rel} changed while it was read; try again") from error
    if memory_refs.read_identity(page.front).error is not None:
        raise PageMergeError("INVALID_ID", f"the memory id of {_quoted(page.title)} is not valid; repair it first")
    return page, guard


def _holds(root: Path, rel: str) -> bool:
    return store_targets.holds(root, rel) if store_read.serves(root, rel) else (root / rel).is_file()


def _refuse_unseen(root: Path, rels: Sequence[str]) -> None:
    """Answer for a page that the caller may not see as for one that does not exist."""
    seen = set(page_names.nameable_among(root, rels))
    for rel in rels:
        if rel not in seen or not _holds(root, rel):
            raise PageMergeError("NOT_FOUND", vault.missing_path_reason(rel))


def _refuse_changed_files(root: Path, pages: Sequence[Page]) -> None:
    """Refuse while the file of one of the pages holds a person's edit that the store did not take in."""
    from .vault_store import rollback

    if not all(store_read.serves(root, page.rel) for page in pages):
        return  # The files are the vault, and the guards of the commit read them.
    with store_read.snapshot(root) as view:
        changed = rollback.changed_files(root, view, [page.rel for page in pages])
    for page in pages:
        if page.rel in changed:
            raise PageMergeError(
                "SOURCE_CHANGED",
                f"the file of {_quoted(page.title)} was changed outside Evermatter, and that change is not taken in yet; "
                f"keep or drop the change in {page.rel} first, then try again",
            )


def _refuse_kinds(root: Path, merged: Page, kept: Page) -> None:
    """Accept only two compiled pages of one note type and, for entities, of one entity type."""
    basis = note_types.Basis(root).reading()
    kinds = []
    for page in (merged, kept):
        kind = semantic_contract.normalized_compiled_type(page.front.get("type"))
        if (tree := vault.in_append_only_tree(page.rel)) is not None:
            why = f"it stands in {tree}/, which keeps what was captured as it was"
        elif basis.selects(kind, note_types.profile):
            why = "it is a profile page; change the profile itself"
        elif not basis.selects(kind, note_types.ranks_as_compiled):
            why = f"its type is {kind or 'missing'!r}; only notes and entities can become one page"
        else:
            kinds.append((kind, registry.token(page.front.get("entity_type")) if basis.selects(kind, note_types.entity) else ""))
            continue
        raise PageMergeError("MERGE_KIND", f"{_quoted(page.title)} cannot be merged: {why}")
    if kinds[0] != kinds[1]:
        said = [" / ".join(part for part in kind if part) for kind in kinds]
        raise PageMergeError(
            "MERGE_KIND",
            f"{_quoted(merged.title)} is of the type {said[0]!r} and {_quoted(kept.title)} of the type {said[1]!r}; "
            "correct the type of one page first, then merge them",
        )


# ----------------------------------------------------------------------------------------- classes and readers


def _policy(root: Path) -> policy_module.Policy:
    policy = policy_module.load(root)
    if policy.blocked:
        raise PageMergeError("POLICY_UNAVAILABLE", "the access policy cannot be read; repair it first")
    return policy


def _classes(root: Path, policy: policy_module.Policy, page: Page) -> tuple[str, ...]:
    """The classes that protect the page: its own, and those that the store derived for these bytes."""
    from .vault_store import sensitivity_lineage

    stored = (
        sensitivity_lineage.page_classes(root, page.rel, vault.content_hash(page.text))
        if store_read.serves(root, page.rel) else None
    )
    if stored is None and policy.class_scope_ids:
        raise PageMergeError(
            "CLASSES_UNPROVEN",
            f"the sensitivity classes of {_quoted(page.title)} are still being worked out; try again in a moment",
        )
    held = {*page_merge.own_classes(root, page.front), *(stored or ())}
    if sensitivity_classes.UNKNOWN in held:
        raise PageMergeError(
            sensitivity_classes.UNKNOWN_CODE,
            f"the `{sensitivity_classes.FIELD}` field of {_quoted(page.title)}, or of a page that it was made from, names "
            "a class that this vault does not have; correct it first",
        )
    return tuple(sorted(held))


def _scopes(
    root: Path, policy: policy_module.Policy, rel: str, front: Mapping[str, Any], classes: tuple[str, ...],
) -> frozenset[str]:
    from .governance import membership

    try:
        return membership.prospective_scopes(root, rel, front, classes=classes, policy=policy)
    except membership.MembershipUnresolved as error:
        raise PageMergeError(
            "POLICY_UNAVAILABLE", f"the access policy cannot decide who may read {rel}; repair the policy first"
        ) from error


def _refuse_different_readers(
    root: Path, policy: policy_module.Policy, one: tuple[str, frozenset[str]], two: tuple[str, frozenset[str]],
    titles: tuple[str, str],
) -> None:
    """Refuse when the two pages, given by path and scopes, could be read by different people or connections."""
    indexable = access.indexable_filter(root)[1]
    apart = sorted(one[1] ^ two[1])
    if (
        name_disclosure.same_readers(policy, one[1], two[1])
        and (indexable is None or indexable(one[0]) == indexable(two[0]))
        and raw_protection.marked(one[0]) == raw_protection.marked(two[0])
    ):
        return
    # A restricted caller hears of no rule that covers one of the pages.
    named = f" ({', '.join(apart)} covers only one of them)" if apart and store_targets.caller_is_owner(root) else ""
    raise PageMergeError(
        "MERGE_ACCESS",
        f"different people or connections could read {_quoted(titles[0])} and {_quoted(titles[1])}{named}, so each would "
        "show the other's name to somebody who may not see it; give both the same access first",
    )


def _refuse_new_reader(policy: policy_module.Policy, title: str, before: frozenset[str], after: frozenset[str]) -> None:
    if name_disclosure.opens_to_more(policy, before, after):
        raise PageMergeError(
            "MERGE_ACCESS",
            f"{_quoted(title)} would take the sensitivity classes of the other page, and an access rule would then let "
            "more people or connections read it; change that rule or the classes first",
        )


def _removal(rel: str, title: str, name: str, held: Sequence[str]) -> dict[str, Any]:
    return {"page": title, "class": name, "remove_with": capabilities.active_call_text("manage_memory_file", {
        "operation": "classify", "path": rel, "sensitivity": [key for key in held if key != name],
        "reason": "The class does not fit this page",
    })}


def _recorded(value: object) -> tuple[str, ...]:
    return tuple(item for item in value if isinstance(item, str)) if isinstance(value, list) else ()


# ------------------------------------------------------------------------------------------------- the merge


def plan_merge(root: Path, *, old_rel: str, new_rel: str, kept_rel: str) -> Plan:
    """The commit that merges the page at `old_rel` into the one at `kept_rel` and archives it at `new_rel`."""
    _refuse_unseen(root, (old_rel, kept_rel))
    if old_rel == kept_rel:
        raise PageMergeError("SAME_PAGE", f"{old_rel} and `merged_into` are one page already; name two pages")
    for rel in (old_rel, kept_rel):
        if vault.in_excluded_scan_dir(rel) or not rel.lower().endswith(".md"):
            raise PageMergeError("MERGE_KIND", f"{rel} is no page in use; a merge takes two Markdown pages outside the archive")
    place = PurePosixPath(old_rel).parent / page_merge.ARCHIVE_FOLDER
    if PurePosixPath(new_rel).parent != place:
        raise PageMergeError(
            "INVALID_PATH",
            f"a merge puts the merged page in the archive folder beside it; pass `new_path` as {place / PurePosixPath(old_rel).name}",
        )
    (merged, _), (kept, kept_guard) = _read(root, old_rel), _read(root, kept_rel)
    _refuse_kinds(root, merged, kept)
    _refuse_changed_files(root, (merged, kept))

    policy = _policy(root)
    held = {page.rel: _classes(root, policy, page) for page in (merged, kept)}
    classes = tuple(sorted({key for keys in held.values() for key in keys}))
    given = {page.rel: [key for key in classes if key not in held[page.rel]] for page in (merged, kept)}
    texts = page_merge.merge_texts(
        kept, merged, archived=new_rel, classes=classes, entry=_entry(root, merged, kept, held[old_rel], given[kept_rel]),
        kept_id=kept.id or memory_refs.new_id(),
    )
    before = {page.rel: _scopes(root, policy, page.rel, page.front, held[page.rel]) for page in (merged, kept)}
    after = {
        old_rel: _scopes(root, policy, new_rel, page_lineage.read_front(texts.merged)[0], classes),
        kept_rel: _scopes(root, policy, kept_rel, page_lineage.read_front(texts.kept)[0], classes),
    }
    _refuse_different_readers(
        root, policy, (new_rel, after[old_rel]), (kept_rel, after[kept_rel]), (merged.title, kept.title)
    )
    for page in (merged, kept):
        _refuse_new_reader(policy, page.title, before[page.rel], after[page.rel])

    others = {old_rel: kept, kept_rel: merged}
    return Plan(
        undo=False, old_rel=old_rel, new_rel=new_rel, source=merged.text, moved=texts.merged, kept_rel=kept_rel,
        kept_source=kept.text, kept=texts.kept, kept_guard=kept_guard, merged_title=merged.title, kept_title=kept.title,
        notes=tuple(
            f"{_quoted(page.title)} now has the sensitivity class {_listed(given[page.rel])} too, because "
            f"{_quoted(others[page.rel].title)} has it."
            for page in (kept, merged) if given[page.rel]
        ),
        classes=tuple(
            _removal(new_rel if page is merged else kept_rel, page.title, key, classes)
            for page in (kept, merged) for key in given[page.rel]
        ),
    )


def _entry(
    root: Path, merged: Page, kept: Page, had: Sequence[str], given: Sequence[str],
) -> page_lineage.MergedPage:
    """The entry for the merged page, but for what depends on the two new texts (`page_merge.merge_texts`)."""
    # Pages that went into this one bring their own entries, so they are left out of its paths.
    own = {key: value for key, value in merged.front.items() if key != page_lineage.MERGED_FIELD}
    units = [
        semantic_index.selected_parent_index_state(root, page.rel, source=page.text).document.units
        for page in (merged, kept)
    ]
    return page_lineage.MergedPage(
        merged.id or memory_refs.new_id(), merged.title, merged.rel,
        tuple(page_lineage.iter_claims(merged.rel, own, merged.id, relayout_record.load(root))),
        operation=pointer_write.new_operation_id(), by=page_merge.BY_MOVE,
        at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        prior={CLASSES_KEY: list(had)} if had else {}, added={CLASSES_KEY: list(given)} if given else {},
        anchors=page_merge.fact_map(*units),
    )


# -------------------------------------------------------------------------------------------------- the undo


def _holder(root: Path, merged: Page, *, newest: bool) -> tuple[Page, vault.PathGuard, page_lineage.MergedPage] | None:
    """The page that holds the entry of the merge that archived `merged`, with that entry; None when no merge did."""
    held = prior_claims.current(root, newest=newest).merged_named("memory", merged.id) if merged.id else ()
    # The claim rows can be missing after a crash of the derived tables; the archived page names the kept one as well.
    named = merged.front.get(page_merge.SUPERSEDED_FIELD)
    links = [
        f"{link.strip().removeprefix('[[').removesuffix(']]').partition('|')[0]}.md"
        for link in (named if isinstance(named, list) else [named]) if isinstance(link, str)
    ]
    for rel in dict.fromkeys((*held, *links)):
        if rel == merged.rel or vault.in_excluded_scan_dir(rel) or not _holds(root, rel):
            continue
        page, guard = _read(root, rel)
        for entry in reversed(page_lineage.merged_pages(page.front)):
            if entry.archived == merged.rel or merged.id is not None and entry.id == merged.id:
                return page, guard, entry
    return None


def _later(root: Path, entries: Sequence[page_lineage.MergedPage], asked: page_lineage.MergedPage) -> list[page_lineage.MergedPage]:
    """The merges that must be undone before `asked`, the latest first.

    `entries` is the list of the page that holds `asked`. The latest merge is its last entry. The entries that came
    with that merged page stand before it, and they stand on that page alone once it is back.
    """
    key = page_merge.entry_key
    entries, found = list(entries), []
    while entries and key(entries[-1]) != key(asked):
        last = entries.pop()
        found.append(last)
        if last.archived is None or not _holds(root, last.archived):
            raise PageMergeError(
                "MERGED_PAGE_GONE",
                f"{_quoted(last.title)} is gone: its archived page {last.archived} does not exist any more. It was merged "
                f"later than {_quoted(asked.title)}, so {_quoted(asked.title)} cannot be brought back. Nothing was changed.",
            )
        own = page_lineage.merged_pages(_read(root, last.archived)[0].front)
        taken = {key(entry) for entry in own}
        entries = list(own) if key(asked) in taken else [entry for entry in entries if key(entry) not in taken]
    return found


def plan_undo(root: Path, *, old_rel: str, new_rel: str, newest: bool) -> Plan | None:
    """The commit that takes back the merge that archived the page at `old_rel`; None when no merge archived it."""
    _refuse_unseen(root, (old_rel,))
    merged, _ = _read(root, old_rel)
    if (found := _holder(root, merged, newest=newest)) is None:
        return None
    kept, kept_guard, entry = found
    if not page_names.nameable_among(root, (kept.rel,)):
        raise PageMergeError("NOT_FOUND", vault.missing_path_reason(old_rel))
    if entry.archived != old_rel and entry.archived is not None and _holds(root, entry.archived):
        raise PageMergeError(
            "MERGED_PAGE",
            f"{old_rel} is a copy. The page that was merged stands at {entry.archived}; bring that one back with "
            f"{way_back(entry.archived, entry.path)}.",
        )
    if later := _later(root, page_lineage.merged_pages(kept.front), entry):
        archives = [item.archived for item in later if item.archived is not None]
        if set(archives) - set(page_names.nameable_among(root, archives)):
            raise PageMergeError("NOT_FOUND", vault.missing_path_reason(old_rel))
        latest = later[0]
        raise PageMergeError(
            "LATER_MERGE",
            f"{_listed(item.title for item in reversed(later))} went into {_quoted(kept.title)} after {_quoted(entry.title)} did, and "
            f"merges are taken back latest first. Nothing was changed. First bring back {_quoted(latest.title)} with "
            f"{way_back(latest.archived or '', latest.path)}.",
        )
    place = _free_place(root, entry.path, own=(old_rel, kept.rel), newest=newest)
    if new_rel not in (entry.path, place):
        raise PageMergeError(
            "INVALID_PATH", f"{_quoted(entry.title)} goes back to where it stood; pass `new_path` as {entry.path}, and move it afterwards"
        )
    if merged.id is not None and any(
        rel not in (old_rel, kept.rel) for rel in memory_refs.paths_for_ids_read_only(root, (merged.id,)).get(merged.id, ())
    ):
        raise PageMergeError(
            "DUPLICATE_ID", f"another page already holds the memory id of {_quoted(entry.title)}; remove that copy first"
        )
    _refuse_changed_files(root, (merged, kept))

    policy = _policy(root)
    held = {page.rel: _classes(root, policy, page) for page in (merged, kept)}
    classes = tuple(sorted({key for keys in held.values() for key in keys}))
    texts = page_merge.split_texts(kept.text, merged.text, entry, classes)
    returned = memory_refs.add_id_to_markdown(texts.merged, entry.id)[0] if merged.id is None else texts.merged
    if place != entry.path:
        returned = page_lineage.append_entry(returned, entry.path)
    for page, rel, text in ((merged, place, returned), (kept, kept.rel, texts.kept)):
        front = page_lineage.read_front(text)[0]
        _refuse_new_reader(
            policy, page.title, _scopes(root, policy, rel, front, held[page.rel]), _scopes(root, policy, rel, front, classes)
        )

    had = _recorded(entry.prior.get(CLASSES_KEY))
    got = {*_recorded(entry.added.get(CLASSES_KEY)), *(set(classes) - set(held[kept.rel]))}
    given = [
        (rel, title, [key for key in classes if key in keys])
        for rel, title, keys in ((place, entry.title, set(classes) - set(had)), (kept.rel, kept.title, got))
    ]
    notes = [f"Text that was copied by hand to {_quoted(kept.title)} stays there."]
    if vault.content_hash(merged.text) != entry.hash:
        notes.append(f"{_quoted(entry.title)} was edited while it was archived, and it keeps that edit.")
    if place != entry.path:
        notes.append(f"Another page stands at its old place, so it is now {PurePosixPath(place).name}.")
    notes += [
        f"{_quoted(title)} has the sensitivity class {_listed(keys)}, which it did not have before the merge; remove it if it does not fit."
        for _rel, title, keys in given if keys
    ]
    return Plan(
        undo=True, old_rel=old_rel, new_rel=place, source=merged.text, moved=returned, kept_rel=kept.rel,
        kept_source=kept.text, kept=texts.kept, kept_guard=kept_guard, merged_title=entry.title, kept_title=kept.title,
        notes=tuple(notes),
        classes=tuple(_removal(rel, title, key, classes) for rel, title, keys in given for key in keys),
    )


def _free_place(root: Path, path: str, *, own: tuple[str, ...], newest: bool) -> str:
    """The merged page's old path, or a numbered name beside it when a file or a page's lineage took that path."""
    taken = bool(prior_claims.reserved_claimants(root, path, own=own, newest=newest))
    if store_read.serves(root, path):
        from .vault_store import rollback

        taken = taken or store_targets.stored(root, path) or store_read.case_refusal(root, path) is not None
        with store_read.snapshot(root) as view:
            taken = taken or rollback.persons_file(root, view, path)
    else:
        place = root / path
        taken = taken or place.exists() or bool(vault.sibling_name_variants(place.parent, place.name))
    if not taken:
        return path
    place = PurePosixPath(path)
    return vault.unique_path(root / place.parent, place.stem, place.suffix, vault_root=root).relative_to(root).as_posix()


# --------------------------------------------------------------------------------------------- the addresses


def leads_to(root: Path, value: str) -> str | None:
    """The page that the address `value` leads to, also through a merge; None when it names none that the caller sees.

    A write refuses the address of a merged page. Two answers that change nothing accept it: that two addresses are
    one page already, and the call that brings a merged page back.
    """
    try:
        rel = page_names.resolve_reference(root, value)
    except ValueError as error:
        kept = getattr(error.__cause__, "kept", None)
        if kept is None:
            return None
        rel = kept
    if _holds(root, rel):
        if not page_names.nameable_among(root, (rel,)):
            return None
        if not vault.in_excluded_scan_dir(rel) or not rel.lower().endswith(".md"):
            return rel
        try:
            found = _holder(root, _read(root, rel)[0], newest=False)
        except PageMergeError:
            return rel
        return rel if found is None or not page_names.nameable_among(root, (found[0].rel,)) else found[0].rel
    claims = prior_claims.current(root)
    seen = page_names.nameable_among(root, claims.claimants(rel.removesuffix(".md")))
    return seen[0] if len(seen) == 1 else None


def one_page(root: Path, first: str, second: str) -> dict[str, Any] | None:
    """The answer to a merge of two addresses that lead to one page, or None when they do not."""
    page = leads_to(root, first)
    if page is None or page != leads_to(root, second):
        return None
    return {
        "outcome": f"The two are already one page, {_quoted(_read(root, page)[0].title)}. Nothing was changed.",
        page_lineage.MERGE_KEY: "already_one_page", "mutated": False, "path": page,
    }


def with_way_back(root: Path, value: str, error: ValueError) -> ValueError:
    """The refusal of a write that names a merged page, with the call that brings that page back when one can."""
    kept = getattr(error.__cause__, "kept", None)
    owner = memory_refs.parse_memory_ref(value) or memory_refs.normalize_id(value)
    if kept is None or owner is None:
        return error
    entry = next((item for item in page_lineage.merged_pages(_read(root, kept)[0].front) if item.id == owner), None)
    if entry is None or entry.archived is None or not page_names.nameable_among(root, (entry.archived,)):
        return error
    return ValueError(f"{error} To bring {_quoted(entry.title)} back, use {way_back(entry.archived, entry.path)}.")

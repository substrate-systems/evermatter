"""Query-time scope membership — evaluated against an already-parsed page.

Selectors read frontmatter the pipeline already holds (path globs, projects,
tags, types, author-declared classes, explicit refs), minus a scope's
`exclude` selectors. A page is a member of a scope when ANY selector kind
matches and no exclude selector catches it (design D4). Results are memoized
per `(policy fingerprint, path, mtime_ns, size)` in a bounded LRU, rather than a
membership table. In store mode the commit stores caller-independent selector inputs;
membership still evaluates the current policy at read time, so a policy edit needs no rebuild.
"""

from __future__ import annotations

import errno
import fnmatch
import hashlib
import json
import os
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from .. import (
    context_refs,
    document_containers,
    find_corpus,
    held_fs,
    kbdir,
    layout,
    memory_refs,
    note_types,
    originals,
    project_membership,
    reserved_paths,
    sensitivity_classes,
    unicode_forms,
    vault,
)
from ..find_types import ParsedPage
from ..kbdir import managed_root_rel, managed_split_parts
from . import companions
from .policy import Policy, Scope
from .policy import load as load_policy

_MEMO_MAX = 4096
_ASSIGNMENT_UNSET = object()
#: The frontmatter fields `markdown_subject` reads, through `ParsedPage`
#: and `find_corpus.all_projects`. A stored summary keeps these for membership.
FRONTMATTER_INPUTS = ("type", "project", "projects", "tags", "classes", *memory_refs.IDENTITY_KEYS)  # nosemgrep: ep-word-set -- the closed frontmatter fields this kernel reads
#: What a memoized answer depends on besides the page: the policy and, in `root`, the areas that its path selectors are
#: read with and the folder that the vault was moved out of. The first part of every memo key below.
_SelectorKey = tuple[str, "layout.Areas | None", str]
#: The last part of a `_MEMO` and `_SNAPSHOT_MEMO` key is the page's effective classes, which move without a byte change.
_MEMO: OrderedDict[
    tuple[_SelectorKey, str, int, int, bool, str, frozenset[str] | None, tuple[str, ...] | None], frozenset[str]
] = OrderedDict()
_SNAPSHOT_MEMO: OrderedDict[
    tuple[_SelectorKey, str, str, str, frozenset[str] | None, tuple[str, ...] | None], frozenset[str]
] = OrderedDict()
_PATH_MEMO: OrderedDict[
    tuple[_SelectorKey, str, tuple[companions.BoundSnapshot, ...], tuple[companions.StoredOriginalProof, ...], frozenset[str] | None], MembershipOutcome
] = OrderedDict()


def _selector_key(policy: Policy) -> _SelectorKey:
    """The policy's fingerprint with what its path selectors are read with, which moves without a policy edit."""
    return policy.fingerprint, layout.selector_areas(), kbdir.bound().former


class MembershipUnresolved(Exception):
    """The page's identity on disk could not be established.

    Deliberately an exception rather than an empty result. `frozenset()` is a
    real, meaningful answer — "this page is a member of no scope" — and
    `decisions.decide` resolves it to `DISCLOSURE_MAX`. So a silent fallback
    to any empty-ish value converts an unreadable file into FULL DISCLOSURE,
    which is the opposite of what an IO failure should cost. Callers must
    translate this into their own fail-closed signal.
    """


@dataclass(frozen=True)
class MembershipOutcome:
    """Membership with proven scopes and, for metadata-only reads, any still possible scopes."""

    state: Literal["classified", "unresolved"]
    scope_ids: frozenset[str]
    reason: Literal[
        "companion_required",
        "metadata_required",
        "artifact_unsafe",
        "companion_unsafe",
        "descriptor_missing",
        "descriptor_invalid",
        "artifact_mismatch",
        "companion_ambiguous",
        "lineage_unproven",
        "place_unproven",
    ] | None = None
    # Includes the proven scopes. None means this outcome has no bound on unresolved membership.
    possible_scope_ids: frozenset[str] | None = None
    # The original's own scopes, then those of its page and, for a picture of a scene, of its video. `scope_ids` is
    # their union, which decides a level: each scope there only lowers it. Empty for an item with one set.
    subjects: tuple[frozenset[str], ...] = ()

    def require_subjects(self) -> tuple[frozenset[str], ...]:
        """Each scope set of the item, for a caller that a set must admit: every one has to."""
        scope_ids = self.require_classified()
        return self.subjects or (scope_ids,)

    def require_classified(self) -> frozenset[str]:
        if self.state == "classified":
            return self.scope_ids
        # `_UNPROVEN` is defined below; the method runs only after the module has loaded.
        raise _UNPROVEN.get(self.reason, MembershipUnresolved)(
            f"non-Markdown membership is unresolved: {self.reason or 'unknown'}"
        )


def reserve_memo(bound: int) -> None:
    """Raise each memo's bound to `bound`. `egress.reserve_decision_memo` sizes it with its own."""
    global _MEMO_MAX
    _MEMO_MAX = max(_MEMO_MAX, bound)


def clear_memo() -> None:
    _MEMO.clear()
    _SNAPSHOT_MEMO.clear()
    _PATH_MEMO.clear()
    _PARENT_SUBJECTS.clear()
    _normalized_refs.cache_clear()


def _kb_relative(rel_path: str) -> str:
    """Strip a leading KB dirname so both authored path forms compare equal."""
    return _relative_to_kb(rel_path)


def _relative_to_kb(rel_path: str, reading: layout.Reading | None = None) -> str:
    rel = rel_path.replace("\\", "/").strip("/")
    below = managed_split_parts(rel.split("/"), key=str.casefold, layout=_layout_of(reading))
    return rel if below is None else "/".join(below)


def _layout_of(reading: layout.Reading | None) -> layout.Layout | None:
    return None if reading is None else reading.layout


def _matches_paths(patterns: tuple[str, ...], rel_path: str, reading: layout.Reading | None = None) -> bool:
    return _globs_match(layout.read_selectors(patterns, reading), rel_path, reading)


def _globs_match(read: tuple[str, ...], rel_path: str, reading: layout.Reading | None) -> bool:
    if not read:
        return False
    kb_rel = _relative_to_kb(rel_path, reading)
    return any(fnmatch.fnmatchcase(rel_path, p) or fnmatch.fnmatchcase(kb_rel, p) for p in read)


@dataclass(frozen=True, slots=True)
class MetadataSubject:
    path: str
    refs: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    types: tuple[str, ...] = ()
    classes: tuple[str, ...] = ()
    #: The item's effective sensitivity classes (`vault_store.sensitivity_lineage`), or None when the
    #: caller supplied none. A class scope reads None or the unknown marker as unresolved.
    sensitivity: tuple[str, ...] | None = None


#: The reason of a binary's outcome whose classes the store cannot prove.
_LINEAGE_UNPROVEN = "lineage_unproven"
_PLACE_UNPROVEN = "place_unproven"


class ClassesUnproven(MembershipUnresolved):
    """The store cannot prove the item's sensitivity classes: a class scope cannot place it.

    A decision for a caller from whom anything can be withheld withholds the item. Every other decision evaluates it
    again with the class scopes that it counts under (`unproven_class_scopes`).
    """


class PlaceUnproven(ClassesUnproven):
    """The item lies where the managed folder was before a relayout (`layout.at_former_place`), so no scope can place it.

    Nobody settles this but the owner, who moves or deletes the item, so a caller from whom nothing is withheld
    reads it everywhere until then.
    """


_UNPROVEN = {_LINEAGE_UNPROVEN: ClassesUnproven, _PLACE_UNPROVEN: PlaceUnproven}


def _require_current_place(rel_path: str) -> None:
    if layout.at_former_place(rel_path):
        raise PlaceUnproven("the item lies in the folder that the vault was moved out of")


def class_scopes(policy: Policy, classes: tuple[str, ...] | None) -> frozenset[str]:
    """The class scopes that an item with effective `classes` belongs to.

    Raises `MembershipUnresolved` under a class policy when the classes are unproven: None, or a
    tuple that holds the unknown marker. An unproven item is withheld, never read as unclassified.
    """
    if not policy.class_scope_ids:
        return frozenset()
    if classes is None or sensitivity_classes.UNKNOWN in classes:
        raise ClassesUnproven("the item's sensitivity classes are not proven yet")
    held = frozenset(classes)
    return frozenset(key for key in policy.class_scope_ids if not held.isdisjoint(policy.scopes[key].sensitivity))


def unproven_class_scopes(policy: Policy, audience: str) -> frozenset[str] | None:
    """The class scopes that an item with unproven classes counts under for the unrestricted caller of `audience`.

    A scope restricts that caller only through a rule that names the audience. Without such a rule the result is
    None: the item is in no scope at all, whatever else its bytes leave undecided. With one, the item keeps its own
    scopes. It could hold any class, so it also counts under each class scope that such a rule names, whatever the
    purpose of the rule. No other class scope can restrict that caller, but its options could lower the level.
    """
    rules = [rule for rule in policy.rules
             if rule.audience == audience and rule.options.get("suspended") is not True]
    if not rules:
        return None
    return policy.class_scope_ids & {scope_id for rule in rules for scope_id in rule.scope_ids}


def effective_classes(
    vault_root: Path | None, rel_path: str, policy: Policy, content: str | None = None,
) -> tuple[str, ...] | None:
    """The stored effective classes of the page at `rel_path`, read only under a class policy.

    `content` is the hash of the bytes being decided, when the caller holds them. None when the store cannot
    prove the classes of those bytes at the request's snapshot, so the kernel withholds the page.
    """
    if not policy.class_scope_ids:
        return ()
    if vault_root is None:
        return None
    from ..vault_store import sensitivity_lineage

    return sensitivity_lineage.page_classes(Path(vault_root), rel_path, content)


def effective_classes_many(
    vault_root: Path, contents: Mapping[str, str], policy: Policy,
) -> dict[str, tuple[str, ...] | None]:
    """`effective_classes` of many pages, by path, each with the hash of the bytes being decided."""
    if not policy.class_scope_ids:
        return dict.fromkeys(contents, ())
    from ..vault_store import sensitivity_lineage

    return sensitivity_lineage.classes_of_pages(Path(vault_root), contents)


def _placing_classes(
    vault_root: Path | None, rel_path: str, policy: Policy, content: str | None, unproven: frozenset[str] | None,
) -> tuple[tuple[str, ...] | None, frozenset[str]]:
    """The classes to place the item with, and the class scopes that it counts under besides.

    `unproven` names the latter for an item whose classes the store cannot prove, which then has no class to place
    it with. None keeps such classes, so the class scopes raise.
    """
    classes = effective_classes(vault_root, rel_path, policy, content)
    if unproven is not None and (classes is None or sensitivity_classes.UNKNOWN in classes):
        return (), unproven
    return classes, frozenset()


def prefetch_classes(vault_root: Path | None, rel_paths: Iterable[str], policy: Policy) -> None:
    """Read the stored classes of many pages in one query, so the request's later decisions find them."""
    if not policy.class_scope_ids or vault_root is None:
        return
    from ..vault_store import sensitivity_lineage

    sensitivity_lineage.prefetch(Path(vault_root), list(rel_paths))


@lru_cache(maxsize=128)
def _normalized_refs(
    values: tuple[str, ...], dirname: str, reading: layout.Reading | None = None,
) -> frozenset[str]:
    # `dirname` is unused in the body; it keys the cache, so a renamed root normalizes afresh.
    # Cache only configured selector data; current subject and authorization decisions stay fresh.
    normalized: set[str] = set()
    for v in values:
        normalized.add(v)
        normalized.add(_relative_to_kb(v, reading))
    return frozenset(normalized)


def _matches_refs(values: tuple[str, ...], rel_path: str, reading: layout.Reading | None = None) -> bool:
    return bool(values) and _refs_match(layout.read_selectors(values, reading), rel_path, reading)


def _refs_match(read: tuple[str, ...], rel_path: str, reading: layout.Reading | None) -> bool:
    if not read:
        return False
    normalized = _normalized_refs(read, managed_root_rel(layout=_layout_of(reading)), reading)
    return rel_path in normalized or _relative_to_kb(rel_path, reading) in normalized


def path_selector_matches(
    patterns: tuple[str, ...], rel_path: str, reading: layout.Reading | None = None,
) -> bool:
    """Whether a `paths` or `exclude_paths` value in `patterns` selects `rel_path`, by the rule that scope membership applies."""
    return _matches_paths(patterns, rel_path, reading)


def ref_selector_matches(
    values: tuple[str, ...], rel_path: str, reading: layout.Reading | None = None,
) -> bool:
    """Whether a path form in a `refs` or `exclude_refs` value list names `rel_path`, by the rule that scope membership applies."""
    return _matches_refs(values, rel_path, reading)


def other_path_matches(
    patterns: tuple[str, ...], rel_path: str, reading: layout.Reading | None = None,
) -> bool:
    """Whether a `paths` or `exclude_paths` value in `patterns` selects `rel_path` at the place that its reading leaves out (`layout.other_places`)."""
    return _globs_match(layout.other_places(patterns, reading), rel_path, reading)


def other_ref_matches(
    values: tuple[str, ...], rel_path: str, reading: layout.Reading | None = None,
) -> bool:
    """Whether a path form in a `refs` or `exclude_refs` value list names `rel_path` at the place that its reading leaves out."""
    return _refs_match(layout.other_places(values, reading), rel_path, reading)


def _glob_below(pattern: str, folder: str) -> bool | None:
    """Whether `fnmatchcase` matches `pattern` to every name longer than `folder` that starts with it (True),
    to none (False), or maybe to some (None)."""
    # fnmatch opens a wildcard at `*`, `?` or `[`; an unclosed `[` is literal there, which only shortens this prefix.
    wild = min((index for index in map(pattern.find, "*?[") if index >= 0), default=len(pattern))
    literal = pattern[:wild]
    if not folder.startswith(literal):
        return None if literal.startswith(folder) else False
    if wild == len(pattern):
        return False  # a literal no longer than the folder names no name below it
    return True if not pattern[wild:].strip("*") else None


def below_form(folder: str) -> str:
    """The KB-relative form of `folder`: every path below `folder` has a KB-relative form below it."""
    return _relative_to_kb(folder + "x")[:-1]


def path_selector_below(patterns: tuple[str, ...], folder: str) -> bool | None:
    """Whether `path_selector_matches(patterns, path)` holds for every path below `folder` (True), for none
    (False), or maybe for some (None).

    A path below `folder`, which ends with ``/``, starts with it and ends with a file name, so that no
    normalization strips its end. The patterns are read in the served layout, as the matcher reads them.
    """
    patterns = layout.read_selectors(patterns)
    found = {_glob_below(pattern, form) for pattern in patterns for form in (folder, below_form(folder))}
    return True if True in found else None if None in found else False


def ref_selector_below(values: tuple[str, ...], folder: str) -> bool | None:
    """False when no path form in `values` names a path below `folder` (as `path_selector_below` reads it),
    else None: a ref names one path, so it may name some of them."""
    forms = (folder, below_form(folder))
    named = _normalized_refs(layout.read_selectors(values), managed_root_rel())
    return None if any(value.startswith(form) for value in named for form in forms) else False


def _named(values: tuple[str, ...], candidates: tuple[str, ...]) -> bool:
    return any(value.lower() in candidates for value in values)


def _refs_name(values: tuple[str, ...], subject: MetadataSubject, reading: layout.Reading | None) -> bool:
    # A policy may name a subject's reference in either scheme.
    return bool(values) and (_matches_refs(values, subject.path, reading) or not {
        context_refs.stored(value) for value in values
    }.isdisjoint(map(context_refs.stored, subject.refs)))


def _scope_matches(scope: Scope, subject: MetadataSubject, reading: layout.Reading | None = None) -> bool:
    if scope.sensitivity:
        # A class scope holds no other selector (`policy._sensitivity_keys`).
        return scope.id in class_scopes_of(scope, subject.sensitivity)
    positive = (
        _matches_paths(scope.paths, subject.path, reading)
        or _named(scope.projects, subject.projects)
        or _named(scope.tags, subject.tags)
        or _named(scope.types, subject.types)
        or _named(scope.classes, subject.classes)
        or _refs_name(scope.refs, subject, reading)
    )
    return positive and not _excluded(scope, subject, reading)


def _excluded(scope: Scope, subject: MetadataSubject, reading: layout.Reading | None = None) -> bool:
    return (
        _matches_paths(scope.exclude_paths, subject.path, reading)
        or _named(scope.exclude_projects, subject.projects)
        or _named(scope.exclude_tags, subject.tags)
        or _named(scope.exclude_types, subject.types)
        or _named(scope.exclude_classes, subject.classes)
        or _refs_name(scope.exclude_refs, subject, reading)
    )


def _states_after(pattern: str, text: str) -> frozenset[int]:
    """The places in `pattern` that `fnmatchcase` may stand at once it has read `text`.

    Two texts that leave the same places match the same names from there on, whatever follows them.
    """
    parts = re.findall(r"\[!?\]?[^\]]*\]|.", pattern, re.DOTALL)

    def passed(places: set[int]) -> set[int]:
        for place in sorted(places):
            while place < len(parts) and parts[place] == "*":
                place += 1
                places.add(place)
        return places

    places = passed({0})
    for letter in text:
        places = passed({
            place if parts[place] == "*" else place + 1
            for place in places if place < len(parts)
            and (parts[place] == "*" or parts[place] == letter or fnmatch.fnmatchcase(letter, parts[place]))
        })
    return frozenset(places)


def _paths_tell_apart(patterns: tuple[str, ...], left: str, right: str) -> bool:
    """Whether a path pattern may match a page below `left` and not the page of that name below `right`, or the reverse."""
    return any(
        _states_after(pattern, one) != _states_after(pattern, other)
        for pattern in layout.read_selectors(patterns)
        for one, other in ((left, right), (below_form(left), below_form(right)))
    )


def told_apart(vault_root: Path, folders: Iterable[tuple[str, str]], projects: tuple[str, str] | None = None) -> bool:
    """Whether an access rule may judge a page of one name otherwise than a page of the other.

    `folders` are the pairs of folders that the two names give, each ending with ``/``; `projects` are the two project
    keys. The answer is True in doubt: a policy that cannot be trusted, or a rule for a part of each folder.
    """
    from .. import access
    from . import policy as policy_module

    _fingerprint, tiers, closed = access._policy_state(vault_root)
    policy = policy_module.load(vault_root)
    if closed or policy.blocked:
        return True
    scopes = tuple(policy.scopes.values())
    if projects is not None and any(
        _named(values, projects[:1]) != _named(values, projects[1:])
        for scope in scopes for values in (scope.projects, scope.exclude_projects)
    ):
        return True
    for left, right in folders:
        below = [(access.matches_below(tiers[tier], left), access.matches_below(tiers[tier], right))
                 for tier in (access.TIER_EXCLUDED, access.TIER_READONLY)]
        below += [(ref_selector_below(values, left), ref_selector_below(values, right))
                  for scope in scopes for values in (scope.refs, scope.exclude_refs)]
        if any(one is None or one != other for one, other in below):
            return True
        if any(_paths_tell_apart(values, left, right) for scope in scopes for values in (scope.paths, scope.exclude_paths)):
            return True
    return False


def class_scopes_of(scope: Scope, classes: tuple[str, ...] | None) -> frozenset[str]:
    """`{scope.id}` when the class scope `scope` selects an item with effective `classes`, else empty."""
    if classes is None or sensitivity_classes.UNKNOWN in classes:
        raise ClassesUnproven("the item's sensitivity classes are not proven yet")
    return frozenset((scope.id,)) if not frozenset(classes).isdisjoint(scope.sensitivity) else frozenset()


def evaluate_metadata_selectors(
    subject: MetadataSubject, policy: Policy, reading: layout.Reading | None = None,
) -> frozenset[str]:
    """The scopes whose selectors match `subject`; the residual scope selects nothing here."""
    return _read_scopes(subject, policy, reading) | _other_place_scopes(
        policy, subject.path, lambda scope: _excluded(scope, subject, reading), reading)


def _read_scopes(
    subject: MetadataSubject, policy: Policy, reading: layout.Reading | None = None,
) -> frozenset[str]:
    """The scopes that select `subject` with each path value read at its one place of now (`layout.read_selectors`)."""
    return frozenset(key for key, scope in policy.scopes.items() if _scope_matches(scope, subject, reading))


def _other_place_scopes(
    policy: Policy, rel_path: str, excluded: Callable[[Scope], bool], reading: layout.Reading | None = None,
) -> frozenset[str]:
    """The scopes whose `paths` or `refs` hold `rel_path` at a place that `_read_scopes` does not read.

    That is the other place of a value `Notes/<X>/...` (`layout.other_places`) and, for a page that stayed in the folder
    that the vault was moved out of, each place that its old path names (`layout.former_places`). A caller adds them to a
    set that is complete without them. So the residual scope and every scope of the page stay, and one more can only
    lower its level. An exclude that names the other place too keeps the page out of the addition, so a page that such a
    scope lets out stays out when a registry changes. For a page in the former folder, an exclude is read against the
    path of now alone, which can only keep more of them in. A scope that serves a read view admits what is in it, so it keeps
    its one place.
    """
    if not policy.scopes or layout.reading_areas(reading) is None:
        return frozenset()
    former = layout.former_places(rel_path) if reading is None else ()

    def holds(scope: Scope) -> bool:
        return (
            other_path_matches(scope.paths, rel_path, reading) or other_ref_matches(scope.refs, rel_path, reading)
            or any(_path_ref_matches(scope, place) or other_path_matches(scope.paths, place)
                   or other_ref_matches(scope.refs, place) for place in former)
        )

    return frozenset(
        key for key, scope in policy.scopes.items()
        if (scope.paths or scope.refs) and scope.serves_view is None and holds(scope) and not excluded(scope)
        and not other_path_matches(scope.exclude_paths, rel_path, reading)
        and not other_ref_matches(scope.exclude_refs, rel_path, reading)
    )


def _complete(
    policy: Policy, matched: frozenset[str], *, classified: bool = False,
    directory: Callable[[], bool] | None = None,
) -> frozenset[str]:
    """Assign the residual scope to an item that nothing else selects.

    The one place the residual scope is assigned. `classified` marks an item a
    vocabulary registry binding classifies, which stays unscoped; `directory`
    is asked last, so a vault without a residual scope never pays it.
    """
    residual = policy.residual_scope_id
    # A class scope only restricts, so its match never takes the residual scope away.
    if residual is None or matched - policy.class_scope_ids or classified or (
        directory is not None and directory()
    ):
        return matched
    return matched | {residual}


def evaluate_metadata(subject: MetadataSubject, policy: Policy) -> frozenset[str]:
    """An item's membership from established identity metadata, including residual completion."""
    return _complete(policy, _read_scopes(subject, policy)) | _other_place_scopes(
        policy, subject.path, lambda scope: _excluded(scope, subject))


def _path_ref_excludes(scope: Scope, rel_path: str, reading: layout.Reading | None = None) -> bool:
    return (
        bool(scope.exclude_paths) and _matches_paths(scope.exclude_paths, rel_path, reading)
    ) or (bool(scope.exclude_refs) and _matches_refs(scope.exclude_refs, rel_path, reading))


def _path_ref_matches(scope: Scope, rel_path: str, reading: layout.Reading | None = None) -> bool:
    return (bool(scope.paths) and _matches_paths(scope.paths, rel_path, reading)) or (
        bool(scope.refs) and _matches_refs(scope.refs, rel_path, reading)
    )


def _needs_frontmatter(scope: Scope) -> bool:
    return bool(scope.projects or scope.tags or scope.types or scope.classes)


def _registry_assignment(vault_root: Path | None, rel_path: str, policy: Policy) -> frozenset[str] | None:
    """The scopes a registry binding assigns, or `None` when no binding classifies the path."""
    from ..vocabulary import instances

    if vault_root is None:
        return None
    try:
        return instances.bound_scopes(vault_root, rel_path, policy)
    except ValueError as error:
        raise MembershipUnresolved("registry binding is unavailable") from error


def registry_assigner(vault_root: Path, policy: Policy) -> Callable[[str], frozenset[str] | None]:
    """`_registry_assignment` for many paths of one request, from one reading of the bindings.

    The bindings are among `subject_inputs`, so an answer may use it wherever it may use that header.
    """
    from ..vocabulary import instances

    if policy.empty or not policy.scopes:
        return lambda rel_path: None  # `evaluate_subject` answers for such a policy before it reads a binding.
    try:
        storage = instances.bound_storage(vault_root)
    except ValueError:
        return lambda rel_path: _registry_assignment(vault_root, rel_path, policy)
    if storage is None:
        return lambda rel_path: None

    def assigned(rel_path: str) -> frozenset[str] | None:
        try:
            return instances.scopes_from_storage(storage, rel_path, policy)
        except ValueError as error:
            raise MembershipUnresolved("registry binding is unavailable") from error

    return assigned


def _classified_by_registry(
    vault_root: Path | None, rel_path: str, assigned: frozenset[str] | None, policy: Policy,
) -> bool:
    """Whether a vocabulary registry classifies the path: a binding, or the public instance's storage."""
    from ..vocabulary import instances

    return assigned is not None or (
        policy.residual_scope_id is not None and vault_root is not None
        and instances.public_storage(vault_root, rel_path)
    )


def _is_directory(vault_root: Path | None, rel_path: str) -> bool:
    return vault_root is not None and (Path(vault_root) / rel_path).is_dir()


@dataclass(frozen=True, slots=True)
class MarkdownSubject(MetadataSubject):
    """The normalized selector inputs and validity flags of one Markdown page."""

    frontmatter_valid: bool = True
    identity_valid: bool = True


def markdown_subject(page: ParsedPage) -> MarkdownSubject:
    """Normalize the page's selector inputs once, for scalar and stored-fact readers alike."""
    classes = page.frontmatter.get("classes") or []
    held = memory_refs.read_identity(page.frontmatter)
    identity = held.id
    return MarkdownSubject(
        path=page.rel_path,
        # A store keeps these facts under `page_admission.FACTS_VERSION`, so the ref keeps
        # its stored spelling.
        refs=(
            (context_refs.stored(memory_refs.memory_ref(identity)),) if identity is not None else ()
        ),
        projects=tuple(sorted(p.lower() for p in find_corpus.all_projects(page.frontmatter))),
        tags=tuple(page.tags),
        types=(page.page_type.lower(),) if page.page_type is not None else (),
        classes=tuple(str(value).lower() for value in classes) if isinstance(classes, list) else (),
        frontmatter_valid=page.frontmatter_valid,
        identity_valid=not held.present or identity is not None,
    )


def evaluate_subject(
    root: Path | None, subject: MarkdownSubject, policy: Policy,
    assigned: frozenset[str] | None | object = _ASSIGNMENT_UNSET,
    *, reading: layout.Reading | None = None, public_storage: bool | None = None,
) -> frozenset[str]:
    """The page's scopes. A planner supplies the `reading` of a layout that the vault does not have now."""
    if reading is None:
        # Before the empty policy: a batch of stored pages then sends this page to the chain that asks who reads it.
        _require_current_place(subject.path)
    if policy.empty or not policy.scopes:
        return frozenset()
    if assigned is _ASSIGNMENT_UNSET:
        assigned = _registry_assignment(root, subject.path, policy)
    matched = _evaluate_markdown_scopes(subject, policy, reading) | (assigned or frozenset())
    # Malformed frontmatter excludes by path alone, as `_evaluate_markdown_scopes` reads it.
    other = _other_place_scopes(
        policy, subject.path,
        lambda scope: _excluded(scope, subject, reading) if subject.frontmatter_valid
        else _path_ref_excludes(scope, subject.path, reading), reading)
    if policy.residual_scope_id is None or matched - policy.class_scope_ids:
        return matched | other
    return _complete(
        policy, matched,
        classified=(assigned is not None or public_storage) if public_storage is not None else
        _classified_by_registry(root, subject.path, assigned, policy),
    ) | other


def subject_inputs(root: Path, policy: Policy) -> tuple:
    """Every input of `evaluate_subject` that the subject does not carry, for a memo of its answers.

    The page-admission scope-set memo keys on this tuple: an input that `evaluate_subject` gains goes here.
    The policy's scopes follow its fingerprint; registry assignment follows the connector requirement,
    the managed root folder name and the root; a path selector follows the areas it is read with, and a page that a
    move left behind follows the folder that the vault was moved out of.
    """
    from . import connector_boundary  # imports this module, so it loads on use

    requirement = json.dumps(connector_boundary.read_requirement(root), sort_keys=True)
    inputs = (str(root), policy.fingerprint, managed_root_rel(), hashlib.sha256(requirement.encode()).hexdigest(),
              layout.selector_areas())
    # Only a vault that moved has a former folder, so no other vault derives its rows again.
    return (*inputs, former) if (former := kbdir.bound().former) else inputs


def _page_membership(
    page: ParsedPage, policy: Policy, assigned: frozenset[str] | None,
    classes: tuple[str, ...] | None | object = _ASSIGNMENT_UNSET, *, unproven: frozenset[str] | None = None,
) -> frozenset[str]:
    counted: frozenset[str] = frozenset()
    if classes is _ASSIGNMENT_UNSET:
        classes, counted = _placing_classes(page.vault_root, page.rel_path, policy, page.snapshot_hash, unproven)
    subject = replace(markdown_subject(page), sensitivity=classes)
    return evaluate_subject(page.vault_root, subject, policy, assigned) | counted


def _evaluate_markdown_scopes(
    subject: MarkdownSubject, policy: Policy, reading: layout.Reading | None = None,
) -> frozenset[str]:
    """`_read_scopes` of a page, whose metadata can be malformed. A page's registry instance follows this set alone."""
    # Before any other reason, so that the order of the scopes never decides whether the caller learns that the
    # classes are unproven.
    of_class = class_scopes(policy, subject.sensitivity)
    if subject.frontmatter_valid:
        if not subject.identity_valid and any(
            memory_refs.parse_memory_ref(ref) is not None
            for scope in policy.scopes.values() for ref in (*scope.refs, *scope.exclude_refs)
        ):
            # Only identity selectors require valid identity; legacy IDs must
            # not block unrelated path or metadata membership.
            raise MembershipUnresolved("malformed governed identity leaves membership unresolved")
        return _read_scopes(subject, policy, reading)

    matched = set(of_class)
    for scope_id, scope in policy.scopes.items():
        if scope.sensitivity or _path_ref_excludes(scope, subject.path, reading):
            continue
        if any(memory_refs.parse_memory_ref(ref) is not None
               for ref in (*scope.refs, *scope.exclude_refs)):
            raise MembershipUnresolved("malformed frontmatter leaves canonical identity unresolved")
        if _path_ref_matches(scope, subject.path, reading):
            matched.add(scope_id)
            continue
        if _needs_frontmatter(scope):
            raise MembershipUnresolved(
                f"malformed frontmatter leaves scope membership unresolved for {subject.path!r}"
            )
    return frozenset(matched)


def evaluate_path_selectors(
    vault_root: Path, rel_path: str, policy: Policy, *, known_directory: bool = False,
) -> frozenset[str]:
    """The scopes a page at `rel_path` has from its path alone, before any content exists.

    Path and ref selectors, a registry binding, and the residual scope when nothing else
    applies. A page's content may add scopes; a capture page must add none.
    """
    if policy.empty or not policy.scopes:
        return frozenset()
    _require_current_place(rel_path)
    assigned = _registry_assignment(vault_root, rel_path, policy)
    matched = frozenset(
        {key for key, scope in policy.scopes.items()
         if not _path_ref_excludes(scope, rel_path) and _path_ref_matches(scope, rel_path)}
        | (assigned or frozenset())
    )
    return _complete(
        policy, matched, classified=_classified_by_registry(vault_root, rel_path, assigned, policy),
        directory=lambda: known_directory or _is_directory(vault_root, rel_path),
    ) | _other_place_scopes(policy, rel_path, lambda scope: _path_ref_excludes(scope, rel_path))


def prospective_scopes(
    vault_root: Path, rel_path: str, frontmatter: Mapping[str, Any], *,
    classes: tuple[str, ...] | None, policy: Policy | None = None,
) -> frozenset[str]:
    """The scope ids a page would belong to at `rel_path` with `frontmatter`, before it exists.

    `classes` are the page's effective sensitivity classes: a class follows the item, not the path,
    so the caller names them (None when it cannot prove them). `policy` is the compiled policy when
    the caller already holds it, so a caller that asks about many pages loads it once. Raises
    `MembershipUnresolved` when the policy cannot decide the page's membership.
    """
    compiled = load_policy(vault_root) if policy is None else policy
    if compiled.empty or not compiled.scopes:
        return frozenset()
    page = ParsedPage(
        path=Path(vault_root) / rel_path,
        rel_path=rel_path,
        frontmatter=dict(frontmatter),
        body="",
        title="",
        mtime=0,
        vault_root=Path(vault_root),
    )
    return _page_membership(page, compiled, _registry_assignment(vault_root, rel_path, compiled), classes)


def _semantic_scope_matches(scope: Scope, companion: companions.BoundCompanion) -> bool:
    projects = {project_membership.project_name(value).casefold() for value in companion.projects}
    tags = {value.casefold() for value in companion.tags}
    types = {value.casefold() for value in companion.types}
    classes = {value.casefold() for value in companion.classes}
    positive = (
        any(value.casefold() in projects for value in scope.projects)
        or any(value.casefold() in tags for value in scope.tags)
        or any(value.casefold() in types for value in scope.types)
        or any(value.casefold() in classes for value in scope.classes)
    )
    excluded = (
        any(value.casefold() in projects for value in scope.exclude_projects)
        or any(value.casefold() in tags for value in scope.exclude_tags)
        or any(value.casefold() in types for value in scope.exclude_types)
        or any(value.casefold() in classes for value in scope.exclude_classes)
    )
    return positive and not excluded


def _binary_selectors(
    path: str, policy: Policy, assigned: frozenset[str] | None, reading: layout.Reading | None = None,
) -> tuple[set[str], list[tuple[str, Scope]]]:
    matched = set(assigned or ())
    undecided = []
    for scope_id, scope in policy.scopes.items():
        if _path_ref_excludes(scope, path, reading):
            continue
        if _path_ref_matches(scope, path, reading):
            matched.add(scope_id)
        elif _needs_frontmatter(scope):
            undecided.append((scope_id, scope))
    return matched, undecided


def _match_companion(undecided: list[tuple[str, Scope]], companion: companions.BoundCompanion) -> set[str]:
    return {scope_id for scope_id, scope in undecided if _semantic_scope_matches(scope, companion)}


def evaluate_binary_subject(
    path: str, policy: Policy, *, assigned: frozenset[str] | None, reading: layout.Reading,
    inherited: frozenset[str], classified_registry: bool, companion: Callable[[], companions.BoundCompanion],
) -> frozenset[str]:
    """Evaluate a planned binary from explicit registry membership and byte-bound provenance."""
    if policy.empty or not policy.scopes:
        return frozenset()
    matched, undecided = _binary_selectors(path, policy, assigned, reading)
    if undecided:
        try:
            matched |= _match_companion(undecided, companion())
        except companions.CompanionClassificationError as error:
            if assigned is None or error.reason != "descriptor_missing":
                raise MembershipUnresolved(error.reason) from error
    return _complete(
        policy, frozenset(matched) | inherited, classified=assigned is not None or classified_registry,
    ) | _other_place_scopes(policy, path, lambda scope: _path_ref_excludes(scope, path, reading), reading)


def evaluate_path_only(
    vault_root: Path, rel_path: str, policy: Policy, *,
    proposed_companion: companions.BoundCompanion | None = None,
    artifact_copy: reserved_paths.GenericFileCopy | None = None,
    resolve_bytes: bool = True,
    include_possible_scopes: bool = False,
    unproven: frozenset[str] | None = None,
    undecided_page_names_all: bool = False,
) -> MembershipOutcome:
    """`_path_only_outcome`, plus the class scopes of the item's stored lineage under a class policy.

    The class scopes are read from the store, not from the item's bytes, so `resolve_bytes=False` reads them too.
    Unproven classes make the outcome unresolved and retain every class scope: a caller that narrows by the
    retained scopes then withholds the item, as it would withhold one that holds each class. With `unproven`, such
    classes add those class scopes instead, and an outcome that is unresolved for another reason keeps that reason.

    An original whose describing page cannot be decided is unresolved. With `undecided_page_names_all`, for a caller
    that no limit binds, each scope that could name the page counts instead, so a damaged page does not keep a file
    from its owner.
    """
    outcome = _with_other_places(_path_only_outcome(
        vault_root, rel_path, policy, proposed_companion=proposed_companion, artifact_copy=artifact_copy,
        resolve_bytes=resolve_bytes, include_possible_scopes=include_possible_scopes, unproven=unproven,
        undecided_page_names_all=undecided_page_names_all,
    ), rel_path, policy, resolve_bytes=resolve_bytes, include_possible_scopes=include_possible_scopes)
    # A writer's proposed file is new material: a label must not stop it from being kept (`connector_boundary`).
    if not policy.class_scope_ids or proposed_companion is not None:
        return outcome
    # The scopes the item could hold, when the caller asked for them: None stays None, which callers withhold.
    possible = outcome.scope_ids if outcome.state == "classified" else outcome.possible_scope_ids
    lineage = _file_class_scopes(Path(vault_root), rel_path, policy, unproven)
    if lineage is None:
        return MembershipOutcome(
            "unresolved", outcome.scope_ids | policy.class_scope_ids, _LINEAGE_UNPROVEN,
            possible_scope_ids=(
                possible | policy.class_scope_ids if include_possible_scopes and possible is not None else None
            ),
        )
    return replace(
        outcome, scope_ids=outcome.scope_ids | lineage, subjects=tuple(scopes | lineage for scopes in outcome.subjects),
        possible_scope_ids=None if outcome.possible_scope_ids is None else outcome.possible_scope_ids | lineage,
    )


def _file_class_scopes(
    root: Path, rel_path: str, policy: Policy, unproven: frozenset[str] | None,
) -> frozenset[str] | None:
    """The class scopes of a file, or `unproven` when the store cannot prove its classes."""
    from ..vault_store import sensitivity_lineage

    try:
        return class_scopes(policy, sensitivity_lineage.file_classes(root, rel_path))
    except MembershipUnresolved:
        return unproven


def _with_other_places(
    outcome: MembershipOutcome, rel_path: str, policy: Policy, *, resolve_bytes: bool, include_possible_scopes: bool,
) -> MembershipOutcome:
    """`outcome` with the scopes that hold the item at another place (`_other_place_scopes`).

    Without the item's bytes, a scope whose exclude reads metadata is only possible, as `_path_only_outcome` decides it.
    """
    if outcome.reason == _PLACE_UNPROVEN:
        return outcome
    found = _other_place_scopes(policy, rel_path, lambda scope: _path_ref_excludes(scope, rel_path)) - outcome.scope_ids
    undecided = frozenset() if resolve_bytes else frozenset(
        key for key in found if _exclude_needs_metadata(policy.scopes[key]))
    if undecided and outcome.state == "classified":
        outcome = MembershipOutcome(
            "unresolved", outcome.scope_ids, "metadata_required",
            possible_scope_ids=outcome.scope_ids if include_possible_scopes else None,
        )
    return replace(
        outcome, scope_ids=outcome.scope_ids | (found - undecided),
        subjects=tuple(scopes | (found - undecided) for scopes in outcome.subjects),
        possible_scope_ids=None if outcome.possible_scope_ids is None else outcome.possible_scope_ids | found,
    ) if found else outcome


def _exclude_needs_metadata(scope: Scope) -> bool:
    """Whether an exclude of `scope` reads the metadata or the identity of an item, so its path alone does not decide it."""
    return bool(
        scope.exclude_projects or scope.exclude_tags or scope.exclude_types or scope.exclude_classes
        or any(memory_refs.parse_memory_ref(ref) is not None for ref in scope.exclude_refs)
    )


def _path_only_outcome(
    vault_root: Path, rel_path: str, policy: Policy, *,
    proposed_companion: companions.BoundCompanion | None = None,
    artifact_copy: reserved_paths.GenericFileCopy | None = None,
    resolve_bytes: bool = True,
    include_possible_scopes: bool = False,
    unproven: frozenset[str] | None = None,
    undecided_page_names_all: bool = False,
) -> MembershipOutcome:
    """Classify a non-Markdown item's path/ref membership without reading it.

    `find_corpus.parse_page` cannot decode a binary, and the caller used to
    read that failure as `None` — a value overloaded to mean both "unreadable"
    and "not permitted". That single conflation broke in BOTH directions at
    once: the walk filter treated every binary as permitted (so withheld media
    stayed visible in counts and samples, and kept a folder from collapsing),
    while `release_allows_download`/`release_allows_frames` treated the same
    value as deny (so creating `_Governance/` broke media for everyone,
    including the owner).

    A path/ref exclusion proves exclusion and a path/ref positive proves
    membership. A still-undecided semantic selector is evaluated only from the
    closed, byte-bound companion registry. Missing, stale, ambiguous, or unsafe
    companion state remains unresolved instead of becoming an empty scope set.

    `resolve_bytes=False` proves only metadata-free selectors. Unknown identity
    or semantic selectors, including exclusions, retain explicit uncertainty.
    `include_possible_scopes` also checks whether the residual scope can apply
    when those selectors cannot be decided.
    """
    if policy.empty or not policy.scopes:
        return MembershipOutcome("classified", frozenset())
    if layout.at_former_place(rel_path):
        return MembershipOutcome(
            "unresolved", frozenset(), _PLACE_UNPROVEN,
            possible_scope_ids=frozenset(policy.scopes) if include_possible_scopes else None,
        )

    dependency = None
    inherited = frozenset()
    missing_metadata = not resolve_bytes and document_containers.in_payload_tree(rel_path)
    possible: set[str] | None = None
    if not resolve_bytes and include_possible_scopes:
        # An unverified parent may supply any scope. The path below still proves its own matches.
        possible = set(policy.scopes) if missing_metadata else set()
    if resolve_bytes:
        try:
            dependency = document_containers.parent_for_path(vault_root, rel_path, artifact_copy=artifact_copy)
            inherited = frozenset() if dependency is None else _current_parent_scopes(
                vault_root, dependency[1], policy, unproven
            ) | evaluate_path_only(vault_root, dependency[0], policy, unproven=unproven).require_classified()
        except (ValueError, OSError, reserved_paths.ReservedPathLeafError, MembershipUnresolved) as error:
            # A parent with unproven classes keeps that reason, so that a caller can evaluate both with `unproven`.
            unproven_parent = isinstance(error, ClassesUnproven) and not isinstance(error, PlaceUnproven)
            return MembershipOutcome(
                "unresolved", frozenset(), _LINEAGE_UNPROVEN if unproven_parent else "companion_unsafe")

    from ..vocabulary import instances

    try:
        assigned = instances.bound_scopes(vault_root, rel_path, policy)
    except ValueError as error:
        raise MembershipUnresolved("registry binding is unavailable") from error

    def classified(scope_ids: set[str]) -> MembershipOutcome:
        return MembershipOutcome("classified", _complete(
            policy, frozenset(scope_ids) | inherited,
            classified=_classified_by_registry(vault_root, rel_path, assigned, policy),
            directory=lambda: _is_directory(vault_root, rel_path),
        ))

    def described(outcome: MembershipOutcome, companion: companions.BoundCompanion | None) -> MembershipOutcome:
        if not resolve_bytes or proposed_companion is not None:
            return outcome
        try:
            named = _describing_scopes(vault_root, rel_path, policy, companion, unproven)
        except MembershipUnresolved as error:
            if undecided_page_names_all and unproven is None and not isinstance(error, (ClassesUnproven, PlaceUnproven)):
                return replace(outcome, scope_ids=outcome.scope_ids | frozenset(policy.scopes))
            unproven_page = isinstance(error, ClassesUnproven) and not isinstance(error, PlaceUnproven)
            return MembershipOutcome(
                "unresolved", outcome.scope_ids, _LINEAGE_UNPROVEN if unproven_page else "companion_unsafe")
        if not named:
            return outcome
        return replace(outcome, scope_ids=outcome.scope_ids.union(*named), subjects=(outcome.scope_ids, *named))

    if resolve_bytes:
        matched, undecided = _binary_selectors(rel_path, policy, assigned)
    else:
        matched = set(assigned or ())
        undecided = []
        for scope_id, scope in policy.scopes.items():
            if _path_ref_excludes(scope, rel_path):
                continue
            if scope_id in matched:
                continue
            positive = _path_ref_matches(scope, rel_path)
            identity_positive = any(
                memory_refs.parse_memory_ref(ref) is not None for ref in scope.refs
            )
            if not (positive or _needs_frontmatter(scope) or identity_positive):
                continue
            if not positive or _exclude_needs_metadata(scope):
                missing_metadata = True
                if possible is not None:
                    possible.add(scope_id)
                continue
            matched.add(scope_id)
    if missing_metadata:
        # If no scope is definite, the residual scope can apply when all remaining selectors miss.
        possible_ids = classified(matched).scope_ids | possible if possible is not None else None
        return MembershipOutcome(
            "unresolved", frozenset(matched), "metadata_required", possible_scope_ids=possible_ids,
        )
    if undecided:
        if assigned is not None and proposed_companion is None:
            try:
                identity = reserved_paths.inspect_generic_path(vault_root, rel_path)
            except reserved_paths.ReservedPathLeafError as error:
                if error.code == "MISSING":
                    from ..originals import original_state

                    if not original_state(vault_root, rel_path).present:
                        return classified(matched)
                else:
                    return MembershipOutcome("unresolved", frozenset(matched), "artifact_unsafe")
                identity = None
            if identity is not None and identity.kind == "directory":
                return MembershipOutcome("classified", frozenset(matched))  # a directory never takes the residual scope
        try:
            companion = proposed_companion if proposed_companion is not None else companions.classify(vault_root, rel_path, artifact_copy=artifact_copy)
            _require_open_companion(companion, rel_path)
        except companions.CompanionClassificationError as error:
            # A portable assignment supplies registry metadata only when no
            # companion exists; malformed or conflicting companion data still refuses.
            if assigned is not None and error.reason == "descriptor_missing":
                return described(classified(matched), None)
            return MembershipOutcome("unresolved", frozenset(matched), error.reason)
        memo_key = (_selector_key(policy), rel_path, companion.identities, companion.stored_originals, assigned)
        cached = _PATH_MEMO.get(memo_key) if proposed_companion is None and dependency is None else None
        if cached is not None:
            _PATH_MEMO.move_to_end(memo_key)
            return described(cached, companion)
        matched |= _match_companion(undecided, companion)
        result = classified(matched)
        if proposed_companion is None and dependency is None:
            _PATH_MEMO[memo_key] = result
            _PATH_MEMO.move_to_end(memo_key)
            while len(_PATH_MEMO) > _MEMO_MAX:
                _PATH_MEMO.popitem(last=False)
        return described(result, companion)
    return described(classified(matched), None)


def _read_spelled(root: Path, path: str) -> reserved_paths.GenericFileSnapshot:
    """The bytes at `path`. A name that the disk holds in another Unicode form than the one doors open is read as written."""
    try:
        return reserved_paths.read_generic_bytes(root, path, retries=reserved_paths.FLOOR_READ_RETRIES)
    except reserved_paths.ReservedPathLeafError as error:
        if error.code != "MISSING" or path.isascii():
            raise
    return reserved_paths.read_generic_bytes(root, path, physical=True, retries=reserved_paths.FLOOR_READ_RETRIES)


def _read_parent_path(root: Path, path: str) -> ParsedPage:
    staged = document_containers.staged_page(root, path)
    if staged is not None:
        return staged
    try:
        snapshot = _read_spelled(root, path)
        page = find_corpus.parse_page(root / path, snapshot.mtime, root, content=snapshot.data)
    except (OSError, ValueError, reserved_paths.ReservedPathLeafError) as error:
        raise MembershipUnresolved("container parent page is unavailable") from error
    if page is None:
        raise MembershipUnresolved("container parent page is unreadable")
    return page


#: Whether `_access.yaml` withholds a parent from the caller that the scopes are read for. Unset, no parent is:
#: a derived scope set is the same for every caller and does not move with the file.
_PARENT_WITHHELD: ContextVar[Callable[[str], bool] | None] = ContextVar("parent_withheld", default=None)


@contextmanager
def parents_withheld_by(withheld: Callable[[str], bool]) -> Iterator[None]:
    """Read scopes for one caller, from whom `withheld` keeps a parent: such a parent counts as a missing one."""
    token = _PARENT_WITHHELD.set(withheld)
    try:
        yield
    finally:
        _PARENT_WITHHELD.reset(token)


def excluded_parents_absent(root: Path) -> AbstractContextManager[None]:
    """Read scopes for a decision that outlives the request or holds for another reader than the caller.

    A parent that `_access.yaml` excludes counts as a missing one, whoever asks. A decision for the caller
    alone asks `egress.excluded_parents`.
    """
    from .. import access

    indexable = access.request_indexable_filter(root)[1]
    return nullcontext() if indexable is None else parents_withheld_by(lambda parent: not indexable(parent))


def _require_open_parent(parent: str) -> None:
    """Refuse a parent that is withheld from the caller, as a missing one: it lends no scope that would release its child."""
    withheld = _PARENT_WITHHELD.get()
    if withheld is not None and withheld(parent):
        raise MembershipUnresolved("parent page is unavailable")


def _describing_scopes(
    root: Path, rel_path: str, policy: Policy, companion: companions.BoundCompanion | None,
    unproven: frozenset[str] | None,
) -> tuple[frozenset[str], ...]:
    """The scope sets of what a stored original belongs to: the page that describes it and the video of a scene.

    The set of a page is its whole membership, with what it inherits from a video or a container.
    """
    found = tuple(evaluate_snapshot(page, policy, content_hash=page.snapshot_hash, unproven=unproven)
                  for page in describing_pages(root, rel_path, companion))
    if (video := companions.scene_video(rel_path)) is None:
        return found
    # A picture of a scene shows its video. The place of the video, its page and its classes say what restricts it: its
    # bytes, which can be many gigabytes, are not read for that, so the labels on the page count without a proof.
    _require_open_parent(video)
    shown = describing_pages(root, video)
    try:
        labels = [companions.recorded_labels(_page_bytes(root, page)) for page in shown] or [companions.recorded_labels(b"")]
    except companions.CompanionClassificationError as error:
        if any(_needs_frontmatter(scope) for scope in policy.scopes.values()):
            raise MembershipUnresolved(error.reason) from error
        labels = [companions.recorded_labels(b"")]
    own = frozenset().union(*(
        evaluate_path_only(root, video, policy, proposed_companion=label, unproven=unproven).require_classified()
        for label in labels))
    if policy.class_scope_ids:
        classes = _file_class_scopes(root, video, policy, unproven)
        if classes is None:
            raise ClassesUnproven("the classes of the video are not proven")
        own |= classes
    return (*found, *(evaluate_snapshot(page, policy, content_hash=page.snapshot_hash, unproven=unproven)
                      for page in shown), own)


def is_captured_text(rel_path: str) -> bool:
    """Whether a path is a Markdown file among captured material, where it can be an original with a page of its own."""
    return rel_path.lower().endswith(".md") and vault.in_append_only_tree(rel_path) is not None


def page_places(rel_path: str) -> tuple[str, ...]:
    """Every path at which a page that describes an original may be.

    A page keeps its name when it moves with its file, so each name that a capture ever gave a page counts in every folder.
    """
    from .. import preserve

    named = (preserve.sidecar_page(Path(rel_path), protected=form).as_posix() for form in (False, True))
    return tuple(dict.fromkeys((*originals.companion_paths(rel_path), *named)))


def has_page_beside(root: Path, rel_path: str) -> bool:
    """Whether a captured Markdown file may be decided with a page beside it, so not by its own bytes alone.

    It says which answers may be kept, and it decides none: `describing_pages` finds the page.
    """
    from ..vault_store import read

    if not is_captured_text(rel_path):
        return False
    names = dict.fromkeys((rel_path, reserved_paths.open_spelling(rel_path), unicode_forms.normalize("NFD", rel_path)))
    return any(
        read.page_exists(root, place) if find_corpus.stores_page(root, place) else _may_be_there(Path(root) / place)
        for name in names for place in page_places(name))


def describing_pages(
    root: Path, rel_path: str, companion: companions.BoundCompanion | None = None, *, proven: bool = False,
) -> tuple[ParsedPage, ...]:
    """The pages that describe an original. A page that is proven to only share its name describes nothing.

    Every place where a page of the original may be counts, so a page that names no original is found too. Raises
    `MembershipUnresolved` when one of them cannot be read. `proven` says that the caller has already read the original.
    """
    # Outside the folders of captured material a Markdown file is a note, and so is a page beside it that names no file.
    note = rel_path.lower().endswith(".md") and not is_captured_text(rel_path)
    bound = [] if companion is None else [proof.path for proof in companion.identities if proof.role == "companion"]
    found = []
    for path in dict.fromkeys((*bound, *_describing_paths(root, rel_path, proven=proven or companion is not None))):
        if path == rel_path:
            continue
        page = _read_parent_path(root, path)
        if path not in bound and _is_ordinary_note(root, page, any_type=note):
            continue
        _require_open_parent(path)
        found.append(page)
    return tuple(found)


def _is_ordinary_note(root: Path, page: ParsedPage, *, any_type: bool) -> bool:
    """Whether a page beside a file is proven to be a note of its own.

    It declares a shipped type that no capture has, and no field of a stored original. A page that is damaged, has no
    type or has one that the shipped pack does not know is no proof: older captures wrote no such field. With
    `any_type`, for a place that no capture writes to, the type says nothing.
    """
    if not page.frontmatter_valid or originals.describes_original(page.frontmatter):
        return False
    declared = page.frontmatter.get("type")
    if not any_type and not any(kind.key == declared for kind in note_types.shipped() if not note_types.raw(kind)):
        return False
    try:
        vault.parse_frontmatter(_page_bytes(root, page).decode("utf-8"), custody=True)
    except vault.FRONTMATTER_PARSE_ERRORS:
        return False
    return True


def _page_bytes(root: Path, page: ParsedPage) -> bytes:
    """The exact bytes that `page` was parsed from."""
    try:
        data = _read_spelled(root, page.rel_path).data
    except (OSError, ValueError, reserved_paths.ReservedPathLeafError) as error:
        raise MembershipUnresolved("the page of the original is unavailable") from error
    if hashlib.sha256(data).hexdigest() != page.snapshot_hash:
        raise MembershipUnresolved("the page of the original changed during its read")
    return data


def _describing_paths(root: Path, rel_path: str, *, proven: bool) -> tuple[str, ...]:
    """Where a page that may describe an original is now. `proven` says that the caller has already read the original.

    A folder has none, and neither has a file in a reserved place, such as a rule: no page there can be read.
    """
    disposition = reserved_paths.classify_logical(rel_path).disposition
    if disposition is reserved_paths.PathDisposition.RESERVED:
        return ()
    if disposition is reserved_paths.PathDisposition.INVALID:
        raise MembershipUnresolved("the original has no place in the vault")
    try:
        if not proven:
            _require_usable_file(root, rel_path)
        places = (_page_at(root, path) for path in page_places(rel_path))
        found = tuple(dict.fromkeys(path for path in places if path is not None))
    except reserved_paths.ReservedPathLeafError as error:
        if _is_folder(root, rel_path):
            return ()
        raise MembershipUnresolved("the page of the original is unavailable") from error
    except ValueError as error:
        raise MembershipUnresolved("the original has no place in the vault") from error
    # The store serves a file that has no page, so the disk is asked about a folder only when there is one.
    return () if found and _is_folder(root, rel_path) else found


def _is_folder(root: Path, rel_path: str) -> bool:
    """Whether `rel_path` is a folder. A page that the store serves is none, whatever the disk has at its place."""
    from ..vault_store import read

    return not (read.serves(root, rel_path) and read.page_exists(root, rel_path)) and _is_directory(root, rel_path)


def _require_usable_file(root: Path, rel_path: str) -> None:
    """Refuse an original that is on the disk and is no ordinary file, such as a link. A missing one is none of those."""
    from ..vault_store import read

    if read.serves(root, rel_path):
        return
    try:
        reserved_paths.inspect_generic_file(root, rel_path)
    except reserved_paths.ReservedPathLeafError as error:
        if error.code != "MISSING":
            raise


def _page_at(root: Path, path: str) -> str | None:
    """The path of the page at `path`, or None: as a door opens it, else as the disk spells it."""
    from ..vault_store import read

    served = read.serves(root, path)
    if _page_is_there(root, path):
        return path if served else reserved_paths.open_spelling(path)
    if served:
        return None
    try:
        return reserved_paths.resolve_physical_relative(root, path)
    except reserved_paths.ReservedPathLeafError as error:
        if error.code == "MISSING" or not _may_be_there((Path(root) / path).parent):
            return None
        raise


def _page_is_there(root: Path, path: str) -> bool:
    """Whether a page is at `path`. The store answers for a page of its own, which it holds before the disk does."""
    from ..vault_store import read

    if read.serves(root, path):
        return read.page_exists(root, path)
    try:
        reserved_paths.inspect_generic_path(root, path)
    except reserved_paths.ReservedPathLeafError as error:
        if error.code == "MISSING" or not _may_be_there(Path(root) / path):
            return False
        raise
    return True


def _may_be_there(path: Path) -> bool:
    """Whether the disk has something at `path` or cannot say. A name that is too long for the disk names nothing."""
    try:
        path.lstat()
    except OSError as error:
        return error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG)
    return True


def _require_open_companion(companion: companions.BoundCompanion, rel_path: str) -> None:
    """Refuse a file whose own page or video is withheld from the caller, as when it is missing.

    A picture of a scene also needs the page of its video, as the page of that scene does.
    """
    withheld = _PARENT_WITHHELD.get()
    if withheld is None:
        return
    for proof in (*companion.identities, *companion.stored_originals):
        if proof.role == "parent" and (withheld(proof.path) or withheld(f"{proof.path}.md")):
            raise companions.CompanionClassificationError("artifact_unsafe")
        if proof.path != rel_path and withheld(proof.path):
            raise companions.CompanionClassificationError("descriptor_missing")


def _current_parent_scopes(
    root: Path, path: str, policy: Policy, unproven: frozenset[str] | None = None,
) -> frozenset[str]:
    _require_open_parent(path)
    page = _read_parent_path(root, path)
    return _page_membership(page, policy, _registry_assignment(root, path, policy), unproven=unproven)


def _container_membership(
    page: ParsedPage, policy: Policy, unproven: frozenset[str] | None = None,
) -> frozenset[str] | None:
    if page.vault_root is None:
        if "container_member" in page.frontmatter:
            raise MembershipUnresolved("container member has no vault root")
        return None
    try:
        dependency = document_containers.parent_for_page(page.vault_root, page.rel_path, page.frontmatter)
    except (ValueError, OSError, reserved_paths.ReservedPathLeafError) as error:
        raise MembershipUnresolved("container parent provenance is unavailable") from error
    if dependency is None:
        return None
    return _current_parent_scopes(page.vault_root, dependency[1], policy, unproven) | evaluate_path_only(
        page.vault_root, dependency[0], policy, unproven=unproven,
    ).require_classified()


#: The two page-to-page inheritance edges that membership reads, named for a caller that reports them.
PART_EDGE = "part"
FRAME_EDGE = "frame"


@dataclass(frozen=True, slots=True)
class InheritanceEdge:
    """The page that a page takes scopes from: its `kind` (`PART_EDGE` or `FRAME_EDGE`) and its vault path."""

    kind: str
    parent: str


def inheritance_edge(
    rel_path: str, *, part_of: bool, parent_media: str | None
) -> InheritanceEdge | None:
    """The edge by which the page at `rel_path` inherits scopes, from three facts about the page; pure.

    `part_of` says the frontmatter carries a `part_of` key, whatever its value, and `parent_media`
    is the frontmatter's `parent_media` as `ParsedPage.parent_media` reads it. A part is hidden
    text of its Source and never an item of its own, so its scope membership, and with it the
    audience that may read it, is exactly the Source's. A frame is an item of its own with its own
    id and tags, and holds text taken from its video, so it belongs to its own scopes and to the
    video's. Because a decision takes the most restrictive of an item's scopes, the added scopes
    can only narrow who reads the frame, and a page that claims a parent it does not have gains
    nothing: a frame needs `parent_media` and to sit in that video's own frames folder. A part
    wins over a frame, as `evaluate` reads them. Container members have no edge here: their
    parent comes from a stored binding, which a pure function cannot read.
    """
    from .. import extraction_parts, scene_frames

    # `Path`, as the readers before this function used: on Windows its comparison folds case, as NTFS does.
    page = Path(rel_path)
    if part_of and (source := extraction_parts.source_page_for(page)) is not None:
        return InheritanceEdge(PART_EDGE, source.as_posix())
    # A value without a file name, such as "/", names no video and so no frames folder.
    if (parent_media is not None and (video := Path(parent_media)).name
            and page.parent == scene_frames.frames_dir_for(video)):
        return InheritanceEdge(FRAME_EDGE, parent_media + ".md")
    return None


def may_inherit(rel_path: str) -> bool:
    """Whether `inheritance_edge` can give the page at `rel_path` a parent, whatever the page says; pure."""
    from .. import extraction_parts, scene_frames

    # A walk asks this of every page. A folder name that ends in a suffix has it in the path, so most pages end here.
    if extraction_parts.FOLDER_SUFFIX not in rel_path and scene_frames.FRAMES_DIR_SUFFIX not in rel_path.casefold():
        return False
    page = Path(rel_path)
    return (page.parent.name.casefold().endswith(scene_frames.FRAMES_DIR_SUFFIX)
            or extraction_parts.source_page_for(page) is not None)


def inheriting_folders(parent: str) -> tuple[str, ...]:
    """The store folders whose pages `inheritance_edge` can give the page at `parent` as their parent; pure.

    A frame sits directly in its video's frames folder, which this builds with the same
    `frames_dir_for` that `inheritance_edge` compares against. A page there inherits only when its
    own facts say so, which `inheritance_edge` decides. No parts folder is named: an unmarked
    Source's parts folder is dot-named, which the store does not own, and a RAW-marked Source's
    parts are RAW-marked, which hold no scope-set row.
    """
    from .. import scene_frames

    # A page named ".md" alone names no video, as `inheritance_edge` reads it.
    if not parent.endswith(".md") or not (video := Path(parent.removesuffix(".md"))).name:
        return ()
    return (scene_frames.frames_dir_for(video).as_posix(),)


def _edge_of(page: ParsedPage) -> InheritanceEdge | None:
    return inheritance_edge(
        page.rel_path, part_of="part_of" in page.frontmatter, parent_media=page.parent_media
    )


#: A container member's inherited scopes come from its parent's companion page and binary.
CONTAINER_INHERITANCE = "container"


class ParentSubjects:
    """Retain just the selector inputs of parents whose file versions remain current."""

    def __init__(self) -> None:
        self._subjects: OrderedDict[
            Path, tuple[tuple[int, int, int, int, int], MarkdownSubject]
        ] = OrderedDict()
        self._lock = Lock()

    def clear(self) -> None:
        with self._lock:
            self._subjects.clear()

    def scopes(
        self, root: Path, parent: str, policy: Policy, *, held_only: bool = False,
        unproven: frozenset[str] | None = None,
    ) -> frozenset[str]:
        from ..vault import generation_can_bind_bytes

        _require_open_parent(parent)
        path = root / parent
        stored = find_corpus.stored_relative(path, root) is not None
        if held_only and (os.name == "nt" or stored):
            raise MembershipUnresolved("parent needs full verification")
        observed_at = time.time_ns()
        try:
            info = None if stored else path.lstat()
            before = None if info is None else held_fs.stat_witness(info)
            with self._lock:
                cached = self._subjects.get(path)
                if cached is not None and cached[0] == before:
                    self._subjects.move_to_end(path)
            if before is not None and cached is not None and cached[0] == before:
                current = reserved_paths.inspect_generic_file(root, parent, physical=True)
                if (current.device, current.inode) != before[:2] or current.link_count != 1:
                    raise MembershipUnresolved("parent file identity changed")
                scopes = evaluate_subject(root, cached[1], policy)
                if held_fs.stat_witness(path.lstat()) != before:
                    raise MembershipUnresolved("parent changed during verification")
                return scopes

            snapshot = find_corpus.read_page_snapshot(path, root)
            if snapshot is None:
                raise MembershipUnresolved("parent page is unreadable")
            if snapshot.identity is not None and snapshot.generation is not None:
                observed = (snapshot.identity.device, snapshot.identity.inode, *snapshot.generation)
                if observed != before:
                    raise MembershipUnresolved("parent changed during the read")
            elif held_only or not stored:
                raise MembershipUnresolved("parent version is unavailable")

            page = find_corpus.parse_page(path, snapshot.mtime, root, content=snapshot.data)
            if page is None:
                raise MembershipUnresolved("parent page is unreadable")
            if (
                _edge_of(page) is not None
                or "container_member" in page.frontmatter
                or document_containers.in_payload_tree(page.rel_path)
            ):
                if held_only:
                    raise MembershipUnresolved("parent has its own inherited scopes")
                assert page.snapshot_hash is not None
                scopes = evaluate_snapshot(page, policy, content_hash=page.snapshot_hash, unproven=unproven)
            else:
                # No class input: a part or frame claims this parent, so the parent's classes reach the
                # child through the child's own lineage (`sensitivity_lineage`).
                subject = replace(markdown_subject(page), sensitivity=())
                scopes = evaluate_subject(root, subject, policy)
                if (
                    before is not None and info is not None
                    and generation_can_bind_bytes(info, observed_at)
                ):
                    with self._lock:
                        self._subjects[path] = before, subject
                        self._subjects.move_to_end(path)
                        if len(self._subjects) > _PARENT_SUBJECT_LIMIT:
                            self._subjects.popitem(last=False)
            if before is not None and held_fs.stat_witness(path.lstat()) != before:
                raise MembershipUnresolved("parent changed during verification")
            return scopes
        except (OSError, ValueError, reserved_paths.ReservedPathLeafError) as error:
            raise MembershipUnresolved("parent page is unavailable") from error


_PARENT_SUBJECT_LIMIT = 256
_PARENT_SUBJECTS = ParentSubjects()


def _inherited_page_scopes(
    page: ParsedPage, edge: InheritanceEdge, policy: Policy, unproven: frozenset[str] | None = None,
) -> frozenset[str]:
    if page.vault_root is None:
        raise MembershipUnresolved(f"the parent page of {page.rel_path!r} has no vault root")
    return _PARENT_SUBJECTS.scopes(page.vault_root, edge.parent, policy, unproven=unproven)


def held_scope_basis(
    page: ParsedPage, policy: Policy, *, content_hash: str, parents: ParentSubjects,
) -> tuple[frozenset[str], dict[str, Any] | None] | None:
    """A page's own scopes and where it inherits the rest, checked against `evaluate_snapshot`.

    The split must give the same scopes as the full rule today, so a later change to one rule that
    misses the other sends the row to full verification instead of a held release.
    """
    if policy.class_scope_ids or layout.at_former_place(page.rel_path):
        # A held basis keeps own scopes with the page's bytes, and a class scope moves without them.
        # A page at a former place has no own scopes to keep.
        return None
    basis = _split_scope_basis(page, policy, content_hash=content_hash)
    if basis is None or basis[1] is None or page.vault_root is None:
        return basis
    own, inherits = basis
    try:
        inherited, _ = live_inherited_scopes(
            page.vault_root, page.rel_path, inherits, policy, parents=parents,
        )
    except MembershipUnresolved:
        return None
    if own | inherited != evaluate_snapshot(page, policy, content_hash=content_hash):
        return None
    return basis


def _split_scope_basis(
    page: ParsedPage, policy: Policy, *, content_hash: str,
) -> tuple[frozenset[str], dict[str, Any] | None] | None:
    """A page's own scopes and, separately, where it inherits the rest, as `evaluate_snapshot` combines them.

    A holder keeps the page's own scopes with its bytes' evidence and rereads only the inherited part,
    through `live_inherited_scopes`, because a parent can be retagged while the page stays unchanged.
    A container member also holds the stat witness of its own payload binary. None means the page
    cannot be held this way.
    """
    if policy.empty or not policy.scopes:
        return frozenset(), None
    edge = _edge_of(page)
    if edge is not None and edge.kind == PART_EDGE:
        # A part's own scopes are its class scopes: it claims its parent, so they hold the parent's classes.
        own = class_scopes(policy, effective_classes(page.vault_root, page.rel_path, policy, content_hash))
        return own, {"kind": PART_EDGE, "parent": edge.parent}
    own = _page_membership(page, policy, _registry_assignment(page.vault_root, page.rel_path, policy))
    if edge is not None and edge.kind == FRAME_EDGE:
        return own, {"kind": FRAME_EDGE, "parent": edge.parent}
    claim = page.frontmatter.get("container_member")
    if claim is not None and page.vault_root is not None:
        try:
            payload = page.vault_root / claim["artifact_path"]
            before = held_fs.stat_witness(os.stat(payload, follow_symlinks=False))
        except (OSError, TypeError, KeyError):
            return None  # A payload held elsewhere has no local witness: the full path proves it.
        if document_containers.parent_for_page(page.vault_root, page.rel_path, page.frontmatter) is not None:
            # The proof above read these payload bytes only if the version did not move around it.
            if held_fs.stat_witness(os.stat(payload, follow_symlinks=False)) != before:
                return None
            return own, {"kind": CONTAINER_INHERITANCE, "claim": claim, "artifact_witness": list(before)}
    return evaluate_snapshot(page, policy, content_hash=content_hash), None


def require_current_held_payload(root: Path, inherited: Mapping[str, Any]) -> None:
    """Prove that the artifact a held container record covered still has its file version."""
    try:
        payload = root / inherited["claim"]["artifact_path"]
        current = held_fs.stat_witness(payload.lstat())
        stored = tuple(inherited["artifact_witness"])
    except (OSError, KeyError, TypeError) as error:
        raise MembershipUnresolved("container payload is unavailable") from error
    if current != stored:
        raise MembershipUnresolved("container payload changed")


def live_inherited_scopes(
    root: Path, path: str, inherited: Mapping[str, Any], policy: Policy, *, parents: ParentSubjects,
) -> tuple[frozenset[str], originals.BinaryBinding | None]:
    """The scopes `path` inherits now, read from its parent alone, and a container member's parent binding.

    Raises `MembershipUnresolved` when the parent cannot be read or no longer validates.
    """
    kind = inherited.get("kind")
    if kind in {PART_EDGE, FRAME_EDGE}:
        return parents.scopes(root, inherited["parent"], policy, held_only=True), None
    if kind == CONTAINER_INHERITANCE:
        try:
            require_current_held_payload(root, inherited)
            binding = document_containers._parent_binding_for_page(
                root, path, {"container_member": inherited["claim"]}, artifact_proven=True,
            )
        except (ValueError, OSError, KeyError, TypeError, reserved_paths.ReservedPathLeafError) as error:
            raise MembershipUnresolved("container parent provenance is unavailable") from error
        if binding is None:
            raise MembershipUnresolved("container parent provenance is unavailable")
        scopes = _current_parent_scopes(root, inherited["claim"]["parent_page"], policy)
        scopes |= evaluate_path_only(root, binding.path, policy).require_classified()
        require_current_held_payload(root, inherited)
        return scopes, binding
    raise MembershipUnresolved("unknown inheritance")


def evaluate(page: ParsedPage, policy: Policy, *, unproven: frozenset[str] | None = None) -> frozenset[str]:
    """Return the set of scope ids `page` belongs to under `policy`, memoized.

    Unproven classes raise `ClassesUnproven`, or count under the class scopes `unproven` when the caller names them.
    """
    if policy.empty or not policy.scopes:
        return frozenset()
    _require_current_place(page.rel_path)
    edge = _edge_of(page)
    inherited = _inherited_page_scopes(page, edge, policy, unproven) if edge is not None else frozenset()
    classes, counted = _placing_classes(page.vault_root, page.rel_path, policy, page.snapshot_hash, unproven)
    inherited |= counted
    if edge is not None and edge.kind == PART_EDGE:
        # A part claims its scope parent, so its own effective classes already hold the parent's.
        return inherited | class_scopes(policy, classes)
    inherited |= _container_membership(page, policy, unproven) or frozenset()
    # `st_size` alongside `st_mtime_ns`, not `st_mtime_ns` alone. Two writes
    # in quick succession can share an identical `st_mtime_ns` — the platform
    # timestamp is not always as fine-grained as the field width suggests
    # (verified on this project's own WSL2/overlay checkout: two consecutive
    # `write_text` calls produced byte-identical nanosecond stamps). With
    # mtime as the sole validity probe, retagging a page into a restricted
    # scope kept serving the STALE membership, so revocation silently never
    # took effect. Size is not a content hash, but it moves for exactly the
    # authoring edit — adding a tag — that mtime alone was missing.
    try:
        stat = find_corpus.page_stat(page.path, page.vault_root)
        mtime_ns, size = stat.st_mtime_ns, stat.st_size
    except OSError as exc:
        # FAIL CLOSED. The old fallback here was `page.mtime` with `size=-1`,
        # which is fail-OPEN twice over: it keys the memo on a stale, parse-time
        # timestamp (so a permissive answer computed before the page moved into
        # a restricted scope is replayed), and if nothing is memoized it goes on
        # to compute a membership for a page it can no longer prove exists in
        # the form it was parsed from. The stat is not an optimization — it is
        # the only evidence tying `page` to the bytes on disk. Without it there
        # is no honest answer, and the honest non-answer must not be
        # `frozenset()`; see `MembershipUnresolved`.
        raise MembershipUnresolved(
            f"cannot stat {page.rel_path!r} to resolve scope membership: {exc}"
        ) from exc
    assigned = _registry_assignment(page.vault_root, page.rel_path, policy)
    key = (_selector_key(policy), page.rel_path, mtime_ns, size, page.frontmatter_valid,
           str(page.vault_root), assigned, classes)
    cached = _MEMO.get(key)
    if cached is not None:
        _MEMO.move_to_end(key)
        return cached | inherited
    # A parent claim may only narrow access; complete the frame's own membership first.
    result = _page_membership(page, policy, assigned, classes)
    _MEMO[key] = result
    _MEMO.move_to_end(key)
    while len(_MEMO) > _MEMO_MAX:
        _MEMO.popitem(last=False)
    return result | inherited


def _snapshot_key(
    vault_root: Path | None, rel_path: str, policy: Policy, content_hash: str, unproven: frozenset[str] | None,
) -> tuple[tuple[_SelectorKey, str, str, str, frozenset[str] | None, tuple[str, ...] | None], frozenset[str]]:
    """The memo key of the page's membership, and the class scopes that it counts under besides (`_placing_classes`)."""
    assigned = _registry_assignment(vault_root, rel_path, policy)
    classes, counted = _placing_classes(vault_root, rel_path, policy, content_hash, unproven)
    return (_selector_key(policy), rel_path, content_hash, str(vault_root), assigned, classes), counted


def cached_snapshot_membership(
    vault_root: Path, rel_path: str, policy: Policy, *, content_hash: str, unproven: frozenset[str] | None = None,
) -> frozenset[str] | None:
    """Reuse byte-bound membership, with current registry assignment, or miss."""
    if policy.empty or not policy.scopes:
        return None
    _require_current_place(rel_path)
    if document_containers.in_payload_tree(rel_path):
        return None  # Parent authority is mutable even when child bytes are unchanged.
    key, counted = _snapshot_key(vault_root, rel_path, policy, content_hash, unproven)
    # Membership is immutable; later eviction cannot invalidate this result.
    cached = _SNAPSHOT_MEMO.get(key)
    return None if cached is None else cached | counted


def evaluate_snapshot(
    page: ParsedPage, policy: Policy, *, content_hash: str, authored: bool = False,
    unproven: frozenset[str] | None = None,
) -> frozenset[str]:
    """Evaluate membership for immutable bytes already held by the caller.

    Direct reads cannot use :func:`evaluate`: its live ``stat`` intentionally
    proves a search candidate still names the on-disk page, but a direct-read
    response must instead bind to the exact representation captured by its
    open file descriptor.  The content hash is that representation identity.
    A part or a scene frame also takes membership from its parent page, read
    live, so neither is memoized under its own bytes. `unproven` is as in :func:`evaluate`.
    """
    if policy.empty or not policy.scopes:
        return frozenset()
    _require_current_place(page.rel_path)
    if (edge := _edge_of(page)) is not None:
        inherited = _inherited_page_scopes(page, edge, policy, unproven)
        classes, counted = ((), frozenset()) if authored else _placing_classes(
            page.vault_root, page.rel_path, policy, content_hash, unproven)
        inherited |= counted
        if edge.kind == PART_EDGE:
            # A part claims its scope parent, so its own effective classes already hold the parent's.
            return inherited | class_scopes(policy, classes)
        return inherited | _page_membership(
            page, policy, _registry_assignment(page.vault_root, page.rel_path, policy), classes,
        )
    inherited = _container_membership(page, policy, unproven)
    if authored:
        # A writer's new bytes have no stored lineage. The existing target has its own release check.
        assigned = _registry_assignment(page.vault_root, page.rel_path, policy)
        return (inherited or frozenset()) | _page_membership(page, policy, assigned, ())
    if inherited is not None:
        return inherited | _page_membership(
            page, policy, _registry_assignment(page.vault_root, page.rel_path, policy), unproven=unproven)
    key, counted = _snapshot_key(page.vault_root, page.rel_path, policy, content_hash, unproven)
    cached = _SNAPSHOT_MEMO.get(key)
    if cached is not None:
        _SNAPSHOT_MEMO.move_to_end(key)
        return cached | counted
    result = _page_membership(page, policy, key[-2], key[-1])
    _SNAPSHOT_MEMO[key] = result
    _SNAPSHOT_MEMO.move_to_end(key)
    while len(_SNAPSHOT_MEMO) > _MEMO_MAX:
        _SNAPSHOT_MEMO.popitem(last=False)
    return result | counted

"""The disclosure diff: who may see which files before the relayout, and who may after it.

Governance decides who sees a file from the file's path, its page metadata and the page it
inherits from. The relayout changes paths, and a path selector that names the old path stops
selecting. This module evaluates today's policy at today's paths and a translated copy of the
policy at the new paths, each with the membership kernel that serves the store itself
(`governance.membership`), and reports what differs. The translated copy runs every `paths`,
`exclude_paths`, `refs` and `exclude_refs` value through `layout.translate_path`. A selector
that names a page which the plan renames cannot be translated, and the owner converts it to an
id ref. The `_access.yaml` tiers go through the same translation.

The diff reads the policy files, `_access.yaml` and the registries, and writes nothing. A policy
or `_access.yaml` that does not load is the state `unknown`, never an empty diff. Page metadata
comes from the plan's first pass (`PageFact.subject`), so no page is read again.
"""

from __future__ import annotations

import bisect
import dataclasses
import hashlib
import json
import os
import posixpath
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .. import (
    access,
    document_containers,
    homes,
    kbdir,
    layout,
    project_keys,
    reserved_paths,
    topic_carriers,
)
from ..cli_ops import OpError
from ..governance import connector_boundary, lifecycle, membership
from ..governance import policy as governance_policy
from ..held_fs import vault_name_key
from ..vault_store import ownership, read
from ..vocabulary import instances
from . import disk_entries, path_authority, payload_proof
from .facts import COMPANION_FIELDS, PARENT_MEDIA, PageFact
from .inventory import open_inventory
from .sampled import SAMPLE_LIMIT, Sampled

if TYPE_CHECKING:
    from .plan import RelayoutPlan

#: The states of a figure. The loader's own results, named for the report; `unknown` is never zero.
STATE_EVALUATED = "evaluated"
STATE_NONE = "none"
STATE_UNKNOWN = "unknown"
ABSENT_TIER = "absent"

#: The two inheritance edges that membership reads, named by the kernel that fixes them.
FRAME = membership.FRAME_EDGE
PART = membership.PART_EDGE

#: Why a file's scopes are not evaluated here: the kernel reads them from a source that the plan does not read.
FROM_CONTAINER = "scopes_from_a_document_container"
FROM_COMPANION = "scopes_from_a_companion"
#: A retired page that the revert restores while the vault has class scopes: the audit holds no class lineage for it.
RESTORED_UNDER_CLASS_SCOPES = "restored_page_under_class_scopes"
#: The keys of a move's audit for `Disclosure.disk_membership` and `policy_files`.
DISK_MEMBERSHIP = "disk_membership"
POLICY_FILES = "policy_files"

#: Why an edge breaks and what that does to the page's scopes. These are the plan's own report values.
FRAME_LEAVES_FRAMES_FOLDER = "frame_leaves_its_frames_folder"
FRAME_POINTER_NOT_REPOINTED = "frame_pointer_not_repointed"
PART_LEAVES_PART_FOLDER = "part_leaves_its_part_folder"
PARENT_PAGE_ABSENT = "parent_page_absent_after_the_move"
PARENT_PAGE_REPLACED = "another_page_sits_at_the_parent_path"
EFFECT_OWN_SCOPES_ONLY = "page_takes_its_own_scopes_only"
EFFECT_UNRESOLVED = "membership_unresolved_so_access_is_refused"
EFFECT_OTHER_PARENT = "page_inherits_from_another_page"

#: How a path value held by a binding fares: it holds the same files after the move, other files, or none today.
MAPS = "maps"
DOES_NOT_MAP = "does_not_map"
HOLDS_NO_FILES = "holds_no_files"

#: The `Scope` fields that hold path text, each with the kernel rule that reads it. The scope schema fixes them.
_SELECTOR_FIELDS: tuple[tuple[str, Callable[[tuple[str, ...], str, layout.Layout], bool]], ...] = (
    ("paths", membership.path_selector_matches),
    ("exclude_paths", membership.path_selector_matches),
    ("refs", membership.ref_selector_matches),
    ("exclude_refs", membership.ref_selector_matches),
)


@dataclass(frozen=True, slots=True)
class Inherit:
    """The page whose scopes a page joins, as membership reads it. `unresolved` says that page is missing."""

    kind: str | None = None
    target: str | None = None
    unresolved: bool = False


NO_EDGE = Inherit()


@dataclass(frozen=True, slots=True)
class BrokenEdge:
    """An inheritance edge that holds today and not after the move."""

    kind: str
    page: str
    new_page: str
    parent: str
    reason: str
    effect: str


@dataclass(frozen=True, slots=True)
class Untranslatable:
    """A selector value that matches renamed pages today and cannot match them after, with examples."""

    scope: str
    field: str
    value: str
    translated: str
    pages: int
    examples: tuple[str, ...]


@dataclass(slots=True)
class ScopeDiff:
    """A scope's member counts before and after the move, and who enters or leaves."""

    scope: str
    name: str | None
    before: int = 0
    after: int = 0
    entering: int = 0
    leaving: int = 0
    entering_sample: list[dict[str, str]] = field(default_factory=list)
    leaving_sample: list[dict[str, str]] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.entering or self.leaving)


@dataclass(frozen=True, slots=True)
class BoundValue:
    """A path value that a registry or `_access.yaml` holds, and whether `translate_path` carries it."""

    owner: str
    value: str
    translated: str
    files_today: int
    files_after: int
    state: str
    member_digest: str


@dataclass(slots=True)
class Group:
    """The values of a single binding source. `state` is unknown when the source did not load."""

    state: str
    detail: str = ""
    values: list[BoundValue] = field(default_factory=list)


@dataclass(slots=True)
class TierChange:
    """The files that move from a single tier to another: all counted, a bounded few named."""

    files: int = 0
    sample: list[dict[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class Tiers:
    """The `_access.yaml` tiers of every file today and after, and the files whose tier changes."""

    state: str
    detail: str = ""
    before: Counter[str] = field(default_factory=Counter)
    after: Counter[str] = field(default_factory=Counter)
    changes: dict[tuple[str, str], TierChange] = field(default_factory=dict)
    changed_files: int = 0
    prefixes: Group = field(default_factory=lambda: Group(STATE_NONE))
    membership: str | None = None

    @property
    def tiers_changed(self) -> int:
        """The tiers whose file set changes: a tier that a file leaves or joins."""
        return len({tier for pair in self.changes for tier in pair if tier != ABSENT_TIER})


@dataclass(slots=True)
class Disclosure:
    """What the relayout changes about who may see which file. See the module docstring."""

    policy_state: str
    policy_detail: str
    scopes: list[ScopeDiff]
    tiers: Tiers
    broken_edges: list[BrokenEdge]
    untranslatable: list[Untranslatable] | None
    bindings: dict[str, Group]
    not_evaluated: dict[str, int]
    items_evaluated: int
    authority: path_authority.Comparison
    basis: dict[str, str | None] = field(default_factory=dict)
    scope_membership: str | None = None
    # Class scopes follow the classes each file holds, which a move keeps; the plan does not count them.
    class_scopes: list[str] = field(default_factory=list)
    #: The scopes of each file that only the disk holds, by its path after the move. No store row proves such a file
    #: later, so `require_membership` names the one that changed.
    disk_membership: dict[str, list[str]] = field(default_factory=dict)

    @property
    def scopes_changed(self) -> int | None:
        if self.policy_state == STATE_UNKNOWN:
            return None
        return sum(1 for scope in self.scopes if scope.changed)

    @property
    def differences(self) -> int | None:
        """Scopes and tiers whose member sets change, broken edges and untranslatable selectors; None when a source is unknown."""
        if (self.policy_state == STATE_UNKNOWN or self.tiers.state == STATE_UNKNOWN
                or self.authority.unresolved is not None
                or any(group.state == STATE_UNKNOWN for group in self.bindings.values())):
            return None
        return (
            (self.scopes_changed or 0)
            + self.tiers.tiers_changed
            + len(self.broken_edges)
            + len(self.untranslatable or ())
            + len(self.authority.changes)
            + sum(value.state == DOES_NOT_MAP for group in self.bindings.values() for value in group.values)
        )

    def unevaluated_governed(self) -> int:
        """Governed files whose members the plan could not compare, so a zero difference is partial.

        Files that no policy governs, files outside the managed folder and files with no new path
        (listed as unmappable) are left out of this count on purpose.
        """
        skipped = self.not_evaluated
        return (
            skipped[FROM_CONTAINER]
            + skipped[FROM_COMPANION]
            + skipped["membership_unresolved_today"]
            + skipped["membership_unresolved_after"]
            + skipped[RESTORED_UNDER_CLASS_SCOPES]
        )

    def figures(self) -> dict[str, int | None]:
        """The headline figures as counts; None marks a figure whose source did not load."""
        return {
            "differences": self.differences,
            "scopes_changed": self.scopes_changed,
            "tiers_changed": None
            if self.tiers.state == STATE_UNKNOWN
            else self.tiers.tiers_changed,
            "broken_inheritance_edges": len(self.broken_edges),
            "untranslatable_selectors": None
            if self.untranslatable is None
            else len(self.untranslatable),
        }

    def binding_membership(self, target: layout.Layout) -> dict[str, str]:
        return {
            kbdir.managed_form(value.translated, layout=target): value.member_digest
            for group in self.bindings.values() for value in group.values
        }


# --------------------------------------------------------------------------- #
# Policy and access config
# --------------------------------------------------------------------------- #


def read_policy(root: Path) -> tuple[str, governance_policy.Policy | None, str]:
    """The loaded policy with its state: evaluated, none (no `_Governance/`), or unknown."""
    try:
        loaded = governance_policy.load(root)
    except Exception as error:  # noqa: BLE001 -- any failure to read the policy is the visible state unknown, not an empty diff
        return STATE_UNKNOWN, None, f"the policy could not be read: {type(error).__name__}"
    if loaded.blocked:
        findings = sorted(
            {f["code"] for f in loaded.findings if f.get("severity", "error") != "warning"}
        )
        return (
            STATE_UNKNOWN,
            None,
            "the policy did not compile: " + (", ".join(findings) or "blocked"),
        )
    if loaded.empty or not loaded.scopes:
        return STATE_NONE, loaded, "no scope is defined"
    return STATE_EVALUATED, loaded, f"{len(loaded.scopes)} scopes"


def _translate(values: Iterable[str], registry: layout.Registry, target: layout.Layout) -> tuple[str, ...]:
    return tuple(layout.translate_path(value, target, registry) for value in values)


def _tier_places(cfg: Mapping[str, list[str]], registry: layout.Registry, target: layout.Layout) -> dict[str, list[str]]:
    """The folders that each tier of `_access.yaml` holds in the `target` layout."""
    return {
        name: [place for value in cfg[name] for place in layout.entry_places(value, target, registry)]
        for name in ("readonly", "excluded")
    }


def _translated_policy(
    policy: governance_policy.Policy, registry: layout.Registry, target: layout.Layout,
) -> governance_policy.Policy:
    """The policy as the requested layout reads each path selector."""
    scopes = {
        scope_id: dataclasses.replace(
            scope,
            paths=_translate(scope.paths, registry, target),
            exclude_paths=_translate(scope.exclude_paths, registry, target),
            refs=_translate(scope.refs, registry, target),
            exclude_refs=_translate(scope.exclude_refs, registry, target),
        )
        for scope_id, scope in policy.scopes.items()
        # A move does not change which classes a file holds, so class scopes stay out of the path comparison.
        if not scope.sensitivity
    }
    return dataclasses.replace(policy, scopes=scopes)


def _load_access(root: Path) -> tuple[str, dict[str, list[str]], str, str | None]:
    """The `_access.yaml` tiers, read from the bytes on disk, with their state."""
    nothing: dict[str, list[str]] = {"readonly": [], "excluded": []}
    path = access.access_config_path(root)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        if path.is_symlink():
            return STATE_UNKNOWN, nothing, f"{access.ACCESS_FILENAME} is a link to a file that is gone", None
        return STATE_NONE, nothing, f"no {access.ACCESS_FILENAME}", None
    except OSError as error:
        return STATE_UNKNOWN, nothing, f"{access.ACCESS_FILENAME} could not be read: {type(error).__name__}", None
    reading = access.read_config(raw)
    if reading.fault is not None:
        return STATE_UNKNOWN, nothing, f"{access.ACCESS_FILENAME} did not parse: {reading.fault}", None
    return STATE_EVALUATED, reading.tiers, access.ACCESS_FILENAME, hashlib.sha256(raw).hexdigest()


def _basis(
    policy: governance_policy.Policy | None, access_digest: str | None, requirement: dict | None,
    tombstones: lifecycle.TombstoneSnapshot,
) -> dict[str, str | None]:
    return {
        "policy": policy.fingerprint if policy is not None else None,
        "access": access_digest,
        "lifecycle": tombstones.fingerprint,
        "connector": None if requirement is None else hashlib.sha256(
            json.dumps(requirement, sort_keys=True, separators=(",", ":")).encode(),
        ).hexdigest(),
    }


def current_basis(root: Path) -> dict[str, str | None] | None:
    """The exact policy inputs to the disclosure proof, or unknown if any cannot be read."""
    policy_state, policy, _ = read_policy(root)
    access_state, _, _, access_digest = _load_access(root)
    if policy_state == STATE_UNKNOWN or access_state == STATE_UNKNOWN:
        return None
    tombstones = lifecycle.tombstone_snapshot(root)
    if lifecycle.FAIL_CLOSED_TOMBSTONE in tombstones.paths:
        return None
    try:
        return _basis(policy, access_digest, connector_boundary.read_requirement(root), tombstones)
    except connector_boundary.BoundaryUnavailable:
        return None


def policy_files(root: Path) -> dict[str, str | None]:
    """The digest of each policy file in the vault, by its path below the policy folder, so a refusal can name one."""
    folder = governance_policy.governance_root(root)
    found: dict[str, str | None] = {}
    for path in governance_policy._iter_all_files(folder, policy_inputs=True):
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            digest = None
        found[path.relative_to(folder).as_posix()] = digest
    return found


def require_basis(
    root: Path, expected: dict[str, str | None] | None, files: Mapping[str, str | None] | None = None,
    *, go_on: str = disk_entries.PUT_IT_BACK,
) -> None:
    """Refuse policy inputs other than those that the plan read. `files` are the plan's `policy_files`."""
    current = current_basis(root)
    if expected is None or current != expected:
        changed = _changed_input(root, current or {}, expected or {}, files)
        raise OpError("RELAYOUT_DISCLOSURE_CHANGED", f"{changed} is not as relayout --plan read it. {go_on}")


def _changed_input(
    root: Path, current: Mapping[str, str | None], expected: Mapping[str, str | None], files: Mapping[str, str | None] | None,
) -> str:
    """The input that differs: a policy file by its name, else the narrowest place that the basis can tell."""
    if _load_access(root)[3] != expected.get("access"):
        return kbdir.managed_join(access.ACCESS_FILENAME)
    folder = kbdir.managed_join(governance_policy.GOVERNANCE_DIRNAME)
    if files is not None:
        now = policy_files(root)
        if differing := sorted(name for name in files.keys() | now.keys() if files.get(name) != now.get(name)):
            return f"{folder}/{differing[0]}"
    if current and current.get("connector") != expected.get("connector"):
        return connector_boundary.requirement_relative_path()
    if current and current.get("lifecycle") != expected.get("lifecycle"):
        return f"{folder}/{lifecycle.TOMBSTONE_DIR}"
    return folder


# --------------------------------------------------------------------------- #
# Membership under a single layout
# --------------------------------------------------------------------------- #


class _World:
    """The scopes of every file under a single policy at a single set of paths, with the inheritance edges it has.

    `paths` maps each file's current path to its path in this world; None is today's own paths.
    """

    def __init__(
        self,
        policy: governance_policy.Policy,
        facts: Mapping[str, PageFact],
        paths: Mapping[str, str] | None,
        edges: Mapping[str, Inherit],
        translated_for: layout.Layout,
        assigned: Callable[[str], frozenset[str] | None],
        public: Callable[[str], bool],
        proofs: payload_proof.Proofs,
    ) -> None:
        self._policy = policy
        self._facts = facts
        self._paths = paths
        self._edges = edges
        self._layout = translated_for
        self._assigned = assigned
        self._public = public
        self._proofs = proofs
        self._resolved: dict[str, frozenset[str] | None] = {}

    def _own(self, item: str) -> frozenset[str]:
        """The file's selector membership, using held bytes for a binary's attributed scopes."""
        path = item if self._paths is None else self._paths[item]
        fact = self._facts.get(item)
        assigned = self._assigned(path)
        public = self._public(item)
        if fact is not None and fact.subject is not None:
            return membership.evaluate_subject(
                None, dataclasses.replace(fact.subject, path=path), self._policy, assigned,
                translated_for=self._layout, public_storage=public,
            )
        if fact is not None:
            raise membership.MembershipUnresolved("the page metadata is unreadable")
        return membership.evaluate_binary_subject(
            path, self._policy, assigned=assigned, translated_for=self._layout,
            inherited=self._container(item), classified_registry=public,
            companion=lambda: self._proofs.companion(item, projected=self._paths is not None),
        )

    def _container(self, item: str) -> frozenset[str]:
        parents = self._proofs.container(item, projected=self._paths is not None)
        if parents is None:
            return frozenset()
        artifact, page = parents
        if artifact == item or page == item or page not in self._facts or (self._paths is not None and artifact not in self._paths):
            raise membership.MembershipUnresolved("the container parent is outside the planned files")
        return self._own(page) | self._own(artifact)

    def scopes(self, item: str) -> frozenset[str] | None:
        """A part takes its source's membership. Frames and payloads also use their proven parent."""
        if item not in self._resolved:
            self._resolved[item] = None  # An inheritance cycle cannot prove membership.
            self._resolved[item] = self._scopes(item)
        return self._resolved[item]

    def _scopes(self, item: str) -> frozenset[str] | None:
        try:
            edge = self._edges.get(item, NO_EDGE)
            if edge.unresolved or (edge.kind is not None and edge.target is None):
                return None
            inherited = self.scopes(edge.target) if edge.target is not None else frozenset()
            if inherited is None or edge.kind == PART:
                return inherited
            own = self._own(item)
            if item in self._facts:
                own |= self._container(item)
            return own | inherited
        except (membership.MembershipUnresolved, ValueError):
            return None


def _edge(
    fact: PageFact,
    path: str,
    pointer: Callable[[str, str], str],
    resolve: Callable[[str], str | None],
) -> Inherit:
    """The page that the file at `path` inherits scopes from, by the kernel's own edge function.

    `pointer(field, value)` is a pointer field's value in the layout read; `resolve(page)` is the
    current path of the file that sits at `page` in that layout, or None.
    """
    media = fact.parent_media
    found = membership.inheritance_edge(
        path,
        part_of=fact.declares_part_of,
        parent_media=None if media is None else pointer(PARENT_MEDIA, media),
    )
    if found is None:
        return NO_EDGE
    target = resolve(found.parent)
    return Inherit(found.kind, target, unresolved=target is None)


def _edges_after(
    candidates: Mapping[str, PageFact],
    paths: Mapping[str, str],
    edits: Mapping[tuple[str, str], str],
) -> dict[str, Inherit]:
    """The inheritance edges of `candidates` once every file sits at `paths` and the planned pointer edits are applied."""
    at = {new: current for current, new in paths.items()}
    found: dict[str, Inherit] = {}
    for item, fact in candidates.items():
        if item not in paths:
            continue
        edge = _edge(
            fact,
            paths[item],
            lambda name, value, item=item: edits.get((item, name), value),
            at.get,
        )
        if edge is not NO_EDGE:
            found[item] = edge
    return found


def _edges_before(
    candidates: Mapping[str, PageFact], facts: Mapping[str, PageFact]
) -> dict[str, Inherit]:
    found: dict[str, Inherit] = {}
    for item, fact in candidates.items():
        edge = _edge(
            fact,
            item,
            lambda _name, value: value,
            lambda page: page if page in facts else None,
        )
        if edge is not NO_EDGE:
            found[item] = edge
    return found


def _breaks(
    item: str, today: Inherit, after: Inherit, new_page: str, *, pointer_stale: bool
) -> BrokenEdge | None:
    """The broken edge of a file whose edge holds today and not after, with the reason and the effect on its scopes.

    `pointer_stale` says the frame's `parent_media` still names a path below today's managed
    folder because the plan has no new path for it.
    """
    if today.kind is None or today.unresolved:
        return None
    if after.kind == today.kind and not after.unresolved and after.target == today.target:
        return None
    if after.unresolved:
        reason, effect = PARENT_PAGE_ABSENT, EFFECT_UNRESOLVED
    elif after.kind is None:
        effect = EFFECT_OWN_SCOPES_ONLY
        if today.kind == PART:
            reason = PART_LEAVES_PART_FOLDER
        else:
            reason = FRAME_POINTER_NOT_REPOINTED if pointer_stale else FRAME_LEAVES_FRAMES_FOLDER
    else:
        reason, effect = PARENT_PAGE_REPLACED, EFFECT_OTHER_PARENT
    return BrokenEdge(today.kind, item, new_page, today.target or "", reason, effect)


# --------------------------------------------------------------------------- #
# Selectors
# --------------------------------------------------------------------------- #


def _untranslatable(policy: governance_policy.Policy, plan: RelayoutPlan) -> list[Untranslatable]:
    """Selector values that match a renamed file today and cannot match it after the move."""
    renamed = [
        (current, new)
        for current, new in sorted(plan.moved.items())
        if posixpath.basename(current) != posixpath.basename(new)
    ]
    found: list[Untranslatable] = []
    for scope_id, scope in sorted(policy.scopes.items()):
        for field_name, matches in _SELECTOR_FIELDS:
            for value in getattr(scope, field_name):
                original = layout.translate_path(value, plan.current, plan.registry)
                translated = layout.translate_path(value, plan.target, plan.registry)
                lost = [
                    current
                    for current, new in renamed
                    if matches((original,), current, plan.current) and not matches((translated,), new, plan.target)
                ]
                if lost:
                    found.append(
                        Untranslatable(
                            scope_id,
                            field_name,
                            value,
                            translated,
                            len(lost),
                            tuple(lost[:SAMPLE_LIMIT]),
                        )
                    )
    return found


# --------------------------------------------------------------------------- #
# Values that registries and _access.yaml hold
# --------------------------------------------------------------------------- #


class _Tree:
    """The files of a single layout, to count what a folder value holds under the vault's name comparison."""

    def __init__(self, paths: Iterable[tuple[str, str]]) -> None:
        entries = sorted((vault_name_key(path), identity) for path, identity in paths)
        self._keys = [path for path, _ in entries]
        self._identities = [identity for _, identity in entries]

    def members(self, value: str) -> frozenset[str]:
        """The file identities at `value` or below it."""
        key = vault_name_key(value.strip("/"))
        if not key:
            return frozenset()
        start = bisect.bisect_left(self._keys, key)
        end = bisect.bisect_right(self._keys, key)
        below = bisect.bisect_left(self._keys, key + "/")
        limit = bisect.bisect_left(self._keys, key + "0")
        return frozenset((*self._identities[start:end], *self._identities[below:limit]))


def _bound(
    owner: str, value: str, plan: RelayoutPlan, today: _Tree, after: _Tree,
) -> BoundValue:
    original = layout.translate_path(value, plan.current, plan.registry)
    translated = layout.translate_path(value, plan.target, plan.registry)
    files_today = today.members(kbdir.managed_form(original, layout=plan.current))
    files_after = after.members(kbdir.managed_form(translated, layout=plan.target))
    state = DOES_NOT_MAP if files_today != files_after else MAPS if files_today else HOLDS_NO_FILES
    return BoundValue(
        owner, value, translated, len(files_today), len(files_after), state,
        _member_digest(sorted(plan.moved.get(path, path) for path in files_after)),
    )


def _vocabulary_paths(document: Mapping[str, object]) -> list[str]:
    """The path text of a version 2 vocabulary binding: each instance's storage and every page binding."""
    paths: list[str] = []
    bindings = [document.get("public"), *dict(document.get("private") or {}).values()]
    for binding in bindings:
        if not isinstance(binding, Mapping):
            continue
        paths += [str(binding[name]) for name in ("namespace", "history") if name in binding]
        for override in dict(binding.get("overrides") or {}).values():
            paths += [str(value) for value in dict(override).values()]
    for name in ("destinations", "selections"):
        paths += [str(path) for path in dict(document.get(name) or {})]
    return paths


def _bindings(
    root: Path, plan: RelayoutPlan, today: _Tree, after: _Tree,
) -> tuple[dict[str, Group], dict | None]:
    """Read the registry bindings and the armed connector's requirement once for both layouts."""
    groups: dict[str, Group] = {}
    requirement = None
    try:
        requirement = connector_boundary.read_requirement(root)
    except connector_boundary.BoundaryUnavailable:
        groups["vocabulary_instances"] = Group(
            STATE_UNKNOWN, "the connector requirement could not be read"
        )
    else:
        armed = requirement is not None and requirement.get("version") == 2
        group = Group(STATE_EVALUATED if armed else STATE_NONE)
        if armed and requirement is not None:
            group.values = [
                _bound("vocabulary_instances", value, plan, today, after)
                for value in _vocabulary_paths(requirement["vocabulary"])
            ]
        groups["vocabulary_instances"] = group
        if requirement is not None:
            groups["connector_capture_folders"] = Group(STATE_EVALUATED, values=[
                _bound("connector_capture_folders", value, plan, today, after)
                for value in requirement["capture_paths"]
            ])

    carriers = topic_carriers.load(root)
    group = Group(STATE_UNKNOWN if carriers.findings else STATE_EVALUATED)
    if carriers.findings:
        group.detail = "the topic-carriers overlay is invalid"
    group.values = [
        _bound("topic_carrier_folders", carrier.match, plan, today, after)
        for carrier in carriers.of_kind(topic_carriers.KIND_FOLDER)
    ]
    groups["topic_carrier_folders"] = group

    home_set = homes.load(root)
    group = Group(STATE_UNKNOWN if home_set.findings else STATE_EVALUATED)
    if home_set.findings:
        group.detail = "the homes overlay is invalid"
    group.values = [
        _bound("homes", layout.home_folder(home, layout.Layout.NESTED), plan, today, after)
        for home in home_set.homes
        if home.active
    ]
    groups["homes"] = group

    # A project key names a folder by its name; only a value that holds a path can need a translation.
    folders = project_keys.load_project_registry(root).project_to_folder.values()
    groups["project_key_folders"] = Group(
        STATE_EVALUATED,
        f"{sum(1 for folder in folders if '/' not in folder)} folders are names that hold no path",
        [
            _bound("project_key_folders", folder, plan, today, after)
            for folder in folders
            if "/" in folder
        ],
    )
    return groups, requirement


# --------------------------------------------------------------------------- #
# The diff
# --------------------------------------------------------------------------- #


def _identity(fact: PageFact | None, path: str) -> dict[str, str]:
    """A file as the report names it: its `exomem_id` when it has an identity, else its path, and always its current path."""
    if fact is not None and fact.exomem_id is not None:
        return {"id": fact.exomem_id, "path": path}
    return {"id": path, "path": path}


def _note(sample: list[dict[str, str]], entry: dict[str, str]) -> None:
    if len(sample) < SAMPLE_LIMIT:
        sample.append(entry)


def _disclosure_paths(plan: RelayoutPlan) -> dict[str, str]:
    # Unmanaged files keep their locations, but the live policy still evaluates paths to them.
    return {**plan.moved, **{path: path for path in plan.outside_files}}


def _tiers(
    cfg_state: str,
    cfg_detail: str,
    cfg: dict[str, list[str]],
    plan: RelayoutPlan,
    today: _Tree,
    after: _Tree,
) -> Tiers:
    result = Tiers(cfg_state, cfg_detail)
    if cfg_state == STATE_UNKNOWN:
        return result
    original = _tier_places(cfg, plan.registry, plan.current)
    translated = _tier_places(cfg, plan.registry, plan.target)
    members = {}
    for current, new in sorted(_disclosure_paths(plan).items()):
        after_tier = access.tier_in(translated, new, translated_for=plan.target)
        before_tier = access.tier_in(original, current, translated_for=plan.current)
        result.before[before_tier] += 1
        result.after[after_tier] += 1
        if _governed_path(current):
            members[new] = after_tier
        if before_tier != after_tier:
            result.changed_files += 1
            change = result.changes.setdefault((before_tier, after_tier), TierChange())
            change.files += 1
            _note(change.sample, {"path": current, "new_path": new})
    for path in plan.retired:
        tier = access.tier_in(original, path, translated_for=plan.current)
        result.before[tier] += 1
        if tier != access.TIER_READ_WRITE:
            result.changed_files += 1
            change = result.changes.setdefault((tier, ABSENT_TIER), TierChange())
            change.files += 1
            _note(change.sample, {"path": path})
    for path in plan.restored:
        tier = access.tier_in(translated, path, translated_for=plan.target)
        result.after[tier] += 1
        if _governed_path(path):
            members[path] = tier
        if tier != access.TIER_READ_WRITE:
            result.changed_files += 1
            change = result.changes.setdefault((ABSENT_TIER, tier), TierChange())
            change.files += 1
            _note(change.sample, {"new_path": path})
    result.prefixes = Group(
        STATE_EVALUATED,
        values=[
            _bound(name, prefix, plan, today, after)
            for name in ("readonly", "excluded")
            for prefix in cfg[name]
        ],
    )
    result.membership = _member_digest(sorted(members.items()))
    return result


@dataclass(frozen=True, slots=True)
class _Reading:
    """What the plan and the vault give the diff: the plan, the policy and the inheritance edges today and after."""

    plan: RelayoutPlan
    root: Path
    policy: governance_policy.Policy
    before_facts: Mapping[str, PageFact]
    after_facts: Mapping[str, PageFact]
    after_paths: Mapping[str, str]
    edges_today: Mapping[str, Inherit]
    edges_after: Mapping[str, Inherit]
    requirement: dict | None


def build(
    plan: RelayoutPlan, vault_root: Path,
    *, policy_read: tuple[str, governance_policy.Policy | None, str], restored_bytes: Mapping[str, bytes],
) -> Disclosure:
    """The disclosure diff of a built `plan` over the vault at `vault_root`. Nothing is written."""
    root = Path(vault_root)
    facts, moved = {**plan.facts, **plan.outside_facts}, _disclosure_paths(plan)
    after_paths = {**moved, **{path: path for path in plan.restored}} if plan.restored else moved
    after_facts = {**facts, **plan.restored_facts} if plan.restored_facts else facts
    policy_state, policy, policy_detail = policy_read
    cfg_state, cfg, cfg_detail, access_digest = _load_access(root)
    tombstones = lifecycle.tombstone_snapshot(root)
    authority = path_authority.compare(
        root, {current: new for current, new in moved.items() if _governed_path(current)},
        {edit.page for edits in (plan.links.edits, plan.collection_links.edits, plan.pointers.edits, plan.collection_pointers)
         for edit in edits},
        policy, tombstones,
        retired=plan.retired, restored=restored_bytes,
    )

    # A folder value reaches an item at a former place again after the move back, so it is counted at its place of today.
    today_tree = _Tree(
        (layout.translate_path(path, plan.current, plan.registry) if layout.at_former_place(path) else path, path)
        for path in (*moved, *plan.retired, *(item.current_path for item in plan.unmappable))
    )
    after_tree = _Tree((new, old) for old, new in after_paths.items())
    bindings, requirement = _bindings(root, plan, today_tree, after_tree)
    tiers = _tiers(cfg_state, cfg_detail, cfg, plan, today_tree, after_tree)

    candidates = {
        path: fact
        for path, fact in after_facts.items()
        if fact.declares_part_of or fact.parent_media is not None
    }
    edits = {(edit.page, edit.field): edit.new for edit in plan.pointers.edits}
    edges_today = _edges_before({path: fact for path, fact in candidates.items() if path in facts}, facts)
    edges_after = _edges_after(candidates, after_paths, edits)
    broken = [
        edge
        for item, today in sorted(edges_today.items())
        if item in moved
        and (
            edge := _breaks(
                item,
                today,
                edges_after.get(item, NO_EDGE),
                moved[item],
                pointer_stale=(item, PARENT_MEDIA) not in edits,
            )
        )
    ]

    not_evaluated = {
        "no_new_path": len(plan.unmappable),
        "not_governed_content": 0,
        FROM_CONTAINER: 0,
        FROM_COMPANION: 0,
        "membership_unresolved_today": 0,
        "membership_unresolved_after": 0,
        RESTORED_UNDER_CLASS_SCOPES: 0,
        "outside_the_managed_folder": sum(entry.files for entry in plan.outside) - len(plan.outside_files),
    }
    scopes: list[ScopeDiff] = []
    evaluated = 0
    members: dict[str, frozenset[str]] = {}
    class_scopes: list[str] = []
    untranslatable: list[Untranslatable] | None = None
    if policy is not None:
        untranslatable = _untranslatable(policy, plan)
    if policy_state == STATE_EVALUATED and policy is not None:
        reading = _Reading(plan, root, policy, facts, after_facts, after_paths, edges_today, edges_after, requirement)
        evaluated, scopes, members = _count_members(reading, not_evaluated)
        class_scopes = sorted(scope_id for scope_id, scope in policy.scopes.items() if scope.sensitivity)
    return Disclosure(
        policy_state,
        policy_detail,
        scopes,
        tiers,
        broken,
        untranslatable,
        bindings,
        not_evaluated,
        evaluated,
        authority,
        _basis(policy, access_digest, requirement, tombstones),
        _scope_digest(members),
        class_scopes,
        {path: sorted(members.get(path, ())) for path in _disk_only(plan, root, after_paths)},
    )


def _disk_only(plan: RelayoutPlan, root: Path, after_paths: Mapping[str, str]) -> Iterator[str]:
    """The new path of each governed file that no store row holds: those outside the managed root, and the disk's own."""
    managed, outside = layout.managed_of(root), set(plan.outside_files)
    for item, path in after_paths.items():
        if _governed_path(path) and (item in outside or ownership.classify(item, managed) is ownership.Ownership.NONE):
            yield path


def _member_digest(members: list) -> str:
    return hashlib.sha256(json.dumps(members, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _scope_digest(paths: Mapping[str, frozenset[str]]) -> str:
    return _member_digest([(path, sorted(scopes)) for path, scopes in sorted(paths.items()) if scopes])


def _governed_path(item: str) -> bool:
    return not (governance_policy.is_governance_path(item) or governance_policy.is_workflow_state_path(item)
                or reserved_paths.classify_logical(item).disposition is reserved_paths.PathDisposition.RESERVED)


def _assignment(
    root: Path, policy: governance_policy.Policy, requirement: dict | None,
    registry: layout.Registry, target: layout.Layout,
):
    storage = None if requirement is None else requirement.get("vocabulary")
    bound = None if storage is None else instances.prepare_bound_storage(
        root, storage, lambda value: layout.translate_path(value, target, registry), layout=target,
    )

    def assigned(path: str) -> frozenset[str] | None:
        return None if bound is None else instances.scopes_from_storage(bound, path, policy)

    def public(item: str) -> bool:
        # Default public overlays and history move with the schema. An armed binding is classified by its own paths.
        return bound is None and policy.residual_scope_id is not None and instances.public_storage(root, item)

    return assigned, public


def require_membership(
    root: Path, audit: dict, moved: Mapping[str, str], restored: Collection[str] = (),
) -> tuple[list[str], list[str]]:
    """Check the actual memberships of the moved files and of the files that only the disk holds.

    The marker keeps the service out, so nobody but a person can repair a file here, and each refusal names the file. The
    audit states the outside files that the plan read. A person can therefore move such a file away: the checks of paths
    keep it in the count, with the scopes that the plan proved. Return each outside file that the plan did not read, and
    each that is gone. The first is in neither state, so the move took nothing from it, and nothing compares it.
    """
    state, compiled, _ = read_policy(root)
    cfg_state, cfg, _, _ = _load_access(root)
    if compiled is None or cfg_state == STATE_UNKNOWN:
        raise OpError("RELAYOUT_DISCLOSURE_UNVERIFIED", "Resolve the unreadable governance policy before verifying the relayout.")
    selected = layout.of(root)
    registry = layout.load_registry(root)
    requirement = connector_boundary.read_requirement(root)
    expected = {*moved.values(), *restored}
    # An audit of an earlier release states no such files. Then the files that are there now are compared.
    recorded: Mapping[str, list[str]] | None = audit.get(DISK_MEMBERSHIP)
    known = recorded or {}

    def repair(path: str) -> str:
        if path in expected:
            return disk_entries.PUT_IT_BACK
        return "Move it out of the vault, then run the same command again. Bring it back when the service runs."

    with open_inventory(root) as inventory:
        managed = [item.path for item in inventory.managed if item.path in expected]
        # The retained wrapper can hold private rollback receipts. The scope test excludes those by name.
        outside = {path for path in inventory.outside_files() if _governed_path(path)}
        unread: list[str] = []
        gone: set[str] = set()
        if recorded is not None:
            if lost := sorted(path for path in expected.difference(managed) if _governed_path(path)):
                raise OpError("RELAYOUT_DISCLOSURE_CHANGED", f"{lost[0]} is gone since the relayout. {repair(lost[0])}")
            planned = recorded.keys() - expected
            unread, gone = sorted(outside - planned), planned - outside
            # A move back makes the former wrapper managed again, so a file there leaves the outside and stays in place.
            managed_again = kbdir.managed_splitter(layout=layout.Layout.NESTED) if selected is layout.Layout.NESTED else None
            stands = sorted(
                path for path in gone
                if os.path.lexists(root / path) and (managed_again is None or managed_again(path) is None)
            )
            if stands:
                raise OpError(
                    "RELAYOUT_DISCLOSURE_CHANGED",
                    f"{stands[0]} is no regular file outside the managed folder any more. {repair(stands[0])}",
                )
            if back := [path for path in unread if path in moved or path in audit["retired"]]:
                raise _came_back(root, back[0], moved.get(back[0]))
            inventory.leave_out(unread)
            outside = planned
        present = [*managed, *sorted(outside)]
        eligible = [path for path in present if _governed_path(path)]
        tombstones = lifecycle.tombstone_snapshot(root)
        if (lifecycle.FAIL_CLOSED_TOMBSTONE in tombstones.paths
                or path_authority.membership(eligible, tombstones) != audit["path_authority"]):
            raise _differs("The committed layout has different RAW or lifecycle protection.")
        tree = _Tree((path, path) for path in present)
        for path, digest in audit["binding_membership"].items():
            if _member_digest(sorted(tree.members(path))) != digest:
                raise _differs(f"The binding for {path} reaches different files after relayout.")
        translated = _tier_places(cfg, registry, selected)
        tiers = [(path, access.tier_in(translated, path, translated_for=selected)) for path in sorted(eligible)]
        if _member_digest(tiers) != audit["tier_membership"]:
            raise _differs("The committed layout has different access tiers.")
        members = {path: frozenset(known[path]) for path in gone}
        if state != STATE_NONE:
            read_facts = inventory.read_facts()
            facts = {**read_facts.managed, **read_facts.outside}
            unreadable = [*read_facts.unreadable, *(path for path in read_facts.unreadable_outside if _governed_path(path))]
            if unreadable:
                raise OpError("RELAYOUT_DISCLOSURE_UNVERIFIED", f"{unreadable[0]} cannot be read. {repair(unreadable[0])}")
            assigned, public = _assignment(root, compiled, requirement, registry, selected)
            proofs = payload_proof.Proofs(root, facts, {}, (), source=selected)
            scopes = _World(
                _translated_policy(compiled, registry, selected), facts, None, _edges_before(facts, facts),
                selected, assigned, public, proofs,
            )
            compared = [path for path in eligible if path not in gone]
            with proofs.prefetch(compared):
                for path in compared:
                    holding = scopes.scopes(path)
                    if path in known and (holding is None or sorted(holding) != known[path]):
                        raise OpError(
                            "RELAYOUT_DISCLOSURE_CHANGED",
                            f"{path} is in other scopes than relayout --plan proved for it. {repair(path)}",
                        )
                    if holding is None:
                        raise OpError("RELAYOUT_DISCLOSURE_UNVERIFIED", f"Resolve the scope membership of {path}.")
                    members[path] = holding
    if _scope_digest(members) != audit["scope_membership"]:
        if gone:
            raise OpError(
                "RELAYOUT_DISCLOSURE_CHANGED",
                f"The committed layout has different scope members, and {min(gone)} is gone since the relayout. "
                f"{disk_entries.PUT_IT_BACK}",
            )
        raise _differs("The committed layout has different scope members.")
    return unread, sorted(path for path in gone if not os.path.lexists(root / path))


def _came_back(root: Path, path: str, new: str | None) -> OpError:
    """The refusal of a file that stands where the move took it from. The store holds no bytes of a binary, so the file
    can be the only good copy of one that changed before its rename, or whose new place another file took."""
    repair = (
        "Move it out of the vault, then run the same command again. Keep it when it holds a change, and make that change "
        "when the service runs."
    )
    if new is not None:
        with read.snapshot(root) as view:
            binary = view.binary(new)
        if binary is not None and not disk_entries.holds(root, new, binary.sha256):
            repair = (
                f"{new} does not hold the recorded bytes, so this can be the only good copy. Do not delete it. If another file "
                f"is at {new}, move that file out of the vault. Move this one to {new}, then run the same command again."
            )
    return OpError("RELAYOUT_DISCLOSURE_CHANGED", f"{path} is again at the place that the relayout took it from. {repair}")


def _differs(problem: str) -> OpError:
    """A difference that no single file explains."""
    return OpError("RELAYOUT_DISCLOSURE_CHANGED", f"{problem} If no file has changed since the move: {disk_entries.RESTORE_IT}")


def _count_members(
    reading: _Reading, not_evaluated: dict[str, int],
) -> tuple[int, list[ScopeDiff], dict[str, frozenset[str]]]:
    """The number of files evaluated, each scope's members before and after the move, and each file's scopes after it."""
    plan, policy = reading.plan, reading.policy
    after_paths = reading.after_paths
    original = _translated_policy(policy, plan.registry, plan.current)
    translated = _translated_policy(policy, plan.registry, plan.target)
    assigned_before, public_before = _assignment(reading.root, policy, reading.requirement, plan.registry, plan.current)
    assigned_after, public_after = _assignment(reading.root, policy, reading.requirement, plan.registry, plan.target)
    proofs = payload_proof.Proofs(
        reading.root, reading.after_facts, after_paths, plan.pointers.edits, source=plan.current, target=plan.target,
    )
    today = _World(
        original, reading.before_facts, None, reading.edges_today, plan.current, assigned_before, public_before, proofs,
    )
    after = _World(
        translated, reading.after_facts, after_paths, reading.edges_after, plan.target, assigned_after, public_after, proofs,
    )
    diffs = {scope_id: ScopeDiff(scope_id, scope.name) for scope_id, scope in original.scopes.items()}

    def diff(scope_id: str) -> ScopeDiff:
        # A registry binding can place a file in a class scope by path; that part is measured, so it is counted.
        return diffs.setdefault(scope_id, ScopeDiff(scope_id, policy.scopes[scope_id].name))
    evaluated = 0
    elsewhere = _scoped_elsewhere(after_paths, reading.after_facts, reading.edges_today)
    restored = set(plan.restored)
    items = sorted(after_paths.keys() | set(plan.retired))
    members = {}
    with proofs.prefetch(items):
        for item in items:
            if not _governed_path(item):
                not_evaluated["not_governed_content"] += 1
                continue
            before = frozenset() if item in restored else today.scopes(item)
            if item in restored and policy.class_scope_ids:
                # A scope may rely on lineage derived after this hub was retired. The audit proves only its bytes.
                not_evaluated[RESTORED_UNDER_CLASS_SCOPES] += 1
                continue
            else:
                then = after.scopes(item) if item in after_paths else frozenset()
            if layout.at_former_place(item):
                before = then  # nothing proved a scope at this place, so the move takes none from it
            if before is None or then is None:
                unresolved = elsewhere.get(item, "membership_unresolved_" + ("today" if before is None else "after"))
                not_evaluated[unresolved] += 1
                continue
            evaluated += 1
            if then:
                members[after_paths[item]] = then
            who = _identity(reading.after_facts.get(item), item)
            for scope_id in before:
                diff(scope_id).before += 1
            for scope_id in then:
                diff(scope_id).after += 1
            for scope_id in then - before:
                diff(scope_id).entering += 1
                _note(diff(scope_id).entering_sample, who)
            for scope_id in before - then:
                diff(scope_id).leaving += 1
                _note(diff(scope_id).leaving_sample, who)
    return evaluated, list(diffs.values()), members


def _scoped_elsewhere(
    moved: Mapping[str, str], facts: Mapping[str, PageFact], edges: Mapping[str, Inherit]
) -> dict[str, str]:
    """The files whose scopes the kernel reads from a container binding or a companion page, each with its reason.

    A document container's member takes its parent's scopes, and so does everything that sits
    in the payload tree. A binary that a page names as a companion's artifact or as a dataset
    card's data file takes the semantic scopes of that page. A part or a frame whose parent is
    such a file takes them too. The plan reads none of those bindings, so it counts these
    files apart rather than evaluating their path alone.
    """
    companion_files = {
        value
        for fact in facts.values()
        for name, value in fact.pointers
        if name in COMPANION_FIELDS
    }
    found: dict[str, str] = {}
    for item in moved:
        fact = facts.get(item)
        if (fact is not None and fact.container_member) or document_containers.in_payload_tree(
            item
        ):
            found[item] = FROM_CONTAINER
        elif fact is None and item in companion_files:
            found[item] = FROM_COMPANION
    for item, edge in edges.items():
        if item in moved and item not in found and edge.target in found:
            found[item] = found[edge.target]
    return found


# --------------------------------------------------------------------------- #
# The report
# --------------------------------------------------------------------------- #


def _group_report(group: Group) -> dict[str, object]:
    held = Counter(value.state for value in group.values)
    return {
        "state": group.state,
        "detail": group.detail,
        "values": len(group.values),
        MAPS: held[MAPS],
        DOES_NOT_MAP: held[DOES_NOT_MAP],
        HOLDS_NO_FILES: held[HOLDS_NO_FILES],
        "values_that_do_not_map": Sampled(
            [
                {name: item for name, item in dataclasses.asdict(value).items() if name != "member_digest"}
                for value in group.values if value.state == DOES_NOT_MAP
            ]
        ),
    }


def _scope_report(scope: ScopeDiff) -> dict[str, object]:
    return {
        "scope": scope.scope,
        "name": scope.name,
        "members_before": scope.before,
        "members_after": scope.after,
        "entering": scope.entering,
        "leaving": scope.leaving,
        "sample_limit": SAMPLE_LIMIT,
        "entering_sample": scope.entering_sample,
        "leaving_sample": scope.leaving_sample,
    }


def report(disclosure: Disclosure) -> dict[str, object]:
    """The disclosure as a JSON-ready section. A figure whose source did not load reads "unknown", never 0."""
    unknown = STATE_UNKNOWN
    figures = {
        name: unknown if value is None else value for name, value in disclosure.figures().items()
    }
    tiers = disclosure.tiers
    changed_first = sorted(disclosure.scopes, key=lambda scope: (not scope.changed, scope.scope))
    scope_section: dict[str, object] = {
        "state": disclosure.policy_state,
        "detail": disclosure.policy_detail,
    }
    if disclosure.policy_state != unknown:
        scope_section |= {
            "changed": figures["scopes_changed"],
            "evaluated": len(disclosure.scopes),
            # Named, not counted as 0: their members follow each file's classes, which the move keeps.
            "not_evaluated_class_scopes": list(disclosure.class_scopes),
            "items": Sampled([_scope_report(scope) for scope in changed_first]),
        }
    tier_section: dict[str, object] = {"state": tiers.state, "detail": tiers.detail}
    if tiers.state != unknown:
        tier_section |= {
            "files_by_tier_today": dict(sorted(tiers.before.items())),
            "files_by_tier_after": dict(sorted(tiers.after.items())),
            "files_whose_tier_changes": tiers.changed_files,
            "tiers_changed": tiers.tiers_changed,
            "changes": [
                {
                    "from": before,
                    "to": after,
                    "files": change.files,
                    "sample_limit": SAMPLE_LIMIT,
                    "sample": change.sample,
                }
                for (before, after), change in sorted(tiers.changes.items())
            ],
            "prefixes": _group_report(tiers.prefixes),
        }
    return {
        "differences": figures["differences"],
        "counted": "changed scopes, tiers, bindings, exact releases, path protections, and unresolved inheritance or selectors",
        "figures": figures,
        "scopes": scope_section,
        "access_tiers": tier_section,
        "path_authority": {
            "state": STATE_UNKNOWN if disclosure.authority.unresolved else STATE_EVALUATED,
            "detail": disclosure.authority.unresolved,
            "changes": Sampled([dataclasses.asdict(item) for item in disclosure.authority.changes]),
        },
        "broken_inheritance_edges": Sampled(
            [dataclasses.asdict(edge) for edge in disclosure.broken_edges]
        ),
        "untranslatable_selectors": unknown
        if disclosure.untranslatable is None
        else Sampled([dataclasses.asdict(item) for item in disclosure.untranslatable]),
        "bindings": {name: _group_report(group) for name, group in disclosure.bindings.items()},
        "files_evaluated": disclosure.items_evaluated,
        "files_not_evaluated": dict(disclosure.not_evaluated),
        "limits": [
            "The plan checks a file's scopes from its path and references or from its verified companion or container. Files with unresolved membership appear under files_not_evaluated.",
            "Files outside the managed folder keep their locations. The plan checks their scopes and access tiers under both layouts.",
            "The plan uses an armed vocabulary's storage bindings to evaluate scopes. The path values and any changes appear under bindings.",
        ],
    }

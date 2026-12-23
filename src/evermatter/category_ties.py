"""Category ties: which categories a widened search adds to an asked one.

Two registries hold them. `category-tie-kinds` ships the tie kinds and a vault adds none: each kind
declares a closed `direction` (`directed` or `symmetric`) and `reach` (`transitive` or `one_step`),
and a `label` that opens the reason of a hit it adds. Code branches only on those two attributes,
never on a tie kind's key. `category-ties` holds the ties. Its shipped pack is empty and stays
empty; a vault keeps its ties in `_Schema/category-ties.yaml`, one entry per tie, with
`attributes: {tie_kind, from, to, review}`. For a directed kind, `from` is the narrower category.

A tie's identity is its tie kind and its two categories after alias resolution, unordered for a
symmetric kind. A tie starts `proposed`, shows the units it would add (`would_add`), and becomes
`accepted` only through an owner's save of a proposed tie, whose reason records its test result.
Only active, accepted ties are followed (`expand_categories`).

Ties are read from the in-memory registry snapshot at search time. No page reads them
(`page_input=False`), they register no category, and they enter no count of the category list.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .vault import kb_root
from .vocabulary import registry

KIND_NAME = "category-tie-kinds"
KIND_PACK = "category-tie-kinds.yaml"
NAME = "category-ties"
PACK = "category-ties.yaml"

#: The most categories a widened search grows to by adding tied ones; every asked category is kept.
MAX_CATEGORIES = 64
#: The units of a proposed tie that its preview and reply show.
WOULD_ADD_SHOWN = 10

# The closed attribute values the tie-kind schema declares and this module implements.
DIRECTED = "directed"
SYMMETRIC = "symmetric"
TRANSITIVE = "transitive"
ONE_STEP = "one_step"
# The closed `review` values of a tie.
PROPOSED = "proposed"
ACCEPTED = "accepted"

#: The tier of a unit that carries an asked category, and of one that carries only an added one.
EXACT_TIER = 0
RELATED_TIER = 1


def kind_registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "category-tie-kinds.yaml"


def registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "category-ties.yaml"


def _implemented(direction: object, reach: object) -> bool:
    """Whether code implements this pair: directed and transitive, or symmetric and one step."""
    return (direction == DIRECTED and reach == TRANSITIVE) or (direction == SYMMETRIC and reach == ONE_STEP)


# --------------------------------------------------------------------------- #
# Tie kinds
# --------------------------------------------------------------------------- #


def _check_kind(entry: registry.Entry, entries: Mapping[str, registry.Entry]) -> None:
    if entry.origin != "pack":
        raise registry.RegistryError(
            f"TIE_KIND_SHIPPED: {entry.key} is not saved, because tie kinds ship with Evermatter; "
            "save a category-ties entry with one of the shipped tie kinds instead"
        )
    if not _implemented(entry.attributes.get("direction"), entry.attributes.get("reach")):
        raise registry.RegistryError(
            f"INVALID_TIE_KIND: {entry.key} must be directed and transitive, or symmetric and one_step"
        )
    if not entry.label:
        raise registry.RegistryError(f"INVALID_TIE_KIND: {entry.key} needs a label that opens a reason")


def _no_page_usage(source: str) -> Callable[[Path, registry.Snapshot], Any]:
    def usage(vault_root: Path, snapshot: registry.Snapshot) -> Any:
        from .vocabulary.usage import Usage

        return Usage(True, {}, source=source)

    return usage


KIND_SPEC: registry.RegistrySpec = registry.RegistrySpec(
    name=KIND_NAME,
    stem=KIND_NAME,
    overlay=kind_registry_path,
    adapter=registry.FixedPackAdapter(KIND_PACK, lambda: KIND_SPEC, _check_kind),
    # nosemgrep: ep-word-set -- the entry fields of the tie-kind schema
    fields=frozenset({"label", "description", "status", "attributes"}),
    # nosemgrep: ep-word-set -- the tie-kind schema fixes these attribute names
    attributes=frozenset({"direction", "reach"}),
    # nosemgrep: ep-word-set -- the same schema attributes, fixed once shipped
    immutable=frozenset({"attributes.direction", "attributes.reach"}),
    usage=_no_page_usage("no page names a tie kind"),
    usage_per_instance=True,
    summarize_keys=False,
    # A tie kind changes how a search follows ties at request time only; no page's rows read it.
    page_input=False,
)


def _kinds() -> Mapping[str, registry.Entry]:
    """The active shipped tie kinds: a vault adds none, so the pack is all there is."""
    return {key: entry for key, entry in registry.load(KIND_SPEC, None).entries.items() if entry.status == "active"}


# --------------------------------------------------------------------------- #
# Ties
# --------------------------------------------------------------------------- #


def _well_formed(value: object) -> bool:
    from .semantic_units import canonicalize_category

    if not isinstance(value, str) or not value:
        return False
    try:
        return canonicalize_category(value) == value
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class _Tie:
    key: str
    kind: str
    source: str
    target: str
    review: str
    active: bool


def _tie(entry: registry.Entry, kinds: Mapping[str, registry.Entry] | None = None) -> _Tie:
    """The tie an entry declares, checked for shape; RegistryError naming the field to change."""
    attributes = entry.attributes
    kinds = _kinds() if kinds is None else kinds
    kind = attributes.get("tie_kind")
    if not isinstance(kind, str) or kind not in kinds:
        raise registry.RegistryError(
            f"INVALID_TIE_KIND: {entry.key} tie_kind must name a shipped tie kind, one of: {', '.join(sorted(kinds))}"
        )
    for name in ("from", "to"):  # nosemgrep: ep-word-set -- the tie schema's two endpoint attributes
        if not _well_formed(attributes.get(name)):
            raise registry.RegistryError(
                f"INVALID_TIE_CATEGORY: {entry.key} {name} must be one category key in canonical form, "
                "lowercase with underscores, such as menu_direction"
            )
    if attributes["from"] == attributes["to"]:
        raise registry.RegistryError(
            f"TIE_TO_ITSELF: {entry.key} from and to both name {attributes['from']}; a tie joins two "
            "different categories"
        )
    review = attributes.get("review")
    if review != PROPOSED and review != ACCEPTED:
        raise registry.RegistryError(
            f"INVALID_TIE_REVIEW: {entry.key} review must be {PROPOSED} for a new tie, or {ACCEPTED} "
            "for a proposed tie that passed review"
        )
    return _Tie(entry.key, kind, attributes["from"], attributes["to"], review, entry.status == "active")


def _symmetric(kind: str, kinds: Mapping[str, registry.Entry] | None = None) -> bool:
    entry = (_kinds() if kinds is None else kinds).get(kind)
    return entry is not None and entry.attributes.get("direction") == SYMMETRIC


def _identity(
    tie: _Tie, resolve: Callable[[str], str] = lambda value: value,
    kinds: Mapping[str, registry.Entry] | None = None,
) -> tuple[str, Any]:
    ends = (resolve(tie.source), resolve(tie.target))
    return (tie.kind, frozenset(ends) if _symmetric(tie.kind, kinds) else ends)


def _check(entry: registry.Entry, entries: Mapping[str, registry.Entry]) -> None:
    _tie(entry)


def _finding(code: str, key: str, detail: str, *, severity: str = "warning") -> dict[str, str]:
    return {"code": code, "path": f"entries.{key}", "severity": severity, "detail": detail}


def _resolver(vault_root: Path | None) -> Callable[[str], str]:
    """A category key as the vault's category registry resolves it through its aliases."""
    from . import semantic_language_registry

    language = semantic_language_registry.load_registry(vault_root)
    cache: dict[str, str] = {}

    def resolve(value: str) -> str:
        if value not in cache:
            resolution = language.resolve_category(value)
            cache[value] = resolution.resolved or resolution.key
        return cache[value]

    return resolve


def _cycles(ties: Iterable[_Tie], resolve: Callable[[str], str]) -> set[str]:
    """The keys of active directed ties that lie on a cycle of ties of their own kind."""
    by_kind: dict[str, list[_Tie]] = {}
    kinds = _kinds()
    for tie in ties:
        entry = kinds.get(tie.kind)
        if tie.active and entry is not None and entry.attributes.get("direction") == DIRECTED:
            by_kind.setdefault(tie.kind, []).append(tie)
    found: set[str] = set()
    for kind_ties in by_kind.values():
        broader: dict[str, set[str]] = {}
        for tie in kind_ties:
            broader.setdefault(resolve(tie.source), set()).add(resolve(tie.target))
        for tie in kind_ties:
            # On a cycle when its broader end reaches its narrower end again.
            start, goal = resolve(tie.target), resolve(tie.source)
            seen, frontier = {start}, [start]
            while frontier and goal not in seen:
                frontier = [nxt for node in frontier for nxt in broader.get(node, ()) if nxt not in seen]
                seen.update(frontier)
            if goal in seen:
                found.add(tie.key)
    return found


class _Adapter(registry.FixedPackAdapter):
    """The fixed-pack grammar plus tie identity, the review rules and the units a proposed tie adds."""

    #: What a caller refused a tie save or preview does instead.
    refusal_remediation = (
        "Only the owner's own connection proposes or accepts category ties; ask the owner to save "
        "this tie from it."
    )

    def parse_document(self, document: Mapping[str, Any]) -> Any:
        typed = super().parse_document(document)
        seen: dict[tuple[str, Any], str] = {}
        kinds = _kinds()
        for entry in typed.entries.values():
            tie = _tie(entry, kinds)
            if not tie.active:
                continue
            identity = _identity(tie, kinds=kinds)
            if identity in seen:
                raise registry.RegistryError(
                    f"TIE_DUPLICATE: {entry.key} ties what {seen[identity]} already ties; change or "
                    f"deprecate {seen[identity]} instead"
                )
            seen[identity] = entry.key
        return typed

    def save_findings(
        self, vault_root: Path, spec: registry.RegistrySpec, candidate: Any,
        touched: Mapping[str, registry.Entry],
    ) -> list[dict[str, str]]:
        """The review rules, alias duplicates, cycles and unknown categories of the ties a save touches."""
        from .governance.principal import effective_principal
        from .governance.raw_protection import is_owner

        root = Path(vault_root)
        entries = self.entries(candidate)
        live = [entries[key] for key in touched if key in entries]
        if not live:
            return []
        before = registry.load(spec, root).entries
        resolve = _resolver(root)
        kinds = _kinds()
        ties = {key: _tie(entry, kinds) for key, entry in entries.items()}
        # Each identity once, so a save over many ties stays linear in them.
        holders: dict[tuple[str, Any], list[str]] = {}
        for other in ties.values():
            if other.active:
                holders.setdefault(_identity(other, resolve, kinds), []).append(other.key)
        findings: list[dict[str, str]] = []
        for entry in live:
            tie = ties[entry.key]
            prior = before.get(entry.key)
            prior_review = None if prior is None else prior.attributes.get("review")
            if tie.review == ACCEPTED and prior_review != PROPOSED and prior_review != ACCEPTED:
                findings.append(_finding(
                    "TIE_NOT_PROPOSED", entry.key,
                    f"{entry.key} is not accepted, because a tie is first proposed; save it with review "
                    f"{PROPOSED}, then accept it after review and test 1",
                    severity="error",
                ))
            elif tie.review == ACCEPTED and prior_review == PROPOSED and not is_owner(effective_principal()):
                findings.append(_finding(
                    "TIE_ACCEPT_OWNER_ONLY", entry.key,
                    f"{entry.key} stays proposed, because only the owner's connection accepts a tie",
                    severity="error",
                ))
            if tie.active:
                other = next(
                    (key for key in holders[_identity(tie, resolve, kinds)] if key != tie.key), None,
                )
                if other is not None:
                    findings.append(_finding(
                        "TIE_DUPLICATE", entry.key,
                        f"{entry.key} ties what {other} already ties once aliases resolve; change or "
                        f"deprecate {other} instead",
                        severity="error",
                    ))
        on_cycle = _cycles(ties.values(), resolve)
        for entry in live:
            if entry.key in on_cycle:
                findings.append(_finding(
                    "TIE_CYCLE", entry.key,
                    f"{entry.key} closes a cycle of {ties[entry.key].kind} ties; a widened search follows "
                    "each category once",
                ))
        findings.extend(self._unknown_categories(root, [ties[entry.key] for entry in live], resolve))
        return findings

    def _unknown_categories(
        self, root: Path, ties: Sequence[_Tie], resolve: Callable[[str], str],
    ) -> list[dict[str, str]]:
        from . import semantic_language_registry

        language = semantic_language_registry.load_registry(root)
        counts: dict[str, int | None] = {}
        findings = []
        for tie in ties:
            for category in (tie.source, tie.target):
                if language.resolve_category(category).definition is not None:
                    continue
                key = resolve(category)
                if key not in counts:
                    counts[key] = _unit_count(root, [key])
                if counts[key] == 0:
                    findings.append(_finding(
                        "TIE_CATEGORY_UNKNOWN", tie.key,
                        f"{category} is not a registered category and no line carries it yet, so the tie "
                        "adds nothing through it until one does",
                    ))
        return findings

    def inspect_view(
        self, vault_root: Path, spec: registry.RegistrySpec, snapshot: registry.Snapshot,
        domain: str | None,
    ) -> tuple[list[registry.Entry], dict[str, dict[str, Any]], list[dict[str, str]]]:
        """Every tie, each proposed one with the count of units it would add, and alias duplicates."""
        if domain is not None:
            raise registry.RegistryError(f"INVALID_REGISTRY_ARGUMENT: {NAME} inspect takes no domain")
        root = Path(vault_root)
        entries = list(snapshot.entries.values())
        resolve = _resolver(root)
        kinds = _kinds()
        ties = [_tie(entry, kinds) for entry in entries]
        marks: dict[str, dict[str, Any]] = {}
        for tie in ties:
            if tie.active and tie.review == PROPOSED:
                found = would_add(root, tie.key, snapshot=snapshot, shown=0)
                marks[tie.key] = {"would_add": {"count": found["count"]} if "count" in found else found}
        return entries, marks, _alias_duplicates(ties, resolve, kinds)

    def reply_extra(
        self, vault_root: Path, spec: registry.RegistrySpec, candidate: Any,
        touched: Mapping[str, registry.Entry],
    ) -> dict[str, Any]:
        """`would_add` for each proposed tie a preview or a save touches.

        It never raises: a save calls it after its commit, so a count that cannot run says why
        beside the committed save instead of turning it into an error.
        """
        try:
            entries = self.entries(candidate)
            keys = [
                key for key in touched
                if key in entries and entries[key].status == "active"
                and entries[key].attributes.get("review") == PROPOSED
            ]
        except Exception as error:  # noqa: BLE001 — every touched tie's count is then unknown
            return {"would_add": {key: _unavailable(error) for key in touched}} if touched else {}
        snapshot_entries = MappingProxyType(dict(entries))
        found: dict[str, dict[str, Any]] = {}
        for key in keys:
            try:
                found[key] = would_add(Path(vault_root), key, entries=snapshot_entries)
            except Exception as error:  # noqa: BLE001 — the count is unknown, never zero
                found[key] = _unavailable(error)
        return {"would_add": found} if found else {}


def _alias_duplicates(
    ties: Sequence[_Tie], resolve: Callable[[str], str], kinds: Mapping[str, registry.Entry],
) -> list[dict[str, str]]:
    seen: dict[tuple[str, Any], str] = {}
    findings = []
    for tie in ties:
        if not tie.active:
            continue
        identity = _identity(tie, resolve, kinds)
        if identity in seen:
            findings.append(_finding(
                "TIE_ALIAS_DUPLICATE", tie.key,
                f"{tie.key} and {seen[identity]} tie the same categories once aliases resolve; a widened "
                f"search uses them once, so deprecate one",
            ))
        else:
            seen[identity] = tie.key
    return findings


SPEC: registry.RegistrySpec = registry.RegistrySpec(
    name=NAME,
    stem=NAME,
    overlay=registry_path,
    adapter=_Adapter(PACK, lambda: SPEC, _check),
    # nosemgrep: ep-word-set -- the entry fields of the category-ties schema
    fields=frozenset({"description", "status", "attributes"}),
    # nosemgrep: ep-word-set -- the category-ties schema fixes these attribute names
    attributes=frozenset({"tie_kind", "from", "to", "review"}),
    # A tie keeps what it ties; another pair is another tie. `review` changes by the review rules.
    # nosemgrep: ep-word-set -- the same schema attributes, fixed once saved
    immutable=frozenset({"attributes.tie_kind", "attributes.from", "attributes.to"}),
    usage=_no_page_usage("no page names a tie key"),
    usage_per_instance=True,
    summarize_keys=False,
    # A tie names categories, which may be the vault's own words: its table takes the raw-registry
    # authority that a domain tie's does.
    cross_registry=True,
    # A tie widens a search at request time only; no page's rows read it.
    page_input=False,
)


# --------------------------------------------------------------------------- #
# Expansion
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Expansion:
    """The categories a widened search covers: the asked ones, then the ones ties add."""

    #: The asked categories after alias resolution, in request order.
    asked: tuple[str, ...]
    #: The categories ties add, by depth then key, after the cut.
    added: tuple[str, ...] = ()
    #: For each added category, the reason of the first tie that reached it ("a kind of direction").
    reasons: Mapping[str, str] = field(default_factory=dict)
    #: How many tied categories the cut at `MAX_CATEGORIES` left out.
    left_out: int = 0

    @property
    def categories(self) -> tuple[str, ...]:
        return (*self.asked, *self.added)

    def tier(self, categories: Iterable[str]) -> int:
        """`EXACT_TIER` when a unit's categories hold an asked one, else `RELATED_TIER`."""
        asked = set(self.asked)
        return EXACT_TIER if any(category in asked for category in categories) else RELATED_TIER

    def reason(self, categories: Sequence[str]) -> str | None:
        """Why a related unit was added: the reason of its first added category; None for an exact one."""
        if self.tier(categories) == EXACT_TIER:
            return None
        return next((self.reasons[category] for category in categories if category in self.reasons), None)

    def digest(self) -> str:
        """What decides the widened list's tiers, so a tie saved between pages changes the list."""
        raw = json.dumps([self.asked, self.added, sorted(self.reasons.items())], ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _active_ties(entries: Mapping[str, registry.Entry], *, include_proposed: bool) -> list[_Tie]:
    out = []
    kinds = _kinds()
    for entry in entries.values():
        try:
            tie = _tie(entry, kinds)
        except registry.RegistryError:
            continue
        if tie.active and (tie.review == ACCEPTED or (include_proposed and tie.review == PROPOSED)):
            out.append(tie)
    return out


def _walk(
    ties: Sequence[_Tie], asked: Sequence[str], resolve: Callable[[str], str],
) -> Expansion:
    """The expansion of `asked` over `ties` (D4): each tie kind followed by its own direction and reach."""
    kinds = _kinds()
    wanted = tuple(dict.fromkeys(resolve(category) for category in asked))
    # Each candidate keeps its first reach: (depth, asked position, kind key, tie key) orders them.
    reached: dict[str, tuple[int, int, str, str, str]] = {}

    def offer(category: str, depth: int, position: int, kind: str, tie_key: str) -> None:
        rank = (depth, position, kind, tie_key, f"{kinds[kind].label} {wanted[position]}")
        if category not in wanted and (category not in reached or rank < reached[category]):
            reached[category] = rank

    by_kind: dict[str, list[_Tie]] = {}
    for tie in ties:
        if tie.kind in kinds:
            by_kind.setdefault(tie.kind, []).append(tie)
    for kind, kind_ties in sorted(by_kind.items()):
        attributes = kinds[kind].attributes
        direction, reach = attributes.get("direction"), attributes.get("reach")
        if direction == DIRECTED and reach == TRANSITIVE:
            # Narrower categories reach a broader one: walk from the asked category to its narrower kinds.
            narrower: dict[str, list[tuple[str, str]]] = {}
            for tie in sorted(kind_ties, key=lambda item: item.key):
                narrower.setdefault(resolve(tie.target), []).append((resolve(tie.source), tie.key))
            for position, start in enumerate(wanted):
                seen, frontier, depth = {start}, [start], 0
                while frontier:
                    depth += 1
                    following = []
                    for node in frontier:
                        for child, tie_key in narrower.get(node, ()):
                            if child not in seen:
                                seen.add(child)
                                following.append(child)
                                offer(child, depth, position, kind, tie_key)
                    frontier = following
        elif direction == SYMMETRIC and reach == ONE_STEP:
            for tie in sorted(kind_ties, key=lambda item: item.key):
                ends = (resolve(tie.source), resolve(tie.target))
                for position, start in enumerate(wanted):
                    if start in ends:
                        offer(ends[1] if ends[0] == start else ends[0], 1, position, kind, tie.key)
    ordered = sorted(reached, key=lambda category: (reached[category][0], category))
    room = max(0, MAX_CATEGORIES - len(wanted))
    kept = tuple(ordered[:room])
    return Expansion(
        asked=wanted,
        added=kept,
        reasons=MappingProxyType({category: reached[category][4] for category in kept}),
        left_out=len(ordered) - len(kept),
    )


def expand_categories(
    vault_root: Path, asked: Sequence[str], *, include_proposed: bool = False,
    entries: Mapping[str, registry.Entry] | None = None,
) -> Expansion:
    """The categories a widened search for `asked` covers, from the vault's active ties.

    Only accepted ties count, unless `include_proposed` (a measurement over proposed ties too).
    Every category resolves through the vault's category aliases. `entries` replaces the vault's
    ties with these, as a preview does. This is the one expansion every reader of ties calls.
    """
    root = Path(vault_root)
    if entries is None:
        entries = registry.load(SPEC, root).entries
    return _walk(_active_ties(entries, include_proposed=include_proposed), asked, _resolver(root))


# --------------------------------------------------------------------------- #
# The units a proposed tie would add
# --------------------------------------------------------------------------- #


def _listed(
    vault_root: Path, categories: Sequence[str], filters: Mapping[str, Any] | None, *, shown: int,
) -> tuple[int, list[dict[str, Any]]]:
    """The exact count of the caller's units in `categories` that pass `filters`, and the first `shown`."""
    from . import commands
    from . import unit_listing as unit_listing_module

    with unit_listing_module.requested(whole=True):
        result = commands.op_find(
            Path(vault_root), query="", categories=list(categories),
            filters=None if filters is None else dict(filters), result_level="unit", mode="keyword",
            graph=False, limit=max(1, shown), detail="full",
        )
    envelope = result if isinstance(result, dict) else {"hits": result}
    hits = [hit for hit in envelope.get("hits") or () if isinstance(hit, dict) and hit.get("unit_ref")]
    if not isinstance(envelope.get("total"), int) or not envelope.get("total_exact", False):
        raise registry.RegistryError("COUNT_UNAVAILABLE: the complete list did not run")
    return int(envelope["total"]), hits[:shown]


def _unit_count(vault_root: Path, categories: Sequence[str]) -> int | None:
    try:
        return _listed(vault_root, categories, None, shown=0)[0]
    except Exception:  # noqa: BLE001 — a count that cannot run is unknown, never zero
        return None


def _unavailable(error: Exception) -> dict[str, Any]:
    """A count that could not run, with the code of what stopped it."""
    code = str(error).partition(":")[0]
    # Only a code travels: an exception's message may name what the caller cannot see.
    return {"available": False, "reason": code if re.fullmatch(r"[A-Z][A-Z0-9_]+", code) else type(error).__name__}


def would_add(
    vault_root: Path, key: str, *, entries: Mapping[str, registry.Entry] | None = None,
    snapshot: registry.Snapshot | None = None, shown: int = WOULD_ADD_SHOWN,
) -> dict[str, Any]:
    """How many units the tie `key` would add to an exact search, and the first `shown` of them.

    A directed tie adds the units in `from`, or in its accepted narrower kinds, that do not carry
    `to`. A symmetric tie adds the units of either end that do not carry the other. The count comes
    from the complete list, so it is exact; a count that cannot run says why instead of a number.
    """
    root = Path(vault_root)
    if entries is None:
        entries = (snapshot or registry.load(SPEC, root)).entries
    tie = _tie(entries[key])
    resolve = _resolver(root)
    source, target = resolve(tie.source), resolve(tie.target)
    if _symmetric(tie.kind):
        categories = [source, target]
        both = {"$and": [{"unit.category": {"$eq": source}}, {"unit.category": {"$eq": target}}]}
        filters: dict[str, Any] = {"$not": both}
    else:
        same_kind = [other for other in _active_ties(entries, include_proposed=False) if other.kind == tie.kind]
        categories = list(_walk(same_kind, [source], resolve).categories)
        filters = {"unit.category": {"$ne": target}}
    try:
        count, hits = _listed(root, categories, filters, shown=shown)
    except Exception as error:  # noqa: BLE001 — the preview says the count is unknown, never zero
        return _unavailable(error)
    return {
        "count": count,
        **({"units": [
            {"page": hit.get("parent_title") or hit.get("parent_path"), "unit": hit["unit_ref"],
             "text": hit.get("content")}
            for hit in hits
        ]} if shown else {}),
    }

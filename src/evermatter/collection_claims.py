"""Deterministic routing over audience-filtered collection claims.

Both sides of the comparison -- a collection's claims and an observation's
terms -- are reduced the same way before they meet: compatibility-normalised,
split into words, stripped of closed-class function words and navigation glue
(`structure_promotion._STOPWORDS`) and folded to one inflection
(`vocabulary_fold.fold_term`). None of it changes authored storage; it decides
only which spellings count as the same term.

Two questions, two functions. `route_page` says where a saved page belongs,
and only a collection's declaration (`claims.match`) can say that: shared words
never do. `route_turn` finds a collection for a turn, which has words and no
facets: a wrong lead there is context for one answer, and nothing is filed
from it.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from . import unicode_forms
from .context_refs import parse_ref
from .structure_promotion import _is_term, _terms
from .text_scripts import is_scriptio_continua
from .vocabulary_fold import fold_term

MIN_CLAIM_COVERAGE = 2  # PROVISIONAL
MAX_MATCHED_TERMS = 6
#: Page facets a `claims.match` predicate may test (see structured_collections).
MATCH_KEYS = ("type", "category", "project", "tags")

_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")

#: A layer type says where a page lives -- an Evidence sidecar is `type:
#: source` -- not what it is about. It can hold a declaration that lists it, and
#: it never counts as another value.
LAYER_TYPES = frozenset({"source"})


@dataclass(frozen=True, slots=True)
class RoutingTarget:
    collection: str
    title: str
    claims: frozenset[str]
    natural_key: tuple[str, ...]
    natural_key_types: tuple[str, ...] = ()
    natural_key_values: frozenset[str] = frozenset()
    #: The part of `claims` that the manifest itself lists, without its rows' values.
    declared: frozenset[str] = frozenset()
    #: Folded `claims.match` predicates: every key must hold, any value may match.
    match: Mapping[str, frozenset[str]] = field(default_factory=dict)
    #: `capture.method` as the author wrote it; unresolved here, because only a delivery needs the page.
    capture_method: str | None = None


def normalize_text(value: object) -> str:
    """Normalize claim-bearing text without changing its authored storage."""
    return unicode_forms.normalize("NFKC", str(value)).strip().casefold()


def normalize_terms(values: Iterable[object]) -> frozenset[str]:
    """Return comparable claim terms: normalised, function words dropped, folded.

    The folded token passes the same filter `_terms` applies to raw tokens, so
    normalising stored terms again returns them unchanged.
    """
    out: set[str] = set()
    for token in _terms(normalize_text(value) for value in values):
        folded = fold_term(token)
        if _is_term(folded):
            out.add(folded)
    return frozenset(out)


def _unspaced(term: str) -> bool:
    return all(map(is_scriptio_continua, term))


def matched_claims(observed: frozenset[str], claims: frozenset[str]) -> frozenset[str]:
    """The claim terms an observation holds: equal terms, and an unspaced claim
    written inside a longer unspaced term (`空調` in `空調機`).

    Japanese joins words into compounds without a space, so the observation's
    term can be a compound that holds the claim. Only there: in a spaced
    script a claim inside a longer word is a fragment, not the word.
    """
    return _matched_in(observed, _compounds(observed), claims)


def _compounds(observed: frozenset[str]) -> tuple[str, ...]:
    """The observation's unspaced terms, which may hold an unspaced claim inside them."""
    return tuple(term for term in observed if _unspaced(term))


def _matched_in(
    observed: frozenset[str], compounds: tuple[str, ...], claims: frozenset[str]
) -> frozenset[str]:
    """`matched_claims` with the observation's compounds found once for every target."""
    matched = observed & claims
    if not compounds:
        return matched
    return matched | frozenset(
        claim
        for claim in claims - matched
        if _unspaced(claim) and any(claim in term for term in compounds)
    )


def fold_value(value: object) -> str:
    """One whole facet or predicate value as a comparison key."""
    return fold_term(normalize_text(value))


def normalize_match(values: Mapping[str, Iterable[object]] | None) -> dict[str, frozenset[str]]:
    """Fold declared predicates, or observed facets, into comparable value sets."""
    out: dict[str, frozenset[str]] = {}
    for key in MATCH_KEYS:
        raw = (values or {}).get(key)
        if raw is None:
            continue
        items = [raw] if isinstance(raw, (str, bytes)) else list(raw)
        folded = frozenset(
            text for item in items if type(item) in {str, int, float, bool}
            if (text := fold_value(item))
        )
        if folded:
            out[key] = folded
    return out


def held_predicates(
    match: Mapping[str, frozenset[str]], facets: Mapping[str, frozenset[str]]
) -> list[str]:
    """`key:value` evidence for each predicate of a folded `match` that the page holds, by key.

    `route_page` never names a collection of whose `match` the page holds nothing.
    """
    evidence: list[str] = []
    for key, allowed in sorted(match.items()):
        hits = sorted(facets.get(key, frozenset()) & allowed)
        if hits:
            evidence.append(f"{key}:{hits[0]}")
    return evidence


def silent_on_the_rest(
    target: RoutingTarget, facets: Mapping[str, frozenset[str]]
) -> bool:
    """Whether the page carries no value for any declared key that it does not hold.

    A page that states another project, category, type or tag has said that it is
    something else; one that states nothing may have lost the field.
    """
    for key, allowed in target.match.items():
        stated = facets.get(key, frozenset())
        other = stated - LAYER_TYPES if key == "type" else stated
        if other and not stated & allowed:
            return False
    return True


def _matches_type(value: str, kind: str) -> bool:
    text = normalize_text(value)
    if kind == "date":
        try:
            dt.date.fromisoformat(text)
        except ValueError:
            return False
        return True
    if kind == "datetime":
        try:
            dt.datetime.fromisoformat(
                f"{text[:-1]}+00:00" if text.endswith("z") else text
            )
        except ValueError:
            return False
        return True
    if kind == "link":
        return (
            (text.startswith("[[") and text.endswith("]]"))
            or parse_ref(text) is not None
            or text.startswith("https://")
            or text.startswith("http://")
        )
    if kind in {"integer", "number"}:
        return _NUMBER.fullmatch(text) is not None
    if kind == "boolean":
        return text.casefold() in {"true", "false"}
    return False


def _names_a_row(raw_terms: Sequence[str], target: RoutingTarget) -> bool:
    """Whether a word is the key of one of the collection's rows, or has the form of one."""
    observed = {normalize_text(value) for value in target.natural_key_values}
    return any(
        normalize_text(value) in observed
        or any(_matches_type(value, kind) for kind in target.natural_key_types)
        for value in raw_terms
    )


def _claim_document_frequency(
    claim_sets: Iterable[frozenset[str]],
) -> Counter[str]:
    """Count how many of this call's targets declare each claim term.

    The population is exactly the targets `route_turn` was asked to choose among --
    the live set of active Records collections at call time. That is a real,
    per-call corpus statistic, not a fixed list: a term every collection
    declares says nothing about which one an observation belongs to, while a
    term only a minority declare is meaningful evidence for its collection.
    """
    frequency: Counter[str] = Counter()
    for claims in claim_sets:
        frequency.update(claims)
    return frequency


def _distinctive_matched_terms(
    matched: frozenset[str], frequency: Counter[str], total_targets: int
) -> frozenset[str]:
    """Matched terms not shared by a majority of this call's routing targets."""
    # A singleton has no comparative population. With multiple targets, a
    # term shared by more than half cannot distinguish the collection.
    ceiling = max(1, total_targets // 2)
    return frozenset(term for term in matched if frequency[term] <= ceiling)


@dataclass(frozen=True, slots=True)
class RoutingCorpus:
    """Routing targets with each one's claims normalised once.

    `route_page` needs the normalised claims for every page, and they depend
    only on the targets. A caller that routes many pages against one set of
    targets builds this once and passes it in place of the targets. It iterates
    as its targets.
    """

    targets: tuple[RoutingTarget, ...]
    claims: tuple[frozenset[str], ...]
    declared: tuple[frozenset[str], ...]

    @classmethod
    def of(cls, targets: Iterable[RoutingTarget]) -> RoutingCorpus:
        if isinstance(targets, RoutingCorpus):
            return targets
        listed = tuple(targets)
        return cls(
            listed,
            tuple(normalize_terms(target.claims) for target in listed),
            tuple(normalize_terms(target.declared) for target in listed),
        )

    def __iter__(self) -> Iterator[RoutingTarget]:
        return iter(self.targets)

    def __len__(self) -> int:
        return len(self.targets)


def route_page(
    terms: Iterable[str],
    facets: Mapping[str, Iterable[object]] | None,
    targets: Iterable[RoutingTarget] | RoutingCorpus,
) -> dict[str, object] | None:
    """The one collection whose declaration a saved page satisfies, else None.

    A collection whose whole `match` holds wins as `strong`, with its
    `matched_predicates`. Without one, a collection whose `match` the page holds
    in part wins as `moderate`, when the page is silent about every other
    declared key and shares `MIN_CLAIM_COVERAGE` words that the manifest itself
    lists. Either way more predicates held rank first, then more shared claim
    words, and a tie is silent. A collection that declares no `match` is never
    named, so a page with no facets gets no route.
    """
    normalized = normalize_terms(str(value) for value in terms)
    compounds = _compounds(normalized)
    observed = normalize_match(facets)
    whole: list[tuple[RoutingTarget, list[str], frozenset[str]]] = []
    part: list[tuple[RoutingTarget, list[str], frozenset[str]]] = []
    corpus = RoutingCorpus.of(targets)
    for target, claims, declared in zip(
        corpus.targets, corpus.claims, corpus.declared, strict=True
    ):
        held = held_predicates(target.match, observed)
        if not held:
            continue
        matched = _matched_in(normalized, compounds, claims)
        if len(held) == len(target.match):
            whole.append((target, held, matched))
        elif (
            silent_on_the_rest(target, observed)
            and len(_matched_in(normalized, compounds, declared)) >= MIN_CLAIM_COVERAGE
        ):
            part.append((target, held, matched))
    ranked = sorted(
        whole or part,
        key=lambda row: (-len(row[1]), -len(row[2]), row[0].collection),
    )
    if not ranked:
        return None
    if len(ranked) > 1 and [len(value) for value in ranked[0][1:]] == [
        len(value) for value in ranked[1][1:]
    ]:
        return None
    target, held, matched = ranked[0]
    return _advisory(target, matched, held if whole else None)


def route_turn(
    terms: Iterable[str], targets: Iterable[RoutingTarget]
) -> dict[str, object] | None:
    """The one collection whose claims a turn's words cover most, else None.

    The winner needs `MIN_CLAIM_COVERAGE` words, no tie, and a subject signal:
    a row's key or the collection's title in the turn, or a matched word that
    few of these collections claim.
    """
    raw_terms = [str(value) for value in terms]
    normalized = normalize_terms(raw_terms)
    compounds = _compounds(normalized)
    claimed = [(target, normalize_terms(target.claims)) for target in targets]
    ranked = sorted(
        ((target, _matched_in(normalized, compounds, claims)) for target, claims in claimed),
        key=lambda row: (-len(row[1]), row[0].collection),
    )
    if not ranked or len(ranked[0][1]) < MIN_CLAIM_COVERAGE:
        return None
    if len(ranked) > 1 and len(ranked[0][1]) == len(ranked[1][1]):
        return None
    target, matched = ranked[0]
    frequency = _claim_document_frequency(claims for _target, claims in claimed)
    if not (
        _names_a_row(raw_terms, target)
        or normalize_text(target.title) in normalized
        or _distinctive_matched_terms(matched, frequency, len(claimed))
    ):
        return None
    return _advisory(target, matched, None)


def _advisory(
    target: RoutingTarget, matched: frozenset[str], predicates: list[str] | None
) -> dict[str, object]:
    """One route; only a whole declaration is `strong` and carries its predicates."""
    return {
        "collection": target.collection,
        "title": target.title,
        "matched_terms": sorted(matched)[:MAX_MATCHED_TERMS],
        **({"matched_predicates": predicates} if predicates is not None else {}),
        "natural_key": list(target.natural_key),
        "strength": "strong" if predicates is not None else "moderate",
    }

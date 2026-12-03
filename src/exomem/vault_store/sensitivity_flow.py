"""Calculate effective classes from the canonical citation snapshot in bounded slices."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum, auto

from . import derivation, lineage_bindings, page_lifetimes, page_sensitivity


@dataclass(frozen=True, slots=True)
class Page:
    version: page_lifetimes.Stamp
    own: frozenset[str] = frozenset()
    floor: frozenset[str] = frozenset()
    mask: frozenset[str] = frozenset()
    unresolved: bool = False


class _Proof(Enum):
    """Why a canonical input supplies no classes yet."""

    UNRESOLVED = auto()
    PENDING = auto()


@dataclass(slots=True)
class _Classes:
    effective: set[str] = field(default_factory=set)
    inherited: set[str] = field(default_factory=set)
    missing_proof: set[_Proof] = field(default_factory=set)


class Flow:
    """Work owned by the derivation thread for one coherent, frozen lineage snapshot.

    The caller supplies canonical pages in the affected set, their stable bindings and
    class proofs for sources outside the set. Omit a boundary source whose proof still
    waits. Restart can recalculate from the committed intent.
    """

    def __init__(
        self, pages: Mapping[str, Page], bindings: Iterable[lineage_bindings.Binding],
        boundary: Mapping[str, page_sensitivity.SourceProof],
    ) -> None:
        self._pages = pages
        self._classes: dict[str, _Classes] = {}
        self._steps = self._calculate(bindings, boundary)
        self._done = False

    def advance(self) -> bool:
        """Run one slice. True when every affected page has a result."""
        for _ in range(derivation.BATCH_PAGES):
            if next(self._steps, False) is False:
                self._done = True
                break
        return self._done

    def results(self, identities: Sequence[str]) -> tuple[page_sensitivity.Result, ...]:
        """Take one output slice. Sources with unfinished proof keep their dependents pending."""
        if not self._done:
            raise ValueError("Effective class calculation is still pending.")
        if len(identities) > derivation.BATCH_PAGES:
            raise ValueError("A sensitivity result batch exceeds the store's page limit.")
        return tuple(self._result(identity) for identity in identities
                     if _Proof.PENDING not in self._classes[identity].missing_proof)

    def _result(self, identity: str) -> page_sensitivity.Result:
        page = self._pages[identity]
        got = self._classes[identity]
        classes = None if page.version.path is None or got.missing_proof else page_sensitivity.Classes(
            frozenset(got.effective), frozenset(got.inherited),
        )
        return page_sensitivity.Result(page.version, classes)

    def _calculate(
        self, bindings: Iterable[lineage_bindings.Binding], boundary: Mapping[str, page_sensitivity.SourceProof],
    ) -> Iterator[bool]:
        reverse: dict[str, set[str]] = defaultdict(set)
        facts: deque[tuple[str, str | _Proof]] = deque()
        for identity, page in self._pages.items():
            if page.version.identity != identity:
                raise ValueError("A sensitivity input must name its canonical page identity.")
            state = self._classes[identity] = _Classes()
            if page.version.path is not None:
                if page.unresolved:
                    state.missing_proof.add(_Proof.UNRESOLVED)
                    facts.append((identity, _Proof.UNRESOLVED))
                for key in page.own:
                    state.effective.add(key)
                    facts.append((identity, key))
                    yield True
                for key in page.floor:
                    if key not in state.effective and key not in page.mask:
                        state.effective.add(key)
                        facts.append((identity, key))
                    yield True
            yield True
        for binding in bindings:
            dependent = self._pages.get(binding.dependent)
            # A claim with no authorized target contributes nothing. An ambiguous claim leaves its page
            # unresolved, as a legacy claim, which has no binding, does through the page's own input.
            if dependent is None or dependent.version.path is None or binding.target is None:
                pass
            elif binding.target == lineage_bindings.AMBIGUOUS:
                self._classes[binding.dependent].missing_proof.add(_Proof.UNRESOLVED)
                facts.append((binding.dependent, _Proof.UNRESOLVED))
            else:
                reverse[binding.target].add(binding.dependent)
            yield True
        for source in reverse:
            if source not in self._pages:
                proof = boundary.get(source)
                if proof is None:
                    facts.append((source, _Proof.PENDING))
                elif proof.version.identity != source:
                    raise ValueError("A sensitivity source proof must name its canonical page identity.")
                elif proof.effective is None:
                    facts.append((source, _Proof.UNRESOLVED))
                else:
                    for key in proof.effective:
                        facts.append((source, key))
                        yield True
            yield True

        # Propagate each class or proof state once per page. Cycles gain no class without a seed.
        while facts:
            source, fact = facts.popleft()
            yield True
            for dependent in reverse.get(source, ()):
                state = self._classes[dependent]
                if isinstance(fact, _Proof):
                    if fact not in state.missing_proof:
                        state.missing_proof.add(fact)
                        facts.append((dependent, fact))
                else:
                    state.inherited.add(fact)
                    if fact not in state.effective and fact not in self._pages[dependent].mask:
                        state.effective.add(fact)
                        facts.append((dependent, fact))
                yield True

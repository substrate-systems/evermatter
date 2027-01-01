"""One domain profile page that builds on another makes its domain a child of the other page's domain.

A profile inherits by its domain's `parent` in the domain registry. The owner says it on the page, with a relation
whose definition declares `nests_domain`; the save that leaves the page so writes the parent in the same commit. A
domain that has another parent keeps it, a loop is never written, and a caller who may not change the registry still
saves the page. The reply names each of these.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import access, note_types, registry_history, source_taxonomy, vault, vocabulary_resolution
from .vocabulary import instances
from .vocabulary import registry as vocabulary_registry

if TYPE_CHECKING:
    from .semantic_contract import SemanticCorpusContext

BEHAVIOUR = "nests_domain"


@dataclass(frozen=True, slots=True)
class Parents:
    """The registry writes the batch takes besides its own, and what the reply says."""

    writes: tuple[vault.PlannedWrite, ...] = ()
    notes: tuple[str, ...] = ()


def edges(corpus: SemanticCorpusContext | None, path: str, *, created: bool = False) -> list[tuple[str, str]]:
    """The (narrower page, broader page) pairs of live profile pages that the page at `path` states.

    With `created`, also those that other pages already stated about it, which named no page until now. Only a
    relation between pages counts: one line that refines another line says nothing about the domains. A page that the
    writer may not see counts as a page that is not there.
    """
    from . import semantic_contract

    page = None if corpus is None else corpus.pages.get(path)
    if corpus is None or page is None:
        return []
    outbound, inbound, _ = semantic_contract.writer_view_relations(page, corpus)
    visible = semantic_contract.writer_visible(corpus)
    facts = [*outbound, *(inbound if created else ())]
    pairs = dict.fromkeys(
        (fact.logical_source_path, fact.resolved_target_path.split("#", 1)[0])
        for fact in facts
        if fact.authored
        and fact.resolved_target_path
        and fact.canonical_relation
        and fact.source_kind == fact.target_kind == "file"
        and corpus.registry.has(fact.canonical_relation, BEHAVIOUR)
        and visible(fact.logical_source_path) and visible(fact.resolved_target_path.split("#", 1)[0])
    )
    if not pairs:
        return []
    types = note_types.Basis(corpus.vault_root).reading()

    def profile(page: str) -> bool:
        state = corpus.pages.get(page)
        return state is not None and state.eligible_governed and types.selects(state.page_type, note_types.profile)

    return [(child, parent) for child, parent in pairs if child != parent and profile(child) and profile(parent)]


def plan(
    root: Path,
    corpus: SemanticCorpusContext | None,
    path: str,
    planned: Sequence[vault.PlannedWrite],
    *,
    created: bool = False,
) -> Parents:
    """The parents that the page at `path` gives, as writes for the batch that holds `planned`.

    A batch that already writes the registry (the page's domain is new) keeps its one write of that file, and the
    parent joins its text there, so the plan that owns the write records the bytes that were committed.
    """
    pairs = edges(corpus, path, created=created)
    if not pairs or corpus is None:
        return Parents()
    try:
        spec = instances.select(root, source_taxonomy.KIND_SPEC)
        overlay = spec.overlay(root)
        own = next((write for write in planned if Path(write.path) == overlay), None)
        refusal = _refusal(root, spec)
        if refusal is not None:
            taxonomy = (
                source_taxonomy.taxonomy_of(spec, str(own.content))
                if own is not None else source_taxonomy.load_taxonomy(root)
            )
            return Parents(notes=tuple(
                f"The page is saved, but the domain `{child}` did not get `{parent}` as its parent, because {refusal}. "
                f"To finish, the owner sets `parent: {parent}` on `{child}` in the domain registry."
                for child, parent in _domains(corpus, taxonomy, pairs)
                if parent not in taxonomy.domain_ancestors(child)
            ))
        instances.recheck(root, spec)
        registry = source_taxonomy.open_registry(root, spec)
        before = registry.text if own is None else str(own.content)
        text, notes = before, []
        for child, parent in _domains(corpus, source_taxonomy.taxonomy_of(spec, before), pairs):
            text, note = _with_parent(source_taxonomy.taxonomy_of(spec, text), text, child, parent)
            notes += [note] if note else []
    except (vocabulary_registry.RegistryError, source_taxonomy.TaxonomyError, vault.PathGuardError, OSError) as error:
        return Parents(notes=(
            "The page is saved and builds on another profile, but the domain registry could not be read, so no "
            f"parent was set ({error}). Repair the registry, then save this page again.",
        ))
    if text == before:
        return Parents(notes=tuple(notes))
    if own is None:
        return Parents(registry.writes(text, operation="set-parent")[1], tuple(notes))
    kept = next((write for write in planned if registry_history.keeps(write, spec.stem, root)), None)
    if kept is not None:
        kept.content = registry_history.with_result(str(kept.content), text)
    own.content = text
    return Parents(notes=tuple(notes))


def _domains(
    corpus: SemanticCorpusContext, taxonomy: source_taxonomy.SourceTaxonomy, pairs: Iterable[tuple[str, str]],
) -> Iterator[tuple[str, str]]:
    """The two domains of each pair; a page for no domain, or for several, gives none."""
    for pair in pairs:
        child, parent = (
            vocabulary_resolution.profile_scope(taxonomy, corpus.pages[page].frontmatter.get("topics")).domain
            for page in pair
        )
        if child and parent and child != parent:
            yield child, parent


def _with_parent(taxonomy: source_taxonomy.SourceTaxonomy, text: str, child: str, parent: str) -> tuple[str, str]:
    """`text` with `parent` above `child`, and the sentence for the reply; unchanged when it may not or need not be."""
    if parent in taxonomy.domain_ancestors(child):
        return text, ""
    if child in taxonomy.domain_ancestors(parent):
        return text, (
            f"The domain `{parent}` already builds on `{child}`, so `{child}` did not get it as its parent: that "
            "would be a loop."
        )
    held = source_taxonomy.stated_parent(text, child) or taxonomy.domains[child].parent
    if held is not None:
        return text, (
            f"The domain `{child}` keeps its parent `{held}` and did not get `{parent}`. To change it, set the "
            f"parent of `{child}` in the domain registry."
        )
    try:
        return source_taxonomy.set_parent(text, child, parent), (
            f"The domain `{child}` now has the parent `{parent}`, so its work also gets that domain's profile."
        )
    except vocabulary_registry.RegistryError as error:
        return text, f"The page is saved, but the domain `{child}` did not get `{parent}` as its parent: {error}"


def _refusal(root: Path, spec: vocabulary_registry.RegistrySpec) -> str | None:
    """Why this caller may not change the domain registry here, or None."""
    from .vocabulary import contract
    from .vocabulary_authority import VocabularyAuthority

    relative = spec.overlay(root).relative_to(root).as_posix()
    if (reason := access.writable_reason(root, relative)) is not None:
        return f"the domain registry may not be written ({reason})"
    if (
        contract.queues_for_owner(root) is not None
        or contract.raw_registry_refusal(root, spec) is not None
        or contract.admission_refusal(root, spec) is not None
    ):
        return "only the owner may change the domain registry"
    try:
        instances.select(root, source_taxonomy.KIND_SPEC, spec.instance_id, authoring=True)
    except vocabulary_registry.RegistryError:
        return "the domain registry has no place assigned to it yet"
    if VocabularyAuthority(root).runtime_status().mode != "v1":
        return "a change of the domain registry needs its own approval in this vault"
    return None

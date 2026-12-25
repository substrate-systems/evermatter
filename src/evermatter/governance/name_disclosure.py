"""Whether writing one page's name into another page shows it to a reader that may not read the first.

OpenSpec join-page-visibility-in-the-store, task 6.3. A move's link repair writes the moved page's new
name into each page that links it. A caller reads a page released to it in full as its stored bytes, so a
new name written into such a page reaches every reader of that page, and an excerpt of it may reach a reader
that the page is released to below full. The repair asks `withholder` first
and keeps the old link in a page where the name would reach a reader that may not read the moved page.
The old link still reaches the moved page through its lineage (`move_file.records_lineage`).

The readers of a page are the compiled decision domain (`projections.equivalence_domains`) with full
session grants on the page's own scopes, as `projections.page_reader_states` counts them, that the page is
released to. Both sides take the release floor that the artifact gate uses for a reference in text
(`egress.RELEASE_FLOOR`): a reader reads the page at it or above, and may read the moved page when its
decision for the moved page's scopes, under the same grants, reaches it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import membership, projections
from . import policy as policy_module
from .decisions import decide


def _levels(
    policy: policy_module.Policy, first: frozenset[str], second: frozenset[str], *, granted: Iterable[str] = (),
) -> Iterator[tuple[Any, Any]]:
    """How far each audience of the policy may read a page in the scopes `first` and one in `second`, for each purpose,
    with full session grants on the scopes `granted` besides the policy's own rules and grants."""
    audiences, purposes = projections.equivalence_domains(policy)
    scopes = sorted(granted)
    for audience in audiences:
        grants = (*policy.grants, *(
            projections.synthetic_scope_grant(scope, audience, index, 6) for index, scope in enumerate(scopes)
        ))
        for purpose in purposes:
            yield tuple(
                decide(held, audience=audience, purpose=purpose, policy=policy, active_grants=grants).level
                for held in (first, second)
            )


def same_readers(policy: policy_module.Policy, first: frozenset[str], second: frozenset[str]) -> bool:
    """Whether everybody may read a page in the scopes `first` exactly as far as one in `second`, also with a session
    grant on the scopes of either. Two such pages may hold each other's names."""
    return first == second or all(
        one == other for granted in ((), first, second) for one, other in _levels(policy, first, second, granted=granted)
    )


def opens_to_more(policy: policy_module.Policy, before: frozenset[str], after: frozenset[str]) -> bool:
    """Whether the policy lets somebody read a page further once its scopes are `after` instead of `before`.

    A sensitivity class can do that: a rule may share a scope that takes the pages of a class, and another scope may
    leave them out. Only the rules and grants of the policy count, because a session grant names its scopes itself.
    """
    return before != after and any(later > earlier for earlier, later in _levels(policy, before, after))


def withholder(
    vault_root: Path, target_rel: str, target_frontmatter: Mapping[str, Any] | None, *,
    classes_at: str | None, linking: Iterable[str] = (),
) -> Callable[[str, str], bool] | None:
    """`withholds(rel, text)`: whether the name of `target_rel` written into page `rel`, whose bytes are
    `text`, would reach a reader of `rel` that may not read `target_rel`. None when the policy restricts no
    reader, so every page may take the name.

    `classes_at` is the stored path whose effective sensitivity classes the target holds, None when no
    stored item answers for them. `linking` names the pages the caller will ask about, so their stored
    classes are read in one batch.

    `target_frontmatter` is None when the target's final frontmatter is unknown. A policy that cannot be
    read, a membership that it cannot decide, or that unknown frontmatter withholds: the page keeps a link
    that still resolves, and no name leaves.
    """
    from .. import indexes
    from ..vault import parse_frontmatter
    from .egress import RELEASE_FLOOR

    root = Path(vault_root)
    compiled = policy_module.load(root)
    if compiled.empty:
        return None
    if target_frontmatter is None:
        return lambda _rel, _text: True
    if compiled.blocked:
        return lambda _rel, _text: True
    membership.prefetch_classes(root, [*([classes_at] if classes_at is not None else []), *linking], compiled)
    target_classes = None if classes_at is None else membership.effective_classes(root, classes_at, compiled)
    try:
        target = membership.prospective_scopes(
            root, target_rel, target_frontmatter, classes=target_classes, policy=compiled,
        )
    except membership.MembershipUnresolved:
        return lambda _rel, _text: True
    # Decisions grow with the distinct scope sets of the linking pages, not with the pages.
    decided: dict[frozenset[str], bool] = {}

    def reaches_a_reader_that_may_not_read(scopes: frozenset[str]) -> bool:
        return any(
            page >= RELEASE_FLOOR > named
            for named, page in _levels(compiled, target, scopes, granted=scopes)
        )

    def withholds(rel: str, text: str) -> bool:
        # A restricted read of a generated listing omits each entry that names a page the caller may not
        # read (`egress.release_generated_listing`), so the listing keeps the owner's current names.
        if indexes.generated_listing_kind(root, rel) is not None:
            return False
        frontmatter, _body, _block = parse_frontmatter(text)
        try:
            # The rewritten link names the same item, so the linking page keeps its stored classes.
            scopes = membership.prospective_scopes(
                root, rel, frontmatter, classes=membership.effective_classes(root, rel, compiled), policy=compiled,
            )
        except membership.MembershipUnresolved:
            return True
        if scopes not in decided:
            decided[scopes] = reaches_a_reader_that_may_not_read(scopes)
        return decided[scopes]

    return withholds

"""Policy for one app or other audience on a Cloud cell, where it has no effect.

Rules and grants match a caller by its audience. A Cloud cell gives every connected app
the audience ``owner``, and ``default_deny`` never applies to the owner. Policy that names
another audience would therefore look like protection and hold nobody back. A cell refuses
to add such policy, names what it already stores, and leaves every way to withdraw it open.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace

from .. import capabilities, cloud_cell
from .policy import Policy
from .principal import OWNER_AUDIENCE
from .transaction import GovernanceError

CODE = "RULE_WITHOUT_EFFECT_ON_CLOUD"
EXPLANATION = (
    "On Evermatter Cloud every app you connect signs in as you, so a rule for one app has no effect. "
    "To stop one app, disconnect it on Home. An import that it started can still run for up to one hour. "
    "A rule for `owner` closes the pages to all your own apps, this one included."
)
GRANT_EXPLANATION = (
    "On Evermatter Cloud nobody but you signs in to your memory, so a grant for another audience opens nothing."
)


def _entries(policy: Policy) -> Iterator[tuple[str, str, object]]:
    """(kind, id, content) of each entry that no Cloud caller can match. A suspended rule is off everywhere."""
    for rule in policy.rules:
        if rule.audience != OWNER_AUDIENCE and rule.options.get("suspended") is not True:
            yield "rules", rule.id, replace(rule, source="")
    for grant in policy.grants:
        if grant.audience != OWNER_AUDIENCE:
            yield "grants", grant.id, replace(grant, source="")
    for release in policy.release_grants:
        if release.to_audience != OWNER_AUDIENCE:
            yield "grants", release.id, replace(release, source="")
    for scope in policy.scopes.values():
        if scope.default_deny:
            # Only the setting has no effect, so the rest of such a scope may still change.
            yield "default_deny", scope.id, True


def without_effect(policy: Policy) -> dict[str, list[str]]:
    """The ids of the stored entries without effect, by kind; empty on every other deployment."""
    found: dict[str, list[str]] = {}
    if cloud_cell.cloud_mode_enabled():
        for kind, entry_id, _content in _entries(policy):
            found.setdefault(kind, []).append(entry_id)
    return {kind: sorted(ids) for kind, ids in found.items()}


def withdrawal_note(kinds: Iterable[str], *, revocable: bool) -> str:
    """What the owner is told beside the stored entries: that they protect nothing, and how each kind goes away.

    `revocable` says whether this store takes the revocation of a grant; one with published policy does not.
    """
    ways = []
    # OpenAI's list can pause a rule and has no tool for a grant or a scope.
    elsewhere = "in another app connected to this memory, " if capabilities.current_tool_list() == capabilities.OPENAI_LIST else ""
    for kind in kinds:
        if kind == "rules":
            ways.append("suspend the rule")
        elif kind == "default_deny":
            ways.append(f"{elsewhere}propose the scope without `default_deny`")
        elif revocable:
            ways.append(f"{elsewhere}revoke the grant")
        else:
            ways.append(f"{elsewhere}propose the grant's file again for the audience `owner`, with `ceiling: 0` if it has a ceiling")
    return ("These have no effect on Evermatter Cloud: every connected app can still read what you can read. "
            f"To withdraw them: {'; '.join(ways)}.")


def refuse_grant_for(audience: str) -> None:
    """On a Cloud cell, refuse a grant whose audience nobody signs in as."""
    if cloud_cell.cloud_mode_enabled() and audience not in {"", OWNER_AUDIENCE}:
        raise GovernanceError(CODE, f"Nothing was changed. {GRANT_EXPLANATION}")


def refuse_new(
    current: Callable[[], Policy], prospective: Callable[[], Policy], *, made_here: str | None = None
) -> None:
    """On a Cloud cell, refuse a change that adds or alters an entry without effect; stored entries may stay.

    `made_here` is an id that this call made up, so the refusal leaves it out: the caller never saw it.
    """
    if not cloud_cell.cloud_mode_enabled():
        return
    stored = {(kind, entry_id): content for kind, entry_id, content in _entries(current())}
    added: dict[str, list[str]] = {}
    for kind, entry_id, content in _entries(prospective()):
        if stored.get((kind, entry_id)) != content:
            added.setdefault(kind, []).append(entry_id)
    if added:
        reasons = [EXPLANATION] if added.keys() - {"grants"} else []
        reasons += [GRANT_EXPLANATION] if "grants" in added else []
        known = {kind: sorted(set(ids) - {made_here}) for kind, ids in added.items()}
        named = "; ".join(f"{kind}: {', '.join(ids)}" for kind, ids in known.items() if ids)
        raise GovernanceError(CODE, " ".join((
            "Nothing was changed.", *reasons, *([f"Without effect here: {named}."] if named else []))))

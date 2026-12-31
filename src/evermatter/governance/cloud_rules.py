"""Policy for one app or other audience on a Cloud cell, where it has no effect.

Rules and grants match a caller by its audience. A Cloud cell gives every connected app
the audience ``owner``, and ``default_deny`` never applies to the owner. Policy that names
another audience would therefore look like protection and hold nobody back. A cell refuses
to add such policy, names what it already stores, and leaves every way to withdraw it open.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace

from .. import cloud_cell
from .policy import Policy
from .principal import OWNER_AUDIENCE
from .transaction import GovernanceError

CODE = "RULE_WITHOUT_EFFECT_ON_CLOUD"
EXPLANATION = (
    "On Evermatter Cloud every app you connect signs in as you, so a rule for one app has no effect. "
    "To stop one app, disconnect it on Home. A rule for `owner` closes the pages to all your apps."
)
WITHOUT_EFFECT = (
    "These have no effect on Evermatter Cloud: every connected app can still read what you can read. "
    "To withdraw them, suspend the rule, revoke the grant or propose the scope without `default_deny`."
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


def refuse_new(current: Callable[[], Policy], prospective: Callable[[], Policy]) -> None:
    """On a Cloud cell, refuse a change that adds or alters an entry without effect; stored entries may stay."""
    if not cloud_cell.cloud_mode_enabled():
        return
    stored = {(kind, entry_id): content for kind, entry_id, content in _entries(current())}
    added: dict[str, list[str]] = {}
    for kind, entry_id, content in _entries(prospective()):
        if stored.get((kind, entry_id)) != content:
            added.setdefault(kind, []).append(entry_id)
    if added:
        named = "; ".join(f"{kind}: {', '.join(sorted(ids))}" for kind, ids in added.items())
        raise GovernanceError(CODE, f"Nothing was changed. {EXPLANATION} Without effect here: {named}.")

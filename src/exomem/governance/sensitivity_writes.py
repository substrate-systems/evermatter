"""Write-boundary rules for sensitivity classes (OpenSpec propagate-sensitivity-through-derivation, D1).

While a policy selects by class, removing a class can release a page or row to more readers. Only the
unrestricted owner may do that. A fenced connector, a guest or any other audience keeps the classes
it found, on every surface: classify, an edit, a replacement, a revert or a row correction.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from itertools import islice
from pathlib import Path

from .. import sensitivity_classes
from ..vault import FrontmatterError, parse_frontmatter

OWNER_REQUIRED = "SENSITIVITY_OWNER_REQUIRED"
FRONTMATTER_UNREADABLE = "SENSITIVITY_FRONTMATTER_UNREADABLE"
UNTRACKED = "SENSITIVITY_PAGE_UNTRACKED"


class SensitivityWriteRefused(ValueError):
    """A sensitivity rule refused the write; the message starts with its code."""

    @property
    def code(self) -> str:
        return str(self).split(":", 1)[0]


def unrestricted_owner(root: Path) -> bool:
    """The owner with nothing withheld: a fenced owner connector does not count."""
    from . import egress, raw_protection
    from .principal import effective_principal

    who = effective_principal()
    return raw_protection.is_owner(who) and not egress.caller_restricted(root, principal=who)


def class_policy_active(root: Path) -> bool:
    from . import policy

    return bool(policy.load(root).sensitivity_scopes)


def require_owner_for_removal(root: Path, subject: str, removed: Iterable[str]) -> None:
    """Refuse when `removed` names a class and a class policy is active, unless the owner writes."""
    lost = sorted(set(removed))
    if lost and class_policy_active(root) and not unrestricted_owner(root):
        raise SensitivityWriteRefused(
            f"{OWNER_REQUIRED}: removing {', '.join(lost)} from {subject} can release it to more readers "
            "while a policy selects by class, so only the owner can do it. Keep those classes in the write, "
            "or ask the owner to make the change."
        )


def check_page_writes(root: Path, writes: Sequence[tuple[str, str]]) -> None:
    """Check planned Markdown pages, as (path, new text), against their committed classes.

    A page the graph does not index takes no new class, because no dependent would inherit it. While a
    policy selects by class, only the owner removes an own class. A class policy needs the store, so the
    committed bytes come from one pinned store snapshot, read in bounded batches.
    """
    if not writes:
        return
    from ..epistemic_graph import _is_graph_page

    untracked = [(rel, text) for rel, text in writes if not _is_graph_page(rel) and _declared(text)]
    masking = [(rel, text) for rel, text in writes if _masked(text)]
    unreadable = [rel for rel, text in writes if not _readable(text)]
    policy_active = class_policy_active(root)
    restricted = (policy_active or bool(masking) or bool(unreadable)) and not unrestricted_owner(root)
    if restricted and unreadable:
        # No reader can see a class or mask in frontmatter YAML cannot build; it would take effect unchecked
        # once someone repairs the YAML. The owner and system writes (media sidecars) keep the lenient read.
        raise SensitivityWriteRefused(
            f"{FRONTMATTER_UNREADABLE}: the frontmatter of {unreadable[0]} is not YAML this vault can read, "
            "so its sensitivity classes cannot be checked. Fix the frontmatter (each date a real date, every "
            "list closed, no YAML tag it cannot build), then save again."
        )
    guarded = restricted and policy_active
    mask_checked = masking if restricted else []
    checked = writes if guarded else [*untracked, *mask_checked]
    if not checked:
        return
    held = _committed(root, [rel for rel, _text in checked])
    for rel, text in mask_checked:
        # A mask drops an inherited class from the page, so it is checked with or without a class policy:
        # one planted before the owner adds a policy would take effect the moment the policy loads.
        before = held.get(rel)
        added = _masked(text) - (_masked(before.decode("utf-8", "replace")) if before is not None else set())
        if added:
            raise SensitivityWriteRefused(
                f"{OWNER_REQUIRED}: masking {', '.join(sorted(added))} on {rel} can release it to more readers, "
                f"so only the owner can do it. Leave `{sensitivity_classes.MASK_FIELD}` as it was, "
                "or ask the owner to make the change."
            )
    for rel, text in untracked:
        before = held.get(rel)
        gained = _declared(text) - (_declared(before.decode("utf-8", "replace")) if before is not None else set())
        if gained:
            raise SensitivityWriteRefused(
                f"{UNTRACKED}: {rel} is in a folder the graph does not index, so {', '.join(sorted(gained))} "
                "would reach no page that cites it. Save the page in an indexed Knowledge Base folder, "
                "or leave it unclassified."
            )
    if not guarded:
        return
    for rel, text in writes:
        before = held.get(rel)
        if before is not None:
            old = sensitivity_classes.classes_of(_front(before.decode("utf-8", "replace")))
            new = sensitivity_classes.classes_of(_front(text))
            require_owner_for_removal(root, rel, set(old) - set(new))


def _front(text: str) -> dict:
    """A page's frontmatter, or none when YAML cannot build it; only the owner and system writes reach here so."""
    try:
        return parse_frontmatter(text)[0]
    except (ValueError, TypeError, AttributeError, KeyError):
        # YAML's constructors raise each of these: a bad date, `!!timestamp invalid`, `!!bool invalid`.
        return {}


def _readable(text: str) -> bool:
    """Whether YAML builds every value of the page's frontmatter; a page with none is readable."""
    try:
        front, _body, block = parse_frontmatter(text)
    except (ValueError, TypeError, AttributeError, KeyError):
        return False
    if block is None or front:
        return True
    # The lenient parser reads YAML it refuses, or a non-mapping root, as no frontmatter.
    try:
        parse_frontmatter(text, strict=True)
    except FrontmatterError as error:
        return error.code == "DUPLICATE_FRONTMATTER_KEY"
    except (ValueError, TypeError, AttributeError, KeyError):
        return False
    return True


def _masked(text: str) -> set[str]:
    """The classes a page's frontmatter masks."""
    masked = _front(text).get(sensitivity_classes.MASK_FIELD)
    return {str(item) for item in masked} if isinstance(masked, (list, tuple)) else set()


def _declared(text: str) -> set[str]:
    """A page's own and floor classes, as its frontmatter writes them."""
    from .. import page_fields

    front = _front(text)
    floor = front.get(page_fields.INHERITED_SENSITIVITY_FIELD)
    return {*sensitivity_classes.classes_of(front), *(str(item) for item in (floor if isinstance(floor, list) else ()))}


def _committed(root: Path, rels: Iterable[str]) -> dict[str, bytes]:
    """The committed bytes of the pages the store holds; a file vault holds them on disk."""
    from ..vault_store import mode, read

    if not mode.store_mode_active(root):
        found: dict[str, bytes] = {}
        for rel in dict.fromkeys(rels):
            try:
                found[rel] = (root / rel).read_bytes()
            except OSError:
                continue
        return found
    held: dict[str, bytes] = {}
    with read.snapshot(root) as view:
        paths = iter(dict.fromkeys(rels))
        while batch := list(islice(paths, read.KEYS_PER_QUERY)):
            held.update(view.bodies(batch))
    return held


#: The one line a read adds when it releases a page with classes. It names no class, so it tells a reader
#: nothing the page itself does not, and it tells the next write how to carry the classes over.
SOURCES_PROMPT = "If a write uses this page, name it in that write's `sources`."


def holds_classes(root: Path, rel: str, frontmatter: dict, content_hash: str | None) -> bool:
    """Whether a released page holds any effective class: its own, its floor less its mask, or inherited ones.

    Inherited classes come from the store's proof for this exact representation. A page the store cannot prove
    counts as holding classes, because a missing prompt would let the next write drop them.
    """
    from ..vault_store import mode, sensitivity_legacy
    from . import membership

    if sensitivity_legacy.authored_classes(root, frontmatter):
        return True
    if content_hash is None or not mode.store_mode_active(root):
        # Only the store derives inherited classes; a file vault has none beyond the page's own fields.
        return False
    try:
        proof = membership.sensitivity_proofs(root, {rel: content_hash}).get(rel)
    except membership.MembershipUnresolved:
        return True
    return proof is None or bool(proof.classes.effective)


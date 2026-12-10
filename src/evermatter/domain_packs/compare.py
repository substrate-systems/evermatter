"""The three-way comparison of one part (design D9, task 5.1): what upgrade does with a part, from three hashes alone.

B is the base as installed, C the user's part now and N the new version's part. Each is a canonical hash. The pack's
text and the page as the vault stores it can spell one part two ways, so B and N are sets of the spellings that count
as the same text. Whether a collection change can then be applied is no part of this rule: the guarded revise's own
dry run decides that, after this rule has said ``apply``.
"""

from __future__ import annotations

# What upgrade does with a part. A closed contract that the upgrade run implements, not a vault vocabulary.
KEEP, APPLY, REBASE, HOLD, LEAVE_DELETED = "keep", "apply", "rebase", "hold", "leave_deleted"
# Why a part is held after an upgrade, as a part's record and its review item name it. The switch rule's own reason for
# a mapped collection with blocking differences is ``switch.BLOCKING``.
EDITED, DELETED, MAPPED_CHANGED, REVISE_REFUSED, NEEDS_NEW_COLLECTION = (
    "edited_by_you", "deleted_by_you", "mapped_part_changed", "revise_refused", "needs_new_collection")


def decide(bases: frozenset[str], current: str | None, new: frozenset[str], *, mapped: bool = False) -> str:
    """The row of the design's table that holds for a part.

    ``bases`` are the spellings of B, ``current`` is C (None when the user deleted the part) and ``new`` the spellings of N.
    A mapped part is never applied: it keeps its state when N equals B and is held otherwise.
    """
    pack_unchanged = bool(bases & new)
    if mapped:
        return KEEP if pack_unchanged else HOLD
    if current is None:
        return LEAVE_DELETED if pack_unchanged else HOLD
    if pack_unchanged:
        return KEEP
    if current in bases:
        return APPLY
    if current in new:
        return REBASE
    return HOLD

"""The save notices of a compact recall: they say less than elsewhere, and give way to what the turn reached.

A recall that fits a size carries the `unsettled_writes` block and the `save_notice` beside its answer. Both come from
here, once: `RecallNotices.room` measures the text that `RecallNotices.send` puts in the reply, also for the case in which
the transport's last login check withholds the saves' names.

`save_notice` gives a save's title with its reference and its refusal, and the block then gives that reference's redeem
call. For a save that the notice does not name (a queued one, one beyond the notice's limit, every one in Cloud) the
block gives all of it, so a title never stands apart from the reference that its redeem call takes. `user_summary` names
the saves too, because the person hears it. Where another reply offers the shared dismissal, these say that the review
tells how to clear a save.

`LEVELS` are the forms, each shorter than the one before: the refusals go first, then the redeem calls and settle steps,
then the names. The counts, the review route, the sentence to check a save that is not confirmed, the one that keeps old
failures out of other answers and the unknown state are in every form.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

from . import (
    serving_vault,
    write_intake,
    write_intake_access,
    write_intake_kept,
    write_intake_notice,
)

#: Each form leaves out what its name says, and all that the forms before it leave out.
WHOLE, NO_REFUSALS, NO_STEPS, NO_NAMES = LEVELS = range(4)

_LANDED = "Saved, but its follow-up failed."


@dataclass(frozen=True, slots=True)
class RecallNotices:
    """What one compact recall says of its caller's saves, read once."""

    #: The caller's block as `write_intake` read it; None when it has none.
    block: dict[str, Any] | None
    counts: write_intake_notice.Counts | None
    #: The transport's last login check decides whether the block and the names leave.
    checked: bool

    def _named(self, level: int) -> frozenset[str]:
        """The saves that the notice gives with their references in this form."""
        return frozenset() if self.counts is None or self.counts.unknown or level >= NO_NAMES else frozenset(
            save.ref for save in self.counts.named)

    def _notice(self, level: int, *, released: bool = True) -> str | None:
        if self.counts is None:
            return None
        # A withheld block titles nothing, and a queued save is none that the notice counts.
        titled = self.block["saves"] if released and level < NO_NAMES and self.block and "saves" in self.block else ()
        found = write_intake_notice.recall_lines(
            self.counts if released else replace(self.counts, named=()),
            refusals=level < NO_REFUSALS, steps=level < NO_STEPS, names=level < NO_NAMES,
            listed=frozenset(save["ref"] for save in titled
                             if save["state"] in (write_intake.FAILED, write_intake_kept.KEPT)))
        return "\n".join(found) or None

    def _block(self, level: int) -> dict[str, Any] | None:
        return None if self.block is None else _worded(
            self.block, level, named=self._named(level), alone=self._notice(level) is None)

    def _add(self, reply: Mapping[str, Any], level: int, *, released: bool) -> dict[str, Any]:
        """`reply` as it is sent with this form, or with what is left of it when the last login check withholds it."""
        if self.block is not None:
            reply = write_intake.render_unsettled_writes(self._block(level) if released else None, reply)
        return write_intake_notice.with_save_notice(reply, self._notice(level, released=released))

    def room(self, level: int) -> int:
        """The characters that `send` and the transport after it add to a reply in this form."""
        from .recall_fit import added_chars

        return max(added_chars(partial(self._add, level=level, released=released))
                   for released in ((True, False) if self.checked else (True,)))

    def send(self, reply: dict[str, Any], level: int) -> dict[str, Any]:
        """`reply` with both notices in this form. A signed login's block waits for the transport's last login check."""
        delivery = write_intake._RECEIPT_DELIVERY.get()  # noqa: SLF001
        if delivery is not None:
            delivery.recall_settled = True
        if not self.checked or delivery is None:
            return self._add(reply, level, released=True)
        delivery.recall_block = self._block(level)
        named = self.counts is not None and bool(self.counts.named)
        delivery.notice_without_names = self._notice(level, released=False) if named else None
        return write_intake_notice.with_save_notice(reply, self._notice(level))


def read(vault_root: Path, released: dict[str, Any], *, notice: bool) -> tuple[RecallNotices, dict[str, Any]]:
    """The notices for the recall whose packet `released` is, and that packet without them.

    `notice` is False for a call that takes no `save_notice`.
    """
    from .governance.principal import effective_principal

    who = effective_principal()
    delivery = write_intake._RECEIPT_DELIVERY.get()  # noqa: SLF001
    checked = delivery is not None and who is not None and write_intake_access.needs_authoritative_release(who)
    block = None
    if checked and delivery.unsettled is not None:
        block = delivery.pending_unsettled()
    elif isinstance(sent := released.get("unsettled_writes"), Mapping):
        block = delivery.unsettled_read if delivery is not None else None
        if sent.get("state") == "unknown":
            block = dict(sent)
        elif block is None and (scopes := write_intake._unsettled_scopes(who)):  # noqa: SLF001
            # Another process released this packet, so its counts are read here once more.
            block = write_intake._pending_unsettled(Path(vault_root), scopes)  # noqa: SLF001
            block = None if block is None else write_intake.for_recall(block)
    counts = write_intake_notice.caller_counts(vault_root, who) if notice else None
    return RecallNotices(block, counts, checked), _without(released, block)


def _without(released: dict[str, Any], block: Mapping[str, Any] | None) -> dict[str, Any]:
    """`released` as it was before `render_unsettled_writes` put `block` and its words in it."""
    if "unsettled_writes" not in released:
        return released
    bare = {key: value for key, value in released.items() if key != "unsettled_writes"}
    spoken = (block or {}).get(write_intake._SPOKEN, (block or {}).get("summary"))  # noqa: SLF001
    said = bare.get("user_summary")
    if spoken and isinstance(said, str) and said.endswith(f" {spoken}"):
        said = said.removesuffix(f" {spoken}")
        # The words before it end with the vault's name, which takes a full stop only before another sentence.
        mark = serving_vault.summary_suffix(mark_read_only=True)
        bare["user_summary"] = said.removesuffix(".") if said.endswith(f"{mark}.") else said
    return bare


def _worded(block: dict[str, Any], level: int, *, named: frozenset[str], alone: bool) -> dict[str, Any]:
    """The `unsettled_writes` block in this form; an unknown one stays as it is.

    `named` holds the saves that the reply's `save_notice` names, and `alone` says that the reply has none.
    """
    facts = block.get(write_intake._FACTS)  # noqa: SLF001
    if facts is None:
        return block
    saves = [_entry(save, facts, level, named=save["ref"] in named) for save in block["saves"]] if level < NO_NAMES else []
    alike = [save["ref"] for save in saves if save.get("redeem") == write_intake_kept.redeem_call(save["ref"])]
    once = len(alike) > 1
    if once:
        saves = [{**save, "redeem": write_intake_kept.REDEEM_OPERATION} if save["ref"] in alike else save for save in saves]
    redeem = None if level >= NO_STEPS else "with redeem_call and its ref" if once else "with the call in its entry"
    if once and any(save.get("redeem", write_intake_kept.REDEEM_OPERATION) != write_intake_kept.REDEEM_OPERATION
                    for save in saves):
        redeem = "with the call in its entry, or redeem_call and its ref"
    say = partial(write_intake._unsettled_sentence, **facts.wording)  # noqa: SLF001
    # Each title stands beside its reference, so the summary only counts.
    counted = partial(say, names=(), kept_names=(), later_names=())
    summary = counted(past=facts.past, redeem=redeem, unnamed=max(0, facts.current - len(saves)) if alone else 0)
    route = write_intake.review_route()
    if facts.cloud and facts.current:
        summary += f" Check a save that is not confirmed with {route} before you call it saved."
    if facts.offers:
        summary += f" {'That review' if route in summary else route} tells how to clear a save."
    if facts.retired and summary:
        summary += f" {write_intake_notice.OLDER_IN_REVIEW}"
    return {
        **{key: value for key, value in block.items() if key != "summary"},
        **({"summary": summary.strip()} if summary else {}),
        write_intake._SPOKEN: write_intake.recall_spoken(  # noqa: SLF001
            facts.wording if level < NO_NAMES else {**facts.wording, "names": (), "later_names": ()}),
        **({"redeem_call": write_intake_kept.redeem_call("<ref>")} if once else {}),
        "saves": saves,
        "truncated": block["truncated"] or len(saves) < len(block["saves"]),
    }


def _entry(save: Mapping[str, Any], facts: write_intake.UnsettledFacts, level: int, *, named: bool) -> dict[str, Any]:
    """One save of the block: its title, refusal and settle step stand here only when the notice does not name it."""
    entry = dict(save)
    if named:
        entry.pop("title", None)
        if "committed" in entry:
            entry.pop("next_step", None)
    else:
        if save["ref"] in facts.landed:
            entry["outcome"] = _LANDED
        if level < NO_REFUSALS and save["ref"] in facts.refusals:
            entry["refusal"] = facts.refusals[save["ref"]]
    if level >= NO_STEPS:
        for key in ("redeem", "fill", "resend", "next_step", write_intake_kept.OVERRIDES_NOT_KEPT):
            entry.pop(key, None)
    return entry

"""Optional post-commit guidance and bounded reconstruction, never a writer.

The canonical command owner calls ``after_commit`` outside its content guard.
Recovery only re-reads point/index evidence. It never invokes the original
mutation, changes its identity, or treats unavailable evidence as an empty KB.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import (
    call_spans,
    deferred_index,
    envelope,
    foreground_priority,
    mutation_lock,
    mutation_terminal,
    tag_variants,
    topic_carrier_considerations,
    vocabulary_notifications,
    vocabulary_projection,
    vocabulary_recovery,
    vocabulary_review,
    write_intake,
)
from .vocabulary_state import VocabularyState
from .vocabulary_workflow import _hash

log = logging.getLogger(__name__)

#: Closed projection reasons the public sync may name. Collapsing them all to
#: ``guidance_unavailable`` hid that an unpublished or lagging graph snapshot,
#: not a raised failure, is the ordinary cause of an unavailable sync.
PROJECTION_REASONS = frozenset(
    {
        "graph_projection_unavailable",
        "target_projection_unavailable",
        "target_projection_changed",
        "ambiguous_entity_identity",
    }
)
PUBLIC_REASONS = PROJECTION_REASONS | {
    "guidance_unavailable",
    "projection_unavailable",
    "origin_independence_unavailable",
    "source_discovery_pending",
}


def _log_unavailable(stage: str, exc: BaseException) -> None:
    """Name the swallowed failure by type and raising frame, never by content.

    Exception messages can quote page text, so only the class and the
    innermost code location travel into the operator log.
    """
    frame = exc.__traceback__
    while frame is not None and frame.tb_next is not None:
        frame = frame.tb_next
    where = (
        f"{frame.tb_frame.f_globals.get('__name__', '?')}:{frame.tb_lineno}"
        if frame is not None else "?"
    )
    log.warning("vocabulary %s unavailable: %s at %s", stage, type(exc).__name__, where)


def _sync(state: str, reason: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"state": state}
    if reason:
        result["reason"] = reason
    if state in {"warming", "unavailable"}:
        result["recovery"] = {"tool": "review_memory", "args": {"mode": "vocabulary"}}
    return result


def _project(vault_root: Path, path: str, continuation: str | None = None) -> dict[str, Any]:
    projected = vocabulary_projection.for_write(vault_root, path=path, continuation=continuation)
    if projected["status"] == "warming":
        return {
            "sync": _sync("warming", "source_discovery_pending"),
            "items": [],
            "continuation": projected["continuation"],
        }
    if projected["status"] != "current":
        reason = projected.get("reason")
        return {
            "sync": _sync(
                "unavailable",
                reason if reason in PROJECTION_REASONS else "projection_unavailable",
            ),
            "items": [],
        }
    if any(signal.get("eligibility") == "unavailable" for signal in projected.get("signals", [])):
        return {"sync": _sync("unavailable", "origin_independence_unavailable"), "items": []}
    return {
        "sync": _sync("current"),
        "items": projected["items"],
        "continuation": projected.get("continuation"),
    }


def _with_tag_advisory(result: dict[str, Any], notice: Mapping[str, Any] | None) -> Any:
    """Fill the single advisory slot with a tag notice only when it is free.

    A relation review notice is evidence-bound work, so it keeps the slot; the
    tag variant stays discoverable through its maintenance route.
    """
    if notice is None or "vocabulary_advisory" in result:
        return result
    return {**result, "vocabulary_advisory": dict(notice)}


def _with_carrier_advisory(vault_root: Path, result: dict[str, Any], path: str) -> Any:
    """Offer the written page's own carrier when the single slot is free, never displacing a notice.

    It runs after the tag advisory, so a tag variant keeps the slot. The slot is checked first
    because taking a notice reserves it for the conversation.
    Optional guidance: a failure here cannot change the committed outcome.
    """
    return _with_carrier_notice(vault_root, result, _carrier_work(vault_root, result, path))


def _carrier_work(vault_root: Path, result: Mapping[str, Any], path: str) -> Any:
    """The written page's carrier consideration while the one slot is free, or None. Reads only."""
    if "vocabulary_advisory" in result:
        return None
    if write_intake.intake_replay_running():
        # Nobody reads this reply now, and the queue settles no later save until the replay returns.
        return None
    try:
        if envelope.resolved()["classes"]["structural_suggestions"]["disposition"] == "off":
            return None
        return topic_carrier_considerations.after_write(vault_root, path)
    except Exception as exc:  # noqa: BLE001 - optional guidance cannot change a committed outcome
        _log_unavailable("carrier advisory", exc)
        return None


def _with_carrier_notice(vault_root: Path, result: Any, work: Any) -> Any:
    """Reserve the carrier's notice for this conversation and carry it. Writes review state."""
    if work is None:
        return result
    try:
        notice = vocabulary_notifications.take_advisory(vault_root, [work])
    except Exception as exc:  # noqa: BLE001 - optional guidance cannot change a committed outcome
        _log_unavailable("carrier advisory", exc)
        return result
    if notice is None:
        return result
    return {**result, "vocabulary_advisory": notice, "_vocabulary_vault": str(vault_root)}


def _tag_advisory(vault_root: Path, path: str) -> dict[str, Any] | None:
    try:
        if envelope.resolved()["classes"]["structural_suggestions"]["disposition"] == "off":
            return None
        from . import prominence

        if prominence.resolve() == "maximal":
            # At maximal the tag writers already warned about every variant
            # (`tag_variants.advise_authored`); one channel carries the advice.
            return None
        return tag_variants.advisory_for_page(vault_root, path)
    except Exception as exc:  # noqa: BLE001 - optional guidance cannot change a committed outcome
        _log_unavailable("tag advisory", exc)
        return None


@call_spans.timed("delivery.vocabulary_after_commit")
def after_commit(vault_root: Path, result: Any) -> Any:
    """Preserve the canonical terminal even if any optional-guidance step fails."""
    # The reply waits on this advice, so every hold it takes shares one short deadline: a save that
    # overlaps another still gets its advice, and a long hold costs the advice, never the reply's wait.
    deadline = mutation_lock.optional_wait_deadline()
    guided = _after_commit(vault_root, result, deadline)
    if guided is not result:
        # Early exits (not a committed write, no page path, or an off envelope)
        # carry no tag guidance either.
        leaf = result.get("leaf_result")
        path = deferred_index._safe_markdown_rel_path(leaf.get("path"))
        with mutation_lock.waiting_until(deadline):
            # A tag variant outranks a carrier: the carrier fills the slot only when the tag notice left it free.
            guided = _with_tag_advisory(guided, _tag_advisory(vault_root, path))
            guided = _with_carrier_advisory(vault_root, guided, path)
    return guided


def committed_page(result: Any) -> str | None:
    """The page of a committed terminal that the vocabulary advice is about, or None."""
    if (
        not isinstance(result, Mapping)
        or result.get("_terminal") != mutation_terminal._TERMINAL_MARKER
        or result.get("version") != mutation_terminal._TERMINAL_VERSION
        or result.get("state") != "committed"
        or result.get("ok") is not True
    ):
        return None
    leaf = result.get("leaf_result")
    return (
        deferred_index._safe_markdown_rel_path(leaf.get("path"))
        if isinstance(leaf, Mapping)
        else None
    )


def _after_commit(vault_root: Path, result: Any, deadline: float) -> Any:
    path = committed_page(result)
    if path is None:
        return result
    try:
        with mutation_lock.waiting_until(deadline):
            proven_empty = vocabulary_projection.proven_empty_for_write(vault_root, path=path)
        if proven_empty:
            try:
                off = (
                    envelope.resolved()["classes"]["structural_suggestions"]["disposition"]
                    == "off"
                )
            except Exception:  # noqa: BLE001 - retain recovery when policy is unavailable
                pass
            else:
                return result if off else {**result, "vocabulary_sync": _sync("current")}
        key = _hash([result.get("request_id"), result.get("receipt_id"), path])
        # Outside the advice's deadline, so every later step that fails still leaves this row to recover from.
        # Its own allowance of the same size: ordinary contention never costs the row, which is the only way
        # the page's advice is ever delivered after a skip. It takes the identity gate a long hold keeps,
        # so a hold that outlasts the allowance skips the row, and the reply still answers within it.
        with mutation_lock.waiting_until(mutation_lock.optional_wait_deadline()):
            vocabulary_recovery.enqueue(vault_root, key, path)
        job = vocabulary_recovery.Job(key, path, 0, None)
        with mutation_lock.waiting_until(deadline):
            return _deliver(vault_root, result, job, path)
    except Exception as exc:  # noqa: BLE001 - optional guidance cannot change a committed outcome
        _log_unavailable("guidance", exc)
        return {**result, "vocabulary_sync": _sync("unavailable", "guidance_unavailable")}


def _deliver(vault_root: Path, result: Mapping[str, Any], job: vocabulary_recovery.Job, path: str) -> Any:
    """Project one queued page and reserve its notice. Raises when a step is unavailable; the job stays queued."""
    if not vocabulary_recovery.claim(vault_root, job):
        return {**result, "vocabulary_sync": _sync("warming", "source_discovery_pending")}
    # Capture a recovery locator before optional policy/projection reads.
    # An off envelope still emits no unsolicited guidance; explicit review
    # can later inspect the committed page under its current permissions.
    if envelope.resolved()["classes"]["structural_suggestions"]["disposition"] == "off":
        return result
    projected = _project(vault_root, path)
    guidance: dict[str, Any] = {"vocabulary_sync": projected["sync"]}
    if projected["sync"]["state"] in {"warming", "current"}:
        notice = (
            vocabulary_notifications.take_advisory(vault_root, projected["items"])
            if projected["sync"]["state"] == "current" else None
        )
        if notice:
            guidance.update(vocabulary_advisory=notice, _vocabulary_vault=str(vault_root))

        vocabulary_recovery.complete(
            vault_root, job, continuation=projected["continuation"]
        )
    return {**result, **guidance}


class WorkerDelivery:
    """The vocabulary advice of one store-mode save, on its request worker (`write_advice.Run`).

    The steps of `after_commit`, split where the served snapshot starts and ends: the notice needs
    no snapshot; the tag notice and the carrier's read decide what this caller may see; reserving
    the carrier's notice writes review state. The carrier probes each hold once and never waits.
    """

    def __init__(self, vault_root: Path, result: Any) -> None:
        self.vault_root = Path(vault_root)
        self.result = result
        self.deadline = mutation_lock.optional_wait_deadline()
        self._path: str | None = None
        self._carrier: Any = None

    def notice(self) -> None:
        guided = _after_commit(self.vault_root, self.result, self.deadline)
        if guided is not self.result:
            # Early exits carry no tag or carrier guidance either, as in `after_commit`.
            self._path = committed_page(self.result)
            self.result = guided

    def carrier_work(self) -> None:
        if self._path is None:
            return
        with mutation_lock.waiting_until(self.deadline), call_spans.span("write_advice.tag_advisory"):
            advisory = _tag_advisory(self.vault_root, self._path)
            self.result = _with_tag_advisory(self.result, advisory)
        with mutation_lock.waiting_until(time.monotonic()), call_spans.span("write_advice.topic_carrier"):
            self._carrier = _carrier_work(self.vault_root, self.result, self._path)

    def take_carrier(self) -> None:
        if self._carrier is None:
            return
        with mutation_lock.waiting_until(time.monotonic()):
            self.result = _with_carrier_notice(self.vault_root, self.result, self._carrier)


def recover(vault_root: Path, *, limit: int = 4) -> dict[str, Any]:
    """Reconstruct at most four visible pending projections on explicit review."""
    if type(limit) is not int or not 1 <= limit <= 4:
        raise ValueError("VOCABULARY_LIMIT_INVALID: recovery budget must be 1 to 4")
    owner = VocabularyState(vault_root)
    processed = 0
    unavailable = False
    warming = False
    # `page` is a closed snapshot, so a bulk pass waits for a request between jobs with nothing held.
    for job in foreground_priority.yielding_in_bulk(vocabulary_recovery.page(vault_root, limit=limit)):
        if not vocabulary_recovery.claim(vault_root, job):
            continue
        # A fixed window bounds disclosure work even when every job is hidden.
        # Rotation is private: hidden rows cannot affect public counts/cursors.
        if not vocabulary_review._visible(
            vault_root, {"target_versions": {job.path: "pending"}, "evidence": []}
        ):
            continue
        try:
            projected = _project(vault_root, job.path, job.continuation)
            if projected["sync"]["state"] == "unavailable":
                unavailable = True
                continue
            warming = warming or projected["sync"]["state"] == "warming" or bool(
                projected["continuation"]
            )
            for item in projected["items"]:
                owner.observe(item)
            vocabulary_recovery.complete(
                vault_root, job, continuation=projected["continuation"]
            )
            processed += 1
        except Exception as exc:  # noqa: BLE001 - recovery never repeats content mutation
            unavailable = True
            _log_unavailable("recovery", exc)
            if isinstance(exc, ValueError) and str(exc).startswith("VOCABULARY_CONTINUATION_STALE"):
                vocabulary_recovery.reset_cursor(vault_root, job)
    return {
        "state": "unavailable" if unavailable else "warming" if warming else "current",
        "processed": processed,
        "coverage": "bounded-pass",
    }


def public_projection(result: Mapping[str, Any]) -> dict[str, Any]:
    """Re-evaluate disclosure on cached notices; never release internal roots."""
    if result.get("state") != "committed":
        return {}
    public = {}
    sync = result.get("vocabulary_sync")
    if isinstance(sync, Mapping) and sync.get("state") in {"current", "warming", "unavailable"}:
        default = {
            "unavailable": "guidance_unavailable",
            "warming": "source_discovery_pending",
        }.get(sync["state"])
        reason = sync.get("reason")
        public["vocabulary_sync"] = _sync(
            sync["state"], reason if default and reason in PUBLIC_REASONS else default
        )
    notice = result.get("vocabulary_advisory")
    if tag_variants.valid_advisory(notice):
        # Derived from tag counts, not review state: the bounded shape is the
        # whole disclosure, so it is re-emitted as validated.
        public["vocabulary_advisory"] = dict(notice)
        return public
    root = result.get("_vocabulary_vault")
    if not isinstance(notice, Mapping) or not isinstance(root, str):
        return public
    try:
        item = VocabularyState(Path(root)).get(notice["ref"])
        if item["fingerprint"] == notice["fingerprint"] and vocabulary_review._visible(
            Path(root), item
        ):
            from .vocabulary_signals import compact_advisory

            public["vocabulary_advisory"] = compact_advisory(
                ref=item["ref"], family=item["family"], fingerprint=item["fingerprint"]
            )
    except Exception:  # noqa: BLE001 - optional guidance fails closed without failing a receipt
        pass
    return public

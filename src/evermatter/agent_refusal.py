"""The error result an agent reads when a tool call is refused.

`cli_ops.public_refusal` builds one public error block for every facade: a stable code, a message,
remediation prose, and whatever operational details the refusing layer attached. The CLI and REST
keep that block. An MCP agent needs less: what happened to its data, and the exact call that can
succeed. This module turns the public block into that, once, for every tool.

Compact result: `{"error": {"code", "message", "user_summary"?, "retry"?, "candidates"?,
"current_values"?}}`.
`user_summary`, when the producer states one, is the outcome in words the agent can repeat to the person.
`message` says what was refused. When there is no `retry`, it carries the whole remediation next,
because that text is the only fix the agent gets. A refused write ends it with what happened to the
data. `current_values` holds what the refused save's fields have now, from a producer that read them.
`retry` is the call that can succeed, spelled for the serving surface. For the tool that was called,
`retry.arguments` holds only the arguments to add or change, and `null` clears one; for another
tool it holds the whole call. `retry` is absent when no retry can succeed. With
`response_detail="full"` the old envelope (umbrella code, remediation prose, ids, `committed`,
waits) rides beside it under `diagnostics`.

A producer states its next call and its outcome in its own details, in command terms, so that this
module keeps no knowledge of any producer: `retry_with` (arguments to change on the call that was
refused), `retry_call` (the whole of a different call) and `fate` (what happened to the data). A refusal
that this module renders by code may state its cause as `lead`, which replaces the generic first sentence.
A typed tool refuses a call before any command exists and states no next call: it names what to fix in
`message`.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Collection, Mapping
from typing import Any

from . import (
    capabilities,
    mutation_journal,
    mutation_lock,
    relation_options,
    serving_vault,
    write_intake_kept,
)

_log = logging.getLogger(__name__)

MAX_CANDIDATES = 5
MAX_FIELDS = 3

#: The code the semantic contract uses when it blocks a write; the finding it blocked on is the
#: specific code. Both names belong to the contract, not to a vault.
_UMBRELLA_CODE = "SEMANTIC_CONTRACT_BLOCKED"
_BUSY_CODE = "MUTATION_BUSY"

NOTHING_SAVED = "Nothing was saved."
#: The lead of a refused save's reply once the seam has kept its input or said why not.
_NOT_SAVED_LEAD = "Not saved:"
#: What a save the answer budget ended says it was: busy, so the same call can run again.
_BUSY_ANSWER = "Evermatter is busy."
_SAVED = "The change was saved."
_SAVE_UNKNOWN = "Whether it was saved is not known."
_NOTHING_READ = "Nothing was read or changed."

_PENDING_CODE = "MUTATION_ACKNOWLEDGEMENT_PENDING"
#: The codes whose refusal never says whether the write was saved; a caller that counts saves keeps them apart.
#: A refusal under another code with `committed: null` is unknown too, and its message says so, but the compact
#: error carries no field for it, so a caller that reads only the code counts it as refused.
UNKNOWN_FATE_CODES = frozenset({write_intake_kept.OUTCOME_UNKNOWN, _PENDING_CODE})

#: The refusals the seam renders by code: many producers raise them, so the agent-facing message
#: lives here and the producer's own text moves to diagnostics and the log. The second item is the
#: `retry.after_s` the seam defaults to when the producer gave no wait.
_COMPOSED_REFUSALS = {
    "COLLECTION_STORE_BUSY": ("Records are busy with other work right now.", 5),
    # No wait: the change that moved the save's basis has already landed, so a resend can run now.
    "COLLECTION_STORE_BASIS_MOVED": ("Records changed while this save was being prepared.", None),
    "MUTATION_BUSY": ("Memory is busy with another change right now.", 5),
    "MUTATION_WARMING": ("Memory is still starting up.", 10),
    _PENDING_CODE: ("The change was sent, but memory has not confirmed it yet.", None),
    "MUTATION_OUTCOME_UNKNOWN": ("Evermatter cannot tell whether this change was saved.", None),
    "INVALID_RECORD_AUDIT": (
        "This collection's change history failed its integrity check, so it cannot be used until it is repaired.",
        None,
    ),
}

#: The two findings the contract raises for a page without a link or a current decision to stand alone.
#: The same reviewed-none call resolves both, so both name it as the retry.
_RELATION_DECISION_MESSAGES = {
    "RELATION_DISPOSITION_MISSING": (
        "No link on this page leads to a page that exists, so it needs one that does or a reason it stands alone."
    ),
    "RELATION_DISPOSITION_STALE": (
        "The reason this page stands alone no longer holds, so it needs a link or a new reason."
    ),
}
_UNLINKED_REASON = "<why this page stands alone>"


def _relation_routes(relations: Collection[str]) -> str:
    """What settles a relation decision besides its retry, naming the relations the finding lists.

    The retry carries only the reviewed-none decision, so without this sentence an agent whose page has a
    relation would never learn which ones qualify, nor that a prose link counts too.
    """
    return (
        "Link a related page with a prose link or a specific relation that the evidence states"
        f"{relation_options.such_as(relations)}, or send the retry with the reason."
    )


def _sentence(text: object) -> str:
    """One trimmed sentence that ends in a full stop."""
    value = " ".join(str(text or "").split())
    if not value:
        return ""
    if value.split(" ", 1)[0].isalpha():
        # An identifier such as a tool name keeps its spelling; only a plain word is capitalised.
        value = value[0].upper() + value[1:]
    return value if value[-1] in ".!?" else f"{value}."


def ranked_without_link(options: Collection[Mapping[str, Any]], link: str) -> list[str]:
    """The ranked option keys for an edge the plain link does not answer, never naming the link."""
    return [str(option["key"]) for option in options if option["key"] != link][:MAX_CANDIDATES]


def _candidates(refusal: Mapping[str, Any]) -> list[Any]:
    """The values the agent can choose from, from the producer that knows them.

    A producer that has `candidates` of its own names them first; a candidate that is a mapping (a
    page named by title and id) reaches the agent whole. `allowed` is the closed set of values a
    refused argument accepts. A producer that only ranks `options` by `key` (the generic-relation
    barrier) is read last.
    """
    for name in ("candidates", "allowed"):
        value = refusal.get(name)
        if isinstance(value, (list, tuple)) and value:
            return [item if isinstance(item, Mapping) else str(item) for item in value]
    options = refusal.get("options")
    if isinstance(options, (list, tuple)):
        return [str(option["key"]) for option in options if isinstance(option, Mapping) and "key" in option]
    return []


def _located(message: str, refusal: Mapping[str, Any]) -> str:
    """A refusal that names the field it failed on, and how to fix it, keeps both in its message.

    The query engine publishes this shape (`at`, `repair`); the agent cannot correct the call
    without them, and `expected` alone ("closed enumerated value") does not say where.
    """
    at = refusal.get("at")
    if not isinstance(at, str) or not at:
        return message
    located = f"{message[:-1] if message else 'Refused'} at {at}."
    return " ".join(filter(None, (located, _sentence(refusal.get("repair")))))


def _blocking_finding(error: BaseException) -> Any | None:
    """The first finding the semantic contract blocked on, found on the exception chain."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        findings = getattr(current, "validation_findings", None)
        if findings:
            return findings[0]
        current = current.__cause__ or current.__context__
    return None


def _fate(refusal: Mapping[str, Any], *, write: bool) -> str | None:
    """What happened to the data; None when the refusal states it itself. A refused read changed nothing."""
    if not write:
        return _NOTHING_READ
    outcome = refusal.get("outcome")
    if isinstance(outcome, Mapping):
        # A batch refusal states its own outcome. Its message names a failed step, so say when the
        # change was nevertheless saved; an unsaved or partial one is named by the message itself.
        return _SAVED if outcome.get("committed") is True else None
    if "committed" not in refusal:
        # A coded refusal a write leaf raises comes before its commit, so nothing changed.
        return NOTHING_SAVED
    committed = refusal["committed"]
    if committed is True:
        return _SAVED
    return NOTHING_SAVED if committed is False else _SAVE_UNKNOWN


def _after_seconds(refusal: Mapping[str, Any]) -> int | None:
    wait = refusal.get("retry_after_ms")
    if (
        isinstance(wait, bool)
        or not isinstance(wait, (int, float))
        or not math.isfinite(wait)
        or wait <= 0
    ):
        return None
    return max(1, math.ceil(wait / 1000))


def _busy_diagnostics(refusal: Mapping[str, Any], error: BaseException | None) -> dict[str, Any]:
    # The holder is read once, for the journal and the ledger too: the cause chain can name one the refusal lost.
    holder = mutation_journal.refusal_holder(error, refusal) or {}
    diagnostics = {}
    if (operation := holder.get("operation")) and operation != mutation_lock.UNKNOWN_LABEL:
        diagnostics["holder_operation"] = operation
    if (kind := holder.get("holder_kind")) and kind != mutation_lock.UNKNOWN_LABEL:
        diagnostics["holder_kind"] = kind
    for name, key in (
        ("holder_command", "command"), ("queued_requests", "queued_requests"),
        ("busy_wait", "wait"), ("busy_cause", "cause"),
    ):
        if (value := holder.get(key)) is not None:
            diagnostics[name] = value
    # These fields and units belong to the mutation-lock diagnostics contract.
    for name, value, scale in (
        ("holder_age_seconds", holder.get("held_ms"), 1000),
        ("caller_wait_seconds", refusal.get("waited_ms", refusal.get("wait_ms")), 1000),
    ):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
            diagnostics[name] = round(value / scale, 1)
    return diagnostics


def _relation_decision(parameters: Collection[str], called: Mapping[str, Any]) -> dict[str, Any] | None:
    """The arguments that record a reviewed-none decision, in the terms of the command that was called.

    The command's own signature says where it takes the decision: a flat argument, or inside the
    `operation` object of a call that carries one. A command that takes neither has no such retry.
    """
    decision = {"relation_disposition": "reviewed_none", "relation_review_reason": _UNLINKED_REASON}
    if "relation_disposition" in parameters:
        return decision
    if isinstance(called.get("operation"), Mapping):
        return {"operation": decision}
    return None


def _merged(base: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """`patch` laid over `base`, key by key and through nested objects; a `null` stays a `null`."""
    merged = dict(base)
    for key, value in patch.items():
        current = merged.get(key)
        merged[key] = (
            _merged(current, value)
            if isinstance(value, Mapping) and isinstance(current, Mapping)
            else value
        )
    return merged


def _changes(base: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    """What turns `base` into `new`: changed and added values, and `null` for each key `new` drops."""
    changes: dict[str, Any] = {}
    for key, value in new.items():
        if key not in base:
            if value is not None:
                changes[key] = value
        elif value != base[key]:
            current = base[key]
            both_objects = isinstance(value, Mapping) and isinstance(current, Mapping)
            changes[key] = _changes(current, value) if both_objects else value
    for key in sorted(set(base) - set(new)):
        changes[key] = None
    return changes


def _without_nulls(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _without_nulls(item) for key, item in value.items() if item is not None}
    return value


def _retry_call(
    command: str,
    called: Mapping[str, Any],
    *,
    patch: Mapping[str, Any] | None,
    call: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """The retry for a producer's next call, spelled for the serving surface.

    `patch` changes the arguments of the call that was refused; `call` is the whole of another
    call. Both are in command terms and go through `active_spell_call`, so the tool and the
    placement of every argument are the ones this surface takes. A call that no rendering carries
    has no retry: guidance for a tool that this surface cannot call is worse than none.
    """
    new = dict(call) if call is not None else _merged(called, patch or {})
    try:
        base_tool, base = capabilities.active_spell_call(command, called)
        tool, spelled = capabilities.active_spell_call(command, new)
    except ValueError:
        return None
    if tool != base_tool:
        return {"tool": tool, "arguments": _without_nulls(spelled)}
    changes = _changes(base, spelled)
    # A call with nothing to change is the call that was refused, and it cannot succeed.
    return {"tool": tool, "arguments": changes} if changes else None


def _called_tool(command: str, called: Mapping[str, Any]) -> str:
    try:
        return capabilities.active_spell_call(command, called)[0]
    except ValueError:
        # A call that no rendering carries was refused before it ran; the command's own name still names a real route.
        return command


def _plain(value: Any) -> Any:
    """A call's arguments as plain data: the models a command validated, dumped without their unset fields."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", exclude_none=True)
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items() if item is not None}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _mapping(value: object) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _at_fault(message: str, refusal: Mapping[str, Any]) -> str:
    """The fields a producer found at fault, up to `MAX_FIELDS`, when the message does not name them.

    A refusal that fails several fields reports them in `issues`, and its message says only that
    the item failed; the agent cannot correct a field it is not told.
    """
    issues = refusal.get("issues")
    if not isinstance(issues, (list, tuple)):
        return ""
    names = list(
        dict.fromkeys(
            str(issue["field"]) for issue in issues if isinstance(issue, Mapping) and issue.get("field")
        )
    )
    shown = names[:MAX_FIELDS]
    if not shown or all(name in message for name in shown):
        return ""
    more = len(names) - len(shown)
    listed = ", ".join(shown) + (f" and {more} more" if more else "")
    return f"{'Field' if len(names) == 1 else 'Fields'} at fault: {listed}."


def reply(
    refusal: Mapping[str, Any],
    error: BaseException,
    *,
    command: str,
    called: Mapping[str, Any],
    parameters: Collection[str],
    write: bool,
    full: bool,
    envelope: Mapping[str, Any],
) -> dict[str, Any]:
    """Shape the public refusal block for an MCP agent; `envelope` is the old reply, for `full`.

    `command` and `called` are the refused command and the arguments it was called with, in
    command terms: every call this reply names is spelled from them for the serving surface.
    """
    called = _plain(called)
    code = str(refusal.get("code") or "OP_ERROR")
    relations: tuple[str, ...] = ()
    message = _located(_sentence(refusal.get("message")), refusal)
    patch, call = _mapping(refusal.get("retry_with")), _mapping(refusal.get("retry_call"))
    fix = _sentence(refusal.get("remediation"))
    if code == _UMBRELLA_CODE and (finding := _blocking_finding(error)) is not None:
        code = str(finding.code)
        message = _sentence(finding.detail) or message
        # The finding names what to change when the refusing layer did not.
        fix = fix or _sentence(getattr(finding, "remediation", None))
        if code in _RELATION_DECISION_MESSAGES:
            message = _RELATION_DECISION_MESSAGES[code]
            patch = _relation_decision(parameters, called)
            relations = tuple(getattr(finding, "options", ()))
            if patch is not None:
                # A retry drops the remediation below, so the message keeps the other ways to settle the finding.
                message = f"{message} {_relation_routes(relations)}"
    fate = _sentence(refusal.get("fate")) or _fate(refusal, write=write)
    kept_diagnostics = _mapping(refusal.get("kept_diagnostics")) or {}
    partly_saved = "files_saved" in kept_diagnostics
    producer_message = None
    producer_remediation = None
    wait_seconds = None
    unknown_outcome = False
    if code in _COMPOSED_REFUSALS:
        producer_message = message
        producer_remediation = fix or None
        _log.info("refusal %s producer message: %s", code, refusal.get("message"))
        message, default_after = _COMPOSED_REFUSALS[code]
        # A producer that knows why, in words that the agent can repeat, says so instead of the generic sentence.
        message = _sentence(refusal.get("lead")) or message
        fix = ""
        if write:
            fate = _sentence(refusal.get("fate")) or (
                _SAVE_UNKNOWN if code == _PENDING_CODE else _fate(refusal, write=True)
            )
        else:
            fate = _NOTHING_READ
        if default_after is not None:
            wait_seconds = _after_seconds(refusal) or default_after
    if code == write_intake_kept.OUTCOME_UNKNOWN:
        # One next step on every cell (OpenSpec settle-unknown-save-outcomes, decision 7): the seam's fate carries it
        # for a save that the intake keeps, and a call that it cannot keep leads with the producer's read. A reply
        # that runs nothing builds no retry.
        unknown_outcome = True
        patch, call = None, None
        if not refusal.get("fate"):
            fix = producer_remediation or ""
    if partly_saved:
        # The keeper supplies the remaining files' fate. A full resend includes spent handles.
        patch, call, fix = None, None, ""
    retry = (
        _retry_call(command, called, patch=patch, call=call)
        if patch is not None or call is not None
        else None
    )
    if retry is None and call is not None and refusal.get("retry_same") is True:
        # `retry_same` marks a producer retry that is the refused call itself: the retry machinery
        # collapses an unchanged call to no retry because "nothing to change" cannot succeed, but
        # this producer refreshed its own guard inside the refusal, so the same call does.
        try:
            tool, spelled = capabilities.active_spell_call(command, dict(call))
            retry = {"tool": tool, "arguments": _without_nulls(spelled)}
        except ValueError:
            retry = None
    after = None if unknown_outcome or partly_saved else _after_seconds(refusal) or wait_seconds
    if retry is None and not (unknown_outcome or partly_saved) and (
        refusal.get("status") == "retryable" or refusal.get("retryable") is True or after is not None
    ):
        # A refusal that advises a wait (`retry_after_ms`) is retryable by definition: warming
        # recall carries one without the `retryable` status. `retryable` is the query engine's
        # own flag for the same fact.
        retry = {"tool": _called_tool(command, called)}
    if retry is not None and after is not None:
        retry["after_s"] = after
    retry_hint = f"Try again in about {retry['after_s']} seconds." if (
        wait_seconds is not None and retry is not None and retry.get("after_s") is not None
    ) else ""
    if retry is not None or fix.casefold() in message.casefold():
        # A structured retry is the fix; a remediation that the message already carries is not said twice.
        fix = ""
    if fate and fate.rstrip(".").casefold() in message.casefold():
        fate = None  # a message that already says what happened to the data is not said twice
    kept = refusal.get("kept") if write else None
    busy_answer = kept is not None and refusal.get("busy_answer") is True
    if busy_answer:
        # The answer budget ended this save (`save_answer.busy_answer`): one sentence says busy and what became of
        # the input, then the retry hint. The producer's wording stays in the diagnostics.
        lead = refusal.get("kept_lead") or _NOT_SAVED_LEAD
        message, fate = f"{lead} {_BUSY_ANSWER} {refusal.get('fate')}", None
    elif kept is not None:
        # The write-intake seam kept this refused save, or said why it could not (`write_intake_kept.mark`).
        message = f"{refusal.get('kept_lead') or _NOT_SAVED_LEAD} {message}"
    # Rule 2 rides every failed write, where it applies. A read-only refusal carries rule 1 instead,
    # and a write whose change was saved did not fail.
    failed_write = write and code not in serving_vault.READ_ONLY_CODES and fate != _SAVED
    rule = serving_vault.FAILED_WRITE_RULE if failed_write else None
    sentences = (message, _at_fault(message, refusal), fix, retry_hint, fate, rule)
    body: dict[str, Any] = {"code": code, "message": " ".join(filter(None, sentences))}
    if isinstance(summary := refusal.get("user_summary"), str) and summary:
        # The producer's sentence for the person, which `message` cannot be when it carries rules for the agent.
        body["user_summary"] = summary
    diagnostics = dict(kept_diagnostics)
    # A producer's own diagnostics are what its caller needs to act, such as a vocabulary preparation.
    diagnostics.update(_mapping(refusal.get("diagnostics")) or {})
    if code in _COMPOSED_REFUSALS:
        diagnostics.update(_busy_diagnostics(refusal, error))
        if producer_message:
            diagnostics["producer_message"] = producer_message
        if producer_remediation:
            diagnostics["producer_remediation"] = producer_remediation
    if kept is not None:
        if isinstance(kept, Mapping) or kept == "unavailable":
            # A busy answer's reply is the same envelope with no new field: what was kept rides in the diagnostics.
            (diagnostics if busy_answer else body)["kept"] = kept
    if diagnostics:
        body["diagnostics"] = diagnostics
    if retry is not None:
        body["retry"] = retry
    if candidates := _candidates(refusal) or list(relations):
        body["candidates"] = candidates[:MAX_CANDIDATES]
    if (current := _mapping(refusal.get("current_values"))) is not None:
        # The agent decides from them whether its edit still fits, so they are no diagnostics and no ready retry.
        body["current_values"] = dict(current)
    if code in serving_vault.READ_ONLY_CODES and isinstance(primary := refusal.get("primary"), Mapping):
        # Rule 1 of the read-only refusal needs the vault that takes writes; the agent resends its own call.
        body["primary"] = dict(primary)
    result: dict[str, Any] = {"error": body}
    if full:
        result["diagnostics"] = dict(envelope)
    return result

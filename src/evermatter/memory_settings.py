"""The closed catalogue of the person's Evermatter settings, served by `memory_settings`.

One module declares every setting the plain tool offers: its name, its values, the
one-sentence meaning of each value and the producer the value maps to. Notice
families come from the review family registry, never redeclared here.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any

from . import mode, reporting_detail, time_zone_setting, word_match
from .cli_ops import OpError

#: The closed set of involvement levels and the one plain sentence each means.
#: Spec-fixed: the levels are `prominence`'s closed CANON and cannot grow
#: without a spec change, so the wording lives here once.
INVOLVEMENT_MEANING: dict[str, str] = {  # nosemgrep: ep-word-dict -- closed prominence levels, fixed by the prominence spec.
    "off": "Evermatter stays out of the way unless the person asks.",
    "light": "Evermatter joins in when a message is clearly about the person's own life or work.",
    "balanced": "Evermatter recalls and saves for any subject of the person's life or work.",
    "maximal": "Evermatter recalls before every substantive message, saves every step, and says so.",
}

#: The closed set of notice dispositions and the one plain sentence each means.
#: The actions are `review_state.DISPOSITION_ACTIONS`, a spec-fixed closed set.
NOTICE_MEANING: dict[str, str] = {  # nosemgrep: ep-word-dict -- closed review disposition actions.
    "normal": "Evermatter raises these when they matter.",
    "quiet": "Evermatter keeps these for a review but does not raise them.",
    "off": "Evermatter stops tracking these.",
}

#: One plain sentence per `envelope.RANGES["proactive_capture"]` value. Keyed
#: on the closed range the spec fixes, same rule as `PROACTIVE_CAPTURE_MEANING`.
SAVING_WITHOUT_ASKING_MEANING: dict[str, str] = {  # nosemgrep: ep-word-dict -- closed envelope disposition range.
    "silent": "Evermatter saves what qualifies without asking.",
    "advisory": "Evermatter suggests saves and waits for a yes.",
    "off": "Evermatter does not offer to save on its own.",
}

#: One plain sentence per `envelope.RANGES["link_acceptance"]` value, keyed on
#: the closed range the spec fixes.
LINK_SUGGESTIONS_MEANING: dict[str, str] = {  # nosemgrep: ep-word-dict -- closed envelope disposition range.
    "advisory": "Evermatter suggests links between pages and waits for a yes.",
    "confirm-shortcut": "Evermatter asks before adding each link.",
    "off": "Evermatter does not suggest links.",
}

#: One plain sentence per `envelope.RANGES["structural_suggestions"]` value,
#: keyed on the closed range the spec fixes.
STRUCTURE_SUGGESTIONS_MEANING: dict[str, str] = {  # nosemgrep: ep-word-dict -- closed envelope disposition range.
    "advisory": "Evermatter suggests ways to reorganise notes and waits for a yes.",
    "off": "Evermatter does not suggest reorganising.",
}

#: The engagement contexts a `context` argument may name — `prominence`'s own
#: closed list, so a new context can never be unreachable from this tool.
from .prominence import CONTEXTS  # noqa: E402

#: The envelope-backed settings: setting name -> (action class, meaning table).
#: The classes and their ranges are `envelope`'s spec-fixed closed sets.
_ENVELOPE_SETTINGS: dict[str, tuple[str, dict[str, str]]] = {
    "saving_without_asking": ("proactive_capture", SAVING_WITHOUT_ASKING_MEANING),
    "link_suggestions": ("link_acceptance", LINK_SUGGESTIONS_MEANING),
    "structure_suggestions": ("structural_suggestions", STRUCTURE_SUGGESTIONS_MEANING),
}

#: The reverse map, for the `review.set_envelope` retry: action class -> setting.
_CLASS_SETTINGS: dict[str, str] = {klass: name for name, (klass, _m) in _ENVELOPE_SETTINGS.items()}

#: What an envelope setting follows, by `envelope.resolved()` provenance: the involvement level derives it,
#: the person's own setting overrides it, or it is fixed. A closed set `envelope` owns.
_FOLLOWS: dict[str, str] = {  # nosemgrep: ep-word-dict -- closed envelope provenance values.
    "derived": "involvement",
    "override": "your setting",
    "fixed": "fixed",
}

#: The setting names `change` and `reset` accept.
SETTING_NAMES: tuple[str, ...] = (
    "involvement", "notices", *_ENVELOPE_SETTINGS, time_zone_setting.SETTING, reporting_detail.SETTING,
)

#: The change that sets the classes of the names that the owner's lineage view lists under the same key
#: (`sensitivity_lineage.assess_retired`). It acts on store data and has no default, so `reset` does not take it.
LINEAGE_CHANGE = "sensitivity_lineage"
#: The refusal of a change that carries `LINEAGE_CHANGE` with another setting.
LINEAGE_ALONE_CODE = "SENSITIVITY_LINEAGE_NOT_ALONE"

_REVISION = re.compile(r"(?:missing|[0-9a-f]{64})\Z")

#: What each MCP session was last shown — a fingerprint of all setting values
#: recorded by the leaf at every show, or a "rev:" preference revision seeded by
#: a retried door call — so a later change is checked against it (design
#: decision 5). Bounded: sessions are not reclaimable, so the map caps.
_SHOWN: OrderedDict[str, str] = OrderedDict()
_SHOWN_LIMIT = 1024


def _record(session_id: str, marker: str) -> None:
    _SHOWN[session_id] = marker
    _SHOWN.move_to_end(session_id)
    while len(_SHOWN) > _SHOWN_LIMIT:
        _SHOWN.popitem(last=False)


def seed(session_id: str | None, revision: object) -> None:
    """Record `revision` as session's shown marker when it is syntactically valid."""
    if isinstance(session_id, str) and session_id and isinstance(revision, str) \
            and _REVISION.fullmatch(revision) is not None:
        _record(session_id, f"rev:{revision}")


def note_shown(session_id: str | None, fingerprint: str) -> None:
    if isinstance(session_id, str) and session_id:
        _record(session_id, fingerprint)


def shown(session_id: str | None) -> str | None:
    return _SHOWN.get(session_id) if session_id else None


def _fingerprint(vault_root: Path) -> str:
    """One digest of every shown setting value, for the stale-change check.

    The preference revision moves only with involvement; this fingerprint moves
    with every setting the tool shows, so a cross-session change to notices or
    an envelope class is stale for a session that saw the earlier values.
    """
    from . import envelope, prominence, review_state

    levels = prominence.levels()
    classes = envelope.resolved()["classes"]
    notices = review_state.disposition_map(review_state.ReviewStateStore(vault_root).load())
    values = {
        "involvement": {name: levels[name]["level"] for name in CONTEXTS},
        "notices": notices,
        time_zone_setting.SETTING: time_zone_setting.current(vault_root).name,
        reporting_detail.SETTING: reporting_detail.current(vault_root),
    }
    for name, (klass, _meaning) in _ENVELOPE_SETTINGS.items():
        values[name] = classes[klass]["disposition"]
    values["domains"] = _domain_values_view(vault_root)
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def removed_op_retry(operation: str, arguments: Any) -> dict[str, Any]:
    """The `memory_settings` call (command terms) a removed door operation maps to.

    `arguments` is the operation's `arguments` object, which may be a JSON string.
    """
    import json

    fields = arguments
    if isinstance(fields, str):
        try:
            fields = json.loads(fields)
        except ValueError:
            fields = {}
    fields = fields if isinstance(fields, dict) else {}
    if operation == "settings.inspect":
        return {}
    if operation == "settings.set":
        call: dict[str, Any] = {"change": {"involvement": fields.get("prominence")}}
        if fields.get("context") is not None:
            call["context"] = fields["context"]
        return call
    if operation == "settings.clear":
        call = {"reset": ["involvement"]}
        if fields.get("context") is not None:
            call["context"] = fields["context"]
        return call
    if operation == "review.set_family":
        from . import review_state

        raw = str(fields.get("ref") or "")
        try:
            family = review_state.parse_family_ref(raw)
        except ValueError:
            family = raw.rsplit("/", 1)[-1].strip()
        call = {"change": {"notices": {family: fields.get("action")}}}
        if fields.get("why") is not None:
            call["why"] = fields["why"]
        return call
    if operation == "review.set_envelope":
        from . import envelope

        try:
            klass = envelope.parse_envelope_ref(str(fields.get("ref") or ""))
        except ValueError:
            klass = None
        setting = _CLASS_SETTINGS.get(klass) if klass else None
        if setting is None:
            # The ref names a class the tool does not carry: the retry still
            # names memory_settings, with no change to misapply.
            return {}
        if str(fields.get("action") or "").strip().lower() == "reset":
            return {"reset": [setting]}
        return {"change": {setting: fields.get("action")}}
    return {}


def _context(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or value not in CONTEXTS:
        raise OpError(
            "INVALID_SETTINGS_ARGUMENTS",
            f"context is one of {list(CONTEXTS)}.",
        )
    return value


#: The one setting that also takes a domain; its value is then that domain's and lives on the domain entry.
DOMAIN_SETTING = "saving_without_asking"
#: The nested shape of such a change, quoted in the refusals that point to it.
DOMAIN_VALUE_SHAPE = '{"value": "off|advisory|silent", "domain": "<domain>"}'
DOMAIN_CHANGE_SHAPE = f'{{"{DOMAIN_SETTING}": {DOMAIN_VALUE_SHAPE}}}'


def _domain_refusal(message: str) -> OpError:
    return OpError("INVALID_SETTINGS_ARGUMENTS", message)


def _registered_domain(vault_root: Path, raw: object) -> tuple[str, Any]:
    """The registry key a `domain` names and its registry entry, or a refusal that names the closest keys."""
    import difflib

    from . import source_taxonomy
    from .vocabulary import registry

    spec = source_taxonomy.DOMAIN_SPEC
    snapshot = registry.load(spec, vault_root)
    if not isinstance(raw, str) or not raw.strip():
        raise _domain_refusal(f"domain names a registered domain, as in {DOMAIN_CHANGE_SHAPE}.")
    try:
        key = spec.adapter.normalize_key(raw.strip())
    except registry.RegistryError:
        key = raw.strip().lower()
    if key in snapshot.entries:
        return key, snapshot.entries[key]
    # difflib over the registry's own keys: a closed list that the owner's registry fixes, not what a word meant.
    close = difflib.get_close_matches(key, sorted(snapshot.entries), n=3, cutoff=0.5)
    raise OpError(
        "UNKNOWN_DOMAIN",
        f"{raw!r} is not a registered domain, so nothing changed. "
        + (f"The closest registered domains: {', '.join(close)}." if close
           else f"Registered domains include {', '.join(sorted(snapshot.entries)[:5])}."),
        details={"closest": close},
    )


UNREAD = "could not be read"


def _domain_change(vault_root: Path, value: object) -> tuple[str, str]:
    """Validate one `{"value", "domain"}` change; return the domain's key and its value.

    Everything the write would refuse is refused here, so a change that validates also applies.
    """
    from . import capture_scopes, envelope

    if not isinstance(value, dict) or set(value) != {"value", "domain"}:
        raise _domain_refusal(f"a domain's saving value is changed as {DOMAIN_CHANGE_SHAPE}.")
    chosen = value["value"]
    if chosen not in envelope.RANGES["proactive_capture"]:
        raise _domain_refusal(f"saving_without_asking is one of {list(envelope.RANGES['proactive_capture'])}.")
    key, entry = _registered_domain(vault_root, value["domain"])
    if entry.status == "deprecated":
        # The registry snapshot decides, not the list of domains that already carry a value: a retired domain
        # with no value yet would otherwise take one that its replacement should hold.
        raise OpError(
            "DOMAIN_DEPRECATED",
            f"{key} is deprecated, so nothing changed"
            + (
                f"; set the value on {entry.replaced_by} instead."
                if entry.replaced_by
                else "; set the value on a current domain or change the vault-wide value instead."
            ),
        )
    if not capture_scopes.readable(vault_root):
        # Unread, the values above this domain are unknown, so the set could neither be checked nor promised to apply.
        raise OpError(
            "DOMAIN_SETTING_REFUSED",
            f"the domain settings could not be read, so nothing changed on {key}. {capture_scopes.REPAIR}",
        )
    wide = capture_scopes.vault_wide()
    above = capture_scopes.inherited(vault_root, key)
    # A domain only lowers: it takes the lowest value on its chain, so a set above the vault-wide value, an
    # ancestor's or a deprecated predecessor's does nothing. The domain that decides is the one named.
    ceiling = above if above is not None and capture_scopes.rank(above.value) < capture_scopes.rank(wide) else None
    limit = (ceiling.value if ceiling else wide)
    if capture_scopes.rank(chosen) > capture_scopes.rank(limit):
        allowed = " or ".join(v for v in envelope.RANGES["proactive_capture"] if capture_scopes.rank(v) <= capture_scopes.rank(limit))
        if ceiling is None:
            raise _domain_refusal(
                f"the vault-wide saving value is {wide}, and a domain only lowers it, so {chosen} on {key} would do "
                f"nothing; choose {allowed}, or change the vault-wide value first."
            )
        holds = (
            f"{ceiling.holder}'s saving value could not be read, so it counts as {ceiling.value} for {key}"
            if ceiling.unreadable else f"{ceiling.holder} holds {ceiling.value} for {key}"
        )
        raise _domain_refusal(
            f"{holds}, and a domain takes the lowest value on its chain, so {chosen} on {key} would do nothing; "
            f"choose {allowed}, or change {ceiling.holder} first."
        )
    return key, chosen


def _write_domain_value(vault_root: Path, key: str, value: str | None, why: object) -> None:
    """Write (or, with None, remove) one domain's value through the registry save, which keeps its history."""
    from . import source_taxonomy
    from .vocabulary import contract, registry

    spec = source_taxonomy.DOMAIN_SPEC
    try:
        saved = contract.save(
            vault_root, spec,
            delta={"upsert": {key: {"attributes": {"proactive_capture": value}}}},
            expected_hash=registry.load(spec, vault_root).content_hash,
            why=_why_text(why),
            owner_setting=True,
        )
    except registry.RegistryError as error:
        code, _, message = str(error).partition(": ")
        raise OpError(code if code.isupper() else "DOMAIN_SETTING_REFUSED", message or str(error)) from error
    if not saved.get("saved"):
        findings = saved.get("findings") or []
        reason = "; ".join(str(f.get("message", f)) if isinstance(f, dict) else str(f) for f in findings)
        raise OpError(
            "DOMAIN_SETTING_REFUSED",
            f"the domain registry did not take the change{': ' + reason if reason else '.'}",
        )


def _domain_values_view(vault_root: Path) -> list[dict[str, Any]] | str:
    """Each domain with its own value, the value that applies to it and the domain that holds that.

    The sentence 'could not be read' stands in when the registry cannot be read as a whole.
    """
    from . import capture_scopes

    try:
        if not capture_scopes.readable(vault_root):
            return f"{UNREAD}. {capture_scopes.REPAIR}"
        items = capture_scopes.domain_values(vault_root, with_unresolved=True)
        wide = capture_scopes.vault_wide()
    except Exception:  # noqa: BLE001 - an unreadable registry is said so, never shown as no domain values
        return f"{UNREAD}. {capture_scopes.REPAIR}"
    view = []
    for item in items:
        who = item.held_by or "the vault-wide value"
        if item.state == capture_scopes.UNREADABLE:
            note = (
                f"{UNREAD}, so it counts as advisory (ask first). {capture_scopes.REPAIR} "
                f'Or reset saving_without_asking with domain "{item.key}" to remove it.'
                + (f" {who} holds {item.applies}, which is lower and applies." if item.held_by != item.key else "")
            )
        elif item.state == capture_scopes.RAISES:
            note = f"not in force: it is above the vault-wide value, {wide}, and a domain only lowers it."
        elif item.state == capture_scopes.OVERRIDDEN:
            note = f"not in force: {who} holds {item.applies}, which is lower, and a domain takes the lowest value on its chain."
        elif item.state == capture_scopes.UNRESOLVED:
            note = (
                "not in force: no registered domain has this key now. "
                f'To remove it, reset saving_without_asking with domain "{item.key}".'
            )
        elif item.deprecated:
            note = "the domain is deprecated; its value still applies to pages tagged with it" + (
                f" and passes to {item.replaced_by}." if item.replaced_by else "."
            )
        else:
            note = None
        view.append({
            "domain": item.key,
            # The stand-in for a value that could not be read is shown as that, never as a value the owner chose.
            "value": UNREAD if item.state == capture_scopes.UNREADABLE else item.value,
            "meaning": SAVING_WITHOUT_ASKING_MEANING[item.value],
            "state": item.state,
            "in_force": item.state == capture_scopes.IN_FORCE,
            "applies": item.applies,
            "held_by": who,
            **({"note": note} if note else {}),
        })
    return view


def _settings_view(vault_root: Path, applied: str) -> list[dict[str, Any]]:
    from . import envelope, prominence, review_state

    levels = prominence.levels()
    saved = review_state.ReviewStateStore(vault_root).load()
    notices = review_state.disposition_map(saved)
    classes = envelope.resolved()["classes"]
    others = {name: levels[name]["level"] for name in CONTEXTS if name != applied}
    following = [
        name for name, (klass, _meanings) in _ENVELOPE_SETTINGS.items()
        if classes[klass]["provenance"] == "derived"
    ]
    view = [
        {
            "name": "involvement",
            "value": levels[applied]["level"],
            "meaning": INVOLVEMENT_MEANING[levels[applied]["level"]],
            "choices": dict(INVOLVEMENT_MEANING),
            # What picking each level changes: its contract summary, and the value each setting that follows
            # involvement would take. A setting the person set themselves does not move with the level, so it is left out.
            "choice_effects": {
                level: {
                    "summary": prominence.CONTRACTS[level].summary,
                    "settings": {
                        name: _ENVELOPE_SETTINGS[name][1].get(derived, derived)
                        for name in following
                        for derived in [envelope.derive_envelope(level)[_ENVELOPE_SETTINGS[name][0]]]
                    },
                }
                for level in INVOLVEMENT_MEANING
            },
            "applies": applied,
            "other_context": others,
        },
        {
            "name": "notices",
            "value": notices,
            "meaning": dict(NOTICE_MEANING),
            "choices": dict(NOTICE_MEANING),
            "families": sorted(review_state.registered_families()),
            "applies": "every context",
        },
    ]
    for name, (klass, meanings) in _ENVELOPE_SETTINGS.items():
        disposition = classes[klass]["disposition"]
        view.append(
            {
                "name": name,
                "value": disposition,
                "meaning": meanings.get(disposition, disposition),
                "choices": {
                    value: meanings[value]
                    for value in envelope.RANGES[klass]
                    if value in meanings
                },
                "follows": _FOLLOWS.get(classes[klass]["provenance"], classes[klass]["provenance"]),
                "applies": "every context",
            }
        )
        if name == DOMAIN_SETTING:
            domains = _domain_values_view(vault_root)
            if domains:
                # The vault-wide value above holds wherever no domain lowers it.
                view[-1]["domains"] = domains
            # The tool's schema stays short, so the show reply is where a caller learns the per-domain shapes.
            view[-1]["by_domain"] = (
                f"To lower one domain, change saving_without_asking to {DOMAIN_VALUE_SHAPE}; "
                "to remove that domain's value, reset saving_without_asking with domain."
            )
    zone = time_zone_setting.current(vault_root)
    view.append(
        {
            "name": time_zone_setting.SETTING,
            "value": zone.name,
            "meaning": (
                f"Evermatter reads the agenda's days in {zone.name}."
                if zone.name
                else f"Evermatter reads the agenda's days by the UTC date, because {zone.why}."
            ),
            "choices": "any zone name from the IANA time zone database, such as Europe/Athens",
            "applies": "every context",
        }
    )
    reporting = reporting_detail.current(vault_root)
    view.append({
        "name": reporting_detail.SETTING,
        "value": reporting.value,
        "meaning": reporting_detail.CHOICES[reporting.value],
        "choices": dict(reporting_detail.CHOICES),
        "state": reporting.origin,
        "applies": "every context",
    })
    return view


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _save_sentences(saves: dict[str, Any], call: str, *, cloud: bool) -> list[str]:
    """The caller's waiting and failed saves, each count with where a person sees exactly those saves.

    The caller's list (`call`) shows its current saves. What it leaves out the owner sees on a local service's
    host with `write_intake.LOCAL_LIST`; on Cloud no list shows them, so the sentence says so.
    """
    from .write_intake import LOCAL_LIST, OLDER_SAVES

    def them(n: int) -> str:
        return "it" if n == 1 else "them"

    def host_list(n: int) -> str:
        return f"`{LOCAL_LIST}` on the vault's host shows {them(n)}."

    split = saves["failed"]
    found = []
    if waiting := saves["waiting"]:
        found.append(f"{_count(waiting, 'save')} {'is' if waiting == 1 else 'are'} still waiting to be applied; "
                     f"{call} shows {them(waiting)}.")
    if own := split.own:
        failed = f"{_count(own, 'save')} failed"
        listed = f" and {'stays' if own == 1 else 'stay'} listed until dismissed"
        if split.complete or split.listed == own:
            failed, where = failed + listed, f"{call} shows {them(own)}."
        elif not cloud:
            failed, where = failed + listed, host_list(own)
        else:
            # No list shows the older ones on Cloud, so the sentence does not say they stay listed.
            where = (f"{call} lists {split.listed} of them" if split.listed else f"{call} does not list {them(own)}")
            where += f". {OLDER_SAVES}"
        # Saves this login sent before an access renewal that the issuer has not matched yet may be its own too.
        found.append(f"{failed}{'' if split.complete else ', by a partial count'}; {where}")
    if unmatched := split.unmatched:
        sent = (f"{_count(unmatched, 'save')} sent through this app before its access was renewed failed and "
                f"{'is' if unmatched == 1 else 'are'} not matched to a login yet")
        found.append(f"{sent}. {OLDER_SAVES}" if cloud else f"{sent}; {host_list(unmatched)}")
    if shown := split.others_listed:
        found.append(f"{_count(shown, 'save')} sent through another sign-in of this app failed; {call} shows {them(shown)}.")
    if others := split.others - split.others_listed:
        sent = f"{_count(others, 'save')} sent through another app or login connected to this memory failed"
        if saves["lists_all"]:
            found.append(f"{sent}; {call} shows {them(others)}.")
        else:
            found.append(f"{sent}; {call} does not list {them(others)}." if cloud else f"{sent}; {host_list(others)}")
    return found


def _state(vault_root: Path, lineage: dict[str, Any] | None | Exception) -> tuple[list[str], int, list[str] | None]:
    """Plain sentences for what Evermatter is doing, each naming the call that acts, and how many parts went uncounted.

    A producer that cannot be read says so; nothing reports zero for something it
    did not count (design decision 6). Its sentence is not an item that needs attention,
    so the count of those keeps it apart. The third value is the sentences with the save counts
    replaced by the unknown one, or None when no count was read.
    """
    from . import capabilities

    sentences: list[str] = []
    uncounted: list[str] = []

    def not_counted(sentence: str) -> None:
        sentences.append(sentence)
        uncounted.append(sentence)

    # The save sentences lead `state`; `unknown` replaces them where the transport cannot release their counts.
    counted, unknown = None, ""

    try:
        from . import cloud_cell, write_intake
        from .governance.principal import effective_principal

        # Each count is the reply block's own (`write_intake.failed_saves`) and names a list that shows those saves.
        saves = write_intake.caller_saves(vault_root, effective_principal())
        call = capabilities.active_call_text("review_memory", {"mode": "queued-write"})
        if saves["state"] == "withheld":
            not_counted("Saves waiting to be applied, and failed ones, are shown to the vault owner only, "
                        "so this session gets no count of them.")
        unknown = f"Saves waiting to be applied could not be counted; {call} checks them."
        if saves["state"] == "unknown":
            not_counted(unknown)
        elif saves["state"] == "ready":
            sentences.extend(_save_sentences(saves, call, cloud=cloud_cell.cloud_mode_enabled()))
            counted = len(sentences)
    except Exception:  # noqa: BLE001 - an unreadable part says so, never a zero
        not_counted("Saves waiting to be applied could not be counted.")

    try:
        from . import due_state, request_budget
        from .vault_store import read as store_read

        call = capabilities.active_call_text("review_memory", {"mode": "attention"})
        served = None
        budget = request_budget.current()
        try:
            # The proofs behind this count stop at the deadline only under a bound read checkpoint, as in
            # bootstrap; without one they wait on a busy link index with no limit. The reserve keeps the rest.
            with request_budget.leaving(request_budget.DELIVERY_RESERVE_SECONDS):
                check = request_budget.nearest_checkpoint()
                # A settings write still holds the writer. Keep the batched page metadata for the whole count.
                with request_budget.checking(check), store_read.request_snapshot(vault_root, holder="memory_settings"):
                    served = due_state.served(vault_root)
        except request_budget.ReadBudgetExhausted:
            if budget is None:
                raise
            budget.note_truncated("memory_settings.due_state")
            not_counted(f"Items waiting for review could not all be counted in time; {call} lists them.")
        # `total` is the visible subset the named route lists; `outstanding_total`
        # counts dismissed and snoozed rows that list_review_items does not show.
        if served is not None and served.get("total"):
            total = served["total"]
            sentences.append(
                f"{_count(total, 'item')} "
                f"{'waits' if total == 1 else 'wait'} for the person's "
                f"review; {call} lists {'it' if total == 1 else 'them'}."
            )
    except Exception:  # noqa: BLE001 - same unreadable-part rule
        not_counted("Items waiting for review could not be counted.")

    try:
        from . import held_operation

        held = held_operation.listing(vault_root, limit=1)
        call = capabilities.active_call_text("review_memory", {"mode": "held"})
        total = held.get("total") or 0
        if total:
            sentences.append(
                f"{_count(total, 'held item')} "
                f"{'waits' if total == 1 else 'wait'} for a choice; {call} shows "
                f"{'it' if total == 1 else 'them'}."
            )
    except Exception:  # noqa: BLE001 - same unreadable-part rule
        not_counted("Held items could not be counted.")

    try:
        from . import held_uploads
        from .governance.principal import effective_principal

        binding = held_uploads.principal_binding(effective_principal())
        uploads = 0
        if binding is not None:
            uploads, _ = held_uploads.pending_count(held_uploads._store(vault_root), binding)
        if uploads:
            call = capabilities.active_call_text("transfer_artifact", {"operation": "upload"})
            sentences.append(
                f"{_count(uploads, 'uploaded file')} {'is' if uploads == 1 else 'are'} waiting "
                f"to be saved; finish {'it' if uploads == 1 else 'them'} with {call}."
            )
    except Exception:  # noqa: BLE001 - same unreadable-part rule
        not_counted("Uploads waiting to be saved could not be counted.")

    if isinstance(lineage, Exception):
        not_counted("Whether connectors can read pages with an inherited sensitivity class could not be checked.")
    elif lineage is not None:
        from .vault_store import sensitivity_lineage

        sentence = sensitivity_lineage.owner_sentence(lineage)
        if sentence:
            sentences.append(sentence)

    lagged = None
    try:
        from .governance import egress
        from .vault_store import read as store_read

        lagged = store_read.request_registry_notice(vault_root)
        if lagged and egress.caller_restricted(vault_root):
            # The count of waiting saves covers the whole vault: this caller hears of the pages that it may see.
            lagged = store_read.request_registry_notice(vault_root, restricted=True)
    except Exception:  # noqa: BLE001 - a missing notice means nothing to report
        lagged = None
    try:
        from . import readiness

        warming = readiness.warming_info()
    except Exception:  # noqa: BLE001 - same unreadable-part rule
        warming = None
    if warming:
        sentences.append(
            "Evermatter is still starting up; a search or recall_context may answer "
            "with less until it finishes."
        )
    if lagged:
        sentences.append(
            "Indexing is behind: recent saves may not be searchable yet; "
            "recall_context reports it in `limits`."
        )
    if counted is None:
        return sentences, len(uncounted), None
    return sentences, len(uncounted), [unknown, *sentences[counted:]]


def _show(vault_root: Path, session_id: str | None, *, more: str | None = None,
          outcome: str | None = None) -> dict[str, Any]:
    """The settings as they stand now, led by `outcome`, the sentence of the write that asks for them, if there is one."""
    from . import prominence

    applied = prominence._applied_context(None)
    lineage = _lineage_view(vault_root, more=more)
    state, uncounted, without_counts = _state(vault_root, lineage)
    if session_id:
        note_shown(session_id, _fingerprint(vault_root))
    level = prominence.levels()[applied]["level"]

    def summary(state: list[str], uncounted: int) -> str:
        if outcome is not None:
            return outcome
        attention = len(state) - uncounted
        parts = []
        if attention:
            parts.append(f"{attention} {'thing needs' if attention == 1 else 'things need'} attention")
        if uncounted:
            parts.append(f"{_count(uncounted, 'part')} could not be checked")
        return (f"Involvement is {level} in {applied}. "
                + (f"{' and '.join(parts)}; see state." if parts else "Nothing needs attention."))

    reply: dict[str, Any] = {
        "user_summary": summary(state, uncounted),
        "settings": _settings_view(vault_root, applied),
        "state": state,
    }
    if without_counts is not None:
        from . import write_intake

        # The transport releases the save counts only after its last login check; where that check cannot run,
        # it sends this summary and state in their place.
        write_intake.offer_reply_without_counts(
            {"user_summary": summary(without_counts, uncounted + 1), "state": without_counts})
    # The standalone nudge hooks resolve their level on the client machine (`prominence.hook_cadence`), so a
    # coding-context client is told from what; a conversation client has no hooks.
    cadence = prominence._hook_cadence_for_context(applied)
    if cadence is not None:
        reply["hook_cadence"] = cadence
    if isinstance(lineage, dict):
        reply["sensitivity_lineage"] = lineage
    from . import client_tool_lists

    tool_list = client_tool_lists.status(vault_root)
    if tool_list["state"] == "older_than_release":
        # The person can refresh the connector; an agent with the old list cannot see this release's tools.
        reply["tool_list"] = tool_list
    return reply


def _lineage_view(vault_root: Path, *, more: str | None = None) -> dict[str, Any] | None | Exception:
    """The owner's lineage diagnostics; None when no rule reads a class, and the error when the read failed."""
    try:
        from .vault_store import sensitivity_lineage

        return sensitivity_lineage.owner_view(vault_root, more=more)
    except Exception as error:  # noqa: BLE001 - an unreadable part says so in `state`, never a zero
        return error


def _why_text(why: object) -> str:
    """The `why` recorded with a notice change: a real reason code, always.

    No `why` records "intentional: the person asked" — the change came through
    the person's own settings tool. A `why` that already leads with a reason
    code (a `review.set_family` retry carries the caller's code) keeps it
    verbatim; anything else is the person's words under `intentional:`.
    """
    from . import review_state

    text = str(why or "").strip()
    if not text:
        return "intentional: the person asked"
    code, _verbatim = review_state.parse_reason(text)
    if code != review_state.DEFAULT_REASON:
        return text
    return f"intentional: {text}"


def _assess_lineage(vault_root: Path, change: dict[str, Any]) -> None:
    """Set the classes of retired names, as the owner assessed them, in a change of its own.

    An assessment releases citers when it commits, so a later setting that failed would leave it applied: a change
    that carries another setting is refused before anything is written.
    """
    from . import sensitivity_classes
    from .vault_store import sensitivity_lineage

    if len(change) > 1:
        raise OpError(
            LINEAGE_ALONE_CODE,
            f"{LINEAGE_CHANGE} changes what the store withholds, so it goes in a change of its own; send "
            f"{sorted(set(change) - {LINEAGE_CHANGE})} in a separate memory_settings call.",
        )
    value = change[LINEAGE_CHANGE]
    if not isinstance(value, dict) or not value or not all(isinstance(key, str) for key in value):
        raise OpError(
            "INVALID_SETTINGS_ARGUMENTS",
            f'Use a listed name_id in {LINEAGE_CHANGE}. Send class keys as a list, [] for none, '
            'or {"unknown": true} to restore uncertainty.',
        )
    try:
        sensitivity_lineage.assess_retired(vault_root, value)
    except sensitivity_classes.SensitivityError as error:
        raise OpError(error.code, error.reason) from error


def _unreadable_config(error: Exception) -> OpError:
    """The settings file holds every machine setting, so a damaged one is refused, not replaced."""
    if isinstance(error, mode.ConfigBusy):
        return OpError("SETTINGS_CONFIG_BUSY", str(error), "Send the same change again in a moment.",
                       details={"status": "refused", "committed": False})
    return OpError("SETTINGS_CONFIG_UNREADABLE", str(error), "The machine's owner repairs the config file, then "
                   "retries the change.", details={"status": "refused", "committed": False})


def _require_readable_config(names) -> None:
    """Refuse before any write, so a refusal that says nothing changed holds for every setting in the call."""
    if any(name in _ENVELOPE_SETTINGS for name in names) and (problem := mode.config_state()[1]) is not None:
        raise _unreadable_config(mode.UnreadableConfig(mode.config_path(), problem))


def _setting_names(names: Any) -> Any:
    """Setting names as the tool spells them. A name chooses what changes, so a near word is not read as one."""
    listed = word_match.known([*SETTING_NAMES, LINEAGE_CHANGE])
    if not isinstance(names, list):
        return names
    return [word_match.same_word(name, listed) or name for name in names]


def _spelled(change: Any) -> Any:
    """`change` with its setting names, notice families and listed values as the tool spells them."""
    from . import envelope, review_state

    if not isinstance(change, dict):
        return change
    spelled = dict(zip(_setting_names(list(change)), change.values(), strict=True))
    if len(spelled) != len(change):
        return change  # one setting under two spellings: the refusal names the unknown one
    for name, value in spelled.items():
        if name == "notices" and isinstance(value, dict):
            families, actions = word_match.known(review_state.registered_families()), word_match.known(NOTICE_MEANING)
            read = {word_match.same_word(family, families) or family: word_match.same_word(action, actions) or action
                    for family, action in value.items()}
            spelled[name] = read if len(read) == len(value) else value
        elif name in _ENVELOPE_SETTINGS and isinstance(value, str):
            ranges = word_match.known(envelope.RANGES[_ENVELOPE_SETTINGS[name][0]])
            spelled[name] = word_match.same_word(value, ranges) or value
        elif name == "involvement":
            spelled[name] = word_match.same_word(value, word_match.known(INVOLVEMENT_MEANING)) or value
    return spelled


def _apply_change(vault_root: Path, change: dict[str, Any], context: str | None, why: str | None) -> None:
    """Validate every name, family and value first; only then write anything."""
    from . import envelope, prominence, prominence_preferences, review_state

    if LINEAGE_CHANGE in change:
        _assess_lineage(vault_root, change)
        return
    registered = review_state.registered_families()
    for name, value in change.items():
        if name == "involvement":
            if not isinstance(value, str) or prominence.normalize(value) not in INVOLVEMENT_MEANING:
                raise OpError(
                    "INVALID_SETTINGS_ARGUMENTS",
                    f"involvement is one of {sorted(INVOLVEMENT_MEANING)}.",
                )
        elif name == "notices":
            if not isinstance(value, dict):
                raise OpError(
                    "INVALID_SETTINGS_ARGUMENTS",
                    "notices is changed by family, such as {\"notices\": {\"<family>\": \"quiet\"}}.",
                )
            for family, action in value.items():
                if family not in registered:
                    raise OpError(
                        "INVALID_SETTINGS_ARGUMENTS",
                        f"{family!r} is not a notice family. Valid: {sorted(registered)}.",
                    )
                if action not in NOTICE_MEANING:
                    raise OpError(
                        "INVALID_SETTINGS_ARGUMENTS",
                        f"a notice family is one of {sorted(NOTICE_MEANING)}.",
                    )
        elif name == time_zone_setting.SETTING:
            time_zone_setting.validate(value)
        elif name == reporting_detail.SETTING:
            reporting_detail.validate(value)
        elif name == DOMAIN_SETTING and isinstance(value, dict):
            _domain_change(vault_root, value)
        elif name in _ENVELOPE_SETTINGS:
            klass, _meanings = _ENVELOPE_SETTINGS[name]
            if value not in envelope.RANGES[klass]:
                raise OpError(
                    "INVALID_SETTINGS_ARGUMENTS",
                    f"{name} is one of {list(envelope.RANGES[klass])}.",
                )
        else:
            raise OpError(
                "INVALID_SETTINGS_ARGUMENTS",
                f"unknown setting {name!r}. Settings are {[*SETTING_NAMES, LINEAGE_CHANGE]}.",
            )
    _require_readable_config(name for name, value in change.items() if not isinstance(value, dict))

    for name, value in change.items():
        if name == DOMAIN_SETTING and isinstance(value, dict):
            key, domain_value = _domain_change(vault_root, value)
            _write_domain_value(vault_root, key, domain_value, why)
        elif name == "involvement":
            revision = prominence_preferences.inspect(vault_root)["revision"]
            # A writer that lands first makes this raise PREFERENCE_CONFLICT, an OpError
            # whose message already names the fix.
            prominence_preferences.set_preference(vault_root, value, revision, context=context)
            prominence.refresh_request_preference(vault_root)
        elif name == "notices":
            store = review_state.ReviewStateStore(vault_root)
            for family, action in value.items():
                try:
                    store.set_disposition(family, action, why=_why_text(why))
                except ValueError as error:
                    # The store's messages carry its path; the tool's own code stands.
                    raise OpError(
                        "INVALID_SETTINGS_ARGUMENTS",
                        f"the notice change was refused ({str(error).split(':', 1)[0]}).",
                    ) from error
        elif name == time_zone_setting.SETTING:
            time_zone_setting.set_zone(vault_root, value)
        elif name == reporting_detail.SETTING:
            reporting_detail.set_value(vault_root, value)
        else:
            klass, _meanings = _ENVELOPE_SETTINGS[name]
            try:
                envelope.set_disposition(klass, value)
            except mode.UnreadableConfig as error:
                raise _unreadable_config(error) from error
            except ValueError as error:
                raise OpError(
                    "INVALID_SETTINGS_ARGUMENTS",
                    f"the change was refused ({str(error).split(':', 1)[0]}).",
                ) from error


def _unresolved_value_key(vault_root: Path, raw: object) -> str | None:
    """The overlay key of a row that holds a value the typed registry cannot carry, as `raw` spells it, or None.

    That is a value on a key no registered domain has, or a value that could not be read: both are removed
    from the overlay's own row, since a registry save only writes values it reads.
    """
    from . import capture_scopes

    if not isinstance(raw, str):
        return None
    spelled = {raw.strip(), raw.strip().lower()}
    try:
        items = capture_scopes.domain_values(vault_root, with_unresolved=True)
    except Exception:  # noqa: BLE001 - an overlay that cannot be read holds no row this tool can address
        return None
    stranded = (capture_scopes.UNRESOLVED, capture_scopes.UNREADABLE)
    return next((item.key for item in items if item.state in stranded and item.key in spelled), None)


def _drop_unresolved_value(vault_root: Path, key: str, why: object) -> None:
    """Remove the saving value from an overlay row the registry no longer resolves, keeping the history.

    The registry save addresses entries by their resolved key, so it cannot reach a row that fails the key
    rules; this writes the one row's attribute through the registry's own commit instead.
    """
    from . import source_taxonomy
    from .vocabulary import contract, registry

    spec = source_taxonomy.DOMAIN_SPEC
    refusal = contract.raw_registry_refusal(vault_root, spec) or contract.admission_refusal(vault_root, spec)
    if refusal is not None:
        raise OpError("DOMAIN_SETTING_REFUSED", "the domain registry did not take the change: this caller may not write it.")
    snapshot = registry.load(spec, vault_root)
    document = spec.adapter.document(snapshot.overlay_text)
    rows = document[source_taxonomy._DOMAIN_SECTION]  # noqa: SLF001
    row = rows.get(key)
    if isinstance(row, dict):
        row.pop("proactive_capture", None)
        if not row:
            rows.pop(key)
    else:
        rows.pop(key, None)  # a row of the wrong shape holds nothing the registry reads: the reset removes it
    registry.commit(
        spec, vault_root, spec.adapter.render(document),
        operation="save", why=_why_text(why), before_hash=snapshot.content_hash, previous=snapshot.overlay_text,
    )


def _reset_domain(vault_root: Path, domain: object, why: object = None) -> None:
    """Remove one domain's own saving value, so the domain follows the vault-wide value again.

    A value on a key the registry no longer resolves can be removed too: it shows in the view as not in force.
    """
    from . import capture_scopes

    try:
        key, _entry = _registered_domain(vault_root, domain)
    except OpError as error:
        key = None
        if error.code != "UNKNOWN_DOMAIN":
            raise
        stranded = _unresolved_value_key(vault_root, domain)
        if stranded is None:
            raise
    else:
        stranded = _unresolved_value_key(vault_root, key)
    if stranded is not None:
        _drop_unresolved_value(vault_root, stranded, why)
        return
    # A domain without a value has nothing to remove; a save would only rewrite its row and add a history version.
    if any(item.key == key for item in capture_scopes.domain_values(vault_root)):
        _write_domain_value(vault_root, key, None, why)


def _apply_reset(
    vault_root: Path, reset: list[Any], context: str | None, why: str | None, domain: object = None,
) -> None:
    """Validate every name first; only then write anything."""
    from . import envelope, prominence_preferences, review_state

    if domain is not None:
        _reset_domain(vault_root, domain, why)
        return
    for name in reset:
        if name == "involvement":
            if context is None:
                raise OpError(
                    "INVALID_SETTINGS_ARGUMENTS",
                    "resetting involvement returns a context to its default; "
                    "say which context with `context`.",
                )
        elif name not in ("notices", time_zone_setting.SETTING, reporting_detail.SETTING, *_ENVELOPE_SETTINGS):
            raise OpError(
                "INVALID_SETTINGS_ARGUMENTS",
                f"unknown setting {name!r}. Settings are {list(SETTING_NAMES)}.",
            )
    _require_readable_config(reset)

    for name in reset:
        if name == "involvement":
            revision = prominence_preferences.inspect(vault_root)["revision"]
            prominence_preferences.clear_preference(vault_root, context, revision)
            from . import prominence

            prominence.refresh_request_preference(vault_root)
        elif name == "notices":
            store = review_state.ReviewStateStore(vault_root)
            registered = review_state.registered_families()
            # Only explicit records are touched, and they are removed — not
            # written `normal` — so a family returns to its shipped default
            # (including a DEFAULT_DISPOSITIONS `off`).
            records = (store.load().get("dispositions") or {})
            for family in records:
                if family in registered:
                    try:
                        store.remove_disposition(family)
                    except ValueError as error:
                        raise OpError(
                            "INVALID_SETTINGS_ARGUMENTS",
                            f"the notice reset was refused ({str(error).split(':', 1)[0]}).",
                        ) from error
        elif name == time_zone_setting.SETTING:
            time_zone_setting.reset(vault_root)
        elif name == reporting_detail.SETTING:
            reporting_detail.reset(vault_root)
        else:
            klass, _meanings = _ENVELOPE_SETTINGS[name]
            try:
                envelope.reset_disposition(klass)
            except mode.UnreadableConfig as error:
                raise _unreadable_config(error) from error
            except ValueError as error:
                raise OpError(
                    "INVALID_SETTINGS_ARGUMENTS",
                    f"the reset was refused ({str(error).split(':', 1)[0]}).",
                ) from error


def op_memory_settings(
    vault_root: Path,
    change: dict[str, Any] | None = None,
    reset: list[str] | None = None,
    context: str | None = None,
    why: str | None = None,
    more: str | None = None,
    domain: str | None = None,
) -> dict:
    """See and change how Evermatter works for the person, and what it is doing now.

    No arguments: show the settings and the current state. `change` sets settings
    by name, `reset` returns settings to their defaults; together they are refused.
    `context` reaches the other context's involvement. A change replies with the
    show reply after the change. Pass ``sensitivity_lineage.more`` alone to see further removals.
    `domain` goes with a reset of `saving_without_asking` to remove one domain's value; a domain's value is set
    inside the change, as {"saving_without_asking": {"value": ..., "domain": ...}}.
    """
    from . import prominence_preferences
    from .command_surface import mcp_session_id

    context = _context(context)
    change, reset = _spelled(change), _setting_names(reset)
    if not reset:
        # An empty reset names nothing to reset, so the call is a change or a show.
        reset = None
    if change is not None and reset is not None:
        raise OpError(
            "INVALID_SETTINGS_ARGUMENTS",
            "change and reset do not go in one call; send them separately.",
        )
    if reset is not None and why is not None:
        raise OpError(
            "INVALID_SETTINGS_ARGUMENTS",
            "why is kept only with a notice or domain change; send reset without it.",
        )
    if domain is not None and list(reset or ()) != [DOMAIN_SETTING]:
        raise _domain_refusal(
            f"domain goes inside the change, as {DOMAIN_CHANGE_SHAPE}, or with reset "
            f'["{DOMAIN_SETTING}"] alone to remove that domain\'s value.'
        )
    if more is not None:
        # The cursor holds a resolution bit and the removal's UUID in hexadecimal.
        if change or reset or not isinstance(more, str) or not re.fullmatch(r"[01][0-9a-f]{32}", more):
            raise OpError("INVALID_SETTINGS_ARGUMENTS", "Pass sensitivity_lineage.more alone to see more removals.")
    if not change and not reset:
        if context is not None or why is not None:
            raise OpError(
                "INVALID_SETTINGS_ARGUMENTS",
                "context and why go with a change or a reset, not a show.",
            )
        return _show(vault_root, mcp_session_id(), more=more)

    session_id = mcp_session_id()
    recorded = shown(session_id)
    if recorded is not None:
        # A "rev:" marker is a seeded preference revision (design decision 7);
        # anything else is the fingerprint the last show recorded.
        if recorded.startswith("rev:"):
            stale = recorded[4:] != prominence_preferences.inspect(vault_root)["revision"]
        else:
            stale = recorded != _fingerprint(vault_root)
    else:
        stale = False
    call = {key: value for key, value in
            {"change": change, "reset": reset, "domain": domain, "context": context, "why": why}.items()
            if value is not None}
    if stale:
        # The refusal shows the current values, so it IS this session's new show:
        # record the fingerprint it carries before asking for the same call again.
        note_shown(session_id, _fingerprint(vault_root))
        raise OpError(
            "SETTINGS_STALE",
            "The settings changed since they were last shown. "
            f"Now: {_current_values_text(vault_root)} "
            "Send the same change again to apply it.",
            details={"retry_call": call, "retry_same": True},
        )
    applied_now = _applied()
    prior = _prior_values(vault_root, context or applied_now)
    scoped = _domain_prior(vault_root, change, domain)
    if change:
        _apply_change(vault_root, dict(change), context, why)
    else:
        _apply_reset(vault_root, list(reset), context, why, domain)
    outcome = None
    if scoped:
        from . import capture_scopes

        outcome = _domain_outcome(
            scoped[DOMAIN_SETTING], change, capture_scopes.applied(vault_root, scoped[DOMAIN_SETTING]["domain"])
        )
    reply = _show(vault_root, session_id, outcome=outcome)
    touched = set(change or reset or ())
    replaced = {name: prior[name] for name in touched if name in prior and name not in scoped}
    replaced.update(scoped)
    if scoped:
        # A domain write is a vault write, so the save projection leads with the leaf's stated `outcome` (named by its
        # `operation`) and spreads the rest of the leaf.
        reply["operation"] = DOMAIN_SETTING
        reply["outcome"] = outcome
    if change and context is None and "involvement" in change:
        # The identity-wide write landed, but the detected context's own saved
        # override is still in force there — the reply says so.
        override = prominence_preferences.inspect(vault_root)["contexts"].get(applied_now)
        if override is not None:
            reply["note"] = (
                f"{applied_now.capitalize()} keeps its own setting, {override}; "
                "pass context to change it there."
            )
    if replaced:
        reply["replaced"] = replaced
    return reply


def _domain_outcome(prior: dict[str, Any], change: dict[str, Any] | None, now: Any) -> str:
    """What a domain change or reset did, the value that applies now with the domain holding it, and what it replaced.

    `now` is the resolver's answer after the write (`capture_scopes.Applied`).
    """
    from . import capture_scopes

    nested = (change or {}).get(DOMAIN_SETTING)
    chosen = nested.get("value") if isinstance(nested, dict) else None
    key = prior["domain"]
    was = "Its earlier value could not be read." if prior["value"] == UNREAD else f"It was {prior['value'] or 'unset'}."
    meaning = SAVING_WITHOUT_ASKING_MEANING[now.value]
    if chosen is not None and now.holder == key:
        return f"Saving without asking in {key} is now {chosen}: {meaning} {was}"
    if now.holder is None:
        applies = f"the vault-wide value, {now.value}, applies"
    elif now.unreadable:
        applies = f"{now.holder}'s saving value could not be read, so {now.value} applies"
    else:
        applies = f"{now.holder}'s {now.value} {'still ' if chosen is None else ''}applies"
    head = f"is now {chosen}" if chosen is not None else "is now unset"
    repair = f" {capture_scopes.REPAIR}" if now.unreadable else ""
    return f"Saving without asking in {key} {head}, and {applies}: {meaning} {was}{repair}"


def _domain_prior(vault_root: Path, change: dict[str, Any] | None, domain: object) -> dict[str, Any]:
    """What a domain-scoped change or reset replaces: that domain's own value, which is None when it had none.

    It stands in for the vault-wide prior value, which a domain change leaves as it was.
    """
    from . import capture_scopes

    nested = (change or {}).get(DOMAIN_SETTING)
    target = nested.get("domain") if isinstance(nested, dict) else domain
    if target is None:
        return {}
    try:
        own = {
            item.key: UNREAD if item.state == capture_scopes.UNREADABLE else item.value
            for item in capture_scopes.domain_values(vault_root, with_unresolved=True)
        }
        try:
            key, _entry = _registered_domain(vault_root, target)
        except OpError:
            key = _unresolved_value_key(vault_root, target)
            if key is None:
                return {}
    except Exception:  # noqa: BLE001 - the change validates and refuses itself; this only reports what it replaced
        return {}
    return {DOMAIN_SETTING: {"domain": key, "value": own.get(key)}}


def _prior_values(vault_root: Path, applied: str) -> dict[str, Any]:
    """The values a change or reset replaced, for the no-earlier-show report."""
    from . import envelope, prominence, review_state

    try:
        level = prominence.levels()[applied]["level"]
    except Exception:  # noqa: BLE001
        level = None
    classes = {}
    try:
        classes = envelope.resolved()["classes"]
    except Exception:  # noqa: BLE001
        classes = {}
    try:
        notices = review_state.disposition_map(
            review_state.ReviewStateStore(vault_root).load()
        )
    except Exception:  # noqa: BLE001
        notices = {}
    reporting = reporting_detail.current(vault_root)
    prior = {
        "involvement": level,
        "notices": notices,
        time_zone_setting.SETTING: time_zone_setting.current(vault_root).name,
        reporting_detail.SETTING: UNREAD if reporting.origin == "unreadable" else reporting.value,
    }
    for name, (klass, _meanings) in _ENVELOPE_SETTINGS.items():
        prior[name] = (classes.get(klass) or {}).get("disposition")
    return prior


def _applied() -> str:
    from . import prominence

    return prominence._applied_context(None)


def _domain_clause(item: dict[str, Any]) -> str:
    """One domain's value for a summary: its own when it holds, else what applies and who holds it."""
    from . import capture_scopes

    if item["state"] == capture_scopes.UNREADABLE:
        return f"{item['domain']} could not be read, so it asks first"
    if item["in_force"]:
        return f"{item['domain']} is {item['value']}"
    return f"{item['domain']} is {item['value']} but {item['held_by']} holds {item['applies']}"


def _current_values_text(vault_root: Path) -> str:
    """The current setting values in one plain clause, for the stale-change refusal."""
    from . import envelope, prominence, review_state

    applied = prominence._applied_context(None)
    level = prominence.levels()[applied]["level"]
    classes = envelope.resolved()["classes"]
    notices = review_state.disposition_map(review_state.ReviewStateStore(vault_root).load())
    quiet = ", ".join(f"{family} is {value}" for family, value in sorted(notices.items()))
    domains = _domain_values_view(vault_root)
    reporting = reporting_detail.current(vault_root)
    parts = [
        f"involvement is {level} in {applied}",
        f"saving without asking is {classes['proactive_capture']['disposition']}",
        f"link suggestions are {classes['link_acceptance']['disposition']}",
        f"structure suggestions are {classes['structural_suggestions']['disposition']}",
        "reporting detail could not be read, so plain language applies"
        if reporting.origin == "unreadable" else f"reporting detail is {reporting.value}",
    ]
    if isinstance(domains, str):
        parts.append(f"saving without asking by domain {domains}")
    elif domains:
        parts.append("saving without asking by domain: " + ", ".join(_domain_clause(item) for item in domains))
    if quiet:
        parts.append(f"notices: {quiet}")
    return "; ".join(parts) + "."

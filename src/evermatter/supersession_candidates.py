"""The earlier standing choices that a new one may replace, named in the save's reply.

A save of a standing choice (a decision, a rule) and its `preview` list up to three rules still in force on pages that
share its domain, project or topic. The agent decides whether the new choice replaces one, and writes the replacement as
`edit_note`'s `supersede_observation` on the earlier rule's page, the same-page edge that recall already reads. Nothing
here writes, and nothing is chosen by similarity alone: two choices on one subject can both hold.

A save is standing when a category it carries has the registry trait `standing`; no category is named here. The rules
are the standing-rules block that recall reads for its turn (`standing_rules`), over the pages of the subject that the
catalogue's indexes name, for the caller's own view. The block is pinned when it is read and guarded and filtered when
the reply is built, as a recall's block is at terminal egress, so a page the caller may not read, or a line holding a
credential, is never named, and each unit decided is receipted. A save's list is read before the save runs or queues, so
a queued save's receipt carries it; a replay of a committed save drops the save's own rules from it. A preview, which
writes nothing, is read by the dispatcher inside its own read-only scope (`read_preview`). A reading that did not cover
the whole subject, its pages that the catalogue has not folded yet included, says so on the reply, never as an empty list.

A caller from whom any page could be withheld gets one fixed answer, the not-checked warning, and nothing is read for it.
A list, a silence or a warning that followed from the subject's pages would tell it that withheld pages exist.
"""

from __future__ import annotations

import contextvars
import logging
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import (
    context_catalogue,
    context_views,
    find,
    memory_refs,
    page_names,
    project_keys,
    request_budget,
    save_answer,
    semantic_language_registry,
    semantic_units,
    source_taxonomy,
    standing_rules,
    topic_carriers,
    vocabulary_resolution,
    working_set,
)
from .governance import egress
from .vault_store import read as store_read

log = logging.getLogger(__name__)

#: The reply key, and the most candidates one reply names. A list longer than this is no help to an agent that must
#: judge each against its new rule.
KEY = "possible_supersedes"
#: The grouped commands whose saves can carry a standing choice: `create_note` and `add_observation`.
REMEMBER, OBSERVE = "remember", "observe_memory"
MAX_CANDIDATES = 3
#: Resource bounds, not vault vocabulary: the pages of one subject that a save reads for rules (the most recently
#: active that the caller sees), and the seconds the reading may take. Under the save's answer budget the reading
#: takes at most `ANSWER_SHARE` of the window that is left, so the save keeps the rest for its own wait.
MAX_SUBJECT_PAGES = 200
MAX_SECONDS = 0.25
#: The pages one reading opens and parses, the best by their indexed rules: opening them is what a reading costs.
#: It leaves room for rules that are withheld or already replaced above the few that a reply names.
MAX_OPENED_PAGES = 12
#: The pages not folded into the catalogue yet that one reading opens to learn their subject; past it the subject is
#: partly checked.
MAX_UNFOLDED_PAGES = 32
ANSWER_SHARE = 0.25
STAGE = "write.possible_supersedes"
#: Unit lines in a reply are one line each; a longer rule is cut here, with its ref left whole.
MAX_LINE_CHARS = 240

UNCHECKED_WARNING = (
    "Earlier standing choices on this subject were not checked, so none is listed. Search the subject before you save "
    "another standing choice on it."
)
PARTIAL_WARNING = (
    "Earlier standing choices on this subject were only partly checked, so the list may miss one. Search the subject "
    "before you save another standing choice on it."
)


@dataclass(frozen=True, slots=True)
class Save:
    """What a standing save says and where it sits: the text that ranks the candidates, and its subject."""

    text: str
    topics: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()
    #: The page the save lands on, as the call names it, when it lands on an existing one.
    page: str | None = None
    #: The save's own standing rules, one line each as the list shows them.
    rules: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Reading:
    """What the read before a save found, held until its reply is built."""

    root: Path
    caller: Any
    #: The standing-rules block, pinned for its guard; None when it could not be read at all.
    block: dict[str, Any] | None
    #: Whether the reading covered the whole subject: every page of it, within the bounds.
    whole: bool
    #: A save's decisions while it read, which its reply's receipt records; a preview's are in the dispatcher's own.
    decided: egress.DisclosureCollector | None = None
    #: The save's own rules, which a retry of it must not list.
    own: tuple[str, ...] = ()

    def reply(self, command: str, request: Mapping[str, Any], *, replayed: bool = False) -> dict[str, Any] | None:
        """The reply keys for the save, after the checks a recall's block passes at terminal egress; None when it adds nothing.

        The pinned block is decided again for the caller (`standing_rules.guard_block`), recording each decision in
        the disclosure boundary that is open, then the keys go through the same egress filter as the reply's own
        fields. A list that could not be read is a warning, never an empty list, because an unread subject is not a
        subject with no earlier choice. It raises only what the dispatcher converts, such as a spent read budget.
        """
        try:
            return self._reply(command, request, replayed)
        except Exception:  # noqa: BLE001 - an aid on a save must not fail the save it rides on
            log.warning("possible supersessions unavailable", exc_info=True)
            return {"warnings": [UNCHECKED_WARNING]}

    def receipted_reply(self, command: str, request: Mapping[str, Any], *, replayed: bool = False) -> dict[str, Any] | None:
        """`reply` for a save, in a disclosure boundary of its own whose receipt records each unit that it decides.

        A save's dispatcher holds no disclosure boundary, and a queued save never reaches it, so the reply holds its
        own, and its receipt also records what the reading decided before the save. It runs after the save, outside the
        dispatcher, so nothing may raise here. A list whose receipt cannot be written is not released: the reply says
        that the subject was not checked.
        """
        try:
            with egress.disclosure_boundary(self.root, command) as collector:
                if self.decided is not None:
                    collector.adopt(self.decided)
                extra = self.reply(command, request, replayed=replayed)
                if not (isinstance(extra, Mapping) and KEY in extra):
                    # Nothing was shown, so the receipt must not claim the reading's releases.
                    collector.discard_release_outcomes()
                egress.emit_boundary_receipt(collector)
            return extra
        except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - the save ran; its own reply stands
            log.warning("possible supersessions unavailable", exc_info=True)
            return {"warnings": [UNCHECKED_WARNING]}

    def _reply(self, command: str, request: Mapping[str, Any], replayed: bool) -> dict[str, Any] | None:
        if self.block is None:
            return {"warnings": [UNCHECKED_WARNING]}
        guarded = standing_rules.guard_block(self.root, self.caller, self.block)
        if guarded.get("state") == "unavailable":
            return {"warnings": [UNCHECKED_WARNING]}
        listed = [_candidate(item) for item in guarded.get("items", ())]
        # A retry may be read after its save committed, so the subject may already hold the save's own rules.
        found = [item for item in listed if not (replayed and item["line"] in self.own)][:MAX_CANDIDATES]
        # A block cut at its rows, or whose one rule did not fit its room, names less than the subject holds.
        left_out = guarded.get("state") == "partial" or (not found and (guarded.get("overflow_refs") or guarded.get("omitted")))
        extra: dict[str, Any] = {KEY: found} if found else {}
        if left_out or not self.whole:
            extra["warnings"] = [PARTIAL_WARNING if found else UNCHECKED_WARNING]
        if not extra:
            return None
        filtered = egress.postfilter(command, extra, self.root, request_kwargs=request)
        # Cut after the filter, never before: it matches whole tokens, so a token that straddled the cut would leak.
        for item in filtered.get(KEY) or ():
            if isinstance(item, dict) and isinstance(item.get("line"), str):
                item["line"] = _cut(item["line"])
        return filtered


#: Set while any command is being served, so a command that a save runs inside itself reads nothing for a reply nobody sees.
_SERVING: contextvars.ContextVar[bool] = contextvars.ContextVar("possible_supersedes_serving", default=False)


@dataclass(slots=True)
class _Preview:
    """A preview of a save that the dispatcher reads inside its own read-only scope; `taken` once it has."""

    command: str
    request: Mapping[str, Any]
    arguments: Mapping[str, Any]
    taken: bool = False


#: The preview of the call being served, for its dispatcher; a command that the call runs inside itself sees None.
_PREVIEW: contextvars.ContextVar[_Preview | None] = contextvars.ContextVar("possible_supersedes_preview", default=None)


@contextmanager
def serving(
    command: Any, injected: tuple[Any, ...], request: Mapping[str, Any], arguments: Mapping[str, Any],
) -> Iterator[Callable[[Any], dict[str, Any] | None]]:
    """Read a save's additions before it runs; yields the function that returns them for the reply the call ends in.

    Only the outermost call of a request reads, and never the intake's own replay of a queued save, whose caller was
    answered when the save queued. A call that the dispatcher counts read-only (a preview) is left to the dispatcher,
    which reads it in the call's one request snapshot and disclosure boundary (`read_preview`), so the function then
    adds nothing, or the not-checked warning if the dispatcher never read it. `request` is the call's own keyword
    arguments, which the egress filter reads; `arguments` are the leaf arguments that the save is made of.
    """
    from . import write_intake
    from .governance.egress import is_vault_root

    reading: Reading | None = None
    preview: _Preview | None = None
    if (
        not _SERVING.get() and injected and command.name in (REMEMBER, OBSERVE)
        and is_vault_root(injected[0]) and not write_intake.intake_replay_running()
    ):
        if _read_only(command, arguments):
            preview = _Preview(command.name, request, arguments)
        else:
            reading = _read_before_save(Path(injected[0]), command.name, arguments)
    serving_token, preview_token = _SERVING.set(True), _PREVIEW.set(preview)
    try:
        yield lambda result: _additions(command.name, request, reading, preview, result)
    finally:
        _PREVIEW.reset(preview_token)
        _SERVING.reset(serving_token)


def read_preview(command: str, root: Any) -> Callable[[Any], Any] | None:
    """For the dispatcher's read-only path: read a preview's candidates now, in the call's own request snapshot.

    Returns the step that adds them to the reply. The dispatcher runs it in its terminal filter, before that filter
    and inside its disclosure boundary, so each unit is decided live and receipted as recall's block is. None for any
    other call. It raises only what the dispatcher converts.
    """
    preview = _PREVIEW.get()
    # `taken` is not checked here: a store retry runs the dispatcher body again, and each attempt has its own
    # snapshot and boundary, so each reads again. `taken` only tells `_additions` that the dispatcher read it.
    if preview is None or preview.command != command:
        return None
    preview.taken = True
    reading = read(Path(root), preview.command, preview.arguments)
    if reading is None:
        return None
    return lambda result: merge(result, reading.reply(preview.command, preview.request))


def _read_only(command: Any, arguments: Mapping[str, Any]) -> bool:
    """Whether the dispatcher counts the call read-only, by its own classifier; a call it refuses counts as a save."""
    from .commands import invocation_is_read_only
    from .governance.egress import SelectorCoverageError

    try:
        return invocation_is_read_only(command, dict(arguments))
    except SelectorCoverageError:
        return False


def _read_before_save(root: Path, command: str, arguments: Mapping[str, Any]) -> Reading | None:
    """A save's reading, before the save runs or queues: outside the dispatcher, so it never raises.

    Its decisions are collected apart from the save's own, for the reply's receipt (`Reading.receipted_reply`).
    """
    try:
        with egress.disclosure_boundary(root, command) as decided:
            reading = read(root, command, arguments)
    except request_budget.ReadBudgetExhausted:
        # No dispatcher runs yet to convert it, and the aid must not fail its save: the subject is unread.
        log.warning("possible supersessions unavailable", exc_info=True)
        return Reading(root, None, None, False)
    return None if reading is None else replace(reading, decided=decided)


def _additions(
    command: str, request: Mapping[str, Any], reading: Reading | None, preview: _Preview | None, result: Any,
) -> dict[str, Any] | None:
    if preview is not None:
        # The dispatcher merged a preview's list into its reply. A preview that it never read was not checked.
        return None if preview.taken else {"warnings": [UNCHECKED_WARNING]}
    if reading is None:
        return None
    return reading.receipted_reply(command, request, replayed=_sent_before(result))


def _sent_before(result: Any) -> bool:
    """Whether the call may be a retry of a save that has landed, so its subject may already hold its own rules.

    A direct save's retry says `replayed`. A resend of a queued save says so in no field of its own, whether it
    landed, landed with a failed follow-up or is landing now, so any reply about a queued save counts.
    """
    return isinstance(result, Mapping) and (result.get("replayed") is True or "queued_write" in result)


def read(root: Path, command: str, arguments: Mapping[str, Any]) -> Reading | None:
    """The reading that a save of a standing choice gets, or None when the call is not one or its subject has no page.

    A fault is an unread reading, whose reply says that the subject was not checked. It raises only what the dispatcher
    converts, such as a spent read budget.
    """
    try:
        registry = semantic_language_registry.load_admitted(root) or semantic_language_registry.core_registry()
        save = _standing_save(root, registry, command, arguments)
        if save is None:
            return None
        if egress.caller_restricted(root):
            # Before the subject is touched, so neither the reply nor its time depends on a page that is withheld.
            return Reading(root, None, None, False)
        reading = _read(root, save)
        return None if reading is None else replace(reading, own=save.rules)
    except Exception:  # noqa: BLE001 - an aid on a save must not fail the save it rides on
        log.warning("possible supersessions unavailable", exc_info=True)
        return Reading(root, None, None, False)


#: The one step a non-empty list asks for. An agent that was only shown the list asked the person for a go-ahead instead.
NEXT_STEP = (
    f"If this replaces a `{KEY}` choice, supersede it on its own page with edit_note(action=\"supersede_observation\"); "
    "if unsure which, name the candidate to the person."
)


def merge(result: Any, extra: Mapping[str, Any] | None) -> Any:
    """The reply with its additions; a reply that is not a mapping is returned as it is."""
    if not extra or not isinstance(result, dict):
        return result
    merged = dict(result)
    for key, value in extra.items():
        if key == "warnings":
            merged["warnings"] = [*(merged.get("warnings") or ()), *value]
        elif key not in merged:
            merged[key] = value
    if extra.get(KEY):
        # The step leads the reply's own: it is this save's own, and the sweep's ask that follows it is every save's.
        own = merged.get("next_action")
        if own is None:
            merged["next_action"] = NEXT_STEP
        elif isinstance(own, str) and len(own.split()) > 1:
            merged["next_action"] = f"{NEXT_STEP} {own}"
        else:
            # A structured or one-word step is a protocol value that takes no prose, so the sentence sits beside it.
            merged[f"{KEY}_next"] = NEXT_STEP
    return merged


def _standing_save(
    root: Path, registry: Any, command: str, arguments: Mapping[str, Any],
) -> Save | None:
    """The save these arguments make when one of its units carries the `standing` trait, else None."""
    if command == REMEMBER:
        content, title = arguments.get("content"), arguments.get("title")
        if not isinstance(content, str) or not isinstance(title, str):
            return None
        units = semantic_units.parse_semantic_units(
            content, language_registry=registry, validate=False, page_type=arguments.get("note_type"),
        ).units
        rules = [unit.content for unit in units if standing_rules.is_rule(registry, unit)]
        if not rules:
            return None
        topics = [*_listed(arguments.get("topics")), *_listed(arguments.get("domain"))]
        projects = [*_listed(arguments.get("project")), *_listed(arguments.get("projects"))]
        return Save("\n".join([title, *rules]), tuple(topics), tuple(projects), rules=tuple(map(_line, rules)))
    if command == OBSERVE:
        operation = arguments.get("operation", "add")
        content, category, path = arguments.get("content"), arguments.get("category"), arguments.get("path")
        names_unit = any(arguments.get(key) for key in ("unit", "unit_ref", "span", "transition_token"))
        # nosemgrep: ep-word-membership -- values of `observe_memory.ObserveOperation`, the operations that add a unit.
        if operation not in ("add", "insert", "validate") or not isinstance(content, str) or not category:
            return None
        if operation == "validate" and names_unit or not isinstance(path, str):
            return None
        labels = [category] if isinstance(category, str) else list(category)
        line = f"- [{semantic_units.render_categories(labels)}] {content}"
        units = semantic_units.parse_semantic_units(
            f"## Observations\n\n{line}\n", language_registry=registry, validate=False,
        ).units
        rules = [unit.content for unit in units if standing_rules.is_rule(registry, unit)]
        if not rules:
            return None
        return Save(content, page=path, rules=tuple(map(_line, rules)))
    return None


def _listed(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [item for item in value if isinstance(item, str)] if isinstance(value, (list, tuple)) else []


def _page_path(root: Path, raw: str) -> str:
    """The vault path an observation's `path` names, found the way `observe_memory` finds it, without a lock."""
    named = raw.strip()
    if not memory_refs.names_reference(named):
        named = page_names.resolve_page(root, named, prefer=page_names.prefer_editable, field="path", by_stem=True)
    return memory_refs.resolve_identifier_read_only(root, named)


def _read(root: Path, save: Save) -> Reading | None:
    """The standing rules in force on the save's subject, ranked for the save; None when the subject has no page.

    Only for a caller from whom nothing is withheld (`read`).
    """
    seconds, started = MAX_SECONDS, time.monotonic()
    if (answer_by := save_answer.wait_deadline()) is not None:
        seconds = min(seconds, ANSWER_SHARE * max(0.0, answer_by - started))
    # `bound_to`, not `capped`: a call with no budget of its own must still end on time.
    with request_budget.bound_to(seconds), request_budget.optional_read(STAGE) as run:
        if run:
            # One store view for the whole reading: each page read opens its own connection otherwise, and those cost more
            # than the pages. It first waits a moment for the rows of the writes before it, such as a rule saved just now. A
            # preview joins its request's view. A save's ends here, before the save runs and commits.
            with store_read.request_snapshot(root, catch_up=True, holder=STAGE):
                # Finding the pages may take half of what is left, so the other half reads the rules of those it found.
                stop_at = (time.monotonic() + started + seconds) / 2
                caller = context_views.CallerView.current(root)
                pages = _subject_pages(root, caller, save, lambda: time.monotonic() >= stop_at)
                if pages is None:
                    return Reading(root, caller, None, False)
                leads, whole = pages
                if not leads:
                    # A subject with no page to read has no rule to list. A subject the bounds cut short is unread.
                    return None if whole else Reading(root, caller, None, False)
                block = standing_rules.in_force(
                    root, caller, leads, query=save.text, snapshot=find.FreshnessSnapshot(root),
                    shortlist=standing_rules.Shortlist(pages=MAX_OPENED_PAGES, rules=MAX_CANDIDATES),
                )
                # A page whose rows still lag its write may hold a rule that the block could not see.
                return Reading(root, caller, block, whole and not store_read.rows_lag(root, leads.keys()))
    # The budget ended the read: the subject is unread, not empty.
    return Reading(root, None, None, False)


def _subject_pages(
    root: Path, caller: Any, save: Save, stop: Callable[[], bool],
) -> tuple[dict[str, str], bool] | None:
    """The pages (path to ref) of the save's subject that this caller sees, and whether they are all of them.

    A page shares the subject when its declared topics resolve to one of the save's topics, it names one of the save's
    projects, or a topic carrier of the vault files it there. The catalogue's indexes name them, so the cost is the
    subject's pages and not the catalogue's. A page that changed since the catalogue's last fold, such as one saved a
    moment ago, is read itself instead. Pages that declare no topic and no project, and join one only through a home or
    a membership relation, are not reached. At most `MAX_SUBJECT_PAGES` come, the unfolded first and then the most
    recently active. They are not all when the catalogue may miss a page that it cannot name. None when it cannot say.
    """
    taxonomy = source_taxonomy.load_taxonomy(root)

    def resolved(raw: Iterable[str]) -> tuple[str, ...]:
        return vocabulary_resolution.resolve_topics(taxonomy, tuple(raw)).resolved

    with closing(context_catalogue.ContextCatalogue(root)) as catalogue:
        if not catalogue.built():
            return None
        unfolded = context_catalogue.unfolded(root, catalogue)
        whole = unfolded is not None
        behind = catalogue.pending().keys() if unfolded is None else unfolded
        topics, projects = set(resolved(save.topics)), set(save.projects)
        carriers = [
            carrier for carrier in (topic_carriers.load(root).carriers if caller.carriers_admitted else ()) if carrier.active
        ]
        page = _page_path(root, save.page) if save.page else None
        own = [entry for entry in catalogue.entries_by_id([page]) if caller.sees(entry.path)] if page else []
        if page in behind and caller.sees(page) and (declared := context_catalogue.declared(root, page)) is not None:
            projects.update(declared.projects)
            topics.update(resolved(declared.topics))
            for carrier in carriers:
                if declared.reached_by(carrier.kind, carrier.match):
                    topics.update(resolved(carrier.topics))
        elif own:
            projects.update(own[0].projects)
            joined = catalogue.memberships(
                own, projects=caller.projects_admitted, carriers=caller.carriers_admitted, homes=caller.homes_admitted,
            )
            topics.update(joined.topics.get(own[0].entry_id, ()))
        if caller.projects_admitted:
            registry = project_keys.load_project_registry(root)
            for key in save.projects:
                topics.update(resolved(registry.domains_for(key)))
            # A project files its pages under its registry domains, so those of a project that files under the subject count.
            projects.update(key for key in registry.project_to_domains if topics.intersection(resolved(registry.domains_for(key))))
        reached = [(carrier.kind, carrier.match) for carrier in carriers if topics.intersection(resolved(carrier.topics))]
        if not topics and not projects:
            return {}, whole
        leads: dict[str, str] = {}
        for position, path in enumerate(sorted(behind)):
            if position == MAX_UNFOLDED_PAGES or stop():
                whole = False
                break
            request_budget.checkpoint()
            if not caller.sees(path) or (declared := context_catalogue.declared(root, path)) is None:
                continue
            if (
                topics.intersection(resolved(declared.topics)) or projects.intersection(declared.projects)
                or any(declared.reached_by(kind, match) for kind, match in reached)
            ):
                leads[path] = declared.ref or path
        sharing = catalogue.entries_sharing(
            lambda raw: bool(topics.intersection(resolved((raw,)))), projects=projects, reached=reached,
        )
        if sharing is None:
            return None
        # Newest first and loaded as they are taken, so the read ends at the cap or the budget without loading the subject.
        for position, entry in enumerate(sharing):
            if position and not position % request_budget.CHECKPOINT_EVERY:
                request_budget.checkpoint()
            if stop():
                return leads, False
            if not entry.path or entry.path in behind or entry.path in leads or not caller.sees(entry.path):
                continue
            if len(leads) >= MAX_SUBJECT_PAGES:
                return leads, False
            leads[entry.path] = entry.ref or entry.path
        return leads, whole


def _line(text: str) -> str:
    """A rule as the list shows it: one line of the unit's bounded text."""
    return " ".join(working_set.bounded_text(text).split())


def _cut(line: str) -> str:
    """A line within `MAX_LINE_CHARS`."""
    return line if len(line) <= MAX_LINE_CHARS else line[: MAX_LINE_CHARS - 1].rstrip() + "…"


def _candidate(item: Mapping[str, Any]) -> dict[str, Any]:
    """One listed rule with its whole line; the reply cuts it after the egress filter has read it whole."""
    line = " ".join(str(item.get("text") or "").split())
    out: dict[str, Any] = {"ref": item["ref"], "line": line, "page": item.get("page_ref")}
    if item.get("date"):
        out["date"] = item["date"]
    return out

"""Once a day, check what the save core wrote on this machine (OpenSpec change `move-the-evermatter-core-to-rust`).

A save that the core commits is Python's own save in another language, and the save oracle holds the two equal on
invented vaults. This audit looks at the real ones. Outside any request it takes the core's saves since the last
audit and proves four things on a private copy of the store: each page holds the bytes that its save committed,
the rows of a sample of the pages are the ones that Python makes of the same bytes, the receipts of the
records form one chain, and a save that its request alone settles did what was asked (`save_audit_asked`). A sample of
Python's own pages is derived beside them, so that a difference which every page shows is not taken for the core's. Each
night it also looks again at every page and row that a save of the last week names, whoever changed them since, and asks
whether the store is still the one that the last audit saw (`save_audit_kept`). What it did not reach stands first in
line the next night. It does not plan a save again, so a wrong count on an index page stays unseen here.

It changes nothing. A difference stands in the service's status with the command that made it, whose switch the owner
can then put back to Python. What could not be judged is counted by reason and never reads as equal. The columns that no
audit can judge stand by name beside the finding (`NOT_COMPARED`).

The same process and the same rules look at each save by itself right after its commit too, and withdraw its command when it
is wrong (`save_check`). This audit stays for what only a whole store shows.

It is off unless `EVERMATTER_SAVE_AUDIT` is ``on``, and runs only in the process that serves one owner's machine. The
work is a child process at low priority with a bound on its pages, its time and its memory (`save_audit_child`), which
holds a copy of the store and no way to the live one. The service ends it when memory runs short.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import queue
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    __version__,
    cloud_cell,
    foreground_activity,
    media_brakes,
    private_state,
    service_standby,
    state_paths,
)
from .governance.principal import owner_local_thread
from .sensor_worker import child_env

log = logging.getLogger(__name__)

SETTING = "EVERMATTER_SAVE_AUDIT"
STORE_DIRNAME = "save-audit"
#: The private folder beside the store in which the core keeps each save's request and the bytes that it replaced.
JOURNAL_DIRNAME = "save-core"
RECORD_STEM = "status"
SCHEMA = 1
#: The record that says since when this release makes saves.
RELEASE_STEM = "release"

#: The local hour at which a day's audit falls due. It then waits for a quiet moment.
DUE_HOUR = 3
#: How long no request may have run before an audit starts, so that it never starts under a conversation.
IDLE_SECONDS = 60.0
#: How long the core keeps a save's outcome and journal, and so the longest window that an audit can look back on.
KEPT_SECONDS = 7 * 86_400.0
#: The bounds of one audit. The pages bound a normal audit, and the time for deriving them bounds one on a slow or busy
#: machine. What waits after either stands first in line the next night.
PAGES, OWN_PAGES, DERIVE_SECONDS = 600, 20, 360.0
AUDIT_SECONDS, COPY_SECONDS = 600.0, 900.0
#: The most time that the check of saves right after their commit may take, and its process to start and to end.
CHECK_SECONDS, START_SECONDS = 60.0, 60.0
#: The signals by which a process ends for a fault of its own. Any other one comes from outside.
CRASHES = (signal.SIGABRT, getattr(signal, "SIGBUS", signal.SIGSEGV), signal.SIGFPE, signal.SIGILL, signal.SIGSEGV)
#: An audit that the service ended starts again after an hour, at most this often in one day.
RETRY_SECONDS, ATTEMPTS = 3600.0, 3
#: A save whose token is younger may still commit, so it belongs to the next audit.
SETTLED_SECONDS = 60.0
_POLL_SECONDS = 300.0
_WATCH_SECONDS = 1.0
#: How far ahead of an audit a save's token must be before its clock, and not its age, is the reason.
AHEAD_SECONDS = 7200.0
#: The most lost saves that a record names.
LOST_NAMED = 10
#: How many audits the record keeps, and how many differing pages of each it names.
KEPT_AUDITS, KEPT_EXAMPLES = 14, 50

# State values are this status protocol's own, not vault vocabulary.
OFF, NEVER, NO_SAVES = "off", "never", "no_saves"
#: ``checked_pages_equal`` says nothing about the pages that the same record counts as unchecked.
EQUAL, DIFFERENT, INCOMPLETE = "checked_pages_equal", "different", "incomplete"
#: The same, but of at least one command the audit judged fewer than `JUDGED_SHARE` of the saves by what their requests asked
#: for. ``judged_by_request`` in the same record says how many of each operation it was (`operation_of`).
REQUESTS_UNJUDGED = "checked_pages_equal_requests_unjudged"
#: The core gets no more saves of an operation when the kept audits of this release looked at so many or more of them, and could
#: judge less than this share by their requests (`mostly_unjudged`). Fewer saves say nothing about an operation, and below a half
#: a clean audit speaks for the smaller part of what the core does.
TELLING_SAVES, JUDGED_SHARE = 10, 0.5
#: Why a save is not judged that an earlier release made: the audit has only the writers of this one.
ANOTHER_RELEASE = "another_release"
#: Why a part of a save is not judged where a rule raised. The check of each save tries such a save again (`save_check`).
JUDGE_FAILED = "judge_failed"
#: The states of an audit that did its work and found no difference.
SOUND = (EQUAL, REQUESTS_UNJUDGED)
#: The receipts of a store that was put back or rewritten since the last audit, and of one that is damaged.
_UNPROVED = ("rewritten", "broken")
#: The store beside the last audit's record: no earlier record, the same store, another one, or an older copy of the same.
AGE_FIRST, AGE_FOLLOWS, AGE_OTHER, AGE_PUT_BACK = "first_seen", "follows", "another_store", "put_back"


class _Counts(NamedTuple):
    """What the audit found of the saves of one command. A line of the process names the command under the check that it is of."""

    #: The text of the pages.
    text: Counter[str]
    #: The rows that the store derives from the pages, and the rows of the collections.
    rows: Counter[str]
    #: What the request asked for.
    asked: Counter[str]


class Judged(NamedTuple):
    """What the rules of a command read of its requests. Each argument that the registry declares stands in one of the first three,
    and a part of an argument that has a model of its own as ``argument.part``."""

    #: A rule holds the save against them.
    arguments: tuple[str, ...]
    #: No rule reads them, and `NOT_COMPARED` says so as ``request.NAME``.
    named: tuple[str, ...]
    #: No rule reads them, and a wrong save could hide behind them: Python makes a save that has one.
    left_to_python: tuple[str, ...] = ()
    #: The operations that have a rule, as `save_route._ACCEPTED` names them. Empty: all of the command. An operation of the
    #: write door has arguments of its own, so it has a rule of its own too, under its own name.
    operations: tuple[str, ...] = ()

    def without_a_rule(self, given: Mapping[str, Any]) -> list[str]:
        """The arguments of a request that are neither judged nor named."""
        known = {name.partition(".")[0] for name in (*self.arguments, *self.named)}
        return [name for name, value in given.items() if value is not None and name not in known]


#: The saves that a rule judges by their requests (`save_audit_asked`), by their command or by their operation of the write
#: door. The core gets no other save (`save_route.not_ready`).
JUDGED: dict[str, Judged] = {  # nosemgrep: ep-word-dict -- the commands, operations and arguments that have a rule
    "add_observation": Judged(
        ("note", "category", "text", "tags", "context", "links.relation", "links.page", "kind", "verdict", "anchor", "as_of",
         "until", "check_by"),
        ("unlinked_reason", "review", "preview", "detail"),
        ("replaces", "why")),
    "edit_note": Judged(
        ("note", "action", "old_text", "new_text", "replace_all", "edits.old_text", "edits.new_text", "edits.replace_all", "tags",
         "fields", "heading", "position", "create_missing", "observation", "expected_revision", "category", "text", "context",
         "links.relation", "links.page", "kind", "as_of", "verdict", "unit", "span"),
        ("why", "retire_units", "unlinked_reason", "review", "preview", "detail"),
        operations=("replace_text", "replace_section append", "replace_section prepend", "replace_section replace", "set_tags",
                    "set_fields", "edit_observation", "edit_observation links", "supersede_observation", "link_observation")),
    "create_note": Judged(
        ("title", "content", "type", "project", "projects", "sources", "tags", "domain", "fields", "sensitivity"),
        ("unlinked_reason", "suggest_links", "review", "preview", "detail"),
        ("vocabulary_decision.evidence_fingerprint", "vocabulary_decision.outcome", "vocabulary_decision.canonical")),
    "supersede_note": Judged(
        ("note", "title", "content", "type", "project", "projects", "sources", "tags", "fields"),
        ("why", "unlinked_reason", "preview", "detail"),
        ("by", "vocabulary_decision.evidence_fingerprint", "vocabulary_decision.outcome", "vocabulary_decision.canonical")),
    "save_episode": Judged(
        ("summary", "episode", "subject", "worked_on", "decided", "open", "said", "about", "client", "sensitivity"), ("detail",)),
    "add_record": Judged(
        ("collection", "item", "body", "effective_at"), ("why", "hold", "detail"),
        ("new_collection.natural_key", "new_collection.references", "held", "sensitivity", "options"), ("row",)),
    "edit_record": Judged(
        ("collection", "record", "changes", "effective_at"), ("why", "detail"),
        ("body", "held", "refresh_presentation", "options")),
    "add_plan_item": Judged(("collection", "item", "body"), ("why", "detail")),
    "edit_plan_item": Judged(
        ("collection", "plan_item", "changes", "status", "body"), ("why", "detail"), operations=("changes", "status")),
    "save_source": Judged(
        ("title", "source_kind", "content", "url", "files.file_id", "files.mime_type", "files.file_name", "files.diarize",
         "files.tracks", "domain", "projects", "tags", "why", "document_form", "options"),
        ("files.download_url", "detail"), ("upload.path", "upload.filename", "sensitivity"), ("text", "files")),
    "save_evidence": Judged(
        ("scope", "category", "name", "text", "files.file_id", "files.mime_type", "files.file_name", "files.diarize",
         "files.tracks", "description", "title", "domain"),
        ("files.download_url", "detail"), ("upload.path", "upload.filename", "sensitivity", "options"), ("text", "files")),
    "connections.create_entity": Judged(
        ("entity_type", "name", "summary", "slug", "why_in_kb", "tags", "aliases", "connections", "relations", "identity_decision",
         "affiliation", "relationship", "domain", "language", "repo", "license", "used_in", "decided", "project",
         "decision_status"),
        ("detail",), ("entity_family", "registry_scope", "facets", "ref")),
    # What a person sees of a suggestion has a mark of its own, which no later index gives again.
    "connections.accept_relation": Judged(
        ("ref", "path", "expected_hash", "requested_relation"), ("expected_fingerprint", "why")),
    "files.move": Judged(
        ("old_path", "new_path", "update_wikilinks"), ("allow_curated", "preview_digest", "detail"),
        ("fields", "promotion_reason", "validate_only")),
    "files.delete": Judged(
        ("path", "confirm", "force_orphan", "force_superseded", "expected_dead_inbound"), ("detail",), ("recursive", "allow_curated")),
    "files.recover": Judged(("trash_path", "path", "restore_path"), ("detail",)),
    "files.classify": Judged(
        ("path", "sensitivity", "revert_record", "reason", "expected_hash", "validate_only"), ("detail",)),
    # A copy at a path of the machine lies outside the vault, where the audit does not look.
    "pack.export": Judged(("pack", "selection", "accept"), ("detail",), ("to",)),
    "schema.save": Judged(
        ("subject", "proposal", "expected_hash", "why"), ("detail",),
        ("name", "registry_scope", "review", "vocabulary_ref", "vocabulary_fingerprint")),
    "schema.restore": Judged(("subject", "version", "expected_hash", "why"), ("detail",), ("registry_scope", "review")),
    "schema.bind_project": Judged(("project", "target"), ("detail",)),
    "schema.unbind_project": Judged(("target",), ("detail",)),
}


#: What a save stores of a page and no audit can make again: when it was, why, what is drawn at random, and what the caller said
#: that the text of the page does not hold. A row's own `unjudged` adds what could not be judged of that page alone. A row of
#: `store_path_keys` that is gone stays unseen too: a store fills it in when it opens, the copy of the audit as well.
#: `files_on_the_disk` stands for the bytes of each file that is no page: the store has only their hash, and the audit opens none.
#: `asked.index_pages`, `asked.log`, `asked.log_archive`, `asked.history_entries` and `asked.review_records` are the pages that the
#: service writes with any save: no check asks whether they are what the request makes of them. Of an entry of the history only the
#: text that it keeps is judged, by the text that the save replaced. A full log gives its older entries
#: to the archive, and every save changes the log, so what one save left of it is rarely known. `asked.pages_beside_a_row` is a
#: page that the save of a row or of an exported pack wrote and did not name: its later saves state the same revision, and the
#: store says which operation wrote a page, not which save. Of the identity that a save gives a page only the
#: form is judged, and of its moments only how far they are from the commit. `asked.unit_names_of_the_past` is why a unit has a
#: number at the end of its name.
#: `asked.titles_of_the_past` is a title that another page had at the save and lost since: the page that the save changed for that
#: title then looks like the only one with it. Beside a row of a collection stand its path as a page (`item_rows.view_path`), the
#: rows that it names (`item_references`), the totals that its manifest declares (`rollup_*`), the values of a field in time
#: (`field_spans`), the counts of a cursor (`query_cursor_state`) and how far these and the dates are kept (`*_state`): no check
#: makes them again, nor the fields and the key that the store holds beside the text of a manifest (`collection_manifests.*`).
#: ``request.*`` are the arguments of a call that no rule reads (`Judged.named`).
NOT_COMPARED = (  # nosemgrep: ep-word-set -- the closed column names of the store's schema, not vocabulary.
    "asked.header_identity", "asked.header_moments", "asked.history_entries", "asked.index_pages", "asked.log",
    "asked.log_archive", "asked.pages_beside_a_row", "asked.review_records", "asked.titles_of_the_past", "asked.unit_names_of_the_past",
    "collection_manifests.natural_key_json", "collection_manifests.schema_json", "field_span_state", "field_spans", "files_on_the_disk",
    "item_date_state", "item_references", "item_rows.view_path", "pages.mtime_ns", "projection_state.stat_identity",
    "query_cursor_state", "rollup_buckets", "rollup_definitions", "rollup_members", "store_audit.at", "store_audit.reason",
    "store_canonicity.derived_from_path", "store_canonicity.superseded_revision", "store_manifest.mtime_ns",
    "store_pages.mtime_ns", "store_path_keys.path", "store_relationship_history", "store_relationships",
    "store_unit_aliases", "store_unit_ids", "unit_revisions.revision",
    *sorted({f"request.{name}" for each in JUDGED.values() for name in each.named}),
)
#: The command under which Python's own pages of the day count: how far a page that no core wrote differs.
PYTHON = "python"
#: The name under which the saves count whose journal cannot be read: only the journal names a save's command.
NO_JOURNAL = "no_journal"
#: The most memory that this process may take. The names of every page of a large vault fit in a fraction of it.
MEMORY_BYTES = 1 << 30


def edit_operation(args: Mapping[str, Any]) -> str | None:
    """The name of an edit as `save_route._ACCEPTED` spells it: its action, with the place for the text of a section, and
    apart when it gives an observation its links, which the core saves in another way."""
    action = args.get("action")
    if action == "edit_observation" and args.get("links") is not None:
        return "edit_observation links"
    return f"{action} {args.get('position') or 'append'}" if action == "replace_section" else action


def named_operation(command: str, args: Mapping[str, Any]) -> str | None:
    """What a call asks of a command that its arguments tell apart, as `save_route._ACCEPTED` spells it. None for every other
    command. A file takes another way through the core than a text, and a new status another one than other changes."""
    if command == "edit_note":  # an edit through `observe_memory` is spelled as one of these too
        return edit_operation(args)
    if command in ("save_source", "save_evidence"):
        return "files" if args.get("files") or args.get("upload") else "text"
    if command == "edit_plan_item":
        return "status" if args.get("status") is not None else "changes"
    return None


def operation_of(command: str, request: Any) -> str:
    """The name under which a save counts for its proof: its command, and behind it the operation where `JUDGED` has rules for
    one. Fifty saves of one operation say nothing about another one of the same command."""
    args = request if isinstance(request, Mapping) else {}
    of_the_door = isinstance(args.get("arguments"), Mapping)
    named = args.get("operation") if of_the_door else named_operation(command, args)
    has_rule = isinstance(named, str) and (of_the_door and named in JUDGED or command in JUDGED and named in JUDGED[command].operations)
    return f"{command} {named}" if has_rule else command


def enabled() -> bool:
    """Whether this service can run the daily audit that saves by the core require."""
    return os.environ.get(SETTING, "").strip().lower() == "on" and not cloud_cell.cloud_mode_enabled()


# --- one audit --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Order:
    """What the service asks for. The window is in milliseconds since the epoch, as a save's token states its time."""

    vault: str
    store: str
    journals: str
    since_ms: int
    until_ms: int
    #: The head that the last audit proved; ``(0, None)`` is genesis.
    base_seq: int
    base_head: str | None
    #: The most pages whose rows are derived again, and the most of Python's own that are derived beside them.
    pages: int
    own_pages: int
    seconds: float
    #: The first moment whose saves are looked at again, and the one from which a token shows a clock that ran ahead.
    kept_ms: int = 0
    ahead_ms: int = 1 << 62
    #: What the last audit saw of the store: its revision, its id, and the newest row of its trail with the row's digest.
    base_revision: int = 0
    base_store: str | None = None
    base_mark: tuple[int, str] | None = None
    #: What the last audit did not reach: saves by token, pages with command and token, and the last kept save it looked at.
    first_saves: tuple[str, ...] = ()
    first_pages: tuple[tuple[str, str, str], ...] = ()
    kept_from: str | None = None
    #: The most time that deriving the pages may take, within ``seconds``.
    derive_seconds: float = DERIVE_SECONDS
    #: The first moment at which this release can have made a save. What Python would write of an older one is not known.
    release_ms: int = 0
    #: Whether to judge the saves of ``first_saves`` alone, on the live store (`save_audit_child.check`).
    is_check: bool = False
    #: The saves that a check does not even read, because one ended at each of them.
    without: tuple[str, ...] = ()
    #: A check judges the scope set of a page as it stands, whatever may still change it, when the save is from this moment or
    #: before.
    let_go_ms: int = 0


@dataclass(frozen=True)
class Past:
    """What an audit takes over from the ones before it: the fields of `Order` of the same names."""

    base_revision: int = 0
    base_store: str | None = None
    base_mark: tuple[int, str] | None = None
    first_saves: tuple[str, ...] = ()
    first_pages: tuple[tuple[str, str, str], ...] = ()
    kept_from: str | None = None
    #: Whether saves were dropped from the store before an audit had taken them on.
    is_late: bool = False


class Report:
    """What the lines of one audit's process add up to."""

    def __init__(self, since_ms: int, until_ms: int, past: Past = Past(), *, most: int | None = None) -> None:  # noqa: B008 - it is frozen
        self.since_ms, self.until_ms, self.past = since_ms, until_ms, past
        self.most = KEPT_EXAMPLES if most is None else most
        #: What the last look at the store's age said, and the kept pages and rows that were looked at again.
        self.store: dict[str, Any] | None = None
        self.kept: Counter[str] = Counter()
        self.kept_due = 0
        self.kept_at: str | None = None
        #: The saves, and the pages with their command, that this audit took on and has not judged. None before it took any.
        self.saves_wait: dict[str, None] | None = None
        self.pages_wait: dict[tuple[str, str], str] = {(token, page): command for command, token, page in past.first_pages}
        #: Those that a check looked at and whose scope set has yet to be made.
        self.pages_unmade: set[tuple[str, str]] = set()
        #: The save whose page a check looked at last.
        self.at: str | None = None
        #: Each save at which a rule of a check raised, with every line on it. None of these lines is counted.
        self.failed: dict[str, list[dict[str, Any]]] = {}
        self.saves: Counter[str] = Counter()
        self.saves_by_python = 0
        self.unread: Counter[str] = Counter()
        self.due: Counter[str] = Counter()
        #: How many of the due pages could not be judged when their turn came, and which bound left those that had none.
        self.unjudged_due: Counter[str] = Counter()
        self.limit = "over_limit"
        #: Why no page's scope set could be judged, or None.
        self.scope_basis: str | None = None
        self.chain: dict[str, Any] | None = None
        #: The places in the store's chain of entries that do not hold and that no judged save made.
        self.damaged: dict[int, None] = {}
        #: Why the audit ended before it had judged everything that it took on, or None.
        self.stopped: str | None = None
        self.ended = False
        self.counts: dict[str, _Counts] = {}
        #: What the audit found of the requests of each operation (`operation_of`), and its saves in which any check found a
        #: difference.
        self.requests: dict[str, Counter[str]] = {}
        self.wrong: dict[str, set[str]] = {}
        self.examples: list[dict[str, Any]] = []

    def _count(self, command: str, check: str) -> Counter[str]:
        return getattr(self.counts.setdefault(command, _Counts(Counter(), Counter(), Counter())), check)

    def take(self, line: dict[str, Any]) -> None:
        """Add one line of the process to the report."""
        if (token := line.get("failed")) is not None:
            self.failed.setdefault(token, []).append(line["line"])
            if self.saves_wait is not None:
                self.saves_wait.pop(token, None)  # the process has done with it, and `save_check` says what follows
            return
        for check in _Counts._fields:
            if (command := line.get(check)) is None:
                continue
            self._judged(self._count(command, check), command, check, line)
            if (operation := line.get("operation")) is not None:
                requests = self.requests.setdefault(operation, Counter())
                if check == "asked":
                    self._tally(requests, check, line)
                if line.get("classes"):
                    self.wrong.setdefault(operation, set()).add(line["token"])
            page = (line["token"], line["page"])
            if line.get("stands") and command != PYTHON:
                self.pages_wait.setdefault(page, command)
            elif check == "rows" and not line.get("stays"):
                self.pages_wait.pop(page, None)
            self.unjudged_due[command] += bool(line.get("is_due")) and "unchecked" in line
        if "kept" in line:
            self.kept_at = line["token"]
            self.kept["looked_at"] += 1
            self._judged(self.kept, None, line["kept"], line)
        self.kept_due = line.get("kept_due", self.kept_due)
        if "damaged_at" in line:
            self.damaged[line["damaged_at"]] = None
        if "store" in line:
            self.store = line
        if "waits" in line:
            self.saves_wait = dict.fromkeys(line["waits"])
        if self.saves_wait is not None:
            self.saves_wait.pop(line.get("read"), None)
        if (token := line.get("unmade")) is not None:
            self.pages_unmade.add((token, line["page"]))
        self.at = line.get("at", self.at)
        if (reason := line.get("unread_save")) is not None:
            self.unread[reason] += 1
            self._example(None, reason, line["token"], None, [])
        if (token := line.get("lost_save")) is not None:
            self._example(None, "outcome_missing", token, None, [])
        self.saves.update(line.get("saves", {}))
        self.saves_by_python = line.get("saves_by_python", self.saves_by_python)
        self.unread.update(line.get("unread", {}))
        self.due.update(line.get("due", {}))
        if "chain" in line:
            self.chain = line
        self.scope_basis = line.get("scope_basis", self.scope_basis)
        self.limit = line.get("limit", self.limit)
        self.stopped = line.get("stopped", self.stopped)
        self.ended = self.ended or bool(line.get("end"))

    @staticmethod
    def _tally(count: Counter[str], check: str, line: dict[str, Any]) -> None:
        if (reason := line.get("unchecked")) is not None:
            count[f"unchecked:{reason}"] += 1
            return
        count["checked"] += 1
        count["different"] += bool(line["classes"])
        for cls in sorted(set(line["classes"])):
            count[f"class:{cls}"] += 1
        for name in line.get("unjudged", ()):
            count[f"unjudged:{name}"] += 1
        count["partly"] += check == "asked" and bool(line.get("unjudged"))

    def _judged(self, count: Counter[str], command: str | None, check: str, line: dict[str, Any]) -> None:
        self._tally(count, check, line)
        if line.get("classes"):
            self._example(command, check, line["token"], line["page"] or line.get("row"), sorted(set(line["classes"])),
                          **({"beside": line["beside"]} if line.get("beside") else {}))

    def _example(self, command: str | None, check: str, token: str, page: str | None, classes: list[str], **more: Any) -> None:
        if len(self.examples) < self.most:
            self.examples.append({"command": command, "check": check, "token": token, "page": page, "classes": classes, **more})

    def _carry(self) -> dict[str, Any] | None:
        """What the next audit takes first, by name, or None when it takes on this one's whole window again.

        A save leaves the list when the store drops its result, so the list never holds more than the saves of a week.
        """
        if self.saves_wait is None or not (self.ended or self.stopped == "time"):
            return None
        kept_waits = max(0, self.kept_due - self.kept["looked_at"])
        return {"saves": list(self.saves_wait),
                "pages": [[command, token, page] for (token, page), command in self.pages_wait.items()],
                # An audit that never came to the kept saves leaves the place of the one before it.
                "kept_from": (self.kept_at or self.past.kept_from) if kept_waits or not self.kept_due else None}

    def record(self) -> dict[str, Any]:
        """The finished report. A page that was due and has no line is counted with the reason that the audit ended."""
        if not self.due:  # the audit ended before it had counted them
            self.due.update(Counter(self.pages_wait.values()))
        for command, due in self.due.items():
            count = self._count(command, "rows")
            waiting = due - count["checked"] - self.unjudged_due[command]
            if waiting > 0:
                count[f"unchecked:{self.limit}" if self.ended else f"unchecked:stopped_{self.stopped}"] += waiting
        commands = {
            command: {check: _figures(count) for check, count in checks._asdict().items()}
            for command, checks in sorted(self.counts.items())
        }
        requests = {operation: _figures(count) | {"different": len(self.wrong.get(operation, ()))}
                    for operation, count in sorted(self.requests.items())}
        own, nameless = commands.pop(PYTHON, None), commands.pop(NO_JOURNAL, None)
        kept = _figures(self.kept)
        carry = self._carry()
        waits = {"saves": len(self.saves_wait or ()), "pages": len(self.pages_wait),
                 "kept": max(0, self.kept_due - self.kept["looked_at"])}
        return {
            "since_ms": self.since_ms, "until_ms": self.until_ms, "state": self._state(commands, requests, nameless, kept),
            "judged_by_request": {operation: _by_request(figures) for operation, figures in requests.items() if operation != NO_JOURNAL},
            "requests": requests,
            "stopped": None if self.ended else self.stopped, "saves": dict(self.saves), "saves_unread": dict(self.unread),
            "saves_by_python": self.saves_by_python, "commands": commands, "no_journal": nameless, "python": own, "chain": self.chain, "store": self.store,
            "scope_basis": self.scope_basis, "damaged_at": [*self.damaged][:KEPT_EXAMPLES],
            "kept": kept, "is_whole": carry is not None, "is_late": self.past.is_late,
            "carried": {name: number for name, number in waits.items() if number} if carry else {},
            "carry": carry, "examples": self.examples, "not_compared": list(NOT_COMPARED),
        }

    def _state(self, commands: dict[str, Any], requests: dict[str, Any], nameless: dict[str, Any] | None, kept: dict[str, Any]) -> str:
        checks = [figures for command in (*commands.values(), *filter(None, [nameless])) for figures in command.values()]
        store = self.store or {}
        if (any(figures["different"] for figures in (*checks, kept)) or (self.chain or {}).get("chain") in _UNPROVED or self.damaged
                or store.get("store") == AGE_PUT_BACK):
            return DIFFERENT
        if (not self.ended or self.unread or self.scope_basis or self.past.is_late or store.get("lost") or store.get("store") == AGE_OTHER
                or (checks and not any(figures["checked"] for figures in checks))):
            return INCOMPLETE
        if any(share["judged"] < share["saves"] * JUDGED_SHARE for share in (
                _by_request(figures) for figures in requests.values())):
            return REQUESTS_UNJUDGED
        return EQUAL if checks else NO_SAVES


def _figures(count: Counter[str]) -> dict[str, Any]:
    def named(kind: str) -> dict[str, int]:
        return {name.removeprefix(kind): number for name, number in sorted(count.items()) if name.startswith(kind) and number}

    return {"checked": count["checked"], "different": count["different"],
            "classes": named("class:"), "unchecked": named("unchecked:"), "unjudged": named("unjudged:"),
            **({"partly": count["partly"]} if count["partly"] else {})}


def _by_request(figures: dict[str, Any], *without: str) -> dict[str, int]:
    """How many saves of an operation an audit had, but for those that it left out for one of these reasons, and how many of them
    it judged by what their requests asked for. ``partly``: those of the judged ones that had a part that no rule judged.
    ``different``: the saves in which any check found a difference, judged by their requests or not."""
    left = sum(number for reason, number in figures["unchecked"].items() if reason not in without)
    return {"saves": figures["checked"] + left, "judged": figures["checked"], "partly": figures.get("partly", 0),
            "different": figures["different"]}


def _few_judged(shares: Mapping[str, Mapping[str, int]]) -> list[str]:
    """The operations of whose saves too few were judged by their requests."""
    return [operation for operation, share in shares.items()
            if share["saves"] >= TELLING_SAVES and share["judged"] < share["saves"] * JUDGED_SHARE]


def in_sum(releases: Mapping[str, Mapping[str, Mapping[str, int]]]) -> dict[str, dict[str, int]]:
    """By operation, what the checks of all these releases found of its saves (`_by_request`)."""
    found: dict[str, Counter[str]] = {}
    for shares in releases.values():
        for operation, share in shares.items():
            found.setdefault(operation, Counter()).update(share)
    return {operation: {name: share[name] for name in ("saves", "judged", "partly", "different")}
            for operation, share in sorted(found.items())}


def said_of(releases: Mapping[str, Mapping[str, Mapping[str, int]]]) -> str | None:
    """How many saves of each operation were equal, different and unjudged, as one sentence that names the releases behind the
    numbers. A save with a difference never counts as equal, so a save that was different and not judged by its request stands
    under both of these."""
    over = [release for release, shares in releases.items() if shares]
    shares = in_sum(releases)
    return shares and f"Of each operation, over {'the releases' if len(over) > 1 else 'the release'} {', '.join(over)}: " + "; ".join(
        f"{operation} {max(share['judged'] - share['different'], 0)} equal"
        + (f" ({share['partly']} judged only in part)" if share["partly"] else "")
        + f", {share['different']} different, {share['saves'] - share['judged']} unjudged"
        for operation, share in shares.items()) + "." or None


def raised_at(error: BaseException) -> str:
    """The kind and the place of an error in a rule. Its text may quote a page, and so nothing tells it."""
    place = traceback.extract_tb(error.__traceback__)[-1]
    return f"{type(error).__name__} at {Path(place.filename).name}:{place.lineno}"


class _Stopped(Exception):
    """The service ended the audit, for the reason that it states."""


def run(
    vault: Path, since_ms: int, until_ms: int, base: tuple[int, str | None], *, stop: threading.Event,
    past: Past = Past(),  # noqa: B008 - it is frozen
) -> dict[str, Any]:
    """Audit the core's saves of the window, look again at the kept ones, and return the record of it."""
    report = Report(since_ms, until_ms, past)

    def ordered(scratch: Path) -> Order:
        return Order(
            vault=os.fspath(vault), store=os.fspath(_copy(vault, scratch, stop)), journals=os.fspath(journals_of(vault)),
            since_ms=since_ms, until_ms=until_ms,
            base_seq=base[0], base_head=base[1], pages=PAGES, own_pages=OWN_PAGES, seconds=AUDIT_SECONDS,
            derive_seconds=DERIVE_SECONDS, release_ms=release_ms(vault, until_ms),
            kept_ms=until_ms - int(KEPT_SECONDS * 1000), ahead_ms=until_ms + int(AHEAD_SECONDS * 1000),
            **{name: value for name, value in vars(past).items() if name != "is_late"},
        )

    judge(vault, report, ordered, prefix="scratch-", stop=stop)
    return report.record()


def journals_of(vault: Path) -> Path:
    from .collection_store import connection

    return connection.store_path(vault).with_name(JOURNAL_DIRNAME)


def judge(vault: Path, report: Report, ordered: Callable[[Path], Order], *, prefix: str, stop: threading.Event) -> None:
    """Have the process do what ``ordered`` makes of a scratch folder of its own, and take what it says into ``report``.
    The folder goes at the end. Where the process ended early, the report says why."""
    scratch = Path(tempfile.mkdtemp(prefix=prefix, dir=private_state.store(vault, STORE_DIRNAME)))
    try:
        _judge(ordered(scratch), scratch, report, stop)
    except _Stopped as ended:
        report.stopped = str(ended)
    except Exception:  # noqa: BLE001 - an audit that fails is an audit that proved nothing, which its record says
        log.warning("the save audit failed", exc_info=True)
        report.stopped = "failed"
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _hold(stop: threading.Event, ends: float) -> None:
    """Raise when the audit must end now."""
    if stop.is_set():
        raise _Stopped("service_stops")
    if time.monotonic() >= ends:
        raise _Stopped("time")
    if media_brakes.short_of_memory():
        raise _Stopped("pressure")


def _copy(vault: Path, scratch: Path, stop: threading.Event) -> Path:
    """Copy the store as it stands now into a state root of its own, a few pages at a time."""
    from . import save_audit_scopes
    from .collection_store import connection, snapshot

    source = connection.store_path(vault)
    if shutil.disk_usage(scratch).free < 3 * source.stat().st_size:
        raise _Stopped("no_room")
    target = scratch / state_paths.vault_state_key(vault) / source.name
    target.parent.mkdir(mode=0o700)
    ends = time.monotonic() + COPY_SECONDS
    checked = 0.0

    def check() -> None:
        nonlocal checked
        if time.monotonic() - checked >= _WATCH_SECONDS:
            checked = time.monotonic()
            _hold(stop, ends)

    with connection.pinned_read(source, snapshot.COPY_HOLDER), closing(sqlite3.connect(target)) as destination:
        before = save_audit_scopes.observed(vault)
        snapshot._backup_fill(source, preserve_schema=False)(destination, check, check)
        save_audit_scopes.keep(vault, target, before)
    return target


def _judge(order: Order, scratch: Path, report: Report, stop: threading.Event) -> None:
    """Run the audit's process and take its lines, until it ends or must end."""
    from .vault import _FILENAME_STYLE_ENV as STYLE

    env = {**child_env(os.environ), "EVERMATTER_STATE_ROOT": os.fspath(scratch)}
    if STYLE in os.environ:  # the writers of this service name new pages by it
        env[STYLE] = os.environ[STYLE]
    errors = scratch / "errors.txt"
    with errors.open("wb") as told:
        child = subprocess.Popen(  # noqa: S603 - fixed interpreter and module
            [sys.executable, "-P", "-m", "evermatter.save_audit_child"], env=env, text=True, encoding="utf-8",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=told,
        )
    lines: queue.Queue[str | None] = queue.Queue()

    def listen() -> None:
        for line in child.stdout:
            lines.put(line)
        lines.put(None)

    try:
        child.stdin.write(json.dumps(vars(order)) + "\n")
        child.stdin.close()
        threading.Thread(target=listen, name="exomem-save-audit-lines", daemon=True).start()
        # The process ends itself when its own time is over. This is for one that hangs.
        ends = time.monotonic() + order.seconds + (START_SECONDS if order.is_check else COPY_SECONDS)
        while True:
            _hold(stop, ends)
            try:
                line = lines.get(timeout=_WATCH_SECONDS)
            except queue.Empty:
                continue
            if line is None:
                break
            if line.endswith("\n"):  # a process that was killed can leave half a line
                report.take(json.loads(line))
        if not report.ended and report.stopped is None:
            code = child.wait(timeout=10)
            log.warning("the save audit's process ended early (%s): %s", code, errors.read_text("utf-8", "replace")[-2000:])
            raise _Stopped("failed" if code >= 0 or -code in CRASHES else "killed")
    finally:
        child.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(timeout=10)


# --- the record -------------------------------------------------------------------------------


def _record_path(vault: Path) -> Path:
    return state_paths.vault_state_dir(Path(vault)) / STORE_DIRNAME / f"{RECORD_STEM}.json"


def _release_path(vault: Path) -> Path:
    return _record_path(vault).with_name(f"{RELEASE_STEM}.json")


def _release_since(vault: Path) -> int | None:
    """The moment from which on this release makes the saves of ``vault``, or None when no save of it was announced."""
    try:
        record = json.loads(_release_path(vault).read_text(encoding="utf-8"))
        return int(record["since_ms"]) if record["version"] == __version__ else None
    except (OSError, ValueError, TypeError, KeyError):
        return None


def release_ms(vault: Path, until_ms: int) -> int:
    """`Order.release_ms`. Without a record of this release every save up to ``until_ms`` may be of another one."""
    return until_ms + 1 if (first := _release_since(vault)) is None else first


def note_release(vault: Path) -> None:
    """Keep since when this release makes saves, before it makes its first one (`save_route.run`).

    The audit makes of each request what the writers of its own release make of it. After an upgrade that changes a writer,
    the right saves of the day before would differ from that.
    """
    if _release_since(vault) is None:
        private_state.write_record(private_state.store(vault, STORE_DIRNAME), RELEASE_STEM, {
            "version": __version__, "since_ms": time.time_ns() // 1_000_000}, temp_suffix=".tmp")


def _audits(vault: Path) -> list[dict[str, Any]] | None:
    """The kept audits, oldest first, or None when the record is missing or cannot be read."""
    try:
        record = json.loads(_record_path(vault).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record["audits"] if isinstance(record, dict) and record.get("schema") == SCHEMA else None


def _whole(audit: dict[str, Any]) -> bool:
    """Whether the next audit starts where this one ended: it judged its window, or named what it did not reach."""
    return audit.get("is_whole", audit["stopped"] is None)


def _past(audits: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """The audits that a clock which ran ahead did not date. One dated in the future would keep the audits off until then."""
    return [audit for audit in audits if audit["at"] <= now and audit.get("until_ms", 0) / 1000 <= now]


def due(audits: list[dict[str, Any]], now: dt.datetime) -> bool:
    """Whether the audit of the day of ``now`` (a local time) is still to be made."""
    slot = now.replace(hour=DUE_HOUR, minute=0, second=0, microsecond=0)
    if slot > now:
        slot -= dt.timedelta(days=1)
    today = [audit for audit in _past(audits, now.timestamp()) if audit["at"] >= slot.timestamp()]
    # One that used its time is the day's, whether or not it reached its end.
    if any(audit["stopped"] in (None, "time") for audit in today) or len(today) >= ATTEMPTS:
        return False
    return not today or now.timestamp() - today[-1]["at"] >= RETRY_SECONDS


def audit_now(vault: Path, *, stop: threading.Event) -> dict[str, Any]:
    """Audit the saves since the last whole audit and keep the record."""
    audits = _audits(vault) or []
    now = time.time()
    whole = [audit for audit in _past(audits, now) if _whole(audit)]
    kept = now - KEPT_SECONDS
    since = max([kept, *(audit["until_ms"] / 1000 for audit in whole)])
    # What an audit saw of the store holds whatever its clock said.
    seen = next((audit["store"] for audit in reversed(audits) if audit.get("store")), None) or {}
    carry = (whole[-1].get("carry") if whole else None) or {}
    past = Past(
        base_revision=seen.get("revision", 0), base_store=seen.get("id"), base_mark=seen.get("mark"),
        first_saves=tuple(carry.get("saves", ())), first_pages=tuple(map(tuple, carry.get("pages", ()))),
        kept_from=carry.get("kept_from"), is_late=bool(whole) and whole[-1]["until_ms"] / 1000 < kept,
    )
    base = next(((audit["chain"]["seq"], audit["chain"]["head"]) for audit in reversed(audits)
                 if (audit["chain"] or {}).get("head")), (0, None))
    made = {"at": now, "release": __version__, **run(vault, int(since * 1000), int((now - SETTLED_SECONDS) * 1000), base, stop=stop, past=past)}
    made["seconds"] = round(time.time() - now, 1)
    made["removed"] = _end_old(vault, audits, now, stop)
    # Only the last whole audit is asked for the names of what it did not reach.
    holder = made if _whole(made) else whole[-1] if whole else None
    audits = [audit if audit is holder else {**audit, "carry": None} for audit in audits]
    store = private_state.store(vault, STORE_DIRNAME)
    private_state.write_record(
        store, RECORD_STEM, {"schema": SCHEMA, "audits": _kept_audits(audits, holder, made)}, temp_suffix=".tmp")
    if made["state"] == DIFFERENT:
        log.warning("the save audit found a difference: commands %s, receipts %s, store %s, kept saves %s",
                    sorted(_differing([made])) or "none", (made["chain"] or {}).get("chain"),
                    (made["store"] or {}).get("store"), sorted(made["kept"]["classes"]) or "none")
    return made


def _end_old(vault: Path, audits: list[dict[str, Any]], now: float, stop: threading.Event) -> int | None:
    """How many old saves lost their outcome and their journal (`save_audit_expiry`), or None where that failed.

    The age counts from the audit before this one: a clock that jumped ahead makes every save old, and a save that is
    asked again without its outcome would be made twice.
    """
    from . import save_audit_expiry
    from .collection_store import connection

    if not audits:
        return 0
    try:
        return save_audit_expiry.remove(
            vault, connection.store_path(vault).with_name(JOURNAL_DIRNAME), min(now, audits[-1]["at"]), stop=stop)
    except Exception:  # noqa: BLE001 - what the audit found stands, and the next one removes them
        log.warning("the save audit could not remove what old saves left", exc_info=True)
        return None


def _kept_audits(audits: list[dict[str, Any]], holder: dict[str, Any] | None, made: dict[str, Any]) -> list[dict[str, Any]]:
    """The newest audits, and the last whole one, whose place in time and whose waiting pages the next audit needs."""
    newest = [*audits, made][-KEPT_AUDITS:]
    return newest if holder is None or any(audit is holder for audit in newest) else [holder, *newest[1:]]


def _share(figures: dict[str, Any], name: str) -> float:
    """How large a part of the checked pages shows the class ``name``."""
    number = figures["classes"].get(name, 0)
    return number / max(figures.get("checked", 0), number, 1)


def _differing(audits: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each command with a difference in one of ``audits``: its classes, when an audit last found one, and whether every
    audit that found one saw each of its classes in Python's own pages as often as in the command's.

    One page of Python's with the same class does not clear a command whose every page shows it, and one night on which
    both showed it does not clear the night on which only the core did. Nothing clears a difference in who may read a page:
    an audit that has no policy to judge it by counts it nowhere. One that is older than that rule keeps its old answer.
    """
    from .save_audit_scopes import is_of_scopes

    found: dict[str, dict[str, Any]] = {}
    for audit in audits:
        own = list((audit["python"] or {}).values())
        nameless = {NO_JOURNAL: checks} if (checks := audit.get("no_journal")) else {}
        for command, checks in {**audit["commands"], **nameless}.items():
            classes = Counter[str]()
            for figures in checks.values():
                classes.update(figures["classes"])
            if classes:
                seen = dt.datetime.fromtimestamp(audit["at"], dt.UTC).isoformat(timespec="seconds")
                is_shared = all(
                    max((_share(figures, name) for figures in own), default=0.0)
                    >= max(_share(figures, name) for figures in checks.values())
                    and not ("scope_basis" in audit and is_of_scopes(name)) for name in classes)
                before = found.get(command, {}).get("python_too", True)
                found[command] = {"last_found": seen, "classes": dict(classes), "python_too": before and is_shared}
    return found


def _unsettled(audits: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """By command, how often the kept audits could not judge a save, or a part of one, by its request, and why."""
    found: dict[str, Counter[str]] = {}
    for audit in audits:
        for command, checks in audit["commands"].items():
            figures = checks.get("asked") or {}
            for kind in ("unchecked", "unjudged"):  # both can have the same reason
                found.setdefault(command, Counter()).update(figures.get(kind, {}))
    return {command: dict(counts) for command, counts in sorted(found.items()) if counts}


def _by_release(audits: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, int]]]:
    """By release, the oldest first, what its audits found of the saves of each operation. Each audit leaves out the saves that
    another release made."""
    found: dict[str, dict[str, dict[str, int]]] = {}
    for audit in audits:
        made = {operation: _by_request(figures, ANOTHER_RELEASE) for operation, figures in audit.get("requests", {}).items()
                if operation != NO_JOURNAL}
        release = audit.get("release") or "unknown"
        found[release] = in_sum({"before": found.get(release, {}), "now": made})
    return found


def _mostly_unjudged(audits: list[dict[str, Any]]) -> list[str]:
    """By the running release alone: what an earlier one could not judge must not hold back a release that has a rule for it."""
    return _few_judged(_by_release(audits).get(__version__, {}))


#: The answer of `mostly_unjudged` by the record of the audits, with the time of the record that it was read from.
_READ: dict[Path, tuple[int, frozenset[str]]] = {}


def mostly_unjudged(vault: Path) -> frozenset[str]:
    """The operations (`operation_of`) that the audits of this release cannot speak for, because they judged too few of their saves
    by the requests.

    Every save asks this, so the record is read again only when an audit has written it.
    """
    path = _record_path(vault)
    try:
        written = path.stat().st_mtime_ns
    except OSError:
        return frozenset()
    if (known := _READ.get(path)) is None or known[0] != written:
        known = _READ[path] = written, frozenset(_mostly_unjudged(_audits(vault) or []))
    return known[1]


def status(vault_root: Path | None) -> dict[str, Any]:
    """The last audit, every command that a kept audit found a difference in, and what no rule settled. It names no page."""
    audits = None if vault_root is None else _audits(Path(vault_root))
    # Neither the examples nor the waiting pages leave the owner's record: they name pages.
    last = {key: value for key, value in audits[-1].items() if key not in ("examples", "carry")} if audits else None
    differing, unsettled, unjudged = _differing(audits or []), _unsettled(audits or []), _mostly_unjudged(audits or [])
    releases = _by_release(audits or [])

    def day(is_found: Callable[[dict[str, Any]], bool]) -> str | None:
        return next((_day(audit) for audit in reversed(audits or []) if is_found(audit)), None)

    # The next audit starts from what then stood, so it finds nothing wrong with these two.
    receipts = day(lambda audit: (audit["chain"] or {}).get("chain") in _UNPROVED)
    put_back = day(lambda audit: (audit.get("store") or {}).get("store") == AGE_PUT_BACK)
    spoiled = day(lambda audit: bool((audit.get("kept") or {}).get("different")))
    damaged = day(lambda audit: bool(audit.get("damaged_at")))
    return {
        "state": last["state"] if last else NEVER if enabled() else OFF,
        "summary": _summary(last, differing, unsettled, unjudged, receipts, put_back, spoiled, releases, damaged),
        "differences": differing,
        "unsettled": unsettled,
        # The proof of an operation reads the sum. It leaves out a release before a change of that operation (design D10).
        "judged_by_request": in_sum(releases),
        "judged_by_release": releases,
        "complete_audits": dict(Counter(audit.get("release") or "unknown" for audit in audits or [] if _whole(audit))),
        "mostly_unjudged": unjudged,
        "store_put_back": put_back,
        "kept_differing": spoiled,
        "history_damaged": damaged,
        "last": last,
    }


def _day(audit: dict[str, Any]) -> str:
    return dt.datetime.fromtimestamp(audit["at"], dt.UTC).date().isoformat()


def _summary(
    last: dict[str, Any] | None, differing: dict[str, dict[str, Any]], unsettled: dict[str, dict[str, int]],
    unjudged: list[str], receipts: str | None, put_back: str | None, spoiled: str | None,
    releases: Mapping[str, Mapping[str, Mapping[str, int]]] | None = None, damaged: str | None = None,
) -> str:
    """What the owner reads. ``receipts``, ``put_back``, ``spoiled`` and ``damaged`` are the last days on which an audit could
    not follow the records' receipts, found an older store, found a kept page or row that does not match its history, and found
    an entry of a collection's history that does not hold."""
    silent = unsettled and "No rule settled these in the kept audits, so they do not speak for a switch: " + "; ".join(
        f"{command} ({', '.join(f'{reason} {count}' for reason, count in sorted(counts.items()))})"
        for command, counts in unsettled.items()) + "."
    if partly := [operation for operation, share in in_sum(releases or {}).items() if share["judged"] and share["partly"] == share["judged"]]:
        silent = f"{silent or ''} Every judged save of {', '.join(partly)} has a part that no rule judged.".lstrip()
    if unjudged:
        silent = (f"The service makes the saves of {', '.join(unjudged)} itself, because the audits could judge fewer than half of "
                  f"them by their requests. {silent or ''}").rstrip()
    silent = " ".join(filter(None, (said_of(releases or {}), silent)))
    if differing or receipts or put_back or spoiled or damaged:
        def named(python_too: bool) -> str:
            return ", ".join(f"{command} (last found {found['last_found'][:10]})" for command, found in sorted(differing.items())
                             if found["python_too"] == python_too and command != NO_JOURNAL)

        core, both, nameless = named(False), named(True), differing.get(NO_JOURNAL)
        return " ".join(filter(None, (
            put_back and f"The store was put back from an older copy (last found {put_back}). Saves that it had taken since "
                         "that copy are not in it.",
            receipts and "The receipts of the records did not follow from the ones that an earlier audit had proved "
                         f"(last found {receipts}).",
            core and f"The save core stored something other than Python would for {core}. "
                     "Put the save switch of each back to Python.",
            both and f"The audit found differences for {both}, and the same kinds as often in pages that Python wrote. "
                     "Find out first why it reads both otherwise: the save core is neither blamed nor cleared.",
            nameless and "Saves of the save core whose command is not known, because their journal cannot be read, differ from "
                         f"what Python would store (last found {nameless['last_found'][:10]}).",
            spoiled and "Pages or rows that the save core saved in the week before do not match their own history any more "
                        f"(last found {spoiled}). The audit does not know who changed them.",
            damaged and f"The history of a collection has an entry that does not hold any more (last found {damaged}). No save that "
                        "the audit judged made that entry, so it is damage of the store and speaks against no command.",
            silent,
        )))
    if last is None:
        return "The save core's saves have not been audited."
    groups = [*last["commands"].values(), *filter(None, [last.get("no_journal")])]
    kept, store, carried = last.get("kept") or {}, last.get("store") or {}, last.get("carried") or {}
    # A record from before a check was there does not have it.
    checked = sum(figures["checked"] for checks in groups for figures in checks.values())
    unchecked = sum(sum(figures["unchecked"].values()) for figures in (
        *(figures for checks in groups for figures in checks.values()), *([kept] if kept else [])))
    asked = [checks["asked"] for checks in groups if "asked" in checks]
    judged, unasked = sum(figures["checked"] for figures in asked), sum(sum(figures["unchecked"].values()) for figures in asked)
    unread, again, waits = sum(last["saves_unread"].values()), kept.get("checked", 0), sum(carried.values())
    return " ".join(filter(None, (
        f"The last audit ({_day(last)}) made {checked} checks on new saves of the save core and looked again at {again} "
        "pages and rows of its kept saves.",
        "It found no difference in these." if checked or again else "It judged nothing, so it says nothing about the saves.",
        f"{unchecked} checks and {unread} saves could not be judged.",
        (judged or unasked) and f"It judged {judged} of {judged + unasked} saves by what their requests asked for.",
        silent,
        waits and f"It did not reach {waits} saves and pages, which the next audit takes first.",
        last["stopped"] and f"It ended early ({last['stopped']}).",
        last.get("saves_by_python") and f"Python made {last['saves_by_python']} saves itself after the save core had been asked for them.",
        store.get("lost") and f"{store['lost']} saves left a journal and no outcome, so they may be lost.",
        store.get("store") == AGE_FIRST and "It had no earlier record to tell an older copy of the store by.",
        store.get("store") == AGE_OTHER and "The store is another one than the last audit saw, so its age was not judged.",
        last.get("scope_basis") and "It could not read the policy as it stood with the store, so it did not judge who may read "
                                    f"the pages ({last['scope_basis']}).",
        last.get("is_late") and "Some saves left the store before an audit had looked at them.",
    )))


# --- the thread -------------------------------------------------------------------------------

_LOCK = threading.Lock()
_stop = threading.Event()
_thread: threading.Thread | None = None


def start(vault_root: Path) -> threading.Thread | None:
    """Start the audit's thread when the setting is on. Idempotent: a second call returns the live one."""
    global _thread
    if not enabled():
        return None
    with _LOCK:
        if _thread is not None and _thread.is_alive():
            if _stop.is_set():
                raise RuntimeError("the save audit is stopping")
            return _thread
        _stop.clear()
        _thread = threading.Thread(target=owner_local_thread(_run), args=(Path(vault_root).resolve(),),
                                   name="exomem-save-audit", daemon=True)
        _thread.start()
        return _thread


def stop(timeout: float = 2.0, *, worker: threading.Thread | None = None) -> None:
    """Stop the thread and wait briefly. A running audit ends its process within a second."""
    global _thread
    with _LOCK:
        thread = _thread
        if worker is not None and thread is not worker:
            return
        _stop.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=timeout)
    with _LOCK:
        if _thread is thread and (thread is None or not thread.is_alive()):
            _thread = None


def _quiet(vault: Path) -> bool:
    return (not service_standby.in_standby() and not media_brakes.short_of_memory()
            and foreground_activity.idle_seconds(vault) >= IDLE_SECONDS)


def _run(vault: Path) -> None:
    for left in private_state.store(vault, STORE_DIRNAME).glob("scratch-*"):
        shutil.rmtree(left, ignore_errors=True)  # a copy that a killed service left behind
    while not _stop.is_set():
        try:
            if due(_audits(vault) or [], dt.datetime.now().astimezone()) and _quiet(vault):
                audit_now(vault, stop=_stop)
        except Exception:  # noqa: BLE001 - a failed audit must not end the thread or deny the service
            log.warning("the save audit did not run; it is tried again at the next poll", exc_info=True)
        _stop.wait(_POLL_SECONDS)

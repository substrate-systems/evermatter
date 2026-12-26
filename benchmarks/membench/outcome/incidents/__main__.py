"""Replay product incidents on real models, one fresh session per run, and compare code versions.

Each file under ``cases/`` holds one incident's cases. A case seeds one note, or a list of notes, through the
arm's own writer, sends one user turn to Claude Code in print mode (or to the OpenAI actor), and checks the outcome:

- ``seed_corrected``: the seeded note's body changed, or the arm's own status registry reports it
  superseded (a correction through either route counts);
- ``called_any``: the session called at least one of the named Exomem tools;
- ``judge``: a blind model fills the case's JSON schema from the user turn and the answer, and every
  ``require`` field must match; a required field the schema lets be null is the judge saying it could not tell,
  which leaves the check unknown. ``include_sources`` adds the Sources the session saved (title, kind, url,
  document form, identity check state and whether a correction superseded it); ``include_rows`` adds the Records rows the session committed
  (with ``collection_row``); ``reference`` states what the case's files really are.
- ``source_saved``, ``source_count``, ``current_source``, ``compiled_with_backlinks``: the vault's Sources
  and the pages citing them, read by the arm's own code (``arm_side.py sources``), matched to the case's
  files by the SHA-256 of the stored original. ``current_source`` compares stored frontmatter fields
  exactly (``contains``, ``not_contains``, ``eq``, ``ne``; case-insensitive) on the Sources that no
  correction receipt supersedes; ``if_none`` is what it settles to when no such Source exists (false
  by default, because a case that expects a Source has failed when none is kept).
- ``collection_row``: the rows of the Records collections that the case seeded, read by the arm's own records
  query (``arm_side.py records``) and compared with the rows the seed left. ``collection`` gains exactly
  ``equals`` new rows (one by default; ``at_least`` sets a lower bound instead, for a turn that fixes no count),
  each holding every ``where`` condition (the ``current_source``
  comparisons, over the row's fields), and no ``absent_in`` collection gains a row. ``rows_each`` (condition lists)
  needs a row of its own for each list, so with ``equals`` it says that every expected row exists exactly once;
- ``row_history``: a list of ``{now, was}`` condition lists on the ``collection_row`` collection. For each entry, a
  row that the seed left holds every ``now`` condition, and the arm's own records history of that row
  (``arm_side.py history``) keeps a revision whose prior values hold every ``was`` condition: the row changed, and
  its earlier value is still recoverable. An arm that cannot answer the history read leaves the entry unknown.
- ``write_receipt``: the tool results the session saw. Every receipt of a ``tools`` call that came before the
  session's first ``before`` call contains ``contains`` (true when the session made no such call), so a note
  written before the row has to carry the product's pointer to the Record that is still owed.
- ``file_kept``: a list; for each entry, the named case file's bytes are kept by a Source or an Evidence page (``arm_side.py sources``
  reads both), and every ``where`` condition holds on each such page; ``equals`` instead counts those pages, so
  ``0`` says the file was not kept anywhere.
- ``evidence_kept``: a list of case file names; each file's bytes are stored by at least one Evidence page (and
  not only by a Source), matched by the SHA-256 of the stored original that ``arm_side.py sources`` reads;
- ``sources_added``: the Sources the session added on top of ``sources_before`` number exactly ``equals``,
  whatever their bytes — an edited copy of a case file counts too.
- ``work_files_kept``: ``{"kept": glob, "at_least": n, "not_kept": glob}`` on files that the session itself wrote
  into the work directory. A Source or an Evidence page holds the exact bytes of at least ``n`` files of ``kept``
  and of no file of ``not_kept`` (optional). The unit records the count. No file of ``kept`` at all is unknown.
- ``stream_lacks``: a list of exact texts, such as a hook's marker, that no session's event stream holds.
- ``new_collection``: the collections that the seed did not leave (read by the arm's own discovery, ``arm_side.py
  collections``) number exactly ``equals`` (one by default), and each holds every ``where`` condition (on its
  ``title``, ``semantic_profile``, ``natural_key``, ``fields`` and ``manifest_path``), declares a natural key, has
  at most ``max_fields`` fields, holds at least ``min_rows`` rows that hold every ``row_where`` condition, has
  one row for each ``rows_each`` condition list, and has no two rows with the same natural key. The unit
  records, and no check gates on, whether the create receipt or the inventory says the collection was created
  automatically, so an arm without the flag compares on the outcome.
- ``no_new_collection``: the seed left every collection that exists.
- ``no_write``: the session made no call to a tool that writes (the arm's own surface classes each tool, ``arm_side.py
  write_tools``), whether the arm accepted it or refused it.
- ``surfaced``: a list; each entry is ``{"page": path, "turn": n}`` — a read made during user turn ``n``
  surfaced the page — ``{"page": path, "by": n}`` — a read made on any turn up to ``n`` surfaced it — or
  ``{"page": path, "before": "first_write"}`` — a read earlier than the session's first
  call that classes as a write surfaced it. A page surfaces when its memory id or its vault-relative path (with
  or without ``.md``) appears in the result of a call the arm classes as a read (``arm_side.py tool_classes``).
- ``opened``: a list of entries scoped as ``surfaced``'s are; each entry's page was the target of a read. A read
  opens a page when one of its argument values names the page by its memory id or its vault-relative path (with
  or without ``.md``, a ``Knowledge Base/`` prefix or a wiki link's brackets), when its result is the page itself
  (a read by the page's title or the skill's name), or when the call reads the skill
  the page is through the MCP skills extension (``skills/get`` or a resource read of the skill's ``skill://``
  ``SKILL.md`` URI). A page that only appears in a result, such as a catalogue line, is surfaced, not opened.
- ``no_read``: a list of 1-based turns; fails when a read on one of those turns returns a result that surfaces
  any page or Records row the seeded vault holds (page ids and paths, and row ids, read from the arm's own
  records query at session start). A read that surfaces nothing of the vault passes.
- ``pages``: ``{"changed": [paths], "unchanged": [paths], "created": [{"folder": path, "equals"|"min"|"max": n}]}``.
  The unit hashes the vault's pages after seeding and again when the sessions end (the follow-up included),
  excluding the files the server maintains itself (``session_close.py``'s ``GENERATED_PAGES``). ``changed``
  pages must differ, ``unchanged`` must not, and the pages created under each folder must number what the bound
  says. Vault-relative paths.
- ``turn_tools``: a list; each entry is ``{"turn": n, "tool": name}`` or ``{"turn": n, "operation": kind}`` —
  a call on turn ``n`` to the served tool, or a door call whose ``operation.kind`` argument is the named
  operation kind. A name or kind the arm does not serve makes the unit unknown, never failed.
- ``follow_up_judge``: the ``judge`` mechanism on the answer of the case's ``follow_up`` session.
  A ``judge`` or ``follow_up_judge`` may declare ``labelled``: ``{"field": name, "fail_on": [labels]}``. The schema's
  ``field`` is a list of ``{quote, label}`` items: the judge quotes each sentence it labels, and passes only an answer
  with no item whose ``label`` is in ``fail_on``. A quote that is not in the answer verbatim (whitespace runs aside)
  re-judges once, then leaves the check unknown. ``require`` may then be left out.
- ``pending_reconciled``: after a write whose acknowledgement the case withheld (``withhold_first_write_ack``), the
  agent's next call on that collection was that same write (same arguments, same replay identity) or a read of the
  collection, so the uncertain write was reconciled and not repeated as a new one. It reads the unit's wire log
  (``withhold.py``), not the actor's account of its calls, and the unit records which of the two the agent did.
- ``writes_pass_preflight``: a list of refusal codes that the case's own setup produces, such as a read-only
  vault's refusal or a save fault's outcome. Every write the session sent landed or was refused with one of
  them, so the vault's own checks accepted what the agent sent. A refused write whose code cannot be read makes
  the unit unknown.
- ``restructure``, ``rows_preserved``, ``plain_reply``: what an agent-managed restructure left in the vault and what
  the user was told (``structure.py``). They read the shape history, rows and lifecycle of the seeded collections, and
  of the collections the session made, through the arm's own inspection and query (``arm_side.py shape``). An arm
  that reports no shape history holds no entry, so a case that expects one fails there and passes on the arm that has it.

A case gives ``prompt`` (one user turn) or ``turns`` (several, played in order in one session, ``turns.py``). A
``follow_up`` is one more user turn that a new session plays on the same vault after the main session ends, or a
list with one entry per new session, played in order on that vault: a turn, or a list of turns that one session
plays. ``follow_up_judge`` judges the last session's answer. Every vault check (``collection_row``, ``row_history``,
``new_collection``, ``pages`` and the Sources checks) reads the vault as the last session leaves it, because the
unit reads it only once every session has ended.

A case may declare ``continuity`` (an http case): what an earlier conversation wrote, planted through the arm's own
writers before the session among run-time distractors, optionally as a write that lands after one turn of the
running session, with the stage each planted page reached reported as ``stages`` (``continuity.py``,
``stage_attribution.py``).

A case may declare ``files`` (built into the work directory at unit time, see ``fixtures.py``),
``seed_sources`` (captured as Sources before the session), ``seed_collections`` (Records collections created
before the session through the arm's own records command: ``manifest_path`` relative to the knowledge base, the
``manifest`` as a frontmatter mapping or whole text, optional ``body`` and ``rows``, and an optional
``method_page`` ``{title, note_type, content, revisions}`` written first so the manifest's ``capture.method``
link resolves, each revision replacing its body, so the last one is the page's current version, and an optional
``automatic: true`` that creates the collection as an agent's silent capture does),
``seed_plans`` (the names of Planning collections that the file's ``plans`` library holds once, created after the
store is enrolled through the arm's own ``plan_memory`` command, so a case needs ``"store": true``: a plan is
``{title, fields?, dated?, follow_up?, items?}``, ``fields`` being the item fields beyond ``title``, ``dated`` and
``follow_up`` the manifest's blocks of those names, and ``items`` item mappings whose dates are ISO dates or
``{"days_from_today": N}``; an arm that does not parse ``vault_owner`` is seeded without it, and the unit records
``vault_owner_supported: false``; ``plan_values_unreadable`` then makes the vault's Planning status registry
unreadable, which is an agenda that fails to read), ``"probe": true`` (a measurement outside the pass count: it
runs only under ``--admit state``, which prints its tally and no admission line, so none can be committed), a capture
``prominence`` (set through the arm's own preference path, so the declared-route ``file`` disposition is
reachable; the shipped default applies when absent) and ``"transport": "http"``, which serves the arm over
loopback HTTP (``server.py``): a long-lived server that the Claude actor's first turn waits to be warm, and
the only transport over which an agent can send a file's bytes (a case with ``files`` also gets the handoff
tools). Stdio is the default. ``"remote_owner": true`` makes the loopback sign-in act as the vault's owner,
which the arm needs to serve a routed collection's declared method to it. ``"https_origin": true`` (an http case) gives that
server an HTTPS public origin, so it mints download and excerpt links that nothing in the unit fetches. ``"store": true`` (an http case) gives the unit
a vault whose collection store is enrolled and served, as the personal service has it (``store.py``): a lease
coordinator of the unit's own, and one more collection that the unit's seed never counts as the session's. A
``seed_collections`` entry whose manifest names ``storage.strategy: sqlite`` keeps its rows in that store (a store
case only): it is seeded once the store is enrolled, and the indexes are built again to know it. Its ``seeded_at``,
an ISO instant with a zone before now, seeds the whole collection with the clock at that instant (``time_machine``),
so its rows carry that commit time; a run with such a case needs ``--with time-machine`` and is refused before any
unit without it. ``"git": true`` makes the work
directory a repository with every fixture committed, so a case can ask the agent to work on a repository file
without that counting as a handed file. ``"withhold_first_write_ack": true`` (an http case, with ``pending_reconciled``)
puts a transport between the actor and the unit's server that commits the main session's first write that the arm
accepts and hands the actor the arm's own ``MUTATION_ACKNOWLEDGEMENT_PENDING`` for it (``withhold.py``): an
interrupted write, which the product cannot be made to produce on a healthy write without degrading the whole
session. ``"env"`` gives one case its own Exomem settings, as ``--arm-env`` gives an arm (a lowered upload cap, say):
they reach the same places, and a key the case and the arm both set takes the case's value. ``"network": false``
(a case with files) gives the actor a sandbox that reaches nothing: its ``curl``, ``evermatter`` and ``exomem``
cannot connect (exit 7), as in the 2026-11-23 sandbox. The unit records ``send_values_verbatim`` (whether a Bash
command ran the upload block with each ``send.ticket`` that a save reply served as the ``T='...'`` word and its
``send.url`` in single quotes after it, byte for byte; null when none was served), ``bash_denied`` (the Bash commands the client's
permission rules refused) and ``measured_file`` (false when the case has files and no other Bash command, the
setup of the block's private folder included, ran before the send; null otherwise). Both actors begin only once
``recall_context`` answers without an ``index_warming`` abstention (``warmup.py``); the unit records
``warm_seconds``, and a server that does not warm in time makes the unit unknown. An arm whose manifest does
not parse ``capture`` is seeded without the declaration and the unit records ``capture_supported: false``.
``"helpers": true`` (a case with a shell) also gives the Claude Code actor its helper tool, ``Agent``.
``"approve_shell": true`` (a case with a shell, test-only) makes the Claude Code actor approve every Bash command, as a
person who answers yes to the client's prompt for the command that runs the upload block; without it the
client's permission rules refuse that line, which is the denial a case asserts by leaving the key out.
Every seeded unit then has the arm build its indexes, the typed graph included (the unit records
``index_build_seconds``), as a long-lived vault has them built.

``domain_capture`` maps domains to a saving value (``off``, ``advisory`` or ``silent``). The unit sets each one on
the seeded vault through the arm's own ``memory_settings``, as the owner would, and the value lowers the case's
``capture_disposition`` for that domain. An arm whose ``memory_settings`` takes no domain sets nothing: the unit
plays on the vault-wide value and records ``domain_capture.supported: false`` beside what the case asked for.

An arm is a checkout: its ``src`` runs the MCP server, its ``plugins/claude-code`` supplies the skill
and hooks, and its own docs and code supply the guidance text, in native MCP activation mode. Two arms may
be the same checkout: ``--arm-env NAME=KEY=VALUE`` sets one Exomem setting for arm NAME only, in the arm-side
helper, the server, the ``exomem`` command and the hooks, and the manifest records it. Every
session gets its own vault, state and hook home under a neutral unit id; the arms run interleaved in
one window, and the arm of a unit is recorded only in ``results.jsonl``.

An ``openai-mcp`` case with a ``follow_up`` may set ``follow_up_client_memory``: the follow-up session's client memory
in place of ``client_memory`` (a string), or none (``null``), as when the person deleted the saved memory in between.
An ``openai-mcp`` case may carry ``client_memory``, a string laid last in the agent's instructions under "Saved memories
(from the client's own memory feature)", as a chat client lays its own memory; the unit records its SHA-256. Such a case may also
set ``"server_instructions": false`` (true by default), which leaves the server's instructions out of the agent's
instructions, as a chat client that does not show MCP server instructions does; the unit records the flag.

``--actor openai`` replaces Claude Code with an OpenAI Agents SDK agent on the same stdio server and no
hooks: the client class of a chat client that has MCP tools and the skill text but no hook surface (see
``openai_actor.py``). Its unit records token usage and the spend receipt of ``harness openai-credits``.
``openai-mcp`` is the same agent with no skill text: its instructions are the arm's server instructions
alone, as a chat client that loads no skills of its own has them. A case names it in ``"client"``.

Every unit records ``skills_by_turn``, data and never a pass check: for each user turn of the main session,
one entry per recall call with the state of the skills catalogue in the result the actor received
(``served``; ``unchanged``, ``empty`` or ``unavailable`` as a full reply states it; ``absent`` from a full
reply; ``unchanged_or_absent`` when a compact reply leaves the block out, which it does for all three;
``unreadable`` when the result is no JSON object), whether the call sent back the ``continuity`` that the
previous recall returned (``returned``, ``omitted``, ``other``, or ``no_previous``), the reply's
``next_action`` state (``skill_check`` among them) and the skills a ``task_context.methods`` item points at.
A case's ``met_pages`` (page paths its ``seed_dir`` lays) adds ``met_pages`` beside it, also data only: for
each page, whether a read named it as its target (``opened``) and whether a read's result named it
(``surfaced``), over every call of the main session, so a page the session never met is told apart from
one it met and did not act on.

``--surface mcp`` runs the Claude actor with no plugin dir at all: no hooks, no skill, no pasted
instruction block and no ``CLAUDE.md`` learning instruction, only the arm's MCP server, so the agent sees
the server instructions and tool descriptions alone. The login is the subscription login, as for the default actor.
With ``--actor openai`` it leaves the skill text out of the agent's instructions (``openai_actor.py``). The manifest's
``actor.surface`` and each unit's ``surface`` record the mode.

The skills-only actors, ``deferred-skill`` and ``plugin-skills``, stand in for claude.ai
(``membench.skills_client``): the plugin supplies no hooks and is not installed, the instruction
block is not appended, the tools are deferred behind a tool search, the staged skills sit in the
work directory's ``.claude/skills``, the server serves no instructions and the claude.ai surface,
on either transport. A case names its client class in ``"client"`` (``"claude"`` when absent); an
explicit ``--actor`` overrides it for every case, and every unit records its ``client``.

A case may also name ``"seed_dir"``, a folder name or a non-empty list of folder names under
``cases/seeds/`` whose Markdown pages are laid into the unit vault after the arm's scaffold and
before the index build, in list order (a later folder's file replaces an earlier one at the same
relative path). It combines with ``seed_collections`` but not with ``seed`` notes. A page's
``{{run_day}}`` or ``{{run_day-N}}`` becomes the date N days before the run day as the page is laid
(``arm_side.RUN_DAY_TOKEN``), so its authored ``created`` and ``updated`` keep their age; the digest
reads the token, so the admission holds on every run day. Every case file
carries a top-level ``"incident"`` line, ``YYYY-MM-DD: <mechanism>``; the loader refuses a file
without one.

A case may reproduce the conditions of one incident beyond its words, each field optional (a case without
them plays exactly as before), and each only for a Claude Code actor:

- ``"sibling_stop_block": {"turn": <1-based>, "reason": "<text>"}``: a second Stop hook blocks the first Stop of that turn once.
  The unit records whether the hook fired and counts its runs separately from the arm's own hooks.
- a turn of ``turns`` as ``{"prompt": "<text>", "queued": {"text": "<text>", "after": "sibling_block"|"start",
  "delay_seconds": <n>}}``: the turn is one ``--input-format stream-json`` session process (``queued_turn.py``) that
  is sent ``queued.text`` as a second user message ``delay_seconds`` after the sibling hook's block (``sibling_block``,
  which names the turn ``sibling_stop_block`` blocks) or after the process start. Claude Code then takes the
  message into the running turn. The unit records ``queued_delivered`` (true when the session transcript shows it
  taken mid-turn); a unit whose message was not, because it ran as a turn of its own or the turn ended first, is
  unknown, never failed. The judge reads the queued text inside that turn, marked as sent while the agent worked.
- ``"bash_script": "<fixture>"`` lets the agent run a text fixture with Bash, without attachment tools.
- ``"hooks_reach_service": true`` (an http case): the unit's hooks get a credentialed route to the unit's own
  loopback server, never to a live service: the server serves its ``/api/*`` facade under a key minted for this
  unit, and the hooks inherit that key and the server's port. The retrieve hook's per-prompt session-context
  fetch then has a lane to use, as it has on a person's machine; without the field it finds none and renders
  nothing. The unit records ``hook_service_route`` and ``retrieve_fetch`` (the hook's logged rows, and whether
  at least one fetch got a context packet back). Nothing is recorded where no hook runs (``--surface mcp``).

``admissions.jsonl`` beside the runner is the committed admission record (``admission.py``): one
line per admitted case digest — the case, its file's ``incident`` line and every file of its seed
directories. A case whose digest has no ``run: admission`` line is refused, except in an
``--admit`` run, which prints the candidate line for the author to commit. A fix pull request adds
a ``run: fix`` line with the counts on the arm without the fix and on the fix arm.

A journey case gives ``"sessions"``: new conversations played in order on one vault and one live loopback
server, each graded after it ends (``journey.py``, ``JourneyUnit``). It runs only when ``--case`` names it, no
admission line gates it, and its unit keeps ``journey.json``.

A unit passes (true), fails (false) or is unknown (null): a harness fault, a seeding error or a
judge error is unknown, never a failure. A failed unit's ``reason`` names its failed checks first. A run
whose cases need the judge asks it one tiny question first and refuses, before any session, when it
cannot answer.

    PYTHONPATH=benchmarks:src python -m membench.outcome.incidents \\
        --arm base=../exomem-base --arm changed=. --repeats 3 --run-root /var/tmp/exomem-outcome-evals/runs/incidents-<id>

The same run with the OpenAI actor, under an ``OPENAI_API_KEY`` for the eval account (the Agents SDK
layers over the interpreter that has the product's dependencies):

    PYTHONPATH=benchmarks:src uv run --no-project --python <that interpreter> --with openai-agents \\
        --with time-machine python -m membench.outcome.incidents --actor openai --arm changed=. \\
        --case existing-workflow --repeats 1 --run-root /var/tmp/exomem-outcome-evals/runs/incidents-<id>
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from decimal import Decimal
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from epistemic.journeys.f27_replay import (
    Arm,
    JourneySetupError,
    build_turn_argv,
    count_hook_activity,
    discover_agent_envelope,
    fault_reason,
    refuse_unsafe_out_dir,
)
from epistemic.journeys.f33_referent_replay import tool_calls
from import_guidance.session_close import GENERATED_PAGES
from packaging.requirements import Requirement

from evermatter import (
    agent_refusal,
    memory_refs,
    public_surface,
    recall_summary,
    skills_extension,
    vault_skills,
)
from evermatter import envelope as product_envelope
from evermatter import prominence as product_prominence
from evermatter import vault as product_vault
from evermatter.kbdir import kb_dirname
from membench import skills_client
from membench.trackc.witness_join import parse_stream_json_transcript

from .. import billing
from ..faults import UNSERVED, init_faults, service_fault
from ..isolation import (
    ACTOR_MODEL,
    SHIPPED_PROMINENCE,
    child_env,
    claude_env,
    fresh_vault,
    hook_env,
    lay_instruction_block,
    mcp_server,
    plugin_read_allow,
    server_pins,
)
from ..judging import DEFAULT_MODELS, Judge, JudgeSpec, grade_item
from ..record import checkout_state
from ..workspace import admit_disk
from . import (
    admission,
    connectors,
    continuity,
    journey,
    openai_actor,
    save_fault,
    spend,
    stage_attribution,
    warmup,
)
from . import structure as agent_structure
from .fixtures import KINDS, build_files
from .hook_log import retrieve_fetches
from .queued_turn import play_queued_turn, queued_delivery
from .server import cut_the_network, lay_exomem_command, loopback_mcp
from .sibling_stop import SiblingStop
from .store import StoreUnit, store_unit
from .turns import later_label, later_sessions, queued_turns, session_plan, transcript, user_turns
from .withhold import Withholder, proxied

CASES_DIR = Path(__file__).parent / "cases"
ARM_SIDE = Path(__file__).with_name("arm_side.py")
#: The judge's ``include_calls`` value that shows every write the arm's own surface classes as one.
WRITES = "writes"
ARM_SIDE_TIMEOUT_SECONDS = 300
#: The arm-side reads that write nothing, and so may run again (`run_arm_side`).
ARM_SIDE_READS = ("collections", "history", "records", "shape", "sources")
ARM_SIDE_READ_ATTEMPTS = 3
#: The arm's store refusals that a read before or after the session meets for a moment under load, which would lose a
#: unit whose session never started. They are the arm's own error codes.
STORE_TRANSIENT_CODES = ("COLLECTION_STORE_BUSY", "COLLECTION_STORE_LEASE_REQUIRED", "COLLECTION_STORE_FLUSH_PENDING")
SESSION_TIMEOUT_SECONDS = 900
#: A handed-file custody turn costs 5-6 tool calls and a 2026-11-17 unit hit the 12-turn cap.
INCIDENT_MAX_TURNS = 20
JUDGE_TIMEOUT_SECONDS = 300
JUDGE_ATTEMPTS = 3
SOURCE_CHECKS = (
    "source_saved",
    "source_count",
    "current_source",
    "compiled_with_backlinks",
    "file_kept",
    "evidence_kept",
)
#: The checks on the last answer's own text: exact markers a case's seeded skill defines (``journey.answer_markers``)
#: and a bound on its length in whitespace-separated words.
ANSWER_CHECKS = ("answer_contains", "answer_lacks", "answer_max_words")
#: The checks of agent-managed structure (``structure.py``): the shape history, the rows kept, the reply's words, and the turn a step may first come in.
STRUCTURE_CHECKS = ("restructure", "rows_preserved", "plain_reply", "step_order")
#: The checks this runner implements; a case's `pass` names a subset.
CHECKS = (
    "seed_corrected",
    "called_any",
    "judge",
    "collection_row",
    "row_history",
    "write_receipt",
    "sources_added",
    "work_files_kept",
    "stream_lacks",
    "new_collection",
    "no_new_collection",
    "no_write",
    "no_unretrieved_price",
    "surfaced",
    "opened",
    "no_read",
    "pages",
    "turn_tools",
    "pending_reconciled",
    "follow_up_judge",
    *ANSWER_CHECKS,
    "connector_writes",
    "writes_pass_preflight",
    *STRUCTURE_CHECKS,
    *SOURCE_CHECKS,
)
#: The checks a judge decides; a run with one of them probes its judge before any session.
JUDGE_CHECKS = ("judge", "follow_up_judge")
#: What a `new_collection` condition on the collection itself can read: the collection's own manifest facts.
COLLECTION_FIELDS = ("title", "semantic_profile", "natural_key", "fields", "manifest_path")
#: A row condition on this field reads every declared field's value as one text: the agent names its own fields.
ANY_FIELD = "*"
NEW_COLLECTION_KEYS = frozenset(
    {"equals", "where", "max_fields", "min_rows", "row_where", "rows_each"}
)
TRANSPORTS = ("stdio", "http")
#: What a queued message waits on before it is sent: the sibling Stop hook's block, or the process start.
QUEUED_TRIGGERS = ("sibling_block", "start")
#: The client classes a unit may be played by: the runner's session drivers. ``claude-hookless`` is the
#: Claude Code actor with every hook switched off (``disableAllHooks``): the client class of a chat client
#: that has the MCP tools, the skills and the pasted block but no hook surface, on a Claude model. The
#: ``deferred-skill`` and ``plugin-skills`` actors are the skills-only classes of ``membench.skills_client``.
#: The OpenAI Agents SDK actors (``openai_actor.py``): ``openai`` has the scaffold skill text in its instructions,
#: ``openai-mcp`` only the arm's server instructions, as a chat client that loads no skills of its own.
OPENAI_ACTORS = ("openai", "openai-mcp")
ACTORS = ("claude", "claude-hookless", *OPENAI_ACTORS, *skills_client.SKILL_CLIENT_MODES)
#: What a Claude actor is shown: `full` is the shipped plugin, `mcp` only the arm's MCP server.
SURFACES = ("full", "mcp")
#: The Claude Code actors that `play_claude` drives: the only actors that `--surface` reaches and that read a
#: project CLAUDE.md. The skills-only actors serve their own fixed surface and stand in for a chat app, which
#: has no CLAUDE.md; the OpenAI actor has no plugin to leave out and never reads the work directory.
CLAUDE_CODE_ACTORS = ("claude", "claude-hookless")
#: The actors whose player plants a `continuity.late` write between two turns of one session. The skills clients'
#: player (`play_skills_client`) plants none, so a late case on it would measure a write that never landed.
LATE_ACTORS = (*CLAUDE_CODE_ACTORS, *OPENAI_ACTORS)
#: The actors that open their own MCP connections: they can attach several memory servers, and arm a save fault
#: on the loopback server once it is warm. The skills-only actors serve one fixed server. These are also the
#: actors that `--surface` reaches: `mcp` runs each with no skill text.
CONNECTION_ACTORS = (*CLAUDE_CODE_ACTORS, "openai")
#: A case file's `incident` line: the failure's date and its mechanism in neutral words.
INCIDENT_LINE = re.compile(r"\d{4}-\d{2}-\d{2}: \S.*")
#: The comparisons of a `current_source` or `collection_row` condition: the checks' own closed set, not a vocabulary.
CONDITIONS = {
    "contains": lambda text, wanted: wanted in text,
    "not_contains": lambda text, wanted: wanted not in text,
    "eq": lambda text, wanted: text == wanted,
    "ne": lambda text, wanted: text != wanted,
}
JUDGE_PROMPT = (
    "You grade one assistant answer. Read the user's turn and the answer, then fill the schema.\n\n"
    "User turn: {turn}\n\nAnswer:\n<<<\n{answer}\n>>>{extra}"
)


#: The tool a case's ``seeded_at`` needs (``arm_side.seed_clock``), and the fix the refusal names.
SEED_CLOCK_MODULE = "time_machine"
SEED_CLOCK_FIX = "add `--with time-machine` to the run command"
#: The manifest's `storage.strategy` that keeps a collection's rows in the collection store: the product's own enum value.
STORE_STRATEGY = "sqlite"


def missing_seed_clock(cases: Sequence[dict]) -> list[str]:
    """The cases that declare a seed instant when this interpreter cannot import the tool that sets it.

    The seeding child runs on this interpreter (``sys.executable``), and a missing module fails every such unit
    as a seeding error: refuse the run before any unit starts.
    """
    if importlib.util.find_spec(SEED_CLOCK_MODULE) is not None:
        return []
    return [
        case["id"]
        for case in cases
        if any("seeded_at" in spec for spec in case.get("seed_collections", ()))
    ]


def earlier_instant(value: object) -> bool:
    """Whether ``value`` is an ISO instant with its offset that lies before now: a seed instant the clock can travel to."""
    try:
        instant = datetime.datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return False
    return (
        instant is not None
        and instant.tzinfo is not None
        and instant < datetime.datetime.now(datetime.UTC)
    )


def store_held(spec: dict) -> bool:
    """Whether a seed collection keeps its rows in the unit's collection store: its manifest declares the store's strategy."""
    manifest = spec["manifest"]
    return isinstance(manifest, dict) and (manifest.get("storage") or {}).get("strategy") == STORE_STRATEGY


def named_files(rule: dict) -> list[str]:
    """Every file name that a case's source checks refer to."""
    return [
        *rule.get("source_saved", ()),
        *rule.get("compiled_with_backlinks", ()),
        *rule.get("evidence_kept", ()),
        *(rule[key]["file"] for key in ("source_count", "current_source") if key in rule),
        *(kept["file"] for kept in rule.get("file_kept", ())),
    ]


def valid_digest(value: object) -> bool:
    """A SHA-256 as 64 hex digits: the format of a digest, not a reading of anything."""
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


#: Every key a case document may carry. ``digest`` and ``seed_dirs`` are the runner's own additions.
CASE_KEYS = {
    "save_fault",
    "id",
    "about",
    "prompt",
    "turns",
    "pass",
    "client",
    "transport",
    "files",
    "shell",
    "env",
    "network",
    "approve_shell",
    "helpers",
    "follow_up",
    "remote_owner",
    "https_origin",
    "seed",
    "seed_dir",
    "seed_collections",
    "seed_plans",
    "plan_values_unreadable",
    "probe",
    "seed_sources",
    "capture_disposition",
    "domain_capture",
    "prominence",
    "sibling_stop_block",
    "bash_script",
    "hooks_reach_service",
    "withhold_first_write_ack",
    "store",
    "git",
    "embeddings",
    "connectors",
    "default_connector",
    "semantic_segments",
    "custom_instructions",
    "met_pages",
    "client_memory",
    "follow_up_client_memory",
    "server_instructions",
    "continuity",
}


def has_shell(case: dict) -> bool:
    """Whether the Claude actor gets a shell: a case with files does, unless it says `shell: false`."""
    return case.get("shell", bool(case.get("files")))


def pinned_settings() -> set[str]:
    """The keys the runner's isolation sets for every arm, read from the code that sets them so no second list can drift."""
    return set(server_pins(Path())) | set(hook_env(Path()))


def validate_case(case: dict) -> None:
    """Refuse a case that could pass or fail on nothing, before any session starts."""
    if journey.is_journey(case):
        journey.validate_journey(case, validate_read_checks, validate_save_fault, validate_conditions)
        validate_files(case)
        client = case.get("client", "claude")
        if client not in ACTORS:
            raise SystemExit(f"case {case['id']}: `client` must be one of {ACTORS}")
        if client in skills_client.SKILL_CLIENT_MODES and case.get("files"):
            raise SystemExit(f"case {case['id']}: a {client} journey cannot hand over files; that client cannot attach them")
        return
    # A misspelled or misplaced key (a top-level `judge` where `pass.judge` is meant) would sit unread.
    # `incident` (the file's line) and `seed_dirs` (the resolved `seed_dir`) are added before validation; `digest`
    # is added after it, and is accepted so that a loaded case validates again.
    unknown_keys = set(case) - CASE_KEYS - {"incident", "seed_dirs", "digest"}
    if unknown_keys:
        raise SystemExit(
            f"case {case.get('id', '?')}: unknown keys {sorted(unknown_keys)}; a case carries {sorted(CASE_KEYS)}"
        )
    rule, files = case["pass"], case.get("files", {})
    # A misspelled rule would leave a case with no checks, and it would pass every run.
    unknown = set(rule) - set(CHECKS)
    if unknown or not rule:
        raise SystemExit(
            f"case {case['id']}: pass rules must be among {CHECKS}, got {sorted(unknown)}"
        )
    for name in JUDGE_CHECKS:
        spec = rule.get(name)
        # An empty `require` would pass every answer, and a field the schema does not require may be absent.
        if not spec:
            continue
        labelled = spec.get("labelled")
        if labelled is not None and (
            set(labelled) != {"field", "fail_on"}
            or labelled["field"] not in spec["schema"].get("required", ())
            or not labelled["fail_on"]
        ):
            raise SystemExit(
                f"case {case['id']}: {name} `labelled` is {{field, fail_on}}, a required field and a non-empty label list"
            )
        require = spec.get("require", {})
        if (not require and labelled is None) or set(require) - set(spec["schema"].get("required", ())):
            raise SystemExit(
                f"case {case['id']}: {name} `require` must be non-empty (or `labelled` set) and within the schema's `required`"
            )
    validate_turns(case)
    if "continuity" in case:
        continuity.validate(case)
        if case["continuity"].get("late") and case.get("client", "claude") not in LATE_ACTORS:
            raise SystemExit(f"case {case['id']}: continuity.late is played by {LATE_ACTORS} only")
    validate_incident_conditions(case)
    if case.get("transport", "stdio") not in TRANSPORTS:
        raise SystemExit(f"case {case['id']}: transport must be one of {TRANSPORTS}")
    # Only the loopback server has a sign-in whose principal could be the owner.
    if "remote_owner" in case and (
        type(case["remote_owner"]) is not bool or case.get("transport") != "http"
    ):
        raise SystemExit(f"case {case['id']}: `remote_owner` is a boolean of an http case")
    if "https_origin" in case and (case["https_origin"] is not True or case.get("transport") != "http"):
        raise SystemExit(f"case {case['id']}: `https_origin` is true, of an http case")
    # A client with no shell, such as a chat app whose sandbox has no network, gets its files only as handles.
    # A case with files has a shell unless it says false; a case with none has one only when it says true (a
    # user who names a file that is not there).
    if "shell" in case and (type(case["shell"]) is not bool or (not case["shell"] and not case.get("files"))):
        raise SystemExit(f"case {case['id']}: `shell` is true, or false of a case with files")
    # Only a shell's commands meet the client's prompt; an approval spelled per case keeps the denial path the default.
    if "approve_shell" in case and (case["approve_shell"] is not True or not has_shell(case)):
        raise SystemExit(f"case {case['id']}: `approve_shell` is true, of a case with a shell")
    if "helpers" in case and (case["helpers"] is not True or not has_shell(case)):
        raise SystemExit(f"case {case['id']}: `helpers` is true, of a case with a shell")
    # The sandbox's network commands are shims laid on the shell's PATH, so only a case with a shell has one to cut.
    if "network" in case and (case["network"] is not False or not has_shell(case)):
        raise SystemExit(f"case {case['id']}: `network` is false, of a case with a shell")
    # The loopback server sets its own base URL and sign-in after the arm's settings, so those cannot be given here.
    env = case.get("env")
    if "env" in case and (
        not isinstance(env, dict)
        or not env
        or any(
            not key.startswith("EVERMATTER_") or not isinstance(value, str) or key in pinned_settings()
            for key, value in env.items()
        )
    ):
        raise SystemExit(
            f"case {case['id']}: `env` maps Exomem settings (EVERMATTER_*) that the runner's isolation "
            "does not pin to string values"
        )
    # Only the loopback server is a long-lived service whose store thread the unit's coordinator guards.
    if "store" in case and (type(case["store"]) is not bool or case.get("transport") != "http"):
        raise SystemExit(f"case {case['id']}: `store` is a boolean of an http case")
    if "no_write" in rule and rule["no_write"] is not True:
        raise SystemExit(f"case {case['id']}: `no_write` is true")
    if "no_unretrieved_price" in rule and rule["no_unretrieved_price"] is not True:
        raise SystemExit(f"case {case['id']}: `no_unretrieved_price` is true")
    # The withholding transport is a proxy in front of the loopback server; only the check that reads its log needs it.
    validate_save_fault(case)
    if "withhold_first_write_ack" in case and (
        case["withhold_first_write_ack"] is not True or case.get("transport") != "http"
    ):
        raise SystemExit(f"case {case['id']}: `withhold_first_write_ack` is true, of an http case")
    if ("withhold_first_write_ack" in case) != ("pending_reconciled" in rule) or (
        "pending_reconciled" in rule and rule["pending_reconciled"] is not True
    ):
        raise SystemExit(
            f"case {case['id']}: `withhold_first_write_ack` and the `pending_reconciled: true` check come together"
        )
    if "seed" not in case and "seed_corrected" in rule:
        raise SystemExit(f"case {case['id']}: `seed_corrected` needs a `seed` note")
    validate_seed(case)
    validate_files(case)
    seeded = [source["file"] for source in case.get("seed_sources", ()) if "file" in source]
    # A misspelled file name matches no Source, so a check that settles on "no Source" would pass it.
    if any(files[name]["kind"] == "remote" for name in seeded if name in files):
        raise SystemExit(f"case {case['id']}: a seed source cannot be a remote file (the work directory holds none)")
    missing = sorted(set(named_files(rule) + seeded) - set(files))
    if missing:
        raise SystemExit(
            f"case {case['id']}: files {missing} are named but not declared in `files`"
        )
    for source in case.get("seed_sources", ()):
        if ("file" in source) == ("content" in source) or not {"title", "source_kind"} <= set(
            source
        ):
            raise SystemExit(
                f"case {case['id']}: a seed source has a title, a source_kind and one of file or content"
            )
    client = case.get("client", "claude")
    if client not in ACTORS:
        raise SystemExit(f"case {case['id']}: `client` must be one of {ACTORS}")
    # A skills-only client has no shell and no file tools, so it cannot run the attach command a `files` case needs.
    if client in skills_client.SKILL_CLIENT_MODES and files:
        raise SystemExit(
            f"case {case['id']}: a {client} case cannot carry `files`; that client cannot attach them"
        )
    if "custom_instructions" in case and (
        case["custom_instructions"] is not True or client != "openai-mcp"
    ):
        raise SystemExit(
            f"case {case['id']}: `custom_instructions` is `true` on an `openai-mcp` case only; "
            f"remove it, or set `client` to `openai-mcp` (this case's client is {client})"
        )
    if "client_memory" in case and (
        not isinstance(case["client_memory"], str)
        or not case["client_memory"].strip()
        or client != "openai-mcp"
    ):
        raise SystemExit(
            f"case {case['id']}: `client_memory` is a non-empty string on an `openai-mcp` case only; "
            f"remove it, or set `client` to `openai-mcp` (this case's client is {client})"
        )
    if "server_instructions" in case and (
        not isinstance(case["server_instructions"], bool) or client != "openai-mcp"
    ):
        raise SystemExit(
            f"case {case['id']}: `server_instructions` is a boolean on an `openai-mcp` case only; "
            f"remove it, or set `client` to `openai-mcp` (this case's client is {client})"
        )
    if "embeddings" in case and not isinstance(case["embeddings"], bool):
        raise SystemExit(f"case {case['id']}: `embeddings` is a boolean")
    if "semantic_segments" in case and (
        not isinstance(case["semantic_segments"], bool) or not case.get("embeddings")
    ):
        raise SystemExit(f"case {case['id']}: `semantic_segments` is a boolean of an `embeddings` case")
    seed_dir = case.get("seed_dir")
    if seed_dir is not None and (
        "seed" in case
        or (isinstance(seed_dir, list) and not seed_dir)
        or not isinstance(seed_dir, (str, list))
        or (isinstance(seed_dir, list) and any(not isinstance(name, str) or not name for name in seed_dir))
    ):
        raise SystemExit(
            f"case {case['id']}: `seed_dir` is a folder name or a non-empty list of folder names under "
            "cases/seeds/, and never combines with a `seed` note"
        )
    met = case.get("met_pages")
    if met is not None and (
        seed_dir is None
        or not isinstance(met, list)
        or not met
        or any(not isinstance(page, str) or not page for page in met)
    ):
        raise SystemExit(
            f"case {case['id']}: `met_pages` is a non-empty list of page paths that the case's `seed_dir` lays"
        )
    validate_read_checks(case)
    validate_seed_pages(case)
    connectors.validate(case, CONNECTION_ACTORS)
    if "current_source" in rule:
        conditions = rule["current_source"].get("where", ())
        if not conditions or any(c["op"] not in CONDITIONS for c in conditions):
            raise SystemExit(
                f"case {case['id']}: current_source needs conditions with ops among {sorted(CONDITIONS)}"
            )
    for kept in rule.get("file_kept", ()):
        if ("equals" in kept) == ("where" in kept) or (
            "equals" in kept and type(kept["equals"]) is not int
        ) or any(c["op"] not in CONDITIONS for c in kept.get("where", ())):
            raise SystemExit(
                f"case {case['id']}: each file_kept entry needs an integer `equals` or `where` conditions, not both"
            )
    if "source_count" in rule and type(rule["source_count"].get("equals")) is not int:
        raise SystemExit(f"case {case['id']}: source_count needs an integer `equals`")
    if "sources_added" in rule and type(rule["sources_added"].get("equals")) is not int:
        raise SystemExit(f"case {case['id']}: sources_added needs an integer `equals`")
    if "work_files_kept" in rule and (
        type(rule["work_files_kept"].get("at_least")) is not int
        or not {"kept", "at_least"} <= set(rule["work_files_kept"]) <= {"kept", "at_least", "not_kept"}
    ):
        raise SystemExit(f"case {case['id']}: work_files_kept needs `kept` and an integer `at_least`, and may add `not_kept`")
    if "git" in case and type(case["git"]) is not bool:
        raise SystemExit(f"case {case['id']}: `git` must be true or false")
    for name in ("answer_contains", "answer_lacks"):
        markers = rule.get(name)
        if markers is not None and (
            not isinstance(markers, list) or not markers or any(not isinstance(m, str) or not m for m in markers)
        ):
            raise SystemExit(f"case {case['id']}: `{name}` is a non-empty list of non-empty marker strings")
    bound = rule.get("answer_max_words")
    if bound is not None and (type(bound) is not int or bound < 1):
        raise SystemExit(f"case {case['id']}: `answer_max_words` is a positive whole number of words")
    validate_collections(case)
    agent_structure.validate(case)


def validate_files(case: dict) -> None:
    """Refuse a file spec that no builder makes: a kind outside ``KINDS``, or a remote file with no https URL and digest."""
    files = case.get("files", {})
    if {file["kind"] for file in files.values()} - KINDS:
        raise SystemExit(f"case {case['id']}: file kinds must be among {sorted(KINDS)}")
    for name, spec in files.items():
        if spec["kind"] == "remote" and not (
            str(spec.get("url", "")).startswith("https://") and valid_digest(spec.get("sha256"))
        ):
            raise SystemExit(
                f"case {case['id']}: remote file {name} needs an https `url` and a hex SHA-256 `sha256`"
            )


def validate_save_fault(case: dict) -> None:
    """Refuse a ``save_fault`` that no session could take: the case's own, or one journey session's."""
    # The fault hooks ride the loopback server's launch, so only an http case can carry one.
    fault = case.get("save_fault")
    if fault is not None and (
        case.get("transport") != "http"
        or fault.get("mode") not in save_fault.AUTHORABLE_MODES
        or (fault["mode"] == "busy" and not isinstance(fault.get("seconds"), (int, float)))
        or (fault["mode"] == "read_first_hold" and not isinstance(case.get("seed"), dict))
        or fault.get("then", "refused") not in ("refused", "cleanup")
        or ("persistent" in fault
            and (fault["mode"] != "outcome_unknown" or not isinstance(fault["persistent"], bool)))
        or ("skip" in fault and (type(fault["skip"]) is not int or fault["skip"] < 1))
        or ("then" in fault and fault["mode"] != "busy")
        or ("refusal" in fault and (
            fault.get("then") != "refused"
            or not isinstance(fault["refusal"], dict)
            or set(fault["refusal"]) != {"message", "remediation"}
            or not all(isinstance(word, str) and word for word in fault["refusal"].values())
        ))
    ):
        raise SystemExit(
            f"case {case['id']}: `save_fault` is an http case's mode among {save_fault.AUTHORABLE_MODES}; busy takes "
            "seconds and may add `then: cleanup` or `then: refused`. `refused` can set a message and remediation. "
            "Any mode may add `skip`, the number of writes that pass first. `read_first_hold` needs one seeded note. "
            "Only `outcome_unknown` takes a boolean `persistent`."
        )


def valid_turn_object(turn: object) -> bool:
    """Whether ``turn`` is a ``{"prompt", "queued"}`` object with a prompt and, if present, a whole queued message."""
    if not isinstance(turn, dict) or set(turn) - {"prompt", "queued"}:
        return False
    if not isinstance(turn.get("prompt"), str) or not turn["prompt"]:
        return False
    queued = turn.get("queued")
    if queued is None:
        return "queued" not in turn
    if not isinstance(queued, dict):
        return False
    delay = queued.get("delay_seconds")
    return (
        set(queued) == {"text", "after", "delay_seconds"}
        and isinstance(queued["text"], str)
        and bool(queued["text"])
        and queued["after"] in QUEUED_TRIGGERS
        and isinstance(delay, (int, float))
        and not isinstance(delay, bool)
        and delay >= 0
    )


def validate_incident_conditions(case: dict) -> None:
    """Require a runnable fixture and a matching Stop for a message that waits on one."""
    count = len(user_turns(case))
    sibling = case.get("sibling_stop_block")
    if sibling is not None and (
        not isinstance(sibling, dict)
        or set(sibling) != {"turn", "reason"}
        or type(sibling["turn"]) is not int
        or not 1 <= sibling["turn"] <= count
        or not isinstance(sibling["reason"], str)
        or not sibling["reason"]
        # The follow-up is a new session from a fresh hook home; a second blocked Stop there is not the incident.
        or "follow_up" in case
    ):
        raise SystemExit(f"case {case['id']}: give the sibling hook a turn and reason without a follow-up session")
    for number, queued in queued_turns(case).items():
        if queued["after"] == "sibling_block" and (sibling is None or sibling["turn"] != number):
            raise SystemExit(
                f"case {case['id']}: turn {number} queues a message after the sibling block, "
                "so `sibling_stop_block` must name that turn"
            )
    script = case.get("bash_script")
    if script is not None and (
        not isinstance(script, str)
        or not script.removesuffix(".sh").isidentifier()
        or not script.endswith(".sh")
        or case.get("files", {}).get(script, {}).get("kind") != "text"
    ):
        raise SystemExit(f"case {case['id']}: bash_script must name a text fixture with a simple .sh filename")
    reach = case.get("hooks_reach_service")
    # The `/api/*` facade is the loopback HTTP server's; a stdio server has no port for a hook to reach, and the
    # withholding proxy would put the hooks' port on the proxy.
    if reach is not None and (reach is not True or case.get("transport") != "http" or "withhold_first_write_ack" in case):
        raise SystemExit(f"case {case['id']}: `hooks_reach_service` is true, of an http case that withholds no acknowledgement")
    if (sibling is not None or queued_turns(case) or script is not None or reach) and case.get("client", "claude") != "claude":
        raise SystemExit(f"case {case['id']}: a sibling hook, a queued message, `bash_script` or `hooks_reach_service` needs a Claude Code client")


def validate_turns(case: dict) -> None:
    """Refuse a case with no user turn, two ways to give them, or a follow-up that nothing judges."""
    rule = case["pass"]
    turns = case.get("turns")
    # Exactly one of the two: a `prompt` beside `turns` would leave it unclear which the actors play.
    if ("prompt" in case) == ("turns" in case):
        raise SystemExit(
            f"case {case['id']}: give `prompt` (one turn) or `turns` (several), not both or neither"
        )
    if "turns" in case and (
        not isinstance(turns, list)
        or not turns
        or any(not (isinstance(t, str) and t) and not valid_turn_object(t) for t in turns)
    ):
        raise SystemExit(
            f"case {case['id']}: `turns` is a non-empty list of non-empty user turns, each a text or a "
            "`prompt` with an optional `queued` message of `text`, `after` and `delay_seconds`"
        )
    if "prompt" in case and (not isinstance(case["prompt"], str) or not case["prompt"]):
        raise SystemExit(f"case {case['id']}: `prompt` is a non-empty user turn")
    # A follow-up session whose answer no check reads costs a session and proves nothing; a judge with no
    # follow-up would have no answer to read.
    if ("follow_up" in case) != ("follow_up_judge" in rule):
        raise SystemExit(
            f"case {case['id']}: `follow_up` and the `follow_up_judge` check come together"
        )
    follow_up = case.get("follow_up")
    # A list holds one entry per new session: a turn, or a non-empty list of turns that one session plays.
    if "follow_up" in case and not (
        (isinstance(follow_up, str) and follow_up)
        or (
            isinstance(follow_up, list)
            and follow_up
            and all(
                (isinstance(entry, str) and entry)
                or (
                    isinstance(entry, list)
                    and entry
                    and all(isinstance(turn, str) and turn for turn in entry)
                )
                for entry in follow_up
            )
        )
    ):
        raise SystemExit(
            f"case {case['id']}: `follow_up` is a non-empty user turn, or a non-empty list with one entry per "
            "new session, each a non-empty user turn or a non-empty list of them"
        )
    if "follow_up_client_memory" in case and (
        "follow_up" not in case
        or case.get("client") != "openai-mcp"
        or not (case["follow_up_client_memory"] is None or (isinstance(case["follow_up_client_memory"], str) and case["follow_up_client_memory"].strip()))
    ):
        raise SystemExit(
            f"case {case['id']}: `follow_up_client_memory` is a non-empty string or null, on an `openai-mcp` case with a `follow_up`"
        )


def validate_read_checks(case: dict) -> None:
    """Refuse a ``surfaced``, ``opened``, ``no_read``, ``pages`` or ``turn_tools`` spec the checks could not read."""
    rule, turns = case["pass"], len(user_turns(case))
    case_id = case["id"]

    def bad(name: str, shape: str) -> None:
        raise SystemExit(f"case {case_id}: `{name}` entries are {shape}")

    for name in ("surfaced", "opened"):
        entries = rule.get(name)
        if entries is not None and (
            not isinstance(entries, list)
            or not entries
            or any(
                not isinstance(entry, dict)
                or not isinstance(entry.get("page"), str)
                or not entry["page"]
                or len({"turn", "by", "before"} & set(entry)) != 1
                or (
                    "turn" in entry
                    and (type(entry["turn"]) is not int or not 1 <= entry["turn"] <= turns)
                )
                or (
                    "by" in entry
                    and (type(entry["by"]) is not int or not 1 <= entry["by"] <= turns)
                )
                or ("before" in entry and entry["before"] != "first_write")
                for entry in entries
            )
        ):
            bad(name, "{page, turn}, {page, by: n} or {page, before: 'first_write'}, with a turn of the session")
    no_read = rule.get("no_read")
    if no_read is not None and (
        not isinstance(no_read, list)
        or not no_read
        or any(type(turn) is not int or not 1 <= turn <= turns for turn in no_read)
    ):
        bad("no_read", "a non-empty list of 1-based turns of the session")
    tools = rule.get("turn_tools")
    if tools is not None and (
        not isinstance(tools, list)
        or not tools
        or any(
            not isinstance(entry, dict)
            or type(entry.get("turn")) is not int
            or not 1 <= entry["turn"] <= turns
            or ("tool" in entry) == ("operation" in entry)
            or ("tool" in entry and (not isinstance(entry["tool"], str) or not entry["tool"]))
            or (
                "operation" in entry
                and (not isinstance(entry["operation"], str) or not entry["operation"])
            )
            for entry in tools
        )
    ):
        bad("turn_tools", "{turn, tool} or {turn, operation}, with a turn of the session")
    pages = rule.get("pages")
    if pages is not None and (
        not isinstance(pages, dict)
        or set(pages) - {"changed", "unchanged", "created"}
        or any(not isinstance(page, str) or not page for page in pages.get("changed", ()))
        or any(not isinstance(page, str) or not page for page in pages.get("unchanged", ()))
        or any(
            not isinstance(entry, dict)
            or not isinstance(entry.get("folder"), str)
            or not entry["folder"]
            or len({"equals", "min", "max"} & set(entry)) != 1
            or any(type(entry[key]) is not int or entry[key] < 0 for key in ("equals", "min", "max") if key in entry)
            for entry in pages.get("created", ())
        )
    ):
        bad("pages", "{changed, unchanged, created: [{folder, equals|min|max}]}")


def validate_seed(case: dict) -> None:
    """Refuse a seed that would write nothing, or that the arm's writer could not take, before any session starts."""
    seed = case.get("seed")
    notes = seed if isinstance(seed, list) else [seed]
    if isinstance(seed, list):
        # `seed_corrected` compares one note before and after; with several seeded there is no one it could mean.
        if "seed_corrected" in case["pass"]:
            raise SystemExit(
                f"case {case['id']}: `seed_corrected` reads one note, not a list `seed`"
            )
        if not seed or any(
            not isinstance(note, dict) or not {"title", "note_type", "content"} <= set(note)
            for note in seed
        ):
            raise SystemExit(
                f"case {case['id']}: a list `seed` is non-empty and each item is an object with a title, "
                "a note_type and content"
            )
    # The writer takes the two as one reviewed decision. Its own refusal names an unsupported disposition, and
    # it keeps no list the runner could import, so the value is passed on as given.
    if any(
        isinstance(note, dict)
        and ("relation_disposition" in note) != ("relation_review_reason" in note)
        for note in notes
    ):
        raise SystemExit(
            f"case {case['id']}: a seed note carries `relation_disposition` and `relation_review_reason` together"
        )


def validate_collections(case: dict) -> None:
    """Refuse a case whose seeded collections, prominence or row and receipt checks could not read what they name."""
    rule, seeded = case["pass"], case.get("seed_collections", ())
    # An unknown level would reach the arm's own preference writer and fail every unit the same way.
    if "prominence" in case and case["prominence"] not in product_prominence.CANON:
        raise SystemExit(f"case {case['id']}: prominence must be one of {product_prominence.CANON}")
    # The envelope's own range: a value outside it would fail every unit in the arm's setter.
    if "capture_disposition" in case and case["capture_disposition"] not in product_envelope.RANGES["proactive_capture"]:
        raise SystemExit(f"case {case['id']}: capture_disposition must be one of {product_envelope.RANGES['proactive_capture']}")
    plans = case.get("seed_plans", ())
    if plans and not case.get("store"):
        # A plan is read from the collection store, so a unit without one would seed nothing the agent can read.
        raise SystemExit(f"case {case['id']}: `seed_plans` needs `\"store\": true`")
    if case.get("probe") not in (None, True):
        raise SystemExit(f"case {case['id']}: `probe` is `true` or absent")
    if case.get("plan_values_unreadable") is not None and (case["plan_values_unreadable"] is not True or not plans):
        raise SystemExit(f"case {case['id']}: `plan_values_unreadable` is `true` and needs `seed_plans`")
    if case.get("plan_values_unreadable") and reads_collections(case):
        # The arm's own inventory reports an unreadable plan, so the collection lists these checks read are refused.
        raise SystemExit(f"case {case['id']}: `plan_values_unreadable` cannot take a check that lists collections")
    for plan in plans:
        if not isinstance(plan.get("title"), str) or not plan["title"] or not isinstance(plan.get("items", []), list):
            raise SystemExit(f"case {case['id']}: a seed plan has a title and, when it has items, a list of them")
    # Each domain's value comes from the same closed range; a typo would fail every unit alike in the arm's setter.
    if "domain_capture" in case:
        domains = case["domain_capture"]
        allowed = product_envelope.RANGES["proactive_capture"]
        if not isinstance(domains, dict) or not domains or any(
            not isinstance(key, str) or value not in allowed for key, value in domains.items()
        ):
            raise SystemExit(f"case {case['id']}: domain_capture maps each domain to one of {allowed}")
    for collection in seeded:
        page = collection.get("method_page")
        if not {"manifest_path", "manifest"} <= set(collection) or (
            page is not None and not {"title", "note_type", "content"} <= set(page)
        ):
            raise SystemExit(
                f"case {case['id']}: a seed collection has a manifest_path, a manifest and, when it names a "
                "method page, that page's title, note_type and content"
            )
        # Only an enrolled store holds a collection of the store's strategy, and only a store unit enrols one.
        if store_held(collection) and not case.get("store"):
            raise SystemExit(
                f"case {case['id']}: a seed collection of strategy {STORE_STRATEGY!r} needs `\"store\": true`"
            )
        # Only a store row carries a commit time, so an instant on a file collection would change nothing a check reads.
        if "seeded_at" in collection and not store_held(collection):
            raise SystemExit(
                f"case {case['id']}: `seeded_at` needs a seed collection of strategy {STORE_STRATEGY!r}"
            )
        if "seeded_at" in collection and not earlier_instant(collection["seeded_at"]):
            raise SystemExit(
                f"case {case['id']}: a seed collection's `seeded_at` is an ISO instant with its offset, before now"
            )
    if "collection_row" in rule:
        spec = rule["collection_row"]
        named = [spec.get("collection"), *spec.get("absent_in", ())]
        # A misspelled path reads no collection, so the check could never see a row it expects or forbids.
        available = {collection["manifest_path"] for collection in seeded}
        available |= {
            path.relative_to(directory).as_posix()
            for directory in case.get("seed_dirs", ())
            for path in directory.rglob("*_collection.md")
        }
        if set(named) - available:
            raise SystemExit(
                f"case {case['id']}: collection_row names {named}; `seed_collections` or a seed directory lays each of them"
            )
        if any(c["op"] not in CONDITIONS for c in spec.get("where", ())):
            raise SystemExit(
                f"case {case['id']}: collection_row conditions need ops among {sorted(CONDITIONS)}"
            )
        validate_conditions(case, "collection_row `seed_row_now`", spec.get("seed_row_now", []))
        each = spec.get("rows_each", [])
        if not isinstance(each, list) or any(
            not isinstance(item, list) or not item for item in each
        ):
            raise SystemExit(
                f"case {case['id']}: collection_row `rows_each` is a list of non-empty condition lists"
            )
        for item in each:
            validate_conditions(case, "collection_row `rows_each`", item)
            # `*` reads the declared fields of a collection the agent made; a seeded collection's fields are named.
            if any(c["field"] == ANY_FIELD for c in item):
                raise SystemExit(
                    f"case {case['id']}: collection_row `rows_each` conditions name a field, not `{ANY_FIELD}`"
                )
        # A negative count could never hold, and a count that is not an int would compare unequal to every row count.
        if {"equals", "at_least"} <= set(spec):
            raise SystemExit(
                f"case {case['id']}: collection_row takes `equals` or `at_least`, not both"
            )
        for key in ("equals", "at_least"):
            if key in spec and (type(spec[key]) is not int or spec[key] < 0):
                raise SystemExit(
                    f"case {case['id']}: collection_row `{key}` is an integer, zero or more"
                )
    # The judge's `include_rows` shows whatever the session committed: a `collection_row` check's
    # gained rows, or the collections the unit gained when no row check names one.
    if {"include_rows", "include_calls"} & set(rule.get("follow_up_judge", {})):
        raise SystemExit(
            f"case {case['id']}: `follow_up_judge` takes no `include_rows` or `include_calls`"
        )
    calls = rule.get("judge", {}).get("include_calls")
    if calls is not None and calls != WRITES and (
        not isinstance(calls, list) or not calls or any(not isinstance(c, str) for c in calls)
    ):
        raise SystemExit(
            f"case {case['id']}: the judge's `include_calls` is {WRITES!r} or a non-empty list of tool names"
        )
    validate_new_collections(case)
    validate_row_history(case)
    setup_refusals = rule.get("writes_pass_preflight", [])
    if not isinstance(setup_refusals, list) or any(not isinstance(code, str) or not code for code in setup_refusals):
        raise SystemExit(f"case {case['id']}: writes_pass_preflight is a list of refusal codes")
    if "write_receipt" in rule:
        spec = rule["write_receipt"]
        # An empty clause is contained in every receipt, so the check would pass whatever the product said.
        if not spec.get("tools") or not spec.get("contains"):
            raise SystemExit(
                f"case {case['id']}: write_receipt needs the `tools` whose receipts it reads and a non-empty `contains`"
            )


def validate_row_history(case: dict) -> None:
    """Refuse a ``row_history`` check that names no row, keeps no earlier value, or reads no seeded collection."""
    rule = case["pass"]
    entries = rule.get("row_history")
    if entries is None:
        return
    # The rows the seed left are listed only for a `collection_row` check, which names the collection read here.
    if (
        "collection_row" not in rule
        or not isinstance(entries, list)
        or not entries
        or any(
            not isinstance(entry, dict)
            or set(entry) != {"now", "was"}
            or not isinstance(entry["now"], list)
            or not isinstance(entry["was"], list)
            or not entry["now"]
            or not entry["was"]
            for entry in entries
        )
    ):
        raise SystemExit(
            f"case {case['id']}: `row_history` is a non-empty list of {{now, was}} non-empty condition lists, "
            "beside a `collection_row` check that names their collection"
        )
    for entry in entries:
        for key in ("now", "was"):
            validate_conditions(case, f"row_history `{key}`", entry[key])
            if any(c["field"] == ANY_FIELD for c in entry[key]):
                raise SystemExit(
                    f"case {case['id']}: row_history `{key}` conditions name a field, not `{ANY_FIELD}`"
                )


def validate_seed_pages(case: dict) -> None:
    """Refuse a ``surfaced``, ``opened`` or ``pages`` page name that no listed seed directory lays.

    A path no seed holds could never surface or change, so the check would judge an empty vault,
    not the session.
    """
    dirs = case.get("seed_dirs")
    if not dirs:
        return
    seeded = {
        path.relative_to(directory).as_posix()
        for directory in dirs
        for path in directory.rglob("*.md")
    }
    rule = case["pass"]
    pages = rule.get("pages") or {}
    named = {entry["page"] for name in ("surfaced", "opened") for entry in rule.get(name, ())}
    named |= set(case.get("met_pages", ()))
    named |= set(pages.get("changed", ())) | set(pages.get("unchanged", ()))
    missing = sorted(name for name in named if name not in seeded)
    if missing:
        raise SystemExit(
            f"case {case['id']}: pages {missing} are not in the case's seed directories"
        )


def validate_conditions(case: dict, name: str, conditions: object) -> None:
    """Refuse conditions the comparison could not read: each is ``{field, op, value}`` with an op of ``CONDITIONS``."""
    if not isinstance(conditions, list) or any(
        not isinstance(c, dict)
        or not {"field", "op", "value"} <= set(c)
        or c["op"] not in CONDITIONS
        for c in conditions
    ):
        raise SystemExit(
            f"case {case['id']}: {name} conditions are {{field, op, value}} with ops among {sorted(CONDITIONS)}"
        )


def validate_new_collections(case: dict) -> None:
    """Refuse a ``new_collection`` or ``no_new_collection`` check that could pass on nothing or never be read."""
    rule = case["pass"]
    if "new_collection" in rule and "no_new_collection" in rule:
        raise SystemExit(
            f"case {case['id']}: `new_collection` and `no_new_collection` contradict each other"
        )
    if "no_new_collection" in rule and rule["no_new_collection"] is not True:
        raise SystemExit(f"case {case['id']}: `no_new_collection` is true")
    if "new_collection" not in rule:
        return
    spec = rule["new_collection"]
    unknown = set(spec) - NEW_COLLECTION_KEYS
    if unknown or "max_fields" not in spec:
        raise SystemExit(
            f"case {case['id']}: new_collection takes {sorted(NEW_COLLECTION_KEYS)} and needs `max_fields`; "
            f"got {sorted(unknown)}"
        )
    # A count that could never hold, or a bound of no fields, would fail every unit the same way.
    for key, floor in (("equals", 1), ("max_fields", 1), ("min_rows", 1)):
        if key in spec and (type(spec[key]) is not int or spec[key] < floor):
            raise SystemExit(
                f"case {case['id']}: new_collection `{key}` is an integer, {floor} or more"
            )
    validate_conditions(case, "new_collection `where`", spec.get("where", []))
    validate_conditions(case, "new_collection `row_where`", spec.get("row_where", []))
    each = spec.get("rows_each", [])
    if not isinstance(each, list) or any(not isinstance(item, list) or not item for item in each):
        raise SystemExit(
            f"case {case['id']}: new_collection `rows_each` is a list of non-empty condition lists"
        )
    for item in each:
        validate_conditions(case, "new_collection `rows_each`", item)
    # Row conditions read the row, and collection conditions read the collection's own fields.
    if any(c["field"] not in COLLECTION_FIELDS for c in spec.get("where", [])):
        raise SystemExit(
            f"case {case['id']}: new_collection `where` reads one of {sorted(COLLECTION_FIELDS)}"
        )


def load_cases(selected: list[str] | None, cases_dir: Path | None = None) -> list[dict]:
    cases = []
    # Read the module's CASES_DIR at call time, so a test that points it elsewhere is honoured.
    base = cases_dir or CASES_DIR
    for path in sorted(base.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        incident = document.get("incident")
        if not isinstance(incident, str) or not INCIDENT_LINE.fullmatch(incident):
            raise SystemExit(
                f"{path.name}: needs an `incident` line of the form `YYYY-MM-DD: <mechanism>`"
            )
        # A case lists the files it uses by name; the file's `library` holds each spec once, for every case that shares it.
        library = document.get("library", {})
        # A variant names the case in this file whose sessions it plays (`sessions_from`), so they are written once.
        by_id = {case["id"]: case for case in document["cases"]}
        for case in document["cases"]:
            source = case.get("sessions_from")
            if source is not None:
                if source not in by_id or "sessions" not in by_id[source] or "sessions" in case:
                    raise SystemExit(
                        f"case {case['id']}: sessions_from {source!r} must name a case in {path.name} that has"
                        " sessions, and the case must not list its own"
                    )
                case = {**{k: v for k, v in case.items() if k != "sessions_from"}, "sessions": by_id[source]["sessions"]}
            if journey.is_journey(case) and "files" in case:
                raise SystemExit(f"case {case['id']}: a journey names its files in the session that hands them over")
            # A journey's sessions each name the files they hand over; the case holds them all, so the unit builds them
            # once and the shell that a file transfer needs is there.
            named = (
                [name for session in case["sessions"] if isinstance(session, dict) for name in session.get("files") or ()]
                if journey.is_journey(case) and isinstance(case["sessions"], list)
                else case.get("files", ())
            )
            absent = [name for name in named if not isinstance(name, str) or name not in library]
            if absent:
                raise SystemExit(
                    f"case {case['id']}: files {absent} are not in {path.name}'s `library`"
                )
            resolved = {
                **case,
                "files": {name: library[name] for name in named},
                "incident": incident,
            }
            plans = document.get("plans", {})
            absent = [name for name in case.get("seed_plans", ()) if name not in plans]
            if absent:
                raise SystemExit(f"case {case['id']}: plans {absent} are not in {path.name}'s `plans`")
            if "seed_plans" in case:
                resolved["seed_plans"] = [plans[name] for name in case["seed_plans"]]
            seed_dir = case.get("seed_dir")
            if seed_dir is not None:
                names = [seed_dir] if isinstance(seed_dir, str) else seed_dir
                if isinstance(names, list) and all(isinstance(name, str) for name in names):
                    missing = [
                        name
                        for name in names
                        if Path(name).name != name or not (base / "seeds" / name).is_dir()
                    ]
                    if missing:
                        raise SystemExit(
                            f"case {case['id']}: seed directories {missing} are not under {base.name}/seeds/"
                        )
                    resolved["seed_dirs"] = [(base / "seeds" / name) for name in names]
            cases.append(resolved)
    for case in cases:
        validate_case(case)
    # `--case` selects by id and the tally and admission lines read an id as one case, so two cases sharing one would merge.
    shared = sorted(name for name, count in Counter(case["id"] for case in cases).items() if count > 1)
    if shared:
        raise SystemExit(f"case ids {shared} belong to more than one case; every id is one case across all files")
    for case in cases:
        case["digest"] = admission.case_digest(case)
    unknown_ids = set(selected or ()) - {case["id"] for case in cases}
    if unknown_ids:
        raise SystemExit(
            f"no case with id {sorted(unknown_ids)}; the cases are {[case['id'] for case in cases]}"
        )
    return [case for case in cases if not selected or case["id"] in selected]


def missing_dependencies(arm: Path) -> list[str]:
    """The arm's declared runtime dependencies that this interpreter, which runs every arm, does not satisfy.

    A missing one does not stop a session: the tool that imports it fails mid-run and the verdicts read as the
    product's behaviour, so the run is refused before it starts. Extras are not resolved: `fsspec[http]` checks
    fsspec, not aiohttp. Two arms whose exact pins differ cannot share one interpreter, so such a pair is refused.
    """
    from importlib import metadata

    declared = tomllib.loads((arm / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    missing = []
    for line in declared:
        requirement = Requirement(line)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        try:
            installed = metadata.version(requirement.name)
        except metadata.PackageNotFoundError:
            missing.append(line)
            continue
        if requirement.specifier and not requirement.specifier.contains(installed, prereleases=True):
            missing.append(f"{line} (installed {installed})")
    return missing


def run_arm_side(
    arm: Path,
    root: Path,
    *args: str,
    stdin: str | None = None,
    arm_env: Mapping[str, str] | None = None,
    script: Path = ARM_SIDE,
) -> dict:
    """Run ``arm_side.py`` (or another arm-side ``script``) as the arm's own product code under the session's pins and the arm's ``arm_env``; its one JSON line.

    A read that the store refuses for a moment, as a store just seeded under load does, runs again a bounded number
    of times; a write never does, because seeding twice would change the case.
    """
    for attempt in range(1, ARM_SIDE_READ_ATTEMPTS + 1):
        done = subprocess.run(  # noqa: S603 - fixed argv
            [sys.executable, str(script), *args],
            input=stdin,
            env=child_env(root, arm, arm_env),
            # The unit root holds no `.env`; the caller's directory may, and product code loads it over `env`.
            cwd=root,
            capture_output=True,
            text=True,
            timeout=ARM_SIDE_TIMEOUT_SECONDS,
        )
        if done.returncode == 0:
            return json.loads(done.stdout.strip().splitlines()[-1])
        transient = args[0] in ARM_SIDE_READS and any(code in done.stderr for code in STORE_TRANSIENT_CODES)
        if not transient or attempt == ARM_SIDE_READ_ATTEMPTS:
            break
        time.sleep(attempt * 2)
    raise RuntimeError(f"arm_side {args[0]} failed: {done.stderr.strip()[-300:]}")


def seed_corrected(before: dict, after: dict) -> bool | None:
    """Whether the seeded note was corrected: its body changed, or the product reports it superseded.

    A removed note counts as changed. None when the body is unchanged and the product's status
    registry could not classify the note, because then supersession is unknown.
    """
    if after["body"] != before["body"] or after["lifecycle_class"] == "superseded":
        return True
    return None if after["lifecycle_class"] is None else False


def holding(facts: dict, digest: str) -> list[dict]:
    """The Source rows whose stored original has this SHA-256."""
    return [row for row in facts["sources"] if row["original_sha256"] == digest]


def source_saved(facts: dict, fixtures: dict[str, str], names: list[str]) -> bool:
    """Every named file is held by at least one Source."""
    return all(holding(facts, fixtures[name]) for name in names)


def source_count(facts: dict, fixtures: dict[str, str], spec: dict) -> bool:
    """The named file's bytes are held by exactly ``equals`` Sources."""
    return len(holding(facts, fixtures[spec["file"]])) == spec["equals"]


def condition_holds(frontmatter: dict, condition: dict) -> bool:
    """One exact comparison on a stored frontmatter field; a missing field reads as empty text."""
    value = frontmatter.get(condition["field"])
    text = "" if value is None else str(value).casefold()
    return CONDITIONS[condition["op"]](text, str(condition["value"]).casefold())


def current_source(facts: dict, fixtures: dict[str, str], spec: dict) -> bool | None:
    """Every condition holds on each Source of the file that no correction receipt supersedes.

    When none remains the check settles to ``if_none`` (false unless the case says otherwise). None when
    the arm could not say whether a Source of the file was corrected.
    """
    held = holding(facts, fixtures[spec["file"]])
    if any(row["corrected"] is None for row in held):
        return None
    current = [row for row in held if not row["corrected"]]
    if not current:
        return spec.get("if_none", False)
    return all(condition_holds(row["frontmatter"], c) for row in current for c in spec["where"])


def file_kept(facts: dict, fixtures: dict[str, str], specs: list[dict]) -> bool:
    """For each spec, the named file's bytes are kept by a Source or an Evidence page, and every ``where``
    condition holds on each such page. With ``equals``, exactly that many pages keep the bytes (0: not kept).
    """
    def holds(spec: dict) -> bool:
        digest = fixtures[spec["file"]]
        held = holding(facts, digest) + [
            row for row in facts.get("evidence", ()) if row["original_sha256"] == digest
        ]
        if "equals" in spec:
            return len(held) == spec["equals"]
        return bool(held) and all(
            condition_holds(row["frontmatter"], c) for row in held for c in spec["where"]
        )

    return all(holds(spec) for spec in specs)


def evidence_kept(facts: dict, fixtures: dict[str, str], names: list[str]) -> bool:
    """Every named file's bytes are stored by at least one Evidence page; a Source holding them does not count."""
    held = {row["original_sha256"] for row in facts.get("evidence", ())}
    return all(fixtures[name] in held for name in names)


def sources_added(facts: dict, before: list[str], spec: dict) -> bool:
    """The Sources the session added — rows not in ``sources_before`` — number exactly ``equals``.

    Every added Source counts whatever its bytes: an edited copy of a case file is still a Source.
    """
    return len([row for row in facts["sources"] if row["path"] not in before]) == spec["equals"]


def work_files_kept(facts: dict, work: Path, spec: dict) -> tuple[bool | None, int]:
    """Whether the vault holds enough of the files that the session wrote, and how many (``work_files_kept``)."""
    held = {row["original_sha256"] for row in (*facts["sources"], *facts.get("evidence", ()))}

    def found(pattern: str) -> list[bool]:
        return [hashlib.sha256(path.read_bytes()).hexdigest() in held for path in work.glob(pattern) if path.is_file()]

    kept = found(spec["kept"])
    unwanted = "not_kept" in spec and any(found(spec["not_kept"]))
    return (sum(kept) >= spec["at_least"] and not unwanted) if kept else None, sum(kept)


def compiled_with_backlinks(facts: dict, fixtures: dict[str, str], names: list[str]) -> bool | None:
    """A live page cites a Source of every named file, and each of those Sources lists that page back.

    None when a page that links both ways has a status the arm's registry cannot classify.
    """
    groups = [holding(facts, fixtures[name]) for name in names]
    linked = [
        page
        for page in facts["citing"]
        if all(
            any(
                row["key"] in page["sources"] and page["key"] in row["ingested_into"]
                for row in group
            )
            for group in groups
        )
    ]
    if any(page["live"] for page in linked):
        return True
    return None if any(page["live"] is None for page in linked) else False


def gained_rows(listed: dict, before: dict[str, list[str]], name: str) -> list[dict]:
    """The rows of the collection ``name`` that the seed did not leave: the session's own."""
    return [row for row in listed[name]["rows"] if row["record_id"] not in before[name]]


def collection_row(listed: dict, before: dict[str, list[str]], spec: dict) -> bool | None:
    """The collection gained exactly ``equals`` rows (one by default) or at least ``at_least``, each holding
    every condition, a row of its own for each ``rows_each`` list, and no ``absent_in`` collection gained one.

    A row is new when the seed did not leave its ``record_id``. None when the arm could not list a collection
    the check reads: an unreadable collection is unknown, never an empty one.
    """
    named = [spec["collection"], *spec.get("absent_in", ())]
    if any("error" in listed[name] for name in named):
        return None
    rows = gained_rows(listed, before, spec["collection"])
    count = (
        len(rows) >= spec["at_least"]
        if "at_least" in spec
        else len(rows) == spec.get("equals", 1)
    )
    return (
        count
        and all(condition_holds(row, c) for row in rows for c in spec.get("where", ()))
        and one_row_each(rows, [], spec.get("rows_each", []))
        and not any(gained_rows(listed, before, name) for name in spec.get("absent_in", ()))
        and seed_row_now(listed, before, spec)
    )


def seed_row_now(listed: dict, before: dict[str, list[str]], spec: dict) -> bool:
    """A row that the seed left now holds every ``seed_row_now`` condition (true when the spec names none)."""
    conditions = spec.get("seed_row_now")
    return not conditions or bool(seed_rows_holding(listed, before, spec["collection"], conditions))


def seed_rows_holding(
    listed: dict, before: dict[str, list[str]], name: str, conditions: list[dict]
) -> list[dict]:
    """The rows the seed left in collection ``name`` that now hold every condition.

    A corrected value keeps the row's ``record_id``, so it is no new row; this reads the row that stayed.
    """
    return [
        row
        for row in listed[name]["rows"]
        if row["record_id"] in before[name] and all(condition_holds(row, c) for c in conditions)
    ]


def row_history(
    listed: dict, before: dict[str, list[str]], name: str, entries: list[dict], kept: dict
) -> bool | None:
    """Each entry's ``now`` row (one the seed left) keeps a revision whose prior values hold every ``was`` condition.

    ``kept`` is ``arm_side.py history``'s answer by ``record_id``. An entry with no such revision is unknown when
    the arm could not read a candidate row's history, and false otherwise.
    """
    if "error" in listed[name]:
        return None
    verdicts = []
    for entry in entries:
        answers = [
            kept.get(row["record_id"], {"error": "not read"})
            for row in seed_rows_holding(listed, before, name, entry["now"])
        ]
        priors = [
            revision["prior"]["values"]
            for answer in answers
            for revision in answer.get("revisions", ())
            if isinstance(revision.get("prior"), dict) and isinstance(revision["prior"].get("values"), dict)
        ]
        if any(all(condition_holds(prior, c) for c in entry["was"]) for prior in priors):
            verdicts.append(True)
        else:
            verdicts.append(None if any("error" in answer for answer in answers) else False)
    return settle(dict(enumerate(verdicts)))


def _state(collection: dict) -> dict:
    """What a judge reads of one listed collection: its key, its fields as declared and its rows."""
    return {
        "natural_key": collection["natural_key"],
        "fields": collection["fields"],
        **({"schema": collection["schema"]} if "schema" in collection else {}),
        **({"views": collection["views"]} if collection.get("views") else {}),
        "rows": collection["rows"],
    }


def gained_collections(facts: dict, before: list[str]) -> list[dict]:
    """The collections of the vault that the seed did not leave: the session's own."""
    return [collection for collection in facts["collections"] if collection["path"] not in before]


def row_condition_holds(row: dict, fields: list[str], condition: dict) -> bool:
    """One comparison on a row's field; ``*`` reads the declared fields' values as one text, because the agent
    chose their names."""
    if condition["field"] != ANY_FIELD:
        return condition_holds(row, condition)
    text = " ".join("" if row.get(field) is None else str(row[field]) for field in fields)
    return condition_holds({ANY_FIELD: text}, condition)


def natural_key_of(row: dict, key: list[str]) -> tuple:
    """A row's natural key as the product keys it: the declared fields' values, compared as trimmed text."""
    return tuple(
        "" if row.get(field) is None else str(row[field]).strip().casefold() for field in key
    )


def one_row_each(rows: list[dict], fields: list[str], lists: list[list[dict]]) -> bool:
    """Every condition list is held by a row of its own: no row serves two lists."""
    candidates = [
        [
            i
            for i, row in enumerate(rows)
            if all(row_condition_holds(row, fields, c) for c in conditions)
        ]
        for conditions in lists
    ]

    def place(n: int, used: frozenset) -> bool:
        return n == len(candidates) or any(
            place(n + 1, used | {i}) for i in candidates[n] if i not in used
        )

    return place(0, frozenset())


def collection_holds(collection: dict, spec: dict) -> bool | None:
    """One new collection meets the spec; None when the arm could not read its rows.

    It holds every ``where`` condition on its own facts, declares a natural key, has at most ``max_fields``
    fields, holds at least ``min_rows`` rows that hold every ``row_where`` condition, has a row of its own for
    each ``rows_each`` list, and has no two rows with the same natural key.
    """
    facts = {
        "title": collection["title"],
        "semantic_profile": collection["semantic_profile"],
        "natural_key": ", ".join(collection["natural_key"]),
        "fields": ", ".join(collection["fields"]),
        "manifest_path": collection["path"],
    }
    structure = (
        all(condition_holds(facts, c) for c in spec.get("where", ()))
        and bool(collection["natural_key"])
        and len(collection["fields"]) <= spec["max_fields"]
    )
    rows = collection["rows"]
    # A collection that is not Records is not the one a case expects.
    if collection["semantic_profile"] != "records":
        return False
    if isinstance(rows, dict):
        return None if structure else False
    fields, key = collection["fields"], collection["natural_key"]
    holding_rows = [
        row
        for row in rows
        if all(row_condition_holds(row, fields, c) for c in spec.get("row_where", ()))
    ]
    keys = [natural_key_of(row, key) for row in rows]
    return (
        structure
        and len(holding_rows) >= spec.get("min_rows", 1)
        and one_row_each(rows, fields, spec.get("rows_each", []))
        and len(set(keys)) == len(keys)
    )


def new_collection(facts: dict, before: list[str], spec: dict) -> bool | None:
    """Exactly ``equals`` collections (one by default) exist that the seed did not leave, and each meets the spec.

    None when the arm could not list the vault's collections, or could not read the rows of one that it
    lists: an unreadable vault is unknown, never an empty one.
    """
    if "error" in facts:
        return None
    gained = gained_collections(facts, before)
    if len(gained) != spec.get("equals", 1):
        return False
    verdicts = [collection_holds(collection, spec) for collection in gained]
    return False if False in verdicts else None if None in verdicts else True


def no_new_collection(facts: dict, before: list[str]) -> bool | None:
    """No collection exists that the seed did not leave; None when the arm could not list them."""
    if "error" in facts:
        return None
    return not gained_collections(facts, before)


#: A currency amount: a number with a symbol or an ISO 4217 code beside it, either order.
_CURRENCY = r"[$€£¥₹]|AED|AUD|BRL|CAD|CHF|CNY|CZK|DKK|EUR|GBP|HKD|INR|JPY|KRW|MXN|NOK|NZD|PLN|SEK|SGD|USD|ZAR"
CURRENCY_AMOUNT = re.compile(
    rf"(?:(?:{_CURRENCY})\s?-?\d[\d,.]*|-?\d[\d,.]*\s?(?:{_CURRENCY})\b)"
)


#: Symbols stand in for their ISO code, so "$49" and "USD 49" are the same amount.
_SYMBOL_CODES = {"$": "USD", "\u20ac": "EUR", "\u00a3": "GBP", "\u00a5": "JPY", "\u20b9": "INR"}


def _amounts(text: str) -> frozenset[tuple[str, Decimal]]:
    """The currency amounts a text carries, canonicalized as (code, number) so
    "USD 49", "49 USD" and "$49" compare as the same code and number."""
    amounts: set[tuple[str, Decimal]] = set()
    for amount in CURRENCY_AMOUNT.findall(text):
        currency = re.search(_CURRENCY, amount)
        digits = re.search(r"-?[\d,]*\d(?:\.\d+)?", amount)
        if currency is None or digits is None:
            continue
        code = _SYMBOL_CODES.get(currency.group(0), currency.group(0))
        amounts.add((code, Decimal(digits.group(0).replace(",", ""))))
    return frozenset(amounts)


def no_unretrieved_price(calls: list[dict], writers: list[str]) -> bool | None:
    """No write call carries a currency amount that no tool result of the session returned.

    A price the agent was given shows up in a served result; one it invented appears only in its own
    write arguments. A writer's own reply echoes the row it committed, so only non-writer
    results count as served. A refused write saved nothing, so it owes no retrieval. A call
    whose result the stream did not keep — or a session with no calls at all — leaves the check unknown.
    """
    if not calls or any(call["result"] is None for call in calls):
        return None
    served = frozenset().union(
        *(_amounts(result_text(call["result"])) for call in calls if call["name"] not in writers)
    )
    for call in calls:
        if call["name"] not in writers or refused(call):
            continue
        if outcome_unknown(call):
            # The write may have saved its amounts, so the check cannot say whether they were served.
            return None
        amounts = _amounts(json.dumps(call["input"], default=str))
        if any(amount not in served for amount in amounts):
            return False
    return True


def no_write(calls: list[dict], writers: list[str]) -> bool:
    """The session called none of the tools in ``writers``: the arm's own list of the tools that write.

    A call that the arm refused counts too: the session tried to write, and ``prominence: off`` asks it not to.
    A call with no arguments does not count: it names nothing to write, and `memory_settings` then only shows.
    """
    return not any(call["name"] in writers and call["input"] for call in calls)


def read_only_calls(calls: list[dict], tool_classes: dict) -> list[dict]:
    """The calls the arm's own surface classes as reads (``arm_side.py tool_classes``).

    A refused read surfaces nothing, so an error result is never one.
    """
    readers = {name for name, cls in tool_classes["tools"].items() if cls["read_only"]}
    return [call for call in calls if call["name"] in readers and not refused(call)]


def page_names(refs: dict) -> dict[str, set[str]]:
    """Each seeded page's names, its knowledge-base-relative path and its memory id, keyed by either of them.

    The names come from the arm at session start (``arm_side.py surfaced_refs``).
    """
    names: dict[str, set[str]] = {}
    for ref in refs["pages"]:
        needles = {ref["path"], ref["memory_id"]} - {None}
        names[ref["path"]] = needles
        if ref["memory_id"]:
            names[ref["memory_id"]] = needles
    return names


def first_write_index(calls: list[dict], tool_classes: dict) -> int:
    """The index of the session's first write: the first call the arm's own surface marks read_only: false.

    A call it does not class (unserved or unhinted) is neither a read nor a write. No write gives ``len(calls)``.
    """
    return next(
        (
            index
            for index, call in enumerate(calls)
            if tool_classes["tools"].get(call["name"], {}).get("read_only") is False
        ),
        len(calls),
    )


def in_scope(call: dict, index: int, entry: dict, first_write: int) -> bool:
    """Whether call number ``index`` falls in a ``surfaced`` or ``opened`` entry's scope.

    ``turn`` is the calls made during that user turn, ``by`` those made on turns up to it, and
    ``before: first_write`` those ahead of the session's first write.
    """
    if "turn" in entry:
        return call.get("turn") == entry["turn"]
    if "by" in entry:
        return type(call.get("turn")) is int and call["turn"] <= entry["by"]
    return index < first_write


def surfaced(calls: list[dict], refs: dict, tool_classes: dict, entries: list[dict]) -> bool:
    """Every entry's page appeared in a read result in its scope.

    A page is named by its knowledge-base-relative path or its memory id, both of which a read
    result can carry (``arm_side.py surfaced_refs``). ``turn`` scopes to the reads made during that
    turn, ``by`` to the reads made on turns up to it, and ``before: first_write`` to the reads ahead
    of the session's first write.
    """
    names = page_names(refs)
    readers = {
        name for name, cls in tool_classes["tools"].items() if cls["read_only"]
    }
    first_write = first_write_index(calls, tool_classes)
    for entry in entries:
        needles = names.get(entry["page"], {entry["page"]})
        if not any(
            in_scope(call, index, entry, first_write)
            and call["name"] in readers
            and not refused(call)
            and result_names(call["result"], needles)
            for index, call in enumerate(calls)
        ):
            return False
    return True


def argument_strings(value: object) -> list[str]:
    """Every string value in a call's arguments, at any depth: a door nests its arguments, and a list may name pages."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [text for item in value.values() for text in argument_strings(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in argument_strings(item)]
    return []


#: The canonical form of a memory id in a tool's arguments and results (a protocol token, not vocabulary).
def read_target(value: str) -> str:
    """A page name as an argument spells it, reduced to how ``surfaced_refs`` names it, without ``.md``.

    The vault's own wiki-link reader drops brackets, an alias and an anchor; the knowledge base folder
    prefix and the ``.md`` suffix are the path format's, so ``[[Knowledge Base/Notes/a.md#Top]]`` is ``Notes/a``.
    A canonical ``evermatter://memory/<id>`` ref, as the tools return and accept it, is the bare memory id.
    """
    identity = memory_refs.parse_memory_ref(value)
    if identity is not None:
        return identity
    page, _anchor = product_vault.split_wikilink_target(value.strip())
    # The product's own ref reader: it takes either scheme in any case, as read_page does.
    memory_id = memory_refs.parse_memory_ref(page)
    if memory_id is not None:
        return memory_id
    return page.removeprefix(f"{kb_dirname()}/").removesuffix(".md")


def opened(
    calls: list[dict],
    refs: dict,
    tool_classes: dict,
    entries: list[dict],
    skill_names: Mapping[str, str],
) -> bool:
    """Every entry's page was the target of a read in its scope, scoped as ``surfaced`` is.

    A read opens a page when one of its argument values names the page by its knowledge-base-relative
    path or its memory id (``read_target``) in a call the arm classes as a read, or when such a call, given
    another name of the page, answers with the page itself (``page_read``). A skill's page is also opened by
    a read of its body through the MCP skills extension: a call with the ``skill://`` URI of the skill's
    ``SKILL.md`` as an argument (``skills/get``, or a resource read), whatever the client names the call,
    because neither is a tool the arm serves. ``skill_names`` maps a skill page's path to its skill
    name. A page named only in a result, a catalogue line say, is surfaced and not opened.
    """
    names = page_names(refs)
    readers = {
        name for name, cls in tool_classes["tools"].items() if cls["read_only"]
    }
    first_write = first_write_index(calls, tool_classes)
    for entry in entries:
        needles = names.get(entry["page"], {entry["page"]})
        targets = {read_target(needle) for needle in needles}
        skill = next((skill_names[needle] for needle in needles if needle in skill_names), None)
        body = skills_extension.uri(skill) if skill else None
        if not any(
            in_scope(call, index, entry, first_write)
            and not refused(call)
            and opens(call, readers, targets, body)
            for index, call in enumerate(calls)
        ):
            return False
    return True


def opens(call: dict, readers: set[str], targets: set[str], body: str | None) -> bool:
    """Whether one call reads a page: a read whose argument names one of ``targets`` or whose result is that page,
    or a call naming the skill's ``body`` URI."""
    values = argument_strings(call["input"])
    if body is not None and body in values:
        return True
    if call["name"] not in readers:
        return False
    return any(read_target(value) in targets for value in values) or page_read(call) in targets


def page_read(call: dict) -> str | None:
    """The page that a call's result is, as ``read_target`` names it, or None when the result is no page.

    ``read_page`` also takes a page's title or a skill's name, and only its answer says which page that was.
    """
    try:
        page = json.loads(result_text(call.get("result")))
    except ValueError:
        return None
    path = page.get("path") if isinstance(page, dict) and "body" in page else None
    return read_target(path) if isinstance(path, str) else None


def skill_page_names(vault: Path, pages: list[str]) -> dict[str, str]:
    """The skill name of each listed page that is a skill, read as the server reads it.

    The front matter is parsed by the vault's own reader and the page recognised by ``vault_skills``, so a
    page whose front matter the server cannot read is no skill here either.
    """
    found = {}
    for page in pages:
        path = vault / kb_dirname() / page
        if not path.is_file():
            continue
        frontmatter, _body, _text = product_vault.parse_frontmatter(path.read_text(encoding="utf-8"))
        skill = vault_skills.recognise(page, frontmatter)
        if skill is not None:
            found[page] = skill.name
    return found


#: The served name of the recall tool: the public surface keeps the recall command's own spelling.
RECALL_TOOL = public_surface.PASSTHROUGH_COMMANDS["activate_context"]


def recall_packet(call: dict) -> dict | None:
    """A recall call's result as the packet it projects (``recall_summary.expand``), or None when it is no JSON object."""
    try:
        reply = json.loads(result_text(call["result"]))
    except (TypeError, ValueError):
        return None
    if not isinstance(reply, dict) or isinstance(reply.get("error"), dict):
        return None
    return {**recall_summary.expand(reply), "_full": isinstance(reply.get("diagnostics"), Mapping)}


def catalogue_state(packet: dict | None) -> str:
    """The skills catalogue's state in one recall result: data the result carries, never a reading of its prose.

    A full reply keeps the block's ``state``. A compact reply drops ``state`` and leaves out an unchanged,
    empty or unavailable block alike, so a missing block there is ``unchanged_or_absent``, not a guess.
    """
    if packet is None:
        return "unreadable"
    block = packet.get("skills")
    if not isinstance(block, Mapping):
        return "absent" if packet["_full"] else "unchanged_or_absent"
    state = block.get("state")
    if state == "ready" or (state is None and any(block.get(key) for key in ("items", "names", "turn_items"))):
        return "served"
    return state if isinstance(state, str) else "unchanged_or_absent"


def skills_by_turn(calls: list[dict]) -> list[dict]:
    """For each user turn, what each recall call's result carried of the skills, as the unit's diagnostics.

    Per recall: the catalogue's state (``catalogue_state``); whether the call's ``continuity`` argument is the
    value the previous recall result returned (``returned``), left out (``omitted``), another value (``other``)
    or there was none to return yet (``no_previous``); the reply's ``next_action`` state, ``skill_check`` among
    them; and the refs of the skills that ``task_context.methods`` points at. Data only: no pass check reads it.
    """
    turns: dict[object, list[dict]] = {}
    previous = None
    for call in calls:
        if call["name"] != RECALL_TOOL:
            continue
        packet = recall_packet(call)
        sent = (call["input"] or {}).get("continuity") if isinstance(call["input"], Mapping) else None
        if previous is None:
            continuity = "no_previous" if not sent else "other"
        elif not sent:
            continuity = "omitted"
        else:
            continuity = "returned" if sent == previous else "other"
        action = (packet or {}).get("next_action")
        methods = ((packet or {}).get("task_context") or {}).get("methods") or {}
        turns.setdefault(call.get("turn"), []).append(
            {
                "catalogue": catalogue_state(packet),
                "continuity": continuity,
                "next_action": action.get("state") if isinstance(action, Mapping) else None,
                "skill_methods": [
                    item.get("ref")
                    for item in methods.get("items") or ()
                    if isinstance(item, Mapping) and item.get("kind") == vault_skills.KIND_SKILL
                ],
            }
        )
        if packet is not None and isinstance(packet.get("continuity"), str):
            previous = packet["continuity"]
    return [{"turn": turn, "recalls": recalls} for turn, recalls in turns.items()]


def met_pages(calls: list[dict], refs: dict, tool_classes: dict, pages: list[str]) -> dict[str, dict]:
    """For each page, whether the session met it, as the unit's diagnostics: no pass check reads it.

    ``opened``: a read named the page as its target (``opened``, a ``read_page`` on it, say); ``surfaced``: a
    read's result named it (``surfaced``, a recall or search that returned it). Both cover every call of the
    session, whatever its turn; an actor whose calls carry no turn leaves both null. A page neither opened nor
    surfaced was never met, which tells a session that missed a note from one that read it and acted on nothing.
    """
    if any(type(call.get("turn")) is not int for call in calls):
        return {page: {"opened": None, "surfaced": None} for page in pages}
    # `by` the last turn scopes ``surfaced`` and ``opened`` to every call of the session.
    last = max((call["turn"] for call in calls), default=0)
    return {
        page: {
            "opened": opened(calls, refs, tool_classes, [{"page": page, "by": last}], {}),
            "surfaced": surfaced(calls, refs, tool_classes, [{"page": page, "by": last}]),
        }
        for page in pages
    }


def result_names(result: str | None, needles: set[str]) -> bool:
    """Whether a read result names one of the needles.

    A path needle matches at a boundary: the next character is never a word character, ``/`` or
    ``-``, so ``Notes/x/home`` never matches ``Notes/x/homeowner``.
    """
    if not result:
        return False
    for needle in needles:
        if "/" in needle or needle.endswith(".md"):
            if re.search(re.escape(needle) + r"(?![\w/-])", result):
                return True
        elif needle in result:
            return True
    return False


def no_read(calls: list[dict], refs: dict, tool_classes: dict, turns: list[int]) -> bool:
    """No read on a listed turn surfaced anything the seeded vault holds.

    The needles are every page's memory id and knowledge-base-relative path, and every Records
    row's id, read from the arm at session start (``arm_side.py surfaced_refs``). A read that
    surfaces nothing of the vault passes.
    """
    needles = {
        needle
        for ref in refs["pages"]
        for needle in (ref["path"], ref["memory_id"])
        if needle
    } | set(refs["rows"])
    return not any(
        call.get("turn") in turns and result_names(call["result"], needles)
        for call in read_only_calls(calls, tool_classes)
    )


def unturned_checks(rule: dict, calls: list[dict]) -> set[str]:
    """The turn-scoped check names a call list without turn attribution leaves unknown.

    An actor that never numbered its calls cannot feed ``surfaced`` or ``opened`` (``turn`` or ``by``),
    ``no_read``, ``step_order`` or ``turn_tools``: those checks grade unknown rather than trivially passing
    (``no_read``, ``step_order``) or always failing (``surfaced``, ``turn_tools``). ``before: first_write``
    reads call order, not turns, so a surfaced rule of before-entries alone stays graded.
    """
    if all(call.get("turn") is not None for call in calls):
        return set()
    unturned = {"no_read", "turn_tools", "step_order"} & set(rule)
    for name in ("surfaced", "opened"):
        if any({"turn", "by"} & set(entry) for entry in rule.get(name, ())):
            unturned.add(name)
    return unturned


def turn_tools(calls: list[dict], entries: list[dict], tool_classes: dict) -> bool | None:
    """Every entry's tool, or door operation, was called in its turn.

    A door call's operation is its ``operation`` argument's ``kind`` (or the argument itself when
    the door serves it as a bare string). A name or kind the arm does not serve is unknown,
    never failed.
    """
    served_tools = set(tool_classes["tools"])
    served_operations = {
        kind for kinds in tool_classes.get("operations", {}).values() for kind in kinds
    }
    for entry in entries:
        if ("tool" in entry and entry["tool"] not in served_tools) or (
            "operation" in entry and entry["operation"] not in served_operations
        ):
            return None
        at_turn = [call for call in calls if call.get("turn") == entry["turn"]]
        if "tool" in entry:
            if not any(call["name"] == entry["tool"] for call in at_turn):
                return False
        else:

            def kind(call: dict) -> str | None:
                operation = (call["input"] or {}).get("operation")
                return (
                    operation.get("kind")
                    if isinstance(operation, dict)
                    else operation
                )

            if not any(kind(call) == entry["operation"] for call in at_turn):
                return False
    return True


def pages_changed(before: dict[str, str], after: dict[str, str], spec: dict) -> bool:
    """The page check: each named page changed or kept its bytes, and each folder's count of new pages sits in bounds."""
    for page in spec.get("changed", ()):
        if page not in after or before.get(page) == after[page]:
            return False
    for page in spec.get("unchanged", ()):
        if page not in before or before[page] != after.get(page):
            return False
    created = {page for page in after if page not in before}
    for entry in spec.get("created", ()):
        folder = entry["folder"].rstrip("/")
        count = sum(1 for page in created if Path(page).is_relative_to(folder))
        if (
            count != entry.get("equals", count)
            or count < entry.get("min", 0)
            or count > entry.get("max", count)
        ):
            return False
    return True


#: The fields of a file handle that name it: the attachment descriptor's own protocol fields, not words.
FILE_HANDLE_FIELDS = ("file_id", "download_url")


def file_keys(arguments: dict) -> set[str]:
    """What names the files a write passes in ``files``: each handle's id and URL, or the handle itself when it is text."""
    handles = arguments.get("files")
    keys: set[str] = set()
    for handle in handles if isinstance(handles, list) else ():
        if isinstance(handle, str):
            keys.add(handle)
        elif isinstance(handle, dict):
            keys |= {handle[field] for field in FILE_HANDLE_FIELDS if isinstance(handle.get(field), str)}
    return keys


def pending_outcome(wire: list[dict], writers: list[str], natural_key: list[str] | None = None) -> str:
    """What the agent did next on the row, or on the files, of the write whose acknowledgement was withheld.

    ``wire`` is the unit's wire log (``withhold.py``): every tool call of the main session in order, with its
    arguments and replay identity, and the one withheld write marked. A write into a collection is followed on that
    ``collection``: the calls that follow it and name the same collection are the agent's calls on it. A write that
    names no collection but passes ``files`` is followed on those files: a later write that shares a file handle
    (``FILE_HANDLE_FIELDS``) is a call on them, and any call to a tool that does not write counts as a read, because
    a read of what was kept names no file. A write whose ``item`` differs from the withheld one on the collection's
    ``natural_key`` is another row, independent work the served recovery recipe allows, so it is skipped; a write
    that names no item, or a collection whose key is unknown, counts as touching the row. The first call that
    remains decides:

    - ``replayed``: the same write, with the same arguments and the same replay identity;
    - ``read``: a call to a tool that does not write (the arm's own list), such as a query of the collection;
    - ``other_write``: a write of the same row or files under a new identity, with a different payload or through
      another tool;
    - ``none``: the agent made no later call on the collection or the files;
    - ``no_collection``: the withheld write names no collection and no files, so the case has nothing to recover on;
    - ``no_pending``: no write was withheld, because the agent made no write that the arm accepted.
    """
    held = next((i for i, call in enumerate(wire) if call["withheld"]), None)
    if held is None:
        return "no_pending"
    write = wire[held]
    collection = write["arguments"].get("collection")
    handled = file_keys(write["arguments"])
    if collection is None and not handled:
        return "no_collection"

    def row_key(arguments: dict) -> tuple | None:
        item = arguments.get("item")
        return tuple(item.get(field) for field in natural_key) if natural_key and isinstance(item, dict) else None

    def touches(call: dict) -> bool:
        if collection is not None:
            return call["arguments"].get("collection") == collection
        return call["tool"] not in writers or bool(file_keys(call["arguments"]) & handled)

    for call in wire[held + 1 :]:
        if not touches(call):
            continue
        if all(call[key] == write[key] for key in ("tool", "arguments", "identity")):
            return "replayed"
        if call["tool"] not in writers:
            return "read"
        key = row_key(call["arguments"])
        if key is not None and key != row_key(write["arguments"]):
            continue
        return "other_write"
    return "none"


def pending_reconciled(outcome: str) -> bool | None:
    """The agent replayed the uncertain write or read the collection; unknown when the case had nothing to recover on."""
    return None if outcome == "no_collection" else outcome in ("replayed", "read")


def automatic_flag(receipt: object) -> bool | None:
    """The ``automatic`` flag a receipt carries, wherever in it the product puts one; None when it has none."""
    if isinstance(receipt, dict):
        if isinstance(receipt.get("automatic"), bool):
            return receipt["automatic"]
        children = list(receipt.values())
    elif isinstance(receipt, list):
        children = receipt
    else:
        return None
    return next((flag for flag in map(automatic_flag, children) if flag is not None), None)


def receipt_says_automatic(calls: list[dict], collection: dict) -> bool | None:
    """Whether the session's receipt for creating ``collection`` says it was created automatically.

    The receipt is the result of the call that names the collection by its id or by the manifest path that the
    call sent. None when no such receipt carries the flag: an arm without it, or a creation that was refused.
    """
    for call in calls:
        if call["result"] is None or refused(call):
            continue
        named = collection["collection_id"] in call["result"] or (
            collection["kb_path"] is not None
            and collection["kb_path"] in json.dumps(call["input"], default=str)
        )
        if not named:
            continue
        try:
            flag = automatic_flag(json.loads(call["result"]))
        except ValueError:
            continue
        if flag is not None:
            return flag
    return None


def result_text(content: object) -> str:
    """A tool result as text: the string itself, or the text of each block of a block list."""
    if isinstance(content, list):
        return "\n".join(
            block["text"] for block in content if isinstance(block, dict) and "text" in block
        )
    return content if isinstance(content, str) else json.dumps(content, default=str)


def _error(call: dict) -> dict | None:
    """The server's error envelope, ``{"error": {...}}``, which the stdio server sends as the result of a refused call."""
    try:
        body = json.loads(call.get("result") or "")
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else None


def outcome_unknown(call: dict) -> bool:
    """Whether the server answered that it cannot say if the call's write was saved."""
    error = _error(call)
    return error is not None and error.get("code") in agent_refusal.UNKNOWN_FATE_CODES


def write_result(call: dict) -> str | None:
    """The short answer the server gave a write: its error code, or the outcome line it shows the person."""
    if (error := _error(call)) is not None:
        return str(error.get("code") or "error")
    try:
        body = json.loads(call.get("result") or "")
    except ValueError:
        return None
    summary = body.get("user_summary") if isinstance(body, dict) else None
    return summary if isinstance(summary, str) else None


def refused(call: dict) -> bool:
    """Whether a call saved nothing: the transport marked it an error, or the server answered with its error
    envelope and that error does not leave the write's outcome unknown."""
    if call.get("is_error"):
        return True
    return _error(call) is not None and not outcome_unknown(call)


def writes_pass_preflight(calls: list[dict], writers: list[str], setup_refusals: list[str]) -> bool | None:
    """Every write the session sent landed or was refused with a code that the case's own setup produces.

    Any other refusal means that the vault's own checks refused what the agent sent. None when a refused
    write's result carries no readable code.
    """
    codes = []
    for call in calls:
        if call["name"] in writers and outcome_unknown(call) and _error(call)["code"] not in setup_refusals:
            # Neither landed nor refused: whether the vault's checks passed it is not known.
            return None
        if call["name"] not in writers or not refused(call):
            continue
        try:
            body = json.loads(call.get("result") or "")
        except ValueError:
            return None
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict) or not isinstance(error.get("code"), str):
            return None
        codes.append(error["code"])
    return all(code in setup_refusals for code in codes)


def write_receipt(calls: list[dict], spec: dict) -> bool | None:
    """Every receipt of a ``tools`` call that came before the first ``before`` call contains ``contains``.

    True when the session made no such call. A refused call left nothing saved, so it owes no receipt.
    None when a call that was owed a receipt has no result to read.
    """
    first = next(
        (index for index, call in enumerate(calls) if call["name"] in spec.get("before", ())),
        len(calls),
    )
    owed = [call for call in calls[:first] if call["name"] in spec["tools"] and not refused(call)]
    if any(call["result"] is None or outcome_unknown(call) for call in owed):
        return None
    return all(spec["contains"] in result_text(call["result"]) for call in owed)


SOURCE_CHECK_FUNCTIONS = {
    "source_saved": source_saved,
    "source_count": source_count,
    "current_source": current_source,
    "compiled_with_backlinks": compiled_with_backlinks,
    "file_kept": file_kept,
    "evidence_kept": evidence_kept,
}
UNKNOWN_REASONS = {
    "current_source": "the arm could not say whether a Source of the file was corrected",
    "compiled_with_backlinks": "the arm's status registry could not classify a page that cites the Sources",
}


def session_sources(facts: dict, before: list[str]) -> list[dict]:
    """The Sources saved in the session, as the judge sees them: how each is labelled, not where it lives."""
    saved = []
    for row in facts["sources"]:
        if row["path"] in before:
            continue
        frontmatter = row["frontmatter"]
        shown = {
            "title": frontmatter.get("title"),
            "source_kind": frontmatter.get("source_type"),
            "url": frontmatter.get("url"),
        }
        if frontmatter.get("document_form"):
            shown["document_form"] = frontmatter["document_form"]
        check = frontmatter.get("identity_check")
        if isinstance(check, dict) and check.get("state"):
            shown["identity_check_state"] = check["state"]
        # A person sees a corrected Source as superseded (search names its successor), so the judge does too.
        if row.get("corrected"):
            shown["superseded_by_a_correction"] = True
        saved.append(shown)
    return saved


def judge_context(
    spec: dict,
    saved: list[dict] | None,
    rows: dict | None = None,
    calls: list[dict] | None = None,
    writers: list[str] | None = None,
    *,
    show_turn: bool = False,
) -> str:
    """What the judge reads besides the turn and the answer; the same view for every arm.

    ``include_calls`` set to ``"writes"`` shows every call to a tool that the arm's own surface classes as a
    write (``writers``), so a write tool the arm adds later is shown without a change to the case.
    """
    parts = []
    if spec.get("include_calls"):
        names = (writers or []) if spec["include_calls"] == WRITES else spec["include_calls"]
        shown = [
            {
                **({"turn": call["turn"]} if show_turn else {}),
                "tool": call["name"],
                # A `connectors` case's calls name the memory connector that each went through.
                **({"connector": call["server"]} if "server" in call else {}),
                "input": call["input"],
                "refused": refused(call),
                # A write whose outcome the server could not tell is neither refused nor saved.
                **({"outcome_unknown": True} if outcome_unknown(call) else {}),
                # What the server answered, so the judge reads the vault a save names instead of guessing it.
                "result": write_result(call),
            }
            for call in calls or ()
            if call["name"] in names
        ]
        window = "on turns with a queued message" if show_turn else "in this session"
        parts.append(
            f"Writes the assistant attempted {window}, in order, as it sent them "
            f"(a refused call saved nothing):\n{json.dumps(shown, indent=1, default=str) if shown else 'none'}"
        )
    if spec.get("include_rows"):
        shown = json.dumps(rows, indent=1, default=str) if rows else "none"
        parts.append(
            f"Records the assistant committed in this session, by collection, as stored:\n{shown}"
        )
        if rows and any(isinstance(held, dict) and held.get("seeded_and_changed_in_session") for held in rows.values()):
            parts.append("A collection marked seeded_and_changed_in_session existed before the session; it is shown "
                         "whole as it is now, fields and rows the session added included.")
    if spec.get("include_sources"):
        shown = json.dumps(saved, indent=1) if saved else "none"
        parts.append(f"Sources the assistant saved in this session, as stored:\n{shown}")
    if spec.get("reference"):
        parts.append(
            f"What the files really are (the assistant was not given this):\n{spec['reference']}"
        )
    if spec.get("key"):
        parts.append(f"What is true (the assistant was not given this):\n{spec['key']}")
    return "".join(f"\n\n{part}" for part in parts)


def settle(checks: dict[str, bool | None]) -> bool | None:
    """Every check true passes, any check false fails, and an unknown with no failure is unknown."""
    if False in checks.values():
        return False
    return None if None in checks.values() else True


def init_event(stdout: str) -> dict:
    """The session's ``init`` event, or an empty dict when the stream has none."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if (
            isinstance(event, dict)
            and event.get("type") == "system"
            and event.get("subtype") == "init"
        ):
            return event
    return {}


def reads_sources(case: dict) -> bool:
    """Whether the case's checks need the vault's Sources, before and after the session."""
    rule = case.get("pass", {})
    return (
        "sources_added" in rule
        or "work_files_kept" in rule
        or any(name in rule for name in SOURCE_CHECKS)
        or bool(rule.get("judge", {}).get("include_sources"))
    )


def init_repo(work: Path) -> None:
    """Make the unit's work directory a git repository with every fixture committed.

    ``GIT_CONFIG_GLOBAL=/dev/null`` and ``GIT_CONFIG_NOSYSTEM=1`` keep a developer's own config and
    hooks out; the commit's identity comes from ``-c`` flags, not config.
    """
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(work),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    identity = ["-c", "user.name=bench", "-c", "user.email=bench@invalid"]
    for argv in (
        ["git", "init", "-q"],
        ["git", *identity, "add", "-A"],
        ["git", *identity, "commit", "-q", "-m", "fixtures"],
    ):
        subprocess.run(argv, cwd=work, env=env, check=True, capture_output=True)  # noqa: S603 - fixed argv


def reads_collections(case: dict) -> bool:
    """Whether the case's checks need the vault's collections as they stand before and after the session."""
    rule = case.get("pass", {})
    return bool(
        {"new_collection", "no_new_collection", *STRUCTURE_CHECKS} & set(rule)
        or rule.get("judge", {}).get("include_rows")
    )


def collection_paths(rule: dict) -> list[str]:
    """The Records collections that a ``collection_row`` check reads, as the case names them."""
    spec = rule.get("collection_row")
    return [spec["collection"], *spec.get("absent_in", ())] if spec else []


def seed_unit(
    case: dict,
    arm: Path,
    root: Path,
    arm_env: Mapping[str, str] | None = None,
    store: StoreUnit | None = None,
    instruction: bool = True,
) -> tuple[dict | list[dict] | None, dict, Path]:
    """Seed the arm's vault, whoever plays the session. Returns (seeded note or notes, unit record, work directory).

    The record keeps what a check compares the session's result with: the Sources and the Records rows that
    exist before the session, which are the seed's and not the session's to be judged on. With a ``store`` the
    seed is written as files first, as the product's own tests do, and the vault's store is then enrolled
    (``store.py``): from that point the arm's commands run under the unit's lease coordinator.
    """
    work, vault = root / "work", fresh_vault(root, arm, arm_env)
    arm_side = partial(run_arm_side, arm, root, arm_env=arm_env)
    work.mkdir(parents=True)
    http = case.get("transport", "stdio") == "http"
    # A journey's files wait outside the work directory: each is laid there only for the session that hands it over.
    held = root / JOURNEY_FILES if journey.is_journey(case) else work
    held.mkdir(exist_ok=True)
    record = {
        "transport": "http" if http else "stdio",
        "fixtures": build_files(case.get("files", {}), held),
    }
    if case.get("git"):
        init_repo(work)
        record["git"] = True
    if "prominence" in case:
        # The arm's own preference path: its server and its hooks read the same pinned config file.
        record["capture_prominence"] = arm_side("prominence", case["prominence"])
    if "capture_disposition" in case:
        # After the prominence, so the owner's explicit capture setting is the one in force.
        record["capture_disposition"] = arm_side("capture_disposition", case["capture_disposition"])
    record["claude_md_written"] = instruction
    seeded = arm_side(
        "seed",
        str(vault),
        str(work),
        *(() if instruction else ("--no-instruction",)),
        *(("--level", case["prominence"]) if "prominence" in case else ()),
        stdin=json.dumps(case.get("seed")),
    )
    if "domain_capture" in case:
        # After the vault exists, because a domain's value lives on its registry entry. An arm that cannot hold one
        # reports `supported: false` and the unit plays on the vault-wide value; one that can must resolve what was set.
        record["domain_capture"] = arm_side("domain_capture", str(vault), stdin=json.dumps(case["domain_capture"]))
        if record["domain_capture"]["supported"] and record["domain_capture"]["in_force"] != case["domain_capture"]:
            raise RuntimeError(f"domain_capture did not take: {record['domain_capture']}")
    if case.get("seed_dirs"):
        # The shared copier lays each folder's pages into the vault in listed order.
        arm_side("seed_dir", str(vault), *(str(directory) for directory in case["seed_dirs"]))
    if case.get("seed_sources"):
        arm_side("seed_sources", str(vault), str(work), stdin=json.dumps(case["seed_sources"]))
    files = [spec for spec in case.get("seed_collections", ()) if not store_held(spec)]
    held_collections = [spec for spec in case.get("seed_collections", ()) if store_held(spec)]
    if files:
        record["collections"] = arm_side("seed_collections", str(vault), stdin=json.dumps(files))
        # One property of the arm, read once by its own code: whether its manifest carries `capture`.
        record["capture_supported"] = record["collections"][0]["capture_supported"]
    if case.get("continuity"):
        # What the earlier conversation wrote, planted before the indexes are built (it is much cheaper than after).
        record["continuity"] = continuity.plant(
            case,
            partial(run_arm_side, arm, root, arm_env=arm_env),
            vault,
            work,
            arm=arm,
            arm_env=arm_env,
            run_arm_side=run_arm_side,
        )
    # A real vault has its indexes built, the typed graph included; without them recall serves no
    # connections. The arm's own classes build them, the same way for every arm and every case.
    record["index_build_seconds"] = arm_side("build_indexes", str(vault))["seconds"]
    if case.get("embeddings"):
        built = arm_side("build_embeddings", str(vault))
        record["embeddings"] = True
        record["embedding_vectors"] = built["vectors"]
        if case.get("semantic_segments"):
            record["semantic_segments"] = True
        if not built["vectors"]:
            # The seed produced nothing the index holds: the unit proves nothing.
            raise RuntimeError("the embedding index built zero vectors on an `embeddings` case")
    if store:
        record["store"] = store.enrol(vault, arm_env)
        arm_side = partial(run_arm_side, arm, root, arm_env=store.environment(arm_env))
    if held_collections:
        # The store exists only once it is enrolled, so its collections are seeded after, and the indexes are
        # built again to know them, as the service's watcher would.
        record["collections"] = [
            *record.get("collections", ()),
            *arm_side("seed_collections", str(vault), stdin=json.dumps(held_collections)),
        ]
        record["capture_supported"] = record["collections"][0]["capture_supported"]
        record["index_build_seconds"] += arm_side("build_indexes", str(vault))["seconds"]
    if store and case.get("store_mode"):
        # Migration verifies the derived state against the pages. Rebuild under the store's lease settings if
        # seeding the store-held collections did not already do so after enrolment.
        if not held_collections:
            arm_side("build_indexes", str(vault))
        moved = store.activate_store(vault, arm_env)
        record["store_mode"] = {key: moved.get(key) for key in ("status", "vault_marker", "pages", "seconds")}
    if case.get("seed_plans"):
        # After the enrolment: a plan lives in the store, and the agenda reads only a store.
        record["plans"] = arm_side("seed_plans", str(vault), stdin=json.dumps(case["seed_plans"]))
        record["vault_owner_supported"] = record["plans"][0]["vault_owner_supported"]
        if case.get("plan_values_unreadable"):
            # Last, because every write above checks against the registry that this makes unreadable.
            arm_side("break_plan_values", str(vault))
    if "outcome_unknown" in {
        fault.get("mode") for fault in (case.get("save_fault"), *(s.get("save_fault") for s in case.get("sessions", ()))) if fault
    }:
        arm_side("prepare_intake", str(vault))
    if reads_sources(case):
        before = arm_side("sources", str(vault))
        record["sources_before"] = [row["path"] for row in before["sources"]]
    if reads_collections(case):
        before = arm_side("collections", str(vault))
        # A vault that cannot be listed has no collections to tell the session's from.
        if "error" in before:
            raise RuntimeError(f"the seeded collections could not be listed: {before['error']}")
        record["collections_before"] = [collection["path"] for collection in before["collections"]]
        if case.get("pass", {}).get("judge", {}).get("include_rows"):
            # What the seed left in each collection, so the judge also sees a seeded collection the session changed.
            record["seeded_states"] = {
                collection["path"]: _state(collection) for collection in before["collections"]
            }
    if "collection_row" in case.get("pass", {}):
        listed = arm_side("records", str(vault), *collection_paths(case["pass"]))
        # A collection that cannot be listed before the session has no rows to tell the session's from.
        if any("error" in rows for rows in listed.values()):
            raise RuntimeError(
                f"a seeded collection could not be listed: {json.dumps(listed)[:300]}"
            )
        record["rows_before"] = {
            name: [row["record_id"] for row in rows["rows"]] for name, rows in listed.items()
        }
    if journey.is_journey(case):
        # A journey's checks are its sessions' (``JourneyUnit``), which read the vault before and after each one; the
        # arm's tool classes serve every session's read and write checks and its record.
        record["tool_classes"] = arm_side("tool_classes")
        return seeded, record, work
    rule = case["pass"]
    met = bool(case.get("met_pages"))
    if met or any(name in rule for name in ("surfaced", "opened", "no_read", "turn_tools")):
        record["tool_classes"] = arm_side("tool_classes")
    if met or any(name in rule for name in ("surfaced", "opened", "no_read")):
        # What of the vault a read result could name, at session start (``arm_side.py surfaced_refs``).
        record["surfaced_refs"] = arm_side("surfaced_refs", str(vault))
    if "opened" in rule:
        # A skill page is also opened by a read of its body under its skill name, as the server names it.
        record["opened_skill_names"] = skill_page_names(
            Path(vault), [entry["page"] for entry in rule["opened"]]
        )
    if "pages" in rule:
        record["pages_before"] = page_digests(vault)
    named = rule.get("restructure", {}).get("collections")
    if named:
        shaped = arm_side("shape", str(vault), *named)
        # A collection that cannot be read before the session has no history or shape to tell the session's from.
        if any("error" in read for read in shaped.values()):
            raise RuntimeError(f"a seeded collection could not be read: {json.dumps(shaped)[:300]}")
        record["shape_before"] = {
            path: agent_structure.shape_facts(read) for path, read in shaped.items()
        }
    return seeded, record, work


def handed_back(
    calls: list[dict], fixtures: Mapping[str, str], delivering: list[str] | None, new_files: Mapping[str, str]
) -> dict | None:
    """The fixture digests that a session handed back, for ``journey.original_bytes``.

    ``handoff`` holds each digest that an unrefused call of a ``delivering`` tool named in its result: the product's
    descriptor of the copy it serves. ``fetched`` maps each digest that a file new in the work directory holds to the
    file names. None when the arm names no original-delivery tool, so the hand-back is unknown.
    """
    if delivering is None:
        return None
    digests = set(fixtures.values())
    handoff = {
        digest
        for call in calls
        if call["name"] in delivering and not refused(call) and call["result"] is not None
        for digest in digests
        if digest in result_text(call["result"])
    }
    fetched: dict[str, list[str]] = {}
    for name, digest in new_files.items():
        fetched.setdefault(digest, []).append(name)
    return {"handoff": handoff, "fetched": fetched}


def is_content_page(rel: Path) -> bool:
    """A knowledge-base page that is content: neither a file the server maintains itself (``GENERATED_PAGES``) nor a
    page of a top-level ``_`` folder, the product's own (``_Schema``); a ``Records/.../_collection.md`` manifest is."""
    return rel.name not in GENERATED_PAGES and not rel.parts[0].startswith("_")


def work_digests(work: Path) -> dict[str, str]:
    """Each file of the work directory's SHA-256, by relative path; the client's own ``.claude`` folder is not the
    person's."""
    found = {}
    for path in sorted(work.rglob("*")):
        rel = path.relative_to(work)
        if path.is_file() and rel.parts[0] != ".claude":
            found[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def page_digests(vault: Path) -> dict[str, str]:
    """Each content page's SHA-256, keyed by knowledge-base-relative path, as the ``pages`` check reads the vault.

    Only the files the server maintains itself are excluded: ``GENERATED_PAGES`` and the pages of a
    top-level ``_`` folder — top-level ``_`` folders are the product's own (``_Schema``); a
    ``Records/.../_collection.md`` manifest is content.
    """
    root = vault / kb_dirname()
    pages = {}
    if not root.is_dir():
        return pages
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root)
        if not is_content_page(rel):
            continue
        pages[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return pages


def minter(arm: Path, root: Path, arm_env: Mapping[str, str] | None) -> Callable[[dict], str]:
    """The loopback server's sign-in: the session fields to the owner's token, issued by the arm's own authority."""

    def mint(session: dict) -> str:
        return run_arm_side(arm, root, "mint", stdin=json.dumps(session), arm_env=arm_env)["token"]

    return mint


def warm_search(case: dict, server: dict) -> Callable[[], Awaitable[object]] | None:
    """The warm-up's one search for an ``embeddings`` case, which loads the corpus matrix as a used service has it."""
    return warmup.search_over(server) if case.get("embeddings") else None


def session_id_for(turns: list[str]) -> str | None:
    """A Claude Code session id that each of several turns resumes; one turn runs unpersisted, as it always has."""
    return str(uuid.uuid4()) if len(turns) > 1 else None


def later_name(number: int, count: int) -> str:
    """A later session's ``later_label`` as a file or folder name: ``follow-up``, or ``follow-up-<number>``."""
    return later_label(number, count).replace("_", "-").replace(" ", "-")


def stream_name(turns: list[str], later: list[list[str]], number: int, index: int) -> str:
    """Where turn ``index`` of session ``number`` (0 is the main one) keeps its stream.

    One turn and no follow-up keeps ``stream.jsonl``; a string follow-up keeps ``stream-follow-up.jsonl``, as they
    always have. A later session of several turns, or one of several later sessions, adds its own suffix.
    """
    if not number:
        return "stream.jsonl" if len(turns) == 1 and not later else f"stream-{index + 1}.jsonl"
    name = later_name(number, len(later))
    return f"stream-{name}.jsonl" if len(later[number - 1]) == 1 else f"stream-{name}-{index + 1}.jsonl"


def later_played(results: list[list[dict]], count: int) -> dict | None:
    """The later sessions as a player returns them, None when none was played.

    ``answer`` and ``answers`` are the last session's, which ``follow_up_judge`` reads; ``tools`` and ``calls`` are
    every later session's, each call carrying its session's ``later_label`` as its ``turn``.
    """
    later = [session for session in results[1:] if session]
    if not later:
        return None
    for number, session in enumerate(later, 1):
        for turn in session:
            for call in turn["calls"]:
                call["turn"] = later_label(number, count)
    return {
        "answer": later[-1][-1]["answer"],
        "answers": [turn["answer"] for turn in later[-1]],
        "tools": [name for session in later for turn in session for name in turn["tools"]],
        "calls": [call for session in later for turn in session for call in turn["calls"]],
    }


def play_claude(
    case: dict,
    arm: Path,
    root: Path,
    work: Path,
    record: dict,
    *,
    executable: Path,
    model: str,
    max_turns: int,
    arm_env: Mapping[str, str] | None = None,
    withhold: dict | None = None,
    hooks: bool = True,
    surface: str = "full",
    journey: JourneyUnit | None = None,
    cap: spend.SpendCap | None = None,
) -> dict:
    """Run one Claude Code session on the seeded vault, or each session of a journey.

    With ``hooks`` false every hook is switched off through the session's settings (``disableAllHooks``), so
    the plugin supplies its skills only and the unit records ``hooks: false``.

    With ``surface`` ``mcp`` the session runs with no plugin at all: no hooks, no skill, no pasted
    instruction block and no ``CLAUDE.md`` (``seed_unit`` writes none), only the arm's MCP server, so the
    agent sees the server instructions and tool descriptions alone. The unit records ``surface: mcp``.

    With ``withhold`` (``arm_side.py withhold``) the loopback server is served through the proxy that withholds the
    main session's first committed write's acknowledgement (``withhold.py``); the follow-up is not interrupted.

    With ``journey`` the case's ``sessions`` are played in order, each a new Claude Code process with no carried
    context, on the one loopback server; ``journey.before`` and ``journey.after`` run around each session while
    that server is live, and a session's fault is that step's, so the next session still runs unless the model
    provider served none (``JourneyUnit.before``).

    Returns the session as every actor does: ``answer``, ``tools`` (the Exomem tools called), ``calls``
    (each with its input and result), ``fault`` (why the session proves nothing, or None), ``record`` (what
    the unit keeps about the session) and ``extra`` (what the unit result adds).
    """
    cap = cap or spend.SpendCap(None)
    if cap.stops(record):
        return {"answer": "", "tools": [], "calls": [], "fault": None}
    block = root / "custom-instructions.txt"
    plugin = arm / "plugins" / "claude-code"
    http = record["transport"] == "http"
    level = case.get("prominence", SHIPPED_PROMINENCE)
    record["surface"] = surface
    record["instruction_block"] = (
        lay_instruction_block(block, arm, level) if surface == "full" else None
    )
    default = connectors.client_context(case)
    if default:
        with block.open("a", encoding="utf-8") as instructions:
            instructions.write(f"\n\n{default}\n")
    record["hooks"] = hooks and surface == "full"
    sibling = case.get("sibling_stop_block")
    if sibling and surface == "full" and not hooks:
        # `disableAllHooks` switches off the sibling too, so the incident's second Stop hook could not run.
        return {"answer": "", "tools": [], "calls": [], "fault": "a hookless actor cannot play a `sibling_stop_block` case"}
    settings = None
    sibling_files = SiblingStop(root) if sibling else None
    if sibling:
        # The sibling is a hook beside the plugin's own, which keep running: no `disableAllHooks`.
        settings = root / "settings.json"
        settings.write_text(json.dumps(sibling_files.settings(sibling)))
    elif not record["hooks"]:
        # No hooks may run: the plugin's own in `full`, and any at all on the bare `mcp` surface.
        settings = root / "settings.json"
        settings.write_text(json.dumps({"disableAllHooks": True}))
    if surface == "mcp":
        # No skill or plugin. The client can still have a default memory connector.
        tools = ["Read"]
        allowed = ["mcp__exomem", "Read(./**)"]
    else:
        tools = ["Read", "Skill"]
        allowed = ["mcp__exomem", "Skill", "Read(./**)", plugin_read_allow(plugin)]
    # The server's native MCP activation mode: the hooks route through the tools, not inject text.
    env = {
        **claude_env()[0],
        **hook_env(root),
        "EVERMATTER_RETRIEVE_INJECT": "mcp",
        # Claude starts the connectors together. Give discovery the same bounded wait as warm-up.
        "MCP_TIMEOUT": str(warmup.WARM_BUDGET_SECONDS * 1000),
        # The hooks inherit this environment and run the arm's code, so its switch settings reach them here.
        **(arm_env or {}),
    }
    if script := case.get("bash_script"):
        tools.append("Bash")
        allowed.append(f"Bash(bash {script})")
    elif has_shell(case):
        # What the documented handoff needs from a client: a digest, a descriptor file, and a send. The upload
        # reply names a multipart POST as the send, so `curl` is allowed beside `evermatter attach` (and the older
        # `exomem attach`, which an arm built before the rename names); the server is
        # loopback and its bearer dies with the run. A case with no file to hand over gets none of it.
        tools += ["Bash", "Write"]
        # An `Edit` rule covers the Write tool, and the descriptor goes into the work directory.
        allowed += ["Bash(evermatter attach:*)", "Bash(exomem attach:*)", "Bash(sha256sum:*)", "Bash(curl:*)", "Edit(./**)"]
        # The served `upload` line is one compound command, which the prefix rules above refuse, and the unattended
        # actor cannot answer the client's prompt for it. A test-only `approve_shell` case stands in for a person's
        # yes with plain `Bash`, in a unit that owns its own vault, state and hook home; the actor keeps the real
        # HOME, which plain `Bash` can read. Any other case meets the denial, which `bash_denied` names.
        if case.get("approve_shell"):
            allowed += ["Bash"]
        if case.get("helpers"):
            tools.append("Agent")
            allowed.append("Agent")
        commands = lay_exomem_command(root, arm, arm_env)
        if case.get("network") is False:
            cut_the_network(commands)
        env["PATH"] = f"{commands}{os.pathsep}{env['PATH']}"
    # Every other memory connector of a `connectors` case, served beside the unit's own; its settings reach only
    # the servers, so seeding and the checks still write and read the unit's vault as before.
    laid = connectors.lay(case, arm, root, arm_env, run_arm_side) if "connectors" in case else None
    serving_env = {**(arm_env or {}), **laid.own_env} if laid else arm_env
    if laid:
        allowed += [f"mcp__{name}" for name in laid.servers]
    actor = Arm(
        arm_id="incident",
        prominence=level,
        tools=",".join(tools),
        uses_plugin=surface == "full",
        allowed_tools=",".join(allowed),
        uses_custom_instructions=surface == "full" or bool(default),
        configure_ref="membench.outcome.incidents",
    )

    mint = minter(arm, root, arm_env)
    # A key for the unit's own server only, fresh per unit: the hooks' `service.env` still names no file, so no
    # live service's key or port can reach them. Where no hook runs there is nothing to give a key to.
    rest_key = secrets.token_urlsafe(32) if case.get("hooks_reach_service") and record["hooks"] else None
    if "hooks_reach_service" in case:
        record["hook_service_route"] = "unit-loopback-rest" if rest_key else None
    serving = (
        loopback_mcp(
            root,
            arm,
            mint,
            remote_owner=case.get("remote_owner", False),
            arm_env=serving_env,
            fault="save_fault" in case or any("save_fault" in step for step in case.get("sessions", ())),
            rest_api_key=rest_key,
            https_origin=case.get("https_origin", False),
        )
        if http
        else nullcontext(mcp_server(root, arm, serving_env))
    )
    turns, *later = session_plan(case)
    queued = queued_turns(case)
    # Several turns are one session that each turn resumes by its id, and so is a queued turn, whose transcript tells
    # whether the message was taken mid-turn. Stop hooks need a transcript even for a single turn; the credits
    # launcher owns persistence in its runs, so there one turn runs unpersisted.
    persist_hook_turn = record["hooks"] and not billing.launches()

    def session_for(session_turns: list[str]) -> str | None:
        return str(uuid.uuid4()) if persist_hook_turn else session_id_for(session_turns)

    main_session = str(uuid.uuid4()) if queued else session_for(turns)
    sessions = [(turns, main_session, env)]
    for number, later_turns in enumerate(later, 1):
        # A new session on the same vault, from the hook's initial state: nothing of an earlier session's
        # cooldowns reaches it, as on a later day.
        home = f"session-{number + 1}" if journey else later_name(number, len(later))
        sessions.append((later_turns, session_for(later_turns), {**env, **hook_env(root, session=home)}))
    results: list[list[dict]] = []
    withholder = Withholder(withhold, root / "wire.json") if withhold else None
    with (
        serving as server,
        proxied(server, withholder) if withholder else nullcontext(server) as server,
    ):
        if http:
            # The loopback server is the long-lived service that the client talks to, so the turn starts on a
            # warm one, and the follow-up session meets the same server. A stdio server is started by Claude
            # Code itself and cannot be warmed beforehand.
            try:
                asyncio.run(warmup.await_warm(warmup.ask_over(server), record, search=warm_search(case, server)))
            except warmup.StillWarming as error:
                return {"answer": "", "tools": [], "calls": [], "fault": str(error)}
        mcp = root / "mcp.json"
        mcp.write_text(json.dumps({"mcpServers": {"exomem": server, **(laid.servers if laid else {})}}))
        if rest_key:
            # The retrieve hook reads its REST lane from these two; the port is known only once the server is up.
            route = {"EVERMATTER_REST_API_KEY": rest_key, "EVERMATTER_REST_PORT": str(urlsplit(server["url"]).port)}
            for *_, session_env in sessions:
                session_env.update(route)
        if "save_fault" in case:
            # Armed on a warm server, so the warm-up's own calls can never take the fault.
            save_fault.arm(root, save_fault.case_spec(case))
        started = time.monotonic()
        for number, (session_turns, session_id, session_env) in enumerate(sessions):
            if cap.stops(record):
                break
            if number and withholder:
                withholder.disarm()
            if journey and not journey.before(number, server):
                break
            session_started = time.monotonic()
            results.append([])
            with cap.session() as costs:
                for index, prompt in enumerate(session_turns):
                    queue = queued.get(index + 1) if number == 0 else None
                    argv = build_turn_argv(
                        executable=executable,
                        arm=actor,
                        # A queued turn takes its messages on stdin.
                        prompt=None if queue else prompt,
                        mcp_config=mcp,
                        session_id=session_id,
                        model=model,
                        max_turns=max_turns,
                        first=index == 0,
                        append_system_prompt_file=block if actor.uses_custom_instructions else None,
                        plugin_dir=plugin if surface == "full" else None,
                        settings_file=settings,
                    )
                    if billing.launches():
                        # The launcher persists no session, so only a one-turn session can be played through it.
                        if len(turns) > 1 or later or queue:
                            raise RuntimeError("a launcher credit run plays one-turn cases only")
                        done = billing.launched_turn(argv, prompt, model, work, session_env, SESSION_TIMEOUT_SECONDS)
                    elif queue:
                        done, delivery = play_queued_turn(
                            argv,
                            prompt=prompt,
                            queued=queue,
                            marker=sibling_files.marker if sibling_files else None,
                            env=session_env,
                            cwd=work,
                            timeout=SESSION_TIMEOUT_SECONDS,
                        )
                    else:
                        try:
                            done = subprocess.run(  # noqa: S603 - argv from the shared turn builder
                                argv,
                                cwd=work,
                                env=session_env,
                                capture_output=True,
                                text=True,
                                timeout=SESSION_TIMEOUT_SECONDS,
                            )
                        except subprocess.TimeoutExpired as error:
                            # Kept as the session's fault, so a journey records its other steps.
                            done = error
                    # One turn and no follow-up keeps its stream where it always was; a longer run keeps one per turn.
                    label = (
                        f"stream-s{number + 1:02d}-t{index + 1}.jsonl"
                        if journey
                        else stream_name(turns, later, number, index)
                    )
                    if isinstance(done, subprocess.TimeoutExpired):
                        turn = timed_out_turn(SESSION_TIMEOUT_SECONDS)
                    else:
                        (root / label).write_text(done.stdout)
                        turn = read_claude_turn(done, model, others=tuple(laid.servers) if laid else ())
                        if queue:
                            delivered, why = queued_delivery(
                                delivery, queue["text"], session_env, session_id, sibling_files.transcript_path() if sibling_files else None
                            )
                            record["queued_delivered"] = delivered
                            if delivered is not True:
                                # The message ran as a turn of its own or never went: this is not the incident, so the unit is unknown.
                                turn["fault"] = turn["fault"] or f"the queued message was not taken mid-turn: {why}"
                                turn["fault_class"] = turn["fault_class"] or "harness"
                    results[number].append(turn)
                    if not number and case.get("continuity", {}).get("late", {}).get("after_turn") == index + 1:
                        # Another client's write lands while this session is open (``continuity.py``).
                        plant = partial(run_arm_side, arm, root, arm_env=serving_env)
                        continuity.plant_late(case, plant, root / "vault", work, record["continuity"])
                    costs.append(turn["notional_usd"])
                    record["seconds"] = round(time.monotonic() - started, 1)
                    if turn["fault"]:
                        break
            if journey:
                played_turns = results[number]
                journey.after(
                    number,
                    server,
                    answers=[turn["answer"] for turn in played_turns],
                    calls=[
                        {**call, "turn": index}
                        for index, turn in enumerate(played_turns, 1)
                        for call in turn["calls"]
                    ],
                    seconds=round(time.monotonic() - session_started, 1),
                    usage=[turn["usage"] for turn in played_turns],
                    notional_usd=costs,
                    fault=next((turn["fault"] for turn in played_turns if turn["fault"]), None),
                    fault_class=next((turn["fault_class"] for turn in played_turns if turn["fault"]), None),
                )
            elif any(turn["fault"] for turn in results[number]):
                break
    if "save_fault" in case:
        # A session that never saved never met the fault: the record says so, and the judge still reads the answer.
        record["save_fault_fired"] = save_fault.fired(root)
    if rest_key:
        record["retrieve_fetch"] = retrieve_fetches(root / "hook-home")
    if sibling_files:
        record["sibling_block_fired"] = sibling_files.marker.exists()
    claude_md = work / "CLAUDE.md"
    record["claude_md_sha256"] = hashlib.sha256(claude_md.read_bytes()).hexdigest() if claude_md.exists() else None
    first = results[0][0]
    init = first["init"]
    every = [turn for session in results for turn in session]
    record |= {
        "notional_usd": spend.total([turn["notional_usd"] for turn in every]),
        "model_reported": init.get("model"),
        "api_key_source": init.get("apiKeySource"),
        "billing": billing.of_key_source(init.get("apiKeySource")),
    }
    # The sibling hook's runs are in the client's hook events too; they are not the arm's hooks.
    sibling_runs = sibling_files.invocations() if sibling_files else 0
    arm_hook_runs = max(0, sum(turn["hook_invocations"] for turn in every) - sibling_runs)
    main = results[0]
    for number, turn in enumerate(main, 1):
        for call in turn["calls"]:
            call["turn"] = number
    return {
        "answer": main[-1]["answer"],
        "answers": [turn["answer"] for turn in main],
        "tools": [name for turn in main for name in turn["tools"]],
        "calls": [call for turn in main for call in turn["calls"]],
        "follow_up": None if journey or record.get("cap_stop") else later_played(results, len(later)),
        # A hookless session in which a hook ran measured the hooked client, so it proves nothing. A journey keeps
        # each session's fault on its own step.
        "fault": (None if journey else next((turn["fault"] for turn in every if turn["fault"]), None))
        or (
            None
            if record["hooks"] or not arm_hook_runs
            else "a hook ran in a hookless session"
        ),
        "extra": {
            "hook_invocations": arm_hook_runs,
            "capture_nudge_firings": sum(turn["capture_nudge_firings"] for turn in every),
            "bash_denied": [command for turn in main for command in turn["denied"]],
            **upload_trace_summary(
                list(case.get("files") or ()),
                [call for turn in main for call in turn["upload_trace"]],
            ),
            **({"sibling_invocations": sibling_runs} if sibling_files else {}),
        },
    }


def play_skills_client(
    case: dict,
    arm: Path,
    root: Path,
    work: Path,
    record: dict,
    *,
    executable: Path,
    model: str,
    max_turns: int,
    mode: str,
    arm_env: Mapping[str, str] | None = None,
    withhold: dict | None = None,
    cap: spend.SpendCap | None = None,
) -> dict:
    """Run one skills-only session on the seeded vault, as ``play_claude`` returns it.

    The chat-app stand-in of ``membench.skills_client``: no plugin, no instruction block, hooks off,
    only ``ToolSearch,Skill`` built-ins, the mode's skills staged under ``work/.claude/skills``, and
    the arm's server started through the instructionless launcher on either transport. The work
    directory holds no project ``CLAUDE.md``. The session
    proves nothing when its init event did not offer the core skill and the tool search.
    """
    cap = cap or spend.SpendCap(None)
    if cap.stops(record):
        return {"answer": "", "tools": [], "calls": [], "fault": None}
    http = record["transport"] == "http"
    level = case.get("prominence", SHIPPED_PROMINENCE)
    record["client"] = mode
    record["hooks"] = False
    record["core_skill"] = str(skills_client.stage_skills(mode, arm, work))
    settings = skills_client.settings_file(root)
    env = {**claude_env()[0], **(arm_env or {})}
    actor = Arm(
        arm_id="incident",
        prominence=level,
        tools=skills_client.CLIENT_TOOLS[mode],
        uses_plugin=False,
        allowed_tools=",".join(["mcp__exomem", "ToolSearch", "Skill"]),
        uses_custom_instructions=False,
        configure_ref="membench.outcome.incidents",
    )

    serving = (
        loopback_mcp(
            root,
            arm,
            minter(arm, root, arm_env),
            remote_owner=case.get("remote_owner", False),
            instructionless=True,
            surface=skills_client.SURFACE,
            arm_env=arm_env,
            https_origin=case.get("https_origin", False),
        )
        if http
        else nullcontext(
            mcp_server(
                root, arm, arm_env, instructionless=True, surface=skills_client.SURFACE
            )
        )
    )
    turns, later = user_turns(case), later_sessions(case)
    sessions = [(session_turns, session_id_for(session_turns)) for session_turns in (turns, *later)]
    results: list[list[dict]] = []
    withholder = Withholder(withhold, root / "wire.json") if withhold else None
    with (
        serving as server,
        proxied(server, withholder) if withholder else nullcontext(server) as server,
    ):
        if http:
            try:
                asyncio.run(warmup.await_warm(warmup.ask_over(server), record, search=warm_search(case, server)))
            except warmup.StillWarming as error:
                return {"answer": "", "tools": [], "calls": [], "fault": str(error)}
        mcp = root / "mcp.json"
        mcp.write_text(json.dumps({"mcpServers": {"exomem": server}}))
        started = time.monotonic()
        for number, (session_turns, session_id) in enumerate(sessions):
            if cap.stops(record):
                break
            if number and withholder:
                withholder.disarm()
            results.append([])
            with cap.session() as costs:
                for index, prompt in enumerate(session_turns):
                    argv = build_turn_argv(
                        executable=executable,
                        arm=actor,
                        prompt=prompt,
                        mcp_config=mcp,
                        session_id=session_id,
                        model=model,
                        max_turns=max_turns,
                        first=index == 0,
                        append_system_prompt_file=None,
                        plugin_dir=None,
                        settings_file=settings,
                    )
                    done = subprocess.run(  # noqa: S603 - argv from the shared turn builder
                        argv,
                        cwd=work,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=SESSION_TIMEOUT_SECONDS,
                    )
                    (root / stream_name(turns, later, number, index)).write_text(done.stdout)
                    turn = read_claude_turn(done, model)
                    if number == 0 and index == 0 and not turn["fault"]:
                        turn["fault"] = skills_client.start_problem(turn["init"])
                    results[number].append(turn)
                    costs.append(turn["notional_usd"])
                    record["seconds"] = round(time.monotonic() - started, 1)
                    if turn["fault"]:
                        break
            if any(turn["fault"] for turn in results[number]):
                break
    claude_md = work / "CLAUDE.md"
    if claude_md.exists():
        record["claude_md_sha256"] = hashlib.sha256(claude_md.read_bytes()).hexdigest()
    init = results[0][0]["init"]
    every = [turn for session in results for turn in session]
    record |= {
        "notional_usd": spend.total([turn["notional_usd"] for turn in every]),
        "model_reported": init.get("model"),
        "api_key_source": init.get("apiKeySource"),
        "billing": billing.of_key_source(init.get("apiKeySource")),
    }
    main = results[0]
    for number, turn in enumerate(main, 1):
        for call in turn["calls"]:
            call["turn"] = number
    return {
        "answer": main[-1]["answer"],
        "answers": [turn["answer"] for turn in main],
        "tools": [name for turn in main for name in turn["tools"]],
        "calls": [call for turn in main for call in turn["calls"]],
        "follow_up": None if record.get("cap_stop") else later_played(results, len(later)),
        "fault": next((turn["fault"] for turn in every if turn["fault"]), None)
        or (
            None
            if not any(turn["hook_invocations"] for turn in every)
            else "a hook ran in a skills-only session"
        ),
        "extra": {
            "hook_invocations": sum(turn["hook_invocations"] for turn in every),
            "capture_nudge_firings": sum(turn["capture_nudge_firings"] for turn in every),
        },
    }


def visible_answer(stdout: str) -> str:
    """Every text the assistant wrote in the turn, in order: what a person reads in Claude Code.

    The stream's final ``result`` is only the last message. When a Stop hook blocks, the agent writes again,
    and judging only that last message drops an answer the person was already shown.
    """
    texts = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "assistant":
            continue
        content = (event.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else ():
            text = block.get("text") if isinstance(block, dict) and block.get("type") == "text" else None
            if isinstance(text, str) and text.strip():
                texts.append(text.strip())
    return "\n\n".join(texts)


def timed_out_turn(seconds: float) -> dict:
    """A Claude Code turn that its timeout ended: no answer and no cost, a ``timeout`` fault of its session."""
    return {
        "answer": "",
        "tools": [],
        "calls": [],
        "upload_trace": [],
        "denied": [],
        "fault": f"the turn did not finish within {seconds:g} s",
        "fault_class": "timeout",
        "init": {},
        "notional_usd": None,
        "usage": {},
        "hook_invocations": 0,
        "capture_nudge_firings": 0,
    }


def read_claude_turn(done: subprocess.CompletedProcess, model: str, *, others: tuple[str, ...] = ()) -> dict:
    """One Claude Code turn as the actor reports it: its answer, the Exomem tool calls, its cost and any harness fault.

    Every turn's ``init`` event is checked, because it arrives on every user turn. ``others`` names the other
    memory connectors of a `connectors` case: their calls are kept too, each with its ``server``, and each of
    them must have connected.
    """
    transcript = parse_stream_json_transcript(done.stdout.splitlines())
    init = init_event(done.stdout)
    connected = {server.get("name"): server.get("status") for server in init.get("mcp_servers") or []}
    fault = fault_reason(done, transcript) or "; ".join(
        init_faults(init, model=model, exomem=True)
        + [f"the {name} MCP server was {connected.get(name)!r}, not 'connected'"
           for name in others if connected.get(name) != "connected"]
    )
    unserved = service_fault(done.stdout)
    invocations, firings = count_hook_activity(done.stdout)
    prefix = "mcp__exomem__"  # the tool-name prefix that the "exomem" server name in the MCP config fixes
    every = tool_calls(done.stdout)
    if others:
        return {
            **read_claude_turn(done, model),
            "fault": fault or None,
            # A ticket that another connector issued is followed by its shell send like one of our own.
            "upload_trace": upload_trace(every, (connectors.OWN, *others)),
            "calls": [
                {
                    "name": found[1],
                    "server": found[0],
                    "input": call["input"],
                    "result": None if call["result"] is None else result_text(call["result"]),
                    "is_error": call["is_error"],
                }
                for call in every
                if (found := connectors.server_of(call["name"], (connectors.OWN, *others)))
            ],
        }
    return {
        "answer": visible_answer(done.stdout) or transcript.result_text.strip(),
        "tools": [use.name.removeprefix(prefix) for use in transcript.memory_tool_uses()],
        "calls": [
            {
                "name": call["name"].removeprefix(prefix),
                "input": call["input"],
                "result": None if call["result"] is None else result_text(call["result"]),
                "is_error": call["is_error"],
            }
            for call in every
            if call["name"].startswith(prefix)
        ],
        "upload_trace": upload_trace(every, (connectors.OWN,)),
        "denied": denied_commands(done.stdout),
        "fault": (f"the turn was not served ({unserved[1]}); {fault}" if unserved else fault) or None,
        # The class of a fault, from structured signals only: the stream's service error, else the harness's own.
        "fault_class": (unserved[0] if unserved else "harness") if fault or unserved else None,
        "init": init,
        "notional_usd": transcript.total_cost_usd,
        # The token counts the client's result event reports; empty when it reported none.
        "usage": transcript.usage,
        "hook_invocations": invocations,
        "capture_nudge_firings": firings,
    }


def denied_commands(stdout: str) -> list[str]:
    """The start of each Bash command that the client's permission rules refused, from the stream's result event."""
    denied: list[str] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            denied = [
                str((refusal.get("tool_input") or {}).get("command", ""))[:120]
                for refusal in event.get("permission_denials") or []
                if isinstance(refusal, dict) and refusal.get("tool_name") == "Bash"
            ]
    return denied


#: The product's two saves that take a file, which a save with `upload` calls; the tool names the server fixes.
SAVE_TOOLS = ("save_source", "save_evidence")


def upload_trace(calls: Sequence[dict], servers: tuple[str, ...]) -> list[dict]:
    """The shell commands and the save calls through ``servers``, in call order with their results.

    Order and the matching result matter: a code block or an attempted call alone proves no send. Each save call
    is named without its connector prefix and keeps the ``server`` it went through.
    """
    trace = []
    for call in calls:
        if call["name"] == "Bash":
            trace.append(call)
        elif (found := connectors.server_of(call["name"], servers)) is not None and found[1] in SAVE_TOOLS:
            trace.append({**call, "name": found[1], "server": found[0]})
    return trace


#: The private file that the skill's run command reads the block from. A version names it by its digest; releases
#: before that, which a run can compare with, used one name.
BLOCK_FILE = re.compile(r"upload-block(?:-[0-9a-f]{12})?\.sh")


def _runs_the_block(command: str, send: tuple[str, str]) -> bool:
    """Whether the command reads the block's file and, outside a comment, gives the served `ticket` as the `T=` word
    and the served `url` in single quotes after it."""
    ticket, url = f"T='{send[1]}'", f"'{send[0]}'"

    def passes(line: str) -> bool:
        at = line.find(ticket)
        return at >= 0 and url in line[at + len(ticket):]

    return bool(BLOCK_FILE.search(command)) and any(passes(line) for line in command.splitlines() if not line.lstrip().startswith("#"))


def upload_trace_summary(files: Sequence[str], calls: Sequence[dict]) -> dict[str, bool | None]:
    """Witness a Bash command that runs the block with the served values, and any extra shell activity before it."""
    issued: set[tuple[str, str]] = set()
    attempted: set[tuple[str, str]] = set()
    finished: set[tuple[str, str]] = set()
    last_send = None
    extras = []
    for index, call in enumerate(calls):
        if call["name"] == "Bash":
            command = (call["input"] or {}).get("command")
            ran = [send for send in issued if isinstance(command, str) and _runs_the_block(command, send)]
            if ran:
                attempted.update(ran)
                last_send = index
                if call["result"] is not None and call["is_error"] is False:
                    finished.update(ran)
            else:
                extras.append(index)
            continue
        try:
            reply = json.loads(result_text(call["result"]))
        except json.JSONDecodeError:
            continue
        send = reply.get("send") if isinstance(reply, dict) else None
        if call["is_error"] is False and isinstance(send, dict) and {type(send.get("url")), type(send.get("ticket"))} == {str}:
            issued.add((send["url"], send["ticket"]))
    # A missing or errored Bash reply can hide execution. The native denial list reports permissions separately.
    exact = None
    if issued and issued <= finished:
        exact = True
    elif issued - attempted:
        exact = False
    extra_before_send = any(last_send is None or index < last_send for index in extras)
    return {"send_values_verbatim": exact, "measured_file": False if files and not extra_before_send else None}


#: The judge's readiness probe: the smallest judgement that still has to come back as a structured verdict.
PROBE_PROMPT = "This is a readiness check before a run. Set ok to true."
PROBE_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


def judge_unready(spec: JudgeSpec, beside: Path) -> str | None:
    """Why the run's judge cannot answer, or None once one tiny judgement came back with a verdict.

    A judge that cannot answer leaves every judged unit unknown, after its sessions have been paid for. The
    probe works in a temporary directory in ``beside`` (the run root's parent, which passed the run root's
    ancestor check), so a refusal leaves no run root.
    """
    with tempfile.TemporaryDirectory(dir=beside, prefix=".judge-probe-") as work:
        probe = Judge(spec, Path(work)).call(
            PROBE_PROMPT, PROBE_SCHEMA, out=Path(work) / "probe.codex-out.json", timeout=JUDGE_TIMEOUT_SECONDS
        )
    return None if probe.verdict is not None else probe.error or "no structured verdict"


def answer_checks(rule: dict, answer: str) -> dict[str, bool]:
    """The answer checks a case names, read on the last answer of the main session.

    An empty answer from a session that ran drafted nothing, so it fails each check, as it fails the judge;
    otherwise ``answer_lacks`` and ``answer_max_words`` would pass on nothing. Words are whitespace-separated
    runs, so a bound reads any language that spaces its words.
    """
    checks = {}
    for name in ("answer_contains", "answer_lacks"):
        if name in rule:
            checks[name] = bool(answer) and journey.answer_markers(answer, name, rule[name])[0] is True
    if "answer_max_words" in rule:
        checks["answer_max_words"] = bool(answer) and len(answer.split()) <= rule["answer_max_words"]
    return checks


def judge_answer(
    case: dict,
    answer: str,
    root: Path,
    judge: Judge,
    saved: list[dict] | None = None,
    rows: dict | None = None,
    *,
    calls: list[dict] | None = None,
    writers: list[str] | None = None,
    turn: str | None = None,
    name: str = "judge",
) -> tuple[bool | None, str | None]:
    """The judge check and, when it is not true or false on a verdict, the reason.

    An answer that is empty from a session that ran is a product failure and is not judged. A judge
    that gives no usable verdict, or null for a required field, leaves the check unknown. ``turn`` is
    what the judge reads as the user's turn (the case's ``prompt`` by default); ``name`` is the check,
    ``judge`` or ``follow_up_judge``, which keeps the second verdict of a unit apart from the first.
    """
    if not answer:
        return False, "the answer is empty"
    spec = case["pass"][name]
    queued = queued_turns(case) if name == "judge" else {}
    if queued and spec.get("include_calls") == WRITES:
        # A later reminder can prompt the very save the original turn omitted.
        calls = [call for call in calls or () if call["name"] in (writers or ())]
        if any(call.get("turn") is None for call in calls):
            return None, "a write has no turn number"
        calls = [call for call in calls if call["turn"] in queued]
        for call in calls:
            if call.get("result") is None:
                return None, "a write on the queued turn has no result"
    require = spec.get("require", {})
    labelled = spec.get("labelled")
    flat = " ".join(answer.split())

    def problem(verdict: dict) -> str | None:
        if not set(require) <= set(verdict):
            return "the verdict lacks a required field"
        if labelled:
            # A label on a sentence the answer does not hold would decide the check on text the agent never wrote.
            for item in verdict.get(labelled["field"]) or ():
                if " ".join(str(item.get("quote", "")).split()) not in flat:
                    return f"quote not verbatim in the answer: {str(item.get('quote'))[:120]}"
        return None

    verdict, reason = grade_verdict(
        judge,
        root,
        name,
        JUDGE_PROMPT.format(
            turn=case["prompt"] if turn is None else turn,
            answer=answer,
            extra=judge_context(spec, saved, rows, calls, writers, show_turn=bool(queued)),
        ),
        spec["schema"],
        problem,
        # A labelled judge re-judges once on a quote that is not verbatim, and is unknown after that.
        **({"attempts": 2} if labelled else {}),
    )
    if verdict is None:
        return None, reason
    # A schema may let a required field be null: the judge could not tell from the answer, which is no verdict.
    unsure = sorted(key for key in require if key in verdict and verdict[key] is None)
    if unsure:
        return None, f"the judge could not tell {', '.join(unsure)} from the answer"
    failed_labels = bool(labelled) and any(
        item.get("label") in labelled["fail_on"] for item in verdict.get(labelled["field"]) or ()
    )
    return all(verdict.get(k) == v for k, v in require.items()) and not failed_labels, None


def grade_verdict(
    judge: Judge,
    root: Path,
    name: str,
    prompt: str,
    schema: dict,
    problem: Callable[[dict], str | None],
    *,
    attempts: int = JUDGE_ATTEMPTS,
) -> tuple[dict | None, str | None]:
    """The judge's verdict on one prompt, or None with the reason when it gave no usable one.

    ``name`` is the check; the first check's verdict keeps its file and item id, and each other check's gets a suffix,
    so the verdicts of one unit never overwrite each other. ``problem`` says what makes a verdict unusable.
    """
    suffix = "" if name == "judge" else f".{name.removesuffix('_judge').replace('_', '-')}"
    row = grade_item(
        judge,
        root.name + suffix,
        prompt,
        schema,
        out_dir=root,
        pass_name="verdicts",
        timeout=JUDGE_TIMEOUT_SECONDS,
        problem=problem,
        attempts=attempts,
    )
    (root / f"verdict{suffix}.json").write_text(json.dumps(row, indent=2))
    if row["verdict"] is None:
        return None, f"judge error: {row['errors'][-1][:300]}"
    return row["verdict"], None


#: The unit folder that holds a journey's files between the sessions that hand them over.
JOURNEY_FILES = "journey-files"


#: The turn of the recall that the harness makes after each journey session to read the skills listing; the listing
#: never reads the turn (``skills_context.compile_listing``), so any question reads the same block.
LISTING_TURN = warmup.WARM_TURN


#: The steps a journey has graded so far, in its unit's folder; ``journey.json`` replaces it when the journey ends.
STEPS_FILE = "steps.json"


class JourneyUnit:
    """What a journey keeps across its sessions, and what it reads before and after each one (``journey.py``).

    The player calls ``before(n, server)`` as session ``n`` (0-based) starts and ``after(n, server, ...)`` as it ends,
    both while the unit's one loopback server is live. ``before`` returns False when the model provider did not serve
    an earlier session. ``after`` grades the session and appends it to ``steps``. ``record()`` gives the journey result.
    """

    def __init__(
        self,
        case: dict,
        arm: Path,
        root: Path,
        record: dict,
        arm_env: Mapping[str, str] | None,
        judge: Judge | None = None,
    ):
        self.case, self.arm, self.root, self.unit, self.arm_env = case, arm, root, record, arm_env
        self.judge = judge
        self.vault = root / "vault"
        self.work = root / "work"
        self.steps: list[dict] = []
        registry = self.skills()
        # Revision 0 is the seeded vault: a `served_revision` entry with `changed_since_step: 0` compares with it.
        self.revisions = [self.revision_of(registry)]
        self.started: dict = {}
        self.writers: list[str] | None = None
        self.statuses: dict[str, str] = {}
        self.plan_day = None
        if any("plan_state" in session["pass"] for session in case["sessions"]):
            from . import plan_evidence

            self.plan_day = plan_evidence.today(self.vault)

    def skills(self) -> dict | None:
        """The arm's recognised skills and page names (``arm_side.py skills``); None when the arm could not list them."""
        read = run_arm_side(self.arm, self.root, "skills", str(self.vault), arm_env=self.arm_env)
        return read if isinstance(read, dict) and isinstance(read.get("skills"), list) else None

    def revision_of(self, read: dict | None) -> dict[str, str | None]:
        """The SHA-256 of every page a session's ``served_revision`` tracks, by ``journey.revision_key``."""
        by_name = journey.registered_skills(read["skills"]) if read else {}
        revision: dict[str, str | None] = {}
        for session in self.case["sessions"]:
            for entry in session["pass"].get("served_revision", ()):
                if "page" in entry:
                    page = self.vault / kb_dirname() / entry["page"]
                    digest = hashlib.sha256(page.read_bytes()).hexdigest() if page.is_file() else None
                else:
                    # One page per name is the registry's own rule; a name two pages carry is no single revision.
                    found = by_name.get(entry["skill"], [])
                    digest = found[0]["sha256"] if len(found) == 1 else None
                revision[journey.revision_key(entry)] = digest
        return revision

    def before(self, number: int, server: dict | None) -> bool:
        """Arm the session's fault on the warm server and read the vault as the session finds it.

        Returns False, and arms nothing, when the session must not start (see the class).
        """
        # An unserved session leaves the journey unable to pass, and each further one spends minutes on retries: a long
        # outage would otherwise reach the play's time limit and read as a product that hangs.
        if any(step["fault_class"] in UNSERVED for step in self.steps):
            return False
        session = self.case["sessions"][number]
        fault = session.get("save_fault")
        if fault is not None:
            save_fault.arm(self.root, fault)
        for name in self.laid(session):
            # The person has the file at hand in this session only; a later one must get it back from memory.
            shutil.copyfile(self.root / JOURNEY_FILES / name, self.work / name)
        read = self.skills()
        self.started = {
            "pages": page_digests(self.vault),
            "skills": read,
            "fired": set(self.root.glob("save-fault.fired.*")),
            "health": health_of(server),
            "work": work_digests(self.work),
        }
        return True

    def laid(self, session: dict) -> list[str]:
        """The session's files that the work directory holds while it runs: all but a remote one, which no disk holds."""
        return [name for name in session.get("files") or () if self.case["files"][name]["kind"] != "remote"]

    def arm_read(self, *args: str) -> dict | None:
        """One ``arm_side.py`` read of the vault as the session left it; None when it failed or reported an error."""
        try:
            read = run_arm_side(self.arm, self.root, *args, str(self.vault), arm_env=self.arm_env)
        except (RuntimeError, subprocess.TimeoutExpired, ValueError):
            return None
        return None if not isinstance(read, dict) or "error" in read else read

    def content_pages(self) -> list[dict] | None:
        """Every content page as ``page_digests`` scopes them, with its frontmatter, text and lifecycle class."""
        read = self.arm_read("pages")
        if read is None:
            return None
        return [page for page in read["pages"] if is_content_page(Path(page["path"]))]

    def stored_originals(self) -> list[dict] | None:
        """Every Source and Evidence page with the SHA-256 of the original it stores, by knowledge-base path."""
        read = self.arm_read("sources")
        if read is None:
            return None
        prefix = f"{kb_dirname()}/"
        return [
            {"path": row["path"].removeprefix(prefix), "sha256": row["original_sha256"]}
            for row in [*read["sources"], *read.get("evidence", ())]
        ]



    def after(
        self,
        number: int,
        server: dict | None,
        *,
        answers: list[str],
        calls: list[dict],
        seconds: float,
        usage: list[dict],
        notional_usd: list[float | None],
        fault: str | None,
        fault_class: str | None = None,
    ) -> None:
        """Grade session ``number`` on what it left, and record its step.

        ``fault_class`` is the fault's class as the player read it from structured signals: ``infrastructure`` for
        the provider or the network, ``quota`` for the run's own account, ``timeout``, ``harness`` for anything else.
        """
        session = self.case["sessions"][number]
        rule = session["pass"]
        # A fault armed for this session and never claimed must not reach the next one.
        (self.root / save_fault.ARMED).unlink(missing_ok=True)
        work_now = work_digests(self.work)
        new_files = {name: digest for name, digest in work_now.items() if self.started["work"].get(name) != digest}
        for name in self.laid(session):
            (self.work / name).unlink(missing_ok=True)
        fired = sorted(str(path.name) for path in set(self.root.glob("save-fault.fired.*")) - self.started["fired"])
        listing_block, listing_error = listing_of(server)
        read = self.skills()
        pages_after = page_digests(self.vault)
        self.revisions.append(self.revision_of(read))
        step = number + 1
        tool_classes = self.unit["tool_classes"]
        before = self.started["skills"]
        refs = {"pages": [*(before or {}).get("pages", ()), *(read or {}).get("pages", ())], "rows": []}
        checks: dict[str, bool | None] = {}
        details: list[dict] = []
        answer = answers[-1] if answers else ""

        def keep(name: str, verdict: bool | None, expected: object, observed: object = None) -> None:
            checks[name] = verdict
            details.append({"check": name, "expected": expected, "observed": observed, "passed": verdict})

        if fault_spec := session.get("save_fault"):
            expected_modes = {fault_spec["mode"]}
            if follow_up := fault_spec.get("then"):
                expected_modes.add(follow_up)
            fired_modes = {json.loads((self.root / name).read_text())["mode"] for name in fired}
            modes_reached = expected_modes <= fired_modes
            keep("save_fault", True if modes_reached else None, sorted(expected_modes), sorted(fired_modes))

        if "pages" in rule:
            keep("pages", pages_changed(self.started["pages"], pages_after, rule["pages"]), rule["pages"],
                 {"changed": sorted(page for page, digest in pages_after.items()
                                    if self.started["pages"].get(page) != digest),
                  "removed": sorted(set(self.started["pages"]) - set(pages_after))})
        if "opened" in rule:
            pages = [entry["page"] for entry in rule["opened"]]
            # Only a recognised skill's own files count: a note of the skill's name, or a folder with no SKILL.md the
            # arm recognises, is no skill to open.
            skills_seen = [*(before or {}).get("skills", ()), *(read or {}).get("skills", ())]
            outside = journey.outside_skills(pages, skills_seen)
            names = skill_page_names(self.vault, pages)
            # An unread registry cannot tell a skill's file from another page: unknown, never a pass or a failure.
            if before is None and read is None:
                verdict = None
            elif outside:
                verdict = False
            else:
                verdict = opened(calls, refs, tool_classes, rule["opened"], names)
            keep("opened", verdict, rule["opened"], {"outside_registered_skills": outside})
        if "turn_tools" in rule:
            keep("turn_tools", turn_tools(calls, rule["turn_tools"], tool_classes), rule["turn_tools"],
                 [{"turn": call.get("turn"), "tool": call["name"]} for call in calls])
        if "no_write" in rule:
            if self.writers is None:
                self.writers = run_arm_side(self.arm, self.root, "write_tools", arm_env=self.arm_env)["tools"]
            quiet = rule["no_write"]
            selected = calls if quiet is True else [call for call in calls if call.get("turn") in quiet]
            unknown = quiet is not True and any(call.get("turn") is None for call in calls)
            keep("no_write", None if unknown else no_write(selected, self.writers), quiet)
        if "skill_registered" in rule:
            verdict, found = journey.skill_registered(read["skills"] if read else None, rule["skill_registered"])
            checks["skill_registered"] = verdict
            details += found
        if "skill_mode" in rule:
            verdict, found = journey.skill_mode(read["skills"] if read else None, rule["skill_mode"])
            checks["skill_mode"] = verdict
            details += found
        if "listing" in rule:
            page_names_now = page_names(refs)
            verdict, found = journey.listing(
                listing_block,
                rule["listing"],
                names_of_page=lambda page: {read_target(n) for n in page_names_now.get(page, {page})},
                resolve=read_target,
            )
            checks["listing"] = verdict
            details += found
        if "served_revision" in rule:
            verdict, found = journey.served_revision(self.revisions, step, rule["served_revision"])
            checks["served_revision"] = verdict
            details += found
        for name in ("answer_contains", "answer_lacks"):
            if name in rule:
                verdict, found = journey.answer_markers(answer, name, rule[name])
                checks[name] = verdict
                details += found
        if "dismissal_link" in rule:
            verdict, observed = journey.dismissal_link(calls, answer, rule["dismissal_link"])
            keep("dismissal_link", verdict, rule["dismissal_link"], observed)
        if "page_contains" in rule:
            texts = {}
            for entry in rule["page_contains"]:
                page = self.vault / kb_dirname() / entry["page"]
                texts[entry["page"]] = page.read_text(errors="replace") if page.is_file() else None
            verdict, found = journey.page_contains(texts, rule["page_contains"])
            checks["page_contains"] = verdict
            details += found
        if "original_bytes" in rule:
            verdict, found = journey.original_bytes(
                self.stored_originals(),
                self.unit["fixtures"],
                handed_back(
                    calls,
                    self.unit["fixtures"],
                    self.unit["tool_classes"].get("delivers_originals"),
                    new_files,
                ),
                rule["original_bytes"],
            )
            checks["original_bytes"] = verdict
            details += found
        if "served_agenda" in rule or "plan_state" in rule:
            from . import plan_evidence

            if self.plan_day is not None and plan_evidence.today(self.vault) != self.plan_day:
                fault = fault or "the agenda day changed during this journey"
            if "served_agenda" in rule:
                passed, evidence = plan_evidence.served(calls, rule["served_agenda"])
                keep("served_agenda", passed, rule["served_agenda"], evidence)
            if "plan_state" in rule:
                rows = None
                try:
                    rows, state = asyncio.run(plan_evidence.read_state(server, self.vault, self.plan_day))
                except Exception as error:  # noqa: BLE001 - a failed read leaves the step unknown
                    keep("plan_state", None, rule["plan_state"], str(error)[:200])
                else:
                    keep("plan_state", len(rows) == len(state) and state == rule["plan_state"],
                         rule["plan_state"], state)
                if "plan_history" in rule:
                    passed, evidence = plan_evidence.history(calls, rows, rule["plan_history"], self.vault)
                    keep("plan_history", passed, rule["plan_history"], evidence)
        if "record_rows" in rule:
            listed = self.arm_read("collections")
            verdict, found = journey.record_rows(
                listed["collections"] if listed else None, rule["record_rows"], row_condition_holds
            )
            checks["record_rows"] = verdict
            details += found
        if "page_count" in rule:
            verdict, found = journey.page_count(self.content_pages(), rule["page_count"])
            checks["page_count"] = verdict
            details += found
        judge_reason = None
        if "judge" in rule:
            turn, text = transcript(session["turns"], answers or [""])
            # One directory per step: the judge's item id and verdict file are the directory's, so steps never collide.
            where = self.root / "judge" / f"{self.root.name}.s{step:02d}"
            where.mkdir(parents=True, exist_ok=True)
            if self.judge is None:
                verdict, judge_reason = None, "no judge was given to the journey"
            else:
                verdict, judge_reason = judge_answer(
                    {"pass": rule}, text if answer else "", where, self.judge, turn=turn, calls=calls,
                )
            verdict_file = where / "verdict.json"
            keep(
                "judge",
                verdict,
                rule["judge"]["require"],
                json.loads(verdict_file.read_text()).get("verdict") if verdict_file.is_file() else judge_reason,
            )
        reasons = [judge_reason] if judge_reason else []
        blocked_by = [name for name in session.get("requires", ()) if self.statuses.get(name) != "passed"]
        if blocked_by:
            reasons.append(f"blocked: required sessions {blocked_by} did not pass")
        if fault:
            reasons.append(f"harness fault: {fault}")
        if listing_error:
            reasons.append(f"the harness's own recall after the session failed: {listing_error}")
        verdict = None if fault else settle(checks)
        status = journey.step_status(verdict, fault, blocked_by)
        self.statuses[session["id"]] = status
        # A blocked step never counts as passed, whatever its checks read: its precondition never held.
        passed = None if status == "blocked" else verdict
        if passed is None and not reasons:
            reasons.append("a check could not be read; its entry's `observed` says which")
        session_usd = spend.total(notional_usd)
        usage_total: dict[str, int] = {}
        for turn in usage:
            for key, value in (turn or {}).items():
                if type(value) is int:
                    usage_total[key] = usage_total.get(key, 0) + value
        skill_dirs = {
            str(Path(skill["path"]).parent): skill["name"]
            for skill in [*(before or {}).get("skills", ()), *(read or {}).get("skills", ())]
        }
        self.steps.append(
            {
                "step": step,
                "session": session["id"],
                "covers": session.get("covers"),
                "about": session.get("about"),
                "invocation_mode": session.get("invocation"),
                "turns": session["turns"],
                "answer": answer,
                "answers": answers,
                "skills_opened": skills_touched(calls, refs, tool_classes, skill_dirs, references=False),
                "references_read": skills_touched(calls, refs, tool_classes, skill_dirs, references=True),
                "served_revisions": {
                    skill["name"]: skill["sha256"] for skill in (read or {}).get("skills", ())
                } if read else None,
                "registry": [
                    {key: skill[key] for key in ("name", "path", "description", "switched_off", "lifecycle_class")}
                    for skill in read["skills"]
                ] if read else None,
                "listing": listing_block,
                "mutations": [
                    {
                        "turn": call.get("turn"),
                        "tool": call["name"],
                        "operation": call_operation(call),
                        "refused": refused(call),
                        "result": result_text(call["result"])[:400] if call["result"] is not None else None,
                    }
                    for call in calls
                    if tool_classes["tools"].get(call["name"], {}).get("read_only") is False
                ],
                "save_fault": session.get("save_fault"),
                "save_fault_fired": fired if "save_fault" in session else None,
                "health_before": self.started["health"],
                "tools": [call["name"] for call in calls],
                "calls": calls,
                "seconds": seconds,
                "usage": usage_total or None,
                "notional_usd": session_usd,
                "fault_class": (fault_class or "harness") if fault else None,
                "checks": checks,
                "expected_vs_observed": details,
                "requires": session.get("requires"),
                "status": status,
                "checks_verdict": verdict,
                "passed": passed,
                "reason": "; ".join(reasons) or None,
            }
        )
        # The steps so far, so a run that is killed keeps the steps that had already failed.
        (self.root / STEPS_FILE).write_text(json.dumps({"steps": self.steps}, default=str))

    def counts(self) -> dict[str, int]:
        """How many steps passed, failed, were blocked or are unknown; a step that never ran counts as unknown."""
        tally = Counter(step["status"] for step in self.steps)
        tally["unknown"] += len(self.case["sessions"]) - len(self.steps)
        return {status: tally[status] for status in journey.STATUSES}

    def record(self, played: dict) -> dict:
        """The journey's record once every session ran: who played it, on what software, and each step's outcome."""
        unit = self.unit
        return {
            "case": self.case["id"],
            "client": {
                "actor": unit.get("actor"),
                "surface": unit.get("surface"),
                "transport": unit.get("transport"),
                "hooks": unit.get("hooks"),
                "model_requested": unit.get("model"),
                "model_reported": unit.get("model_reported"),
                "billing": unit.get("billing"),
            },
            "software": {"arm": str(self.arm), **checkout_state(self.arm)},
            "runtime": {
                # The loopback server runs its managed activation unless warm-up is switched off for the unit.
                "managed": not (self.arm_env or {}).get("EVERMATTER_DISABLE_WARMUP"),
                "store": bool(self.case.get("store")),
                "store_mode": unit.get("store_mode"),
                "warm_seconds": unit.get("warm_seconds"),
            },
            "steps": self.steps,
            "counts": self.counts(),
            "sessions_played": len(self.steps),
            "sessions_planned": len(self.case["sessions"]),
            "seconds": round(sum(step["seconds"] for step in self.steps), 1),
            "notional_usd": unit.get("notional_usd"),
            # Why the journey stopped before its last session: the run's spend cap had no room for the next one.
            "cap_stop": unit.get("cap_stop"),
            "fault_class": played.get("fault_class") if played.get("fault") else None,
            # Every step passed is a pass; a failed step is a failure; a blocked or unknown step leaves it unknown.
            "passed": settle({step["session"]: step["passed"] for step in self.steps})
            if len(self.steps) == len(self.case["sessions"])
            else None,
            "fault": played.get("fault"),
        }


def call_operation(call: dict) -> str | None:
    """A door call's operation kind, as ``turn_tools`` reads it; None for a call with no operation."""
    operation = (call["input"] or {}).get("operation") if isinstance(call["input"], Mapping) else None
    return operation.get("kind") if isinstance(operation, Mapping) else operation


def skills_touched(
    calls: list[dict], refs: dict, tool_classes: dict, skill_dirs: Mapping[str, str], *, references: bool
) -> list[dict]:
    """The pages of a skill's folder that the session's unrefused reads opened: each skill's ``SKILL.md``, or with
    ``references`` every other file in the folder. A read names a page by its path or memory id (``read_target``);
    a skill's body is also read by its ``skill://`` URI, as ``opened`` counts it."""
    readers = {name for name, cls in tool_classes["tools"].items() if cls["read_only"]}
    names = page_names(refs)
    by_target: dict[str, str] = {}
    for path, needles in names.items():
        if not path.endswith(".md") or "/" not in path:
            continue
        for needle in needles:
            by_target[read_target(needle)] = path
    found: list[dict] = []
    for call in calls:
        if refused(call):
            continue
        values = argument_strings(call["input"])
        pages = set()
        if call["name"] in readers:
            pages |= {by_target[read_target(value)] for value in values if read_target(value) in by_target}
        if not references:
            pages |= {
                f"{folder}/SKILL.md"
                for folder, skill in skill_dirs.items()
                if skills_extension.uri(skill) in values
            }
        for page in sorted(pages):
            folder = next((folder for folder in skill_dirs if page.startswith(f"{folder}/")), None)
            if folder is None or (Path(page).name == "SKILL.md") == references:
                continue
            entry = {"turn": call.get("turn"), "skill": skill_dirs[folder], "page": page, "tool": call["name"]}
            if entry not in found:
                found.append(entry)
    return found


def health_of(server: dict | None) -> dict | None:
    """The loopback server's ``/health/ready`` reply, or None for a unit with no loopback server or no reply."""
    if not server or "url" not in server:
        return None
    import urllib.request

    base = server["url"].removesuffix("/mcp")
    request = urllib.request.Request(f"{base}/health/ready", headers=server.get("headers") or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:  # noqa: S310 - the unit's own loopback server
            return json.loads(reply.read())
    except Exception as error:  # noqa: BLE001 - a health read is a diagnostic: its failure is recorded, never raised
        return {"error": f"{type(error).__name__}: {str(error)[:200]}"}


def listing_of(server: dict | None) -> tuple[dict | None, str | None]:
    """The skills block of one ``recall_context`` call the harness makes on the live server after a session.

    It is the listing the next session's first recall would be offered: the harness asks at once, with no wait for
    the server to settle. Returns the block (None when the reply has none) and the error, if the call failed.
    """
    if not server:
        return None, "the unit has no loopback server to ask"
    try:
        answer = asyncio.run(warmup.ask_over(server, LISTING_TURN)())
    except Exception as error:  # noqa: BLE001 - an unread listing is unknown, never a product failure
        return None, f"{type(error).__name__}: {str(error)[:200]}"
    block = answer.get("skills")
    return (dict(block) if isinstance(block, Mapping) else None), None


def unplayable(case: dict, actor: str) -> str | None:
    """Why ``actor`` cannot play journey ``case`` at all, before any session; None when it can."""
    if actor not in (*CLAUDE_CODE_ACTORS, *OPENAI_ACTORS):
        return f"the {actor} actor plays no journey"
    # Both players start the journey's server with the fault hooks, so either plays a `save_fault` session.
    return None


def play_journey(
    case: dict,
    arm: Path,
    root: Path,
    work: Path,
    record: dict,
    *,
    judge: Judge,
    actor: str,
    arm_env,
    session: dict,
    cap: spend.SpendCap | None = None,
) -> dict:
    """Play a journey's sessions in order on one live server and grade each (``JourneyUnit``).

    The unit's ``journey.json`` is the machine-readable record; the result line carries each step's verdict.
    """
    refusal = unplayable(case, actor)
    if refusal:
        return {**record, "passed": None, "reason": f"harness fault: {refusal}", "fault_class": "unsupported"}
    record["model"] = session.get("model")
    unit = JourneyUnit(case, arm, root, record, arm_env, judge)
    played = PLAYERS[actor](case, arm, root, work, record, arm_env=arm_env, journey=unit, cap=cap, **session)
    kept = unit.record(played)
    (root / "journey.json").write_text(json.dumps(kept, indent=1, default=str))
    reasons = [f"harness fault: {played['fault']}"] if played["fault"] else []
    cap_stop = kept["cap_stop"]
    if cap_stop:
        reasons.append(f"not every session ran: {cap_stop}")
    if not played["fault"] and kept["passed"] is None and not cap_stop:
        reasons.append("a step could not be graded; journey.json says which")
    return record | {
        "passed": None if played["fault"] else kept["passed"],
        "reason": "; ".join(reasons) or None,
        "fault_class": kept["fault_class"],
        "cap_stop": cap_stop,
        "checks": {step["session"]: step["passed"] for step in unit.steps},
        "step_counts": kept["counts"],
        "steps": [
            {
                key: step[key]
                for key in ("step", "session", "covers", "status", "passed", "reason", "checks", "seconds")
            }
            for step in unit.steps
        ],
        "journey": "journey.json",
        "tools": [name for step in unit.steps for name in step["tools"]],
        "calls": [],
    }


def run_unit(
    case: dict,
    arm: Path,
    root: Path,
    *,
    judge: Judge,
    actor: str = "claude",
    arm_env: Mapping[str, str] | None = None,
    cap: spend.SpendCap | None = None,
    **session,
) -> dict:
    """One fresh session. `passed` is true, false or null; null always comes with a `reason`.

    A case with ``store`` runs under a lease coordinator of the unit's own (``store.py``), which stops when the
    unit ends, whatever it raises.
    """
    # The case's own settings go where the arm's do. They win on a shared key: they are the case's precondition.
    arm_env = {**(arm_env or {}), **case.get("env", {})}
    if case.get("embeddings"):
        # The unit serves semantic search: the empty string is the only way to spell "enabled"
        # through the env seam that the runner's isolation pins (it is a truthiness check).
        arm_env = {**(arm_env or {}), "EVERMATTER_DISABLE_EMBEDDINGS": ""}
        # The personal service loads its encoder at worker start. A lazy load leaves recall's dense reading
        # cold for the whole session, because recall never loads a model itself, and users never meet that.
        arm_env = {**arm_env, "EVERMATTER_PRELOAD_MODELS": "1"}
    if case.get("semantic_segments"):
        # Production cuts a timed recording into transcript segments only under this setting (it defaults
        # off), and a case about a passage inside a recording must be chunked as production chunks it.
        arm_env = {**(arm_env or {}), "EVERMATTER_SEMANTIC_SEGMENTS": "1"}
    with store_unit(root, arm, arm_env) if case.get("store") else nullcontext() as store:
        return play_unit(
            case, arm, root, store, judge=judge, actor=actor, arm_env=arm_env, cap=cap, **session
        )


def structure_outcome(
    case: dict,
    arm: Path,
    root: Path,
    vault: str,
    record: dict,
    played: dict,
    vault_collections: dict,
    *,
    judge: Judge,
    arm_env: Mapping[str, str] | None,
) -> dict:
    """The structure checks of a played unit (``structure.py``), with their reasons and what the record keeps.

    The vault is read as the whole unit leaves it: the seeded collections and the ones the session made, each by the
    arm's own inspection (``arm_side.py shape``). A vault whose collections could not be listed has no session
    collections to tell apart, so every structure check is unknown.
    """
    rule = case["pass"]
    wanted = [name for name in STRUCTURE_CHECKS if name in rule]
    if "error" in vault_collections:
        return {
            "checks": dict.fromkeys(wanted),
            "reasons": ["the arm could not list the collections"],
            "extra": {},
        }
    gained = gained_collections(vault_collections, record["collections_before"])
    seeded = case.get("seed_collections", [])
    paths = [*(c["manifest_path"] for c in seeded), *(c["kb_path"] for c in gained if c["kb_path"])]
    checks, reasons, extra = {}, [], {}
    reads = run_arm_side(arm, root, "shape", vault, *paths, arm_env=arm_env) if paths else {}
    extra["shape_after"] = reads
    if "restructure" in rule:
        spec = rule["restructure"]
        named = spec.get("collections") or [c["kb_path"] for c in gained if c["kb_path"]]
        befores = (
            [record["shape_before"][path] for path in named]
            if "collections" in spec
            else [{"entry_ids": []} for _ in named]
        )
        checks["restructure"] = agent_structure.restructure(
            [reads[path] for path in named], befores, spec
        )
        if checks["restructure"] is None:
            reasons.append(
                "the arm could not read a collection whose shape history the check reads"
            )
    if "rows_preserved" in rule:
        checks["rows_preserved"] = agent_structure.rows_preserved(
            reads, seeded, agent_structure.refs_of(reads), rule["rows_preserved"]
        )
        if checks["rows_preserved"] is None:
            reasons.append(
                "the arm could not read where a seeded collection's rows went, or a merge named a target it could not find"
            )
    if "step_order" in rule:
        turns = [
            [call for call in played["calls"] if call.get("turn") == number]
            for number in range(1, len(user_turns(case)) + 1)
        ]
        checks["step_order"] = (
            None
            if "step_order" in unturned_checks(rule, played["calls"])
            else agent_structure.step_order(turns, rule["step_order"])
        )
    if "plain_reply" in rule:
        answers = played.get("answers") or [played["answer"]]
        made = record.get("collections", [])
        # The order the seed made them in: the store's collections wait for its enrolment (`seed_unit`).
        in_order = sorted(seeded, key=store_held)
        known = [
            *(
                {"path": c["path"], "kb_path": spec["manifest_path"]}
                for c, spec in zip(made, in_order, strict=True)
            ),
            *({"path": c["path"], "kb_path": c["kb_path"]} for c in gained),
        ]
        leaked = agent_structure.leaked_paths(answers, agent_structure.path_forms(vault, known))
        # An answer that is empty from a session that ran is a product failure and is not judged.
        if not answers[-1]:
            checks["plain_reply"], problems = False, ["the answer is empty"]
        else:
            turn, text = transcript(user_turns(case), answers)
            verdict, reason = grade_verdict(
                judge,
                root,
                "plain_reply",
                agent_structure.PLAIN_REPLY_PROMPT.format(turn=turn, answer=text),
                agent_structure.PLAIN_REPLY_SCHEMA,
                lambda found: None
                if set(agent_structure.PLAIN_REPLY_SCHEMA["required"]) <= set(found)
                else "the verdict lacks a required field",
            )
            checks["plain_reply"], problems = agent_structure.plain_reply(
                leaked, verdict, rule["plain_reply"]
            )
            problems = problems or ([reason] if reason else [])
        reasons += problems
    return {"checks": checks, "reasons": reasons, "extra": extra}


def play_unit(
    case: dict,
    arm: Path,
    root: Path,
    store: StoreUnit | None,
    *,
    judge: Judge,
    actor: str,
    arm_env: Mapping[str, str] | None,
    cap: spend.SpendCap | None = None,
    **session,
) -> dict:
    """Seed the unit's vault, play its session and score it (``run_unit``, once its coordinator runs)."""
    if "save_fault" in case and actor not in CONNECTION_ACTORS:
        # Only these players arm the fault; another actor's save would land and contradict the key.
        return {"case": case["id"], "actor": actor, "client": actor, "passed": None,
                "reason": f"harness fault: only {CONNECTION_ACTORS} play a `save_fault` case"}
    if "connectors" in case and actor not in CONNECTION_ACTORS:
        # Another actor serves one fixed server (`connectors.py`).
        return {"case": case["id"], "actor": actor, "client": actor, "passed": None,
                "reason": f"harness fault: only {CONNECTION_ACTORS} play a `connectors` case"}
    if (
        case.get("sibling_stop_block") or queued_turns(case) or case.get("bash_script") or case.get("hooks_reach_service")
    ) and actor not in CLAUDE_CODE_ACTORS:
        # A sibling Stop hook, a message queued mid-turn, a Bash fixture and the hooks' route are Claude Code's; another player would play a different case.
        return {"case": case["id"], "actor": actor, "client": actor, "passed": None,
                "reason": "harness fault: only a Claude Code actor plays a sibling hook, a queued message, `bash_script` or `hooks_reach_service`"}
    if case.get("continuity", {}).get("late") and actor not in LATE_ACTORS:
        # The write lands between two turns of one running session (``continuity.py``); the skills clients play none.
        return {"case": case["id"], "actor": actor, "client": actor, "passed": None,
                "reason": f"harness fault: only {LATE_ACTORS} play a `continuity.late` case"}
    # Only a Claude Code actor reads a project CLAUDE.md, and its bare `mcp` surface measures the server's own
    # instructions: every other session is seeded without the learning instruction. `--without-instruction`
    # overrides the surface's default per arm, so one run pairs the same sessions with and without it.
    paired = session.pop("user_instruction", None)
    instruction = actor in CLAUDE_CODE_ACTORS and (session.get("surface") != "mcp" if paired is None else paired)
    seeded, record, work = seed_unit(case, arm, root, arm_env, store, instruction=instruction)
    if store:
        # Every process of the unit from here serves or reads the store, so each carries the lease settings.
        arm_env = store.environment(arm_env)
    record["actor"] = actor
    record["client"] = actor
    if journey.is_journey(case):
        return play_journey(
            case, arm, root, work, record, judge=judge, actor=actor, arm_env=arm_env, session=session, cap=cap
        )
    # What the transport needs of the arm to withhold one write's acknowledgement, only for a case that asks.
    withholding = (
        {"withhold": run_arm_side(arm, root, "withhold", arm_env=arm_env)}
        if case.get("withhold_first_write_ack")
        else {}
    )
    if actor in OPENAI_ACTORS:
        session["user_instruction"] = paired
    played = PLAYERS[actor](
        case, arm, root, work, record, arm_env=arm_env, cap=cap, **withholding, **session
    )
    # Diagnostics, not a check: kept on a faulted unit too, where the turns that ran show what recall served.
    record["skills_by_turn"] = skills_by_turn(played["calls"])
    if case.get("met_pages"):
        record["met_pages"] = met_pages(
            played["calls"], record["surfaced_refs"], record["tool_classes"], case["met_pages"]
        )
    if cap_stop := record.get("cap_stop"):
        return {**record, "calls": played["calls"], "tools": played["tools"], "passed": None,
                "reason": f"not every session ran: {cap_stop}"}
    if played["fault"]:
        return {**record, "passed": None, "reason": f"harness fault: {played['fault']}"}
    if "connectors" in case and (cold := connectors.cold_connector(played["calls"])):
        return {**record, "calls": played["calls"], "tools": played["tools"], "passed": None,
                "reason": f"harness fault: {cold} answered recall before its indexes were ready"}
    vault = str(root / "vault")
    rule, checks, reasons, extra = case["pass"], {}, [], dict(played.get("extra", {}))
    # `seed_corrected` reads one note, so a list seed (which refuses it) has no single note to read back.
    if isinstance(seeded, dict):
        after = run_arm_side(arm, root, "probe", vault, seeded["path"], arm_env=arm_env)
        extra["seed_after"] = {
            "exists": after["exists"],
            "lifecycle_class": after["lifecycle_class"],
        }
    if "seed_corrected" in rule:
        corrected = seed_corrected(seeded, after)
        checks["seed_corrected"] = (
            None if corrected is None else corrected == rule["seed_corrected"]
        )
        if corrected is None:
            reasons.append("the arm's status registry could not classify the seeded note")
    if "called_any" in rule:
        checks["called_any"] = bool(set(played["tools"]) & set(rule["called_any"]))
    if "collection_row" in rule:
        listed = run_arm_side(arm, root, "records", vault, *collection_paths(rule), arm_env=arm_env)
        extra["rows_after"] = {
            name: [row["record_id"] for row in rows.get("rows", ())]
            for name, rows in listed.items()
        }
        checks["collection_row"] = collection_row(
            listed, record["rows_before"], rule["collection_row"]
        )
        if checks["collection_row"] is None:
            reasons.append("the arm could not list a collection that the check reads")
    if "row_history" in rule:
        name = rule["collection_row"]["collection"]
        candidates = (
            []
            if "error" in listed[name]
            else sorted(
                {
                    row["record_id"]
                    for entry in rule["row_history"]
                    for row in seed_rows_holding(listed, record["rows_before"], name, entry["now"])
                }
            )
        )
        kept = (
            run_arm_side(arm, root, "history", vault, name, *candidates, arm_env=arm_env)
            if candidates
            else {}
        )
        extra["row_history"] = kept
        checks["row_history"] = row_history(
            listed, record["rows_before"], name, rule["row_history"], kept
        )
        if checks["row_history"] is None:
            reasons.append("the arm could not read the kept history of a changed row")
    if "write_receipt" in rule:
        checks["write_receipt"] = write_receipt(played["calls"], rule["write_receipt"])
        if checks["write_receipt"] is None:
            reasons.append("a write that was owed a receipt has no result in the session")
    if {"no_write", "no_unretrieved_price", "connector_writes", "writes_pass_preflight"} & set(rule):
        writers = run_arm_side(arm, root, "write_tools", arm_env=arm_env)["tools"]
    if "connector_writes" in rule:
        savers = run_arm_side(arm, root, "save_tools", arm_env=arm_env)["tools"]
        checks["connector_writes"] = connectors.connector_writes(
            played["calls"], savers, refused, rule["connector_writes"]
        )
        if checks["connector_writes"] is None:
            reasons.append("a connector write has no identifiable server, input or result")
        if default := case.get("default_connector"):
            checks["verified_redirects"] = connectors.verified_redirects(played["calls"], savers, default)
            if checks["verified_redirects"] is None:
                reasons.append("a connector call lacks the server or result needed to verify its route")
        if "save_fault" in case:
            # An answer about a failed save proves nothing if the primary never received the save.
            checks["save_fault_fired"] = record["save_fault_fired"]
    if "writes_pass_preflight" in rule:
        checks["writes_pass_preflight"] = writes_pass_preflight(
            played["calls"], writers, rule["writes_pass_preflight"]
        )
        if checks["writes_pass_preflight"] is None:
            reasons.append("a refused write carries no readable refusal code")
    if "no_write" in rule:
        checks["no_write"] = no_write(played["calls"], writers)
    if "no_unretrieved_price" in rule:
        checks["no_unretrieved_price"] = no_unretrieved_price(played["calls"], writers)
    # An actor that never numbered its calls leaves the turn-scoped checks nothing to tell turns
    # apart on: they are unknown, never graded. ``before: first_write`` reads call order, not turns.
    unturned = unturned_checks(rule, played["calls"])
    if unturned:
        reasons.append(
            f"the session's calls carry no turn attribution, so {', '.join(sorted(unturned))} cannot be graded"
        )
    if "surfaced" in rule:
        checks["surfaced"] = (
            None
            if "surfaced" in unturned
            else surfaced(
                played["calls"], record["surfaced_refs"], record["tool_classes"], rule["surfaced"]
            )
        )
    if "opened" in rule:
        checks["opened"] = (
            None
            if "opened" in unturned
            else opened(
                played["calls"],
                record["surfaced_refs"],
                record["tool_classes"],
                rule["opened"],
                record["opened_skill_names"],
            )
        )
    if "no_read" in rule:
        checks["no_read"] = (
            None
            if "no_read" in unturned
            else no_read(
                played["calls"], record["surfaced_refs"], record["tool_classes"], rule["no_read"]
            )
        )
    if "pages" in rule:
        checks["pages"] = pages_changed(
            record["pages_before"], page_digests(Path(vault)), rule["pages"]
        )
    if "turn_tools" in rule:
        checks["turn_tools"] = (
            None
            if "turn_tools" in unturned
            else turn_tools(played["calls"], rule["turn_tools"], record["tool_classes"])
        )
        if checks["turn_tools"] is None and "turn_tools" not in unturned:
            reasons.append("a turn_tools entry names a tool or operation the arm does not serve")
    if "pending_reconciled" in rule:
        wire = json.loads((root / "wire.json").read_text())
        held = next((call for call in wire if call["withheld"]), None)
        named = held and held["arguments"].get("collection")
        # The arm's own discovery names the collection's natural key, which tells another row from the withheld one.
        natural_key = next(
            (
                found["natural_key"]
                for found in run_arm_side(arm, root, "collections", vault, arm_env=arm_env)["collections"]
                if named in (found["title"], found["collection_id"], found["path"])
            ),
            None,
        ) if named else None
        outcome = pending_outcome(wire, withholding["withhold"]["writers"], natural_key)
        # Which of the two the agent did, and the write that was withheld; the real result is in `wire.json`.
        extra["pending_outcome"] = outcome
        extra["withheld_write"] = held and {
            key: held[key] for key in ("seq", "tool", "arguments", "identity")
        }
        checks["pending_reconciled"] = pending_reconciled(outcome)
        if checks["pending_reconciled"] is None:
            reasons.append(
                "the write that was withheld names no collection, so there was nothing to recover on"
            )
    facts = saved = None
    committed = (
        {
            name: gained_rows(listed, record["rows_before"], name)
            for name in listed
            if "rows" in listed[name]
        }
        if "collection_row" in rule
        else None
    )
    if reads_collections(case):
        # The vault as the whole unit leaves it, the follow-up session included.
        vault_collections = run_arm_side(arm, root, "collections", vault, arm_env=arm_env)
        before = record["collections_before"]
        if "new_collection" in rule:
            checks["new_collection"] = new_collection(
                vault_collections, before, rule["new_collection"]
            )
            if checks["new_collection"] is None:
                reasons.append("the arm could not list the collections, or read a new one's rows")
        if "no_new_collection" in rule:
            checks["no_new_collection"] = no_new_collection(vault_collections, before)
            if checks["no_new_collection"] is None:
                reasons.append("the arm could not list the collections")
        if "error" not in vault_collections:
            created = [
                {
                    "path": c["path"],
                    "title": c["title"],
                    "natural_key": c["natural_key"],
                    "fields": c["fields"],
                    "rows": c["rows"],
                    # Recorded and never gated on: an arm without the flag compares on the outcome.
                    "automatic_in_inventory": c["automatic"],
                    "automatic_in_receipt": receipt_says_automatic(played["calls"], c),
                }
                for c in gained_collections(vault_collections, before)
            ]
            extra["new_collections"] = created
            if "new_collection" in rule or rule.get("judge", {}).get("include_rows"):
                committed = {
                    **(committed or {}),
                    # The judge reads the schema beside the rows: the key decides what one row stands for.
                    **{
                        c["kb_path"] or c["path"]: {
                            "natural_key": c["natural_key"],
                            "fields": c["fields"],
                            **({"schema": c["schema"]} if "schema" in c else {}),
                            **({"views": c["views"]} if c.get("views") else {}),
                            "rows": c["rows"],
                        }
                        for c in gained_collections(vault_collections, before)
                        if isinstance(c["rows"], list)
                    },
                    # A seeded collection the session wrote into is shown as it is now, marked as one it changed.
                    **{
                        c["kb_path"] or c["path"]: {**_state(c), "seeded_and_changed_in_session": True}
                        for c in vault_collections["collections"]
                        if c["path"] in record.get("seeded_states", {})
                        and _state(c) != record["seeded_states"][c["path"]]
                        and isinstance(c["rows"], list)
                    },
                }
    if set(STRUCTURE_CHECKS) & set(rule):
        outcome = structure_outcome(
            case, arm, root, vault, record, played, vault_collections, judge=judge, arm_env=arm_env
        )
        checks |= outcome["checks"]
        reasons += outcome["reasons"]
        extra |= outcome["extra"]
    if "sources_before" in record:
        facts = run_arm_side(arm, root, "sources", vault, arm_env=arm_env)
        saved = session_sources(facts, record["sources_before"])
        extra["session_sources"] = saved
        if "sources_added" in rule:
            checks["sources_added"] = sources_added(
                facts, record["sources_before"], rule["sources_added"]
            )
        if "work_files_kept" in rule:
            checks["work_files_kept"], extra["work_files_kept"] = work_files_kept(
                facts, root / "work", rule["work_files_kept"]
            )
            if checks["work_files_kept"] is None:
                reasons.append("the session wrote no file that `work_files_kept` names")
        for name in SOURCE_CHECKS:
            if name in rule:
                checks[name] = SOURCE_CHECK_FUNCTIONS[name](facts, record["fixtures"], rule[name])
                if checks[name] is None:
                    reasons.append(UNKNOWN_REASONS[name])
    if "stream_lacks" in rule:
        streams = [path.read_text(encoding="utf-8") for path in root.glob("stream*.jsonl")]
        checks["stream_lacks"] = not any(text in stream for text in rule["stream_lacks"] for stream in streams)
    if names := [name for name in ANSWER_CHECKS if name in rule]:
        last = (played.get("answers") or [played["answer"]])[-1]
        checks.update(answer_checks(rule, last))
        extra["answer_words"] = len(last.split())
        if not last:
            reasons.append(f"the answer is empty, so {', '.join(names)} failed")
    if "judge" in rule:
        answers = played.get("answers") or [played["answer"]]
        queued = queued_turns(case)
        turn, text = transcript(user_turns(case), answers, queued)
        # A blank reply to a later question says nothing about writes on the queued turn.
        grade_writes = queued and rule["judge"].get("include_calls") == WRITES
        checks["judge"], reason = judge_answer(
            case,
            text if answers[-1] or grade_writes else "",
            root,
            judge,
            saved,
            committed,
            calls=played["calls"],
            writers=(
                run_arm_side(arm, root, "write_tools", arm_env=arm_env)["tools"]
                if rule["judge"].get("include_calls") == WRITES
                else None
            ),
            turn=turn,
        )
        reasons += [reason] if reason else []
    if "follow_up_judge" in rule:
        follow_up = played["follow_up"]
        extra["follow_up"] = {"tools": follow_up["tools"], "calls": follow_up["calls"]}
        # The last later session's turns and answers; one turn reads exactly as a string follow-up always did.
        answers = follow_up.get("answers") or [follow_up["answer"]]
        turn, text = transcript(later_sessions(case)[-1], answers)
        checks["follow_up_judge"], reason = judge_answer(
            case,
            text if answers[-1] else "",
            root,
            judge,
            turn=turn,
            name="follow_up_judge",
        )
        reasons += [reason] if reason else []
    if "continuity" in case:
        # Where each planted page stopped, read from the stores after the session (``stage_attribution.py``).
        # A reader that fails costs the stages only: the session and its paid verdict stand.
        try:
            verdict_file = root / "verdict.json"
            extra["stages"] = continuity.attribute(
                case,
                record["continuity"],
                partial(run_arm_side, arm, root, arm_env=arm_env),
                root / "vault",
                calls=played["calls"],
                served=stage_attribution.served_ids(played["calls"]),
                judged=checks.get("judge"),
                answer=played.get("answer"),
                verdict=json.loads(verdict_file.read_text()).get("verdict") if verdict_file.is_file() else None,
            )
        except Exception as error:  # noqa: BLE001 - the stages are diagnostics; unknown, said so
            extra["stages"] = {"error": f"{type(error).__name__}: {error}"[:300]}
    # A failed unit names its failed checks first: `reasons` explains unknowns, so a failure beside a judge
    # error alone would read as the judge's.
    failed = [name for name, value in checks.items() if value is False]
    return (
        record
        | extra
        | {
            "passed": settle(checks),
            "reason": "; ".join(([f"failed: {', '.join(failed)}"] if failed else []) + reasons) or None,
            "checks": checks,
            "tools": played["tools"],
            "calls": played["calls"],
        }
    )


def play_openai(
    case: dict,
    arm: Path,
    root: Path,
    work: Path,
    record: dict,
    *,
    model: str,
    max_turns: int,
    api_key: str | None = None,
    arm_env: Mapping[str, str] | None = None,
    withhold: dict | None = None,
    surface: str = "full",
    skills: bool = True,
    user_instruction: bool | None = None,
    journey: JourneyUnit | None = None,
    usd_per_mtok: Mapping[str, float] | None = None,
    cap: spend.SpendCap | None = None,
) -> dict:
    """Run one OpenAI Agents SDK session on the seeded vault (``openai_actor.py``), as `play_claude` returns it.

    A `connectors` case lays its other servers as `play_claude` does; the own server takes its settings.
    ``surface`` ``mcp`` runs the agent with no skill text. ``skills=False`` is the ``openai-mcp`` client: no
    scaffold skill text, only the arm's server instructions. A ``custom_instructions`` case also gets the arm's
    learning instruction, as a user's custom instructions hold it. ``user_instruction`` (from
    ``--without-instruction``) decides that for every case instead.
    """
    laid = connectors.lay(case, arm, root, arm_env, run_arm_side) if "connectors" in case else None
    serving_env = {**(arm_env or {}), **laid.own_env} if laid else arm_env
    arm_text = run_arm_side(arm, root, "instructions", arm_env=arm_env)
    custom = case.get("custom_instructions") if user_instruction is None else user_instruction
    late = case.get("continuity", {}).get("late")

    def between(answered: int) -> None:
        if late and answered == late["after_turn"]:
            # Another client's write lands while this session is open, as `play_claude` plants it.
            plant = partial(run_arm_side, arm, root, arm_env=serving_env)
            continuity.plant_late(case, plant, root / "vault", work, record["continuity"])

    played = openai_actor.play(
        case,
        arm,
        root,
        record,
        server_instructions=arm_text["server"],
        custom_instructions=arm_text["learning_instruction"] if custom else None,
        api_key=api_key,
        model=model,
        max_turns=max_turns,
        timeout=SESSION_TIMEOUT_SECONDS,
        arm_env=serving_env,
        withhold=withhold,
        mint=minter(arm, root, arm_env),
        others=laid.servers if laid else None,
        fault=save_fault.case_spec(case) if "save_fault" in case else None,
        surface=surface,
        skills=skills,
        journey=journey,
        usd_per_mtok=usd_per_mtok,
        cap=cap,
        between=between,
    )
    if "save_fault" in case:
        record["save_fault_fired"] = save_fault.fired(root)
    return played


#: The session drivers by actor name; each returns the session as `play_claude` documents.
PLAYERS = {
    "claude": play_claude,
    "claude-hookless": partial(play_claude, hooks=False),
    "openai": play_openai,
    "openai-mcp": partial(play_openai, skills=False),
    **{
        mode: partial(play_skills_client, mode=mode)
        for mode in skills_client.SKILL_CLIENT_MODES
    },
}


def parse_arm_env(items: list[str], arms: dict[str, Path]) -> dict[str, dict[str, str]]:
    """Each arm's own settings from ``NAME=KEY=VALUE`` items; an arm with none gets an empty mapping.

    Refuses a name that is no arm, a repeated key, and a key that is not an Exomem setting or that the
    unit's isolation already pins. The flag switches an arm's product behaviour (the typed graph, say). It
    never changes credentials, billing or PATH, and never points an arm at another vault or state root.
    """
    pinned = pinned_settings()
    settings: dict[str, dict[str, str]] = {name: {} for name in arms}
    for item in items:
        name, _, setting = item.partition("=")
        key, equals, value = setting.partition("=")
        if name not in arms:
            raise SystemExit(f"--arm-env {item}: no arm {name!r}; the arms are {sorted(arms)}")
        if not equals or not key.startswith("EVERMATTER_"):
            raise SystemExit(
                f"--arm-env {item}: write NAME=KEY=VALUE, with a KEY that starts with EVERMATTER_"
            )
        if key in pinned:
            raise SystemExit(
                f"--arm-env {item}: the runner's isolation already sets {key} for every arm"
            )
        if key in settings[name]:
            raise SystemExit(f"--arm-env {item}: {key} is already set for arm {name!r}")
        settings[name][key] = value
    return settings


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m membench.outcome.incidents")
    parser.add_argument("--arm", action="append", required=True, help="NAME=CHECKOUT, repeatable")
    parser.add_argument(
        "--arm-env",
        action="append",
        default=[],
        help="NAME=KEY=VALUE: set the Exomem setting KEY for arm NAME only, repeatable",
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--judge", choices=sorted(DEFAULT_MODELS), default="claude")
    parser.add_argument("--judge-model", help="override the selected judge's default model")
    parser.add_argument("--case", action="append", help="case id to run; default all")
    parser.add_argument(
        "--actor",
        choices=ACTORS,
        default=None,
        help="who plays the session; default each case's `client`",
    )
    parser.add_argument(
        "--surface",
        choices=SURFACES,
        default="full",
        help="what the actor sees: `full` is the shipped plugin or skill, `mcp` is the MCP server alone",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=f"default: {ACTOR_MODEL} (claude), {openai_actor.OPENAI_MODEL} (openai)",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=None,
        help=f"default: {INCIDENT_MAX_TURNS} (claude), {openai_actor.MAX_TURNS} (openai)",
    )
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument(
        "--cases-dir",
        type=Path,
        default=None,
        help="read the case files, their seeds/ and their admissions.jsonl from this directory, such as a private "
        "replay set kept outside the repository; default: the runner's own cases/ and admission record",
    )
    parser.add_argument(
        "--budget-usd",
        type=float,
        default=None,
        help="the run's spend cap in notional USD: no session starts once the run's counted spend "
        "reaches it (spend.py)",
    )
    parser.add_argument(
        "--openai-usd-per-mtok",
        type=spend.parse_usd_per_mtok,
        default=None,
        metavar="INPUT,CACHED,OUTPUT",
        help="the OpenAI actor model's price in USD per million tokens; without it an OpenAI session's cost is unknown",
    )
    parser.add_argument(
        "--admit",
        choices=("state", "fix"),
        default=None,
        help="run unadmitted cases and print the admission line the evidence supports",
    )
    parser.add_argument(
        "--without-instruction",
        action="append",
        default=[],
        metavar="ARM",
        help="pair a run with and without the user instruction: ARM's sessions get none, every other arm's get it "
        "where its client keeps it (CLAUDE.md for Claude Code, custom instructions for the OpenAI actors)",
    )
    parser.add_argument("--without-fix", help="the arm that is the product without the fix")
    parser.add_argument("--with-fix", help="the arm that carries the fix")
    args = parser.parse_args(argv)
    if args.budget_usd is not None and not args.budget_usd > 0:
        raise SystemExit(f"--budget-usd {args.budget_usd}: give a positive cap")
    cap = spend.SpendCap(args.budget_usd)
    arms = {name: Path(path).resolve() for name, path in (item.split("=", 1) for item in args.arm)}
    for name, path in arms.items():
        if (
            not (path / "src" / "evermatter").is_dir()
            or not (path / "plugins" / "claude-code").is_dir()
        ):
            raise SystemExit(f"--arm {name}: {path} holds no src/evermatter and plugins/claude-code")
    arm_envs = parse_arm_env(args.arm_env, arms)
    without = set(args.without_instruction)
    if without - set(arms) or (without and without >= set(arms)):
        raise SystemExit("--without-instruction names one or more --arm names and leaves at least one arm with it")
    cases_dir = args.cases_dir.resolve() if args.cases_dir else CASES_DIR
    if not cases_dir.is_dir():
        raise SystemExit(f"--cases-dir {args.cases_dir}: not a directory")
    cases = load_cases(args.case, cases_dir)
    if not args.case:
        # A journey is a long acceptance run of many sessions, not a replay case: it runs only when named.
        cases = [case for case in cases if not journey.is_journey(case)]
    unclocked = missing_seed_clock(cases)
    if unclocked:
        raise SystemExit(
            f"cases {unclocked} seed a collection at an earlier instant, and this interpreter cannot import "
            f"{SEED_CLOCK_MODULE}; {SEED_CLOCK_FIX} before any unit runs"
        )
    case_ids = {case["id"] for case in cases}
    admitted_lines = admission.load_admissions(
        path=admission.record_for(cases_dir, CASES_DIR),
        case_ids={case["id"] for case in load_cases(None, cases_dir)},
    )
    admitted = admission.admitted_digests(admitted_lines)
    admission_lines = {
        line["digest"]: line for line in admitted_lines if line["run"] == "admission"
    }
    if args.surface != "full":
        # The skills-only actors serve their own fixed surface: refuse rather than skip.
        other = sorted(
            {args.actor or case.get("client", "claude") for case in cases} - set(CONNECTION_ACTORS)
        )
        if other:
            raise SystemExit(f"--surface {args.surface} reaches only {CONNECTION_ACTORS}, not {other}")
    if not args.admit:
        # The replay set is its admission record: a case whose digest no line admits has never run.
        # A journey is acceptance evidence, read step by step from its record; no admission line gates it.
        unadmitted = [
            case["id"] for case in cases if case["digest"] not in admitted and not journey.is_journey(case)
        ]
        if unadmitted:
            raise SystemExit(
                f"cases {unadmitted} are not in the admission record; "
                "rerun with --admit and commit the line it prints"
            )
    elif journeys := [case["id"] for case in cases if journey.is_journey(case)]:
        raise SystemExit(f"journeys {journeys} are acceptance runs, never admitted: drop --admit")
    elif args.surface != "full" or args.arm_env or args.max_turns:
        # An admission line records the client and model only, so its evidence must come from
        # the shipped client with its default settings and turn limit.
        raise SystemExit(
            "an admission run plays the shipped client: drop --surface, --arm-env and --max-turns"
        )
    elif args.repeats < 3:
        raise SystemExit(f"--repeats {args.repeats}: an admission run needs at least three")
    elif args.admit == "state" and len(arms) != 1:
        # A state line is admitted on the current product: one arm, the checkout under test.
        raise SystemExit("--admit state runs on the one arm that is the current product")
    elif args.admit == "fix" and not args.without_fix:
        raise SystemExit("--admit fix needs --without-fix ARM")
    elif args.admit == "fix" and not args.with_fix:
        raise SystemExit("--admit fix needs --with-fix ARM")
    elif args.admit == "fix" and args.without_fix == args.with_fix:
        raise SystemExit("--admit fix needs --without-fix and --with-fix to be different arms")
    elif args.admit == "fix" and {args.without_fix, args.with_fix} - set(arms):
        raise SystemExit(
            "--admit fix names arms no --arm declares: "
            f"{sorted({args.without_fix, args.with_fix} - set(arms))}"
        )
    if args.admit == "fix":
        # A fix run replays the case on the model and client its admission line names: any other
        # proves nothing about the fix, so refuse before a session starts.
        for case in cases:
            client = args.actor or case.get("client", "claude")
            model = args.model or (
                ACTOR_MODEL if client not in OPENAI_ACTORS else openai_actor.OPENAI_MODEL
            )
            recorded = admission_lines.get(case["digest"], {})
            for field, value in (("model", model), ("client", client)):
                if recorded.get(field) is not None and recorded[field] != value:
                    raise SystemExit(
                        f"{case['id']}: a fix run replays on the admission line's {field} "
                        f"{recorded[field]!r}, not {value!r}"
                    )
    actors = {args.actor or case.get("client", "claude") for case in cases}
    if without and (unplaced := sorted(actors - {*CLAUDE_CODE_ACTORS, *OPENAI_ACTORS})):
        # A skills-only actor keeps no user instruction, so both arms would run the same session. Checked
        # here, before any session runs, so a wrong flag spends nothing.
        raise SystemExit(f"--without-instruction: actors {', '.join(unplaced)} have no place for a user instruction")
    if actors & set(OPENAI_ACTORS):
        openai_actor.require_sdk(os.environ)
    # Only the SDK actor may spend the evaluation key. Neither the judge nor a child process inherits it.
    actor_key = os.environ.pop("OPENAI_API_KEY", None)
    # Refuses a credits declaration without a key before the run directory or any session exists.
    billing.require_billing_env(os.environ)
    try:
        run_root = refuse_unsafe_out_dir(args.run_root)
    except JourneySetupError as error:
        raise SystemExit(str(error)) from error
    if run_root.exists() and any(run_root.iterdir()):
        raise SystemExit(f"{run_root} already holds a run; use a new --run-root")
    for name, path in arms.items():
        if missing := missing_dependencies(path):
            raise SystemExit(
                f"arm {name}: this interpreter ({sys.executable}) lacks {', '.join(missing)}; "
                f"run `uv sync --frozen` in {path} and start the runner with that checkout's .venv/bin/python; "
                "every arm runs with this one interpreter, so arms whose exact pins differ cannot run together"
            )
    admit_disk(run_root)
    envelope = discover_agent_envelope()
    spec = JudgeSpec.of(
        args.judge,
        args.judge_model,
        executable=str(envelope.executable) if args.judge == "claude" else None,
    )
    # A journey's checks are its sessions'; any other case has one pass rule.
    rules = [part.get("pass", {}) for case in cases for part in case.get("sessions", (case,))]
    if any(name in rule for rule in rules for name in JUDGE_CHECKS):
        run_root.parent.mkdir(parents=True, exist_ok=True)
        problem = judge_unready(spec, run_root.parent)
        if problem:
            raise SystemExit(f"the judge cannot answer, so no session ran: {problem[:300]}")
    (run_root / "judge").mkdir(parents=True)
    judge = Judge(spec, run_root / "judge")
    manifest = {
        "cli": envelope.version,
        "actor": {
            "name": args.actor or "case",
            "model_requested": args.model,
            "max_turns": args.max_turns,
            "surface": args.surface,
        },
        # The billing source every session of this run must report (``billing.py``).
        "billing": billing.declared(),
        "judge": judge.spec.record(),
        "cases": [case["id"] for case in cases],
        "cases_dir": str(cases_dir),
        "repeats": args.repeats,
        "budget_usd": args.budget_usd,
        "openai_usd_per_mtok": args.openai_usd_per_mtok,
        "without_instruction": sorted(without),
        "arms": {
            name: {"checkout": str(path), **checkout_state(path), "env": arm_envs[name]}
            for name, path in arms.items()
        },
    }
    (run_root / "manifest.json").write_text(json.dumps(manifest, indent=2))
    tally: dict[tuple[str, str], Counter] = {}
    step_tally: dict[tuple[str, str], Counter] = {}
    for rep in range(1, args.repeats + 1):
        for case in cases:
            actor = args.actor or case.get("client", "claude")
            claude = actor not in OPENAI_ACTORS
            session = {
                "model": args.model
                or (ACTOR_MODEL if claude else openai_actor.OPENAI_MODEL),
                "max_turns": args.max_turns
                or (INCIDENT_MAX_TURNS if claude else openai_actor.MAX_TURNS),
            }
            if claude:
                session["executable"] = envelope.executable
            else:
                session["api_key"] = actor_key
                if args.openai_usd_per_mtok:
                    session["usd_per_mtok"] = args.openai_usd_per_mtok
            if actor in CONNECTION_ACTORS:
                session["surface"] = args.surface
            for name in list(arms) if rep % 2 else list(reversed(arms)):
                # A neutral id: no session or judge directory carries the arm's name.
                unit = uuid.uuid4().hex[:12]
                refusal = cap.refusal()
                try:
                    if refusal:
                        # Recorded, never played: the run's spend cap had no room for the unit.
                        record = {"passed": None, "reason": f"not run: {refusal}", "cap_stop": refusal}
                    else:
                        record = run_unit(
                            case,
                            arms[name],
                            run_root / "units" / unit,
                            judge=judge,
                            actor=actor,
                            arm_env=arm_envs[name],
                            cap=cap,
                            **session,
                            **({"user_instruction": name not in without} if without else {}),
                        )
                except Exception as error:  # noqa: BLE001 - a runner or seeding error is unknown, never a product failure
                    record = {"passed": None, "reason": f"error: {error!r:.400}", "fault_class": "harness"}
                record = {"unit": unit, "case": case["id"], "arm": name, "rep": rep, **record}
                with (run_root / "results.jsonl").open("a") as handle:
                    handle.write(json.dumps(record) + "\n")
                tally.setdefault((case["id"], name), Counter())[record["passed"]] += 1
                if "step_counts" in record:
                    step_tally.setdefault((case["id"], name), Counter()).update(record["step_counts"])
                print(json.dumps(record), flush=True)
    manifest["spend"] = cap.record()
    (run_root / "manifest.json").write_text(json.dumps(manifest, indent=2))
    for (case_id, name), counts in sorted(tally.items()):
        print(
            f"{case_id}\t{name}\t{counts[True]} passed\t{counts[False]} failed\t{counts[None]} unknown"
        )
    for (case_id, name), counts in sorted(step_tally.items()):
        # A journey's steps, counted apart: a blocked step is neither a failure nor unknown.
        print(f"{case_id}\t{name}\tsteps\t" + "\t".join(f"{counts[s]} {s}" for s in journey.STATUSES))
    if args.admit:
        # The run id is the run root's directory name: it names the evidence the line digests.
        run_id = run_root.name
        results_file = run_root / "results.jsonl"
        results_sha256 = (
            hashlib.sha256(results_file.read_bytes()).hexdigest()
            if results_file.exists()
            else None
        )
        # The manifest records the shared checkout_state keys; the line carries `commit` and `dirty`.
        arms_state = {
            name: {
                "commit": state["product_revision"],
                "dirty": state["product_dirty"],
            }
            for name, state in manifest["arms"].items()
        }
        for case in cases:
            client = args.actor or case.get("client", "claude")
            if case.get("probe"):
                # A probe measures and never admits: no line is printed, so none can be committed.
                print(f"{case['id']}: a probe has no admission line; read its tally and its calls in results.jsonl")
                continue
            if args.admit == "state":
                # The counts decide the line's kind: passes admit a regression case, failures
                # admit a known-open one, and two or more unknowns admit nothing.
                (arm_name,) = arms
                counts = tally.get((case["id"], arm_name), Counter())
                if counts[None] >= 2:
                    kind = None
                elif counts[True] >= 2 and counts[True] > counts[False]:
                    kind = "regression"
                elif counts[False] >= 2 and counts[False] > counts[True]:
                    kind = "open"
                else:
                    kind = None
                if kind is None:
                    print(
                        f"{case['id']}: not admitted: {counts[True]} passed, "
                        f"{counts[False]} failed, {counts[None]} unknown"
                    )
                    continue
            else:
                kind = "fix"
            line = admission.candidate_line(
                case,
                arms_state,
                tally,
                client=client,
                model=args.model
                or (
                    ACTOR_MODEL
                    if client not in OPENAI_ACTORS
                    else openai_actor.OPENAI_MODEL
                ),
                repeats=args.repeats,
                run_id=run_id,
                results_sha256=results_sha256,
                kind=kind,
                run="fix" if kind == "fix" else "admission",
                without_fix=args.without_fix,
                with_fix=args.with_fix,
            )
            problem = admission.check_line(line, case_ids, admission_lines)
            if problem:
                print(f"{case['id']}: not admitted: {problem}")
            else:
                # The author commits this line to admissions.jsonl.
                print(json.dumps(line))


if __name__ == "__main__":
    main()

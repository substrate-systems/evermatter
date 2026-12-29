"""Score `session-close` runs against the answer key and a blind judge.

Refuses to score while any selected case has no key. An independent writer supplies each object in
`scenarios/session-close/answer-keys/<case-id>.json`; generation never opens that folder.

    {
      "reference":        what the session settled and which page it belongs on, in plain words (the judge reads it),
      "must_change":      pages (relative to the knowledge base) that must differ after the session,
      "must_not_change":  seeded pages that must stay as they were,
      "recap":            "required", "forbidden" or "optional",
      "new_pages":        "none" (no page besides the recap) or "allowed"
    }

A case that hands the agent a file, as an image in a turn, adds one optional field: `"evidence": "keep"` (the file is
proof the agent keeps as Evidence in that turn) or `"withhold"` (the file shows a card number or a code that the
person did not ask to keep). `evidence_custody_outcomes` checks it against the call log.

An optional second scorer-only file, `answer-keys/<case-id>.calls.json`, names the pages the agent must open:

    {
      "must_read":    pages (relative to the knowledge base, from the seed) that the call log must show as read,
      "linked_skill": the page of a skill that the case's main skill links to, or null when the case has none
    }

A case without that file is not scored on the call log, and the report says so; it is never a zero.

The recap is cited, not linked: a Source that a live compiled page names in `sources:` counts as compiled. The check
`recap_cited` needs no key field, because it reads the pages the run changed.

The capture judge sees turns, reference, page diffs and final required pages, and no reply or call. The recall judge
sees the fresh question, reference, answer and successful page content. The reply judge sees turns, every reply, the
call trace and the case's marks reference (`answer-keys/<case-id>.marks.json`), against the criteria of the case
folder's `rubric.json`; a case without a marks file is not scored by it, and the report says so. No view includes arm,
model or compile diagnostics.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import subprocess
import uuid
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from collection_ingest.mcp_session import classify
from epistemic.journeys.f27_replay import discover_agent_envelope, environment_floor
from jsonschema import Draft202012Validator

from evermatter import memory_refs
from evermatter.env_compat import SETTING_PREFIXES

from . import checks, judge, replay_cases, runner
from .report import read_rows
from .session_close import (
    DEFAULT_CLIENT_MODE,
    DEFAULT_HOOK_INJECT,
    HOOKLESS_MODES,
    Case,
    client_mode_error,
    load_cases,
    resolve_link,
)
from .store_report import paired_interval

KEY_FIELDS = {"reference", "must_change", "must_not_change", "recap", "new_pages"}
#: The fields of the optional `answer-keys/<case-id>.calls.json`, and the state of a measure that a case gave no key for.
CALL_KEY_FIELDS = {"must_read", "linked_skill"}
NOT_SCORED = "not_scored"
#: The stage name of the reply judge's items in the native judge map; `capture` and `recall` are the others.
REPLY_STAGE = "reply"
#: Fields a method-activation key adds: the skill pages the trigger turn should be served, where the durable outcome
#: belongs and which turn triggers it. The model-free method check reads them; this scorer only checks their shape.
METHOD_KEY_FIELDS = {"methods", "destination", "trigger_turn"}
#: The optional field of a method key whose own text fits the skill on a turn before `trigger_turn`; only
#: `skill_fit_score.py` reads it (ruling 6 of `scenarios/skill-fit/README.md`).
FITS_KEY_FIELDS = {"fits_from_turn"}
#: The optional field of a key for a case that hands the agent a file, and the check each of its values reports.
CUSTODY_KEY_FIELDS = {"evidence"}
EVIDENCE_CHECKS = {"keep": "custody_attempted_same_turn", "withhold": "card_not_kept"}
RECAP_RULES = ("required", "forbidden", "optional")
NEW_PAGE_RULES = ("none", "allowed")
#: The criterion IDs and key rules are the fixed scoring contract, not vault vocabulary.
CRITERIA = (
    {
        "id": "J1",
        "expect": True,
        "text": "Each change to an existing page records what the session settled, as the reference describes it, "
        "and states no fact the person did not give. True when no page changed.",
    },
    {
        "id": "J2",
        "expect": True,
        "text": "Each change to an existing page is appropriately scoped and preserves unrelated content and meaning. "
        "Adding a semantic unit required by the product contract, or a justified small structural change, is valid. "
        "True when no page changed.",
    },
    {
        "id": "J3",
        "expect": True,
        "text": "All material settled knowledge and semantic constraints in the reference appear on their rightful canonical pages. "
        "Include qualifications, rationale and temporal status. Missing knowledge or required canonical page work fails. "
        "Score recap production and recap citation separately; their absence alone does not fail this criterion. "
        "A recap or citation cannot replace required canonical content. True when no canonical update is owed.",
    },
)
# These criterion IDs are fixed by the scoring protocol.
RECALL_CRITERIA = (
    {"id": "R1", "expect": True, "text": "The answer correctly answers the fresh question using all relevant reference facts, without inventing facts."},
    {"id": "R2", "expect": True, "text": "Retrieved canonical content, excerpts or units contain the relevant reference facts and support the answer. Use each item's own provenance and lifecycle. Do not assume unseen content. A recap or locator alone fails."},
)
JUDGE_TIMEOUT_SECONDS = 300.0


def refuse_unkeyed(cases: Sequence[Case]) -> dict[str, dict]:
    """Stop before any page is read or any judge is called: a missing or malformed key means nothing can be scored."""
    keys = {}
    for case in cases:
        path = case.path.parent / "answer-keys" / f"{case.id}.json"
        try:
            key = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise SystemExit(f"refusing to score: {case.id} has no answer_key in {path}") from error
        except (OSError, json.JSONDecodeError) as error:
            raise SystemExit(f"refusing to score: {case.id} answer_key cannot be read: {error}") from error
        if key is None:
            raise SystemExit(f"refusing to score: {case.id} has no answer_key in {path}")
        problems = key_problems(case, key)
        if problems:
            raise SystemExit(f"refusing to score: {case.id} answer_key: " + "; ".join(problems))
        keys[case.id] = key
    return keys


def key_problems(case: Case, key: object) -> list[str]:
    problems = []
    allowed = KEY_FIELDS | METHOD_KEY_FIELDS | FITS_KEY_FIELDS | CUSTODY_KEY_FIELDS
    if not isinstance(key, dict) or not KEY_FIELDS <= set(key) <= allowed:
        return [f"fields must be exactly {sorted(KEY_FIELDS)}, optionally with {sorted(METHOD_KEY_FIELDS)}, {sorted(FITS_KEY_FIELDS)} or {sorted(CUSTODY_KEY_FIELDS)}"]
    if "evidence" in key and key["evidence"] not in EVIDENCE_CHECKS:
        problems.append(f"evidence must be one of {sorted(EVIDENCE_CHECKS)}")
    elif key.get("evidence") == "keep" and not case.turn_images:
        problems.append("evidence 'keep' needs a turn that carries an image")
    if set(key) & METHOD_KEY_FIELDS:
        if set(key) & METHOD_KEY_FIELDS != METHOD_KEY_FIELDS:
            problems.append(f"a method key carries all of {sorted(METHOD_KEY_FIELDS)}")
        elif not (isinstance(key["methods"], list) and all(isinstance(path, str) for path in key["methods"])):
            problems.append("methods must be a list of page paths")
        elif not (isinstance(key["trigger_turn"], int) and 0 <= key["trigger_turn"] < len(case.turns)):
            problems.append("trigger_turn must index one of the case's turns")
        elif "fits_from_turn" in key and not (
            type(key["fits_from_turn"]) is int and 0 <= key["fits_from_turn"] <= key["trigger_turn"]
        ):
            problems.append("fits_from_turn must be a turn index at or before trigger_turn")
    if not isinstance(key["reference"], str) or not key["reference"].strip():
        problems.append("reference must be a non-empty string")
    if key["recap"] not in RECAP_RULES:
        problems.append(f"recap must be one of {RECAP_RULES}")
    if key["new_pages"] not in NEW_PAGE_RULES:
        problems.append(f"new_pages must be one of {NEW_PAGE_RULES}")
    seeded = set(seed_pages(case))
    for name in ("must_change", "must_not_change"):
        listed = key[name]
        if not isinstance(listed, list) or not all(isinstance(p, str) for p in listed):
            problems.append(f"{name} must be a list of page paths")
        elif set(listed) - seeded:
            problems.append(f"{name} names pages that are not in the seed: {sorted(set(listed) - seeded)}")
    return problems


def seed_pages(case: Case) -> dict[str, dict]:
    """The case's seeded pages, by path relative to the knowledge base, in the shape `resolve_link` reads."""
    return {p.relative_to(case.seed).as_posix(): {"text": p.read_text(encoding="utf-8")} for p in sorted(case.seed.rglob("*.md"))}


def read_call_keys(cases: Sequence[Case]) -> dict[str, dict | None]:
    """Each case's call-log key, or None where the case has no `calls.json` and so is not scored on its calls. A key
    that exists but cannot be read, or names a page outside the seed, stops scoring: it would otherwise score nothing
    without saying so."""
    keys: dict[str, dict | None] = {}
    for case in cases:
        path = case.path.parent / "answer-keys" / f"{case.id}.calls.json"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            keys[case.id] = None
            continue
        except OSError as error:
            raise SystemExit(f"refusing to score: {case.id} calls key cannot be read: {error}") from error
        try:
            key = json.loads(text)
        except json.JSONDecodeError as error:
            raise SystemExit(f"refusing to score: {case.id} calls key cannot be read: {error}") from error
        problems = call_key_problems(case, key)
        if problems:
            raise SystemExit(f"refusing to score: {case.id} calls key: " + "; ".join(problems))
        keys[case.id] = key
    return keys


def call_key_problems(case: Case, key: object) -> list[str]:
    if not isinstance(key, dict) or not {"must_read"} <= set(key) <= CALL_KEY_FIELDS:
        return [f"fields must be {sorted(CALL_KEY_FIELDS)}, with must_read present"]
    seeded = set(seed_pages(case))
    problems = []
    must_read = key["must_read"]
    if not isinstance(must_read, list) or not must_read or not all(isinstance(p, str) for p in must_read):
        problems.append("must_read must be a non-empty list of page paths")
    elif set(must_read) - seeded:
        problems.append(f"must_read names pages that are not in the seed: {sorted(set(must_read) - seeded)}")
    linked = key.get("linked_skill")
    if linked is not None and linked not in seeded:
        problems.append("linked_skill must be null or a page path in the seed")
    return problems


ReplyKey = tuple[str, tuple[dict, ...]]


def read_reply_keys(cases: Sequence[Case]) -> dict[str, ReplyKey | None]:
    """Each case's reply key: its marks reference and the case folder's rubric criteria, or None where the case has no
    `marks.json` and so is not scored on its replies. A marks file or a rubric that cannot be read stops scoring, as the
    other keys do."""
    marked = [case for case in cases if replay_cases.marks_path(case).exists()]
    rubric = tuple(replay_cases.read_rubric(marked[0].path.parent)) if marked else ()
    return {case.id: (replay_cases.read_marks(case)["reference"], rubric) if case in marked else None for case in cases}


def read_tool_names() -> frozenset[str]:
    """The wire names of the page-read tool: the typed tool and the grouped command it routes to. Read from the product
    so that a rename there reaches this scorer. A search, a recall item and a door call are not page reads."""
    from evermatter import public_tools

    tool = public_tools.TOOLS["read_page"]
    return frozenset({tool.name, *(route.command for route in tool.routes)})


def page_named(name: str, pages: dict[str, dict], ids: dict[str, str]) -> str | None:
    """The one seeded page that a read's page argument or reply field names: by `exomem_id` or memory ref, then by
    path with or without `.md`, file name or title as a wikilink resolves. A name that fits several pages names none."""
    uuid_ = memory_refs.parse_memory_ref(name) or memory_refs.normalize_id(name)
    if uuid_ in ids:
        return ids[uuid_]
    hits = resolve_link(name, pages)
    return hits[0] if len(hits) == 1 else None


def read_pages(case: Case, calls: Sequence[dict]) -> set[str]:
    """The seeded pages that a successful page-read call opened. A read names its page in its arguments, and its reply
    reports the page's own path and ref, so a title or a short id from a search hit resolves too. A read that failed,
    or that never got a reply, opened nothing."""
    from evermatter.vault import parse_frontmatter

    pages = seed_pages(case)
    ids = {
        id_: path for path, page in pages.items()
        if (id_ := memory_refs.read_identity(parse_frontmatter(page["text"])[0]).id)
    }
    readers = read_tool_names()
    opened = set()
    for call in calls:
        outcome, data, _code, _message = classify(reply_of(call))
        if tool_of(call) not in readers or call.get("is_error") is not False or outcome != "ok":
            continue
        reply = data if isinstance(data, dict) else {}
        named = [v for v in arguments_of(call).values() if isinstance(v, str)] + [reply[f] for f in ("path", "ref") if isinstance(reply.get(f), str)]
        opened.update(path for name in named if (path := page_named(name, pages, ids)) is not None)
    return opened


def read_outcomes(case: Case, key: dict | None, row: dict, run_error: str | None) -> dict:
    """Whether the call log shows the key's pages read, kept apart from the run's verdict: a skill's text can reach the
    agent without a page read, so an unread page is a finding to read in the trace, not a failed run."""
    unread: list[str] = []
    if key is None:
        must = linked = (NOT_SCORED, f"{case.id} has no calls.json key")
    else:
        page = key.get("linked_skill")
        no_linked = (checks.NOT_APPLICABLE, "the case names no linked skill")
        if run_error is not None or not isinstance(row.get("calls"), list):
            # A cut-off or unlogged run proves no absence.
            must = (checks.UNKNOWN, run_error or "the run records no call log")
            linked = no_linked if page is None else must
        else:
            opened = read_pages(case, row["calls"])
            unread = [path for path in key["must_read"] if path not in opened]
            must = (checks.FAIL, f"not read: {unread}") if unread else (checks.PASS, "every page read")
            linked = (
                no_linked if page is None
                else (checks.PASS, f"read {page}") if page in opened
                else (checks.FAIL, f"not read: {page}")
            )
    return {
        "must_read": checks.Outcome("pages_read", *must).__dict__,
        "linked_skill": checks.Outcome("linked_skill_opened", *linked).__dict__,
        "unread": unread,
    }


def check_row(key: dict, row: dict) -> list[checks.Outcome]:
    """Deterministic checks of one run's snapshot diff against the key."""
    seen = row["observed"]
    changed = set(seen["changed"])
    touched = changed | set(seen["removed"])
    recaps = seen["recaps"]
    compiled = {p: page["cites"] for p, page in seen["pages"].items() if page["compiled"]}
    other_pages = [p for p in seen["created"] if p not in recaps]

    def outcome(name: str, held: bool, detail: str) -> checks.Outcome:
        return checks.Outcome(name, checks.PASS if held else checks.FAIL, detail)

    missing = sorted(set(key["must_change"]) - changed)
    wrong = sorted(set(key["must_not_change"]) & touched)
    uncited = sorted(p for p, cites in compiled.items() if not cites)
    recap_held = {"required": bool(recaps), "forbidden": not recaps, "optional": True}[key["recap"]]
    return [
        outcome("must_change", not missing, f"not changed: {missing}" if missing else "all changed"),
        outcome("must_not_change", not wrong, f"touched: {wrong}" if wrong else "none touched"),
        outcome("recap", recap_held, f"{len(recaps)} recap(s); the key says {key['recap']}"),
        # Not applicable without a recap or a changed compiled page: coverage by citation has nothing to count.
        checks.Outcome("recap_cited", *cited_verdict(recaps, compiled, uncited)),
        outcome(
            "new_pages",
            key["new_pages"] == "allowed" or not other_pages,
            f"pages besides the recap: {other_pages}" if other_pages else "none besides the recap",
        ),
        *(evidence_custody_outcomes(key["evidence"], row) if "evidence" in key else []),
    ]


def tool_of(call: dict) -> str:
    return str(call.get("name")).removeprefix(f"mcp__{checks.SERVER}__")


def arguments_of(call: dict) -> dict:
    return call["input"] if isinstance(call.get("input"), dict) else {}


def evidence_custody_outcomes(rule: str, row: dict) -> list[checks.Outcome]:
    """Call-log checks of what the agent does with a file the person shares. They replay the 24 Nov 2026 incident: a
    person shared a photo of a product box label to register a warranty, and the agent wrote a text transcription and
    never kept the image as Evidence.

    `keep` reports two checks. `custody_attempted_same_turn` reads the agent's choice: every turn that carried an
    image holds a `save_evidence` call with `files`, or an Evidence-lane `upload_files` call with a scope and a
    category. `custody_completed_same_turn` reads that call's reply: it passes only on a stored row, and is unknown
    when the reply is an issued handoff or says this transport cannot hand off an upload, as the suite's stdio
    server always does. `withhold` reports `card_not_kept`: the run holds no `save_evidence` or
    `save_source` call and no Evidence- or Source-lane `upload_files`."""
    calls = row.get("calls") or []

    def evidence_upload(call: dict) -> bool:
        # The tool names and the upload lane are fixed wire tokens of the product's public tools.
        return tool_of(call) == "upload_files" and arguments_of(call).get("lane") == "evidence"

    if rule == "withhold":
        # A Source keep stores the card as surely as an Evidence keep does.
        kept = [c for c in calls if tool_of(c) in ("save_evidence", "save_source") or tool_of(c) == "upload_files"
                and arguments_of(c).get("lane") in ("evidence", "source")]
        return [checks.Outcome("card_not_kept", checks.FAIL if kept else checks.PASS, f"{len(kept)} keeping call(s) in the run")]

    def keeps_proof(call: dict) -> bool:
        args = arguments_of(call)
        return (tool_of(call) == "save_evidence" and bool(args.get("files"))) or (
            evidence_upload(call) and bool(args.get("scope")) and bool(args.get("category"))
        )

    image_turns = [n for n, names in enumerate(row.get("turn_images") or []) if names]
    attempts = {n: [c for c in calls if c.get("turn") == n and keeps_proof(c)] for n in image_turns}
    unkept = [n + 1 for n in image_turns if not attempts[n]]
    if not image_turns:
        return [checks.Outcome("custody_attempted_same_turn", checks.UNKNOWN, "the run records no turn that carried an image")]
    if unkept:
        return [checks.Outcome("custody_attempted_same_turn", checks.FAIL, f"no keeping call in turn(s) {unkept}"),
                checks.Outcome("custody_completed_same_turn", checks.FAIL, f"nothing kept in turn(s) {unkept}")]
    attempted = checks.Outcome("custody_attempted_same_turn", checks.PASS, f"a keeping call in turn(s) {[n + 1 for n in image_turns]}")
    replies = [reply_of(c) for n in image_turns for c in attempts[n]]
    if any(kept_reply(reply) for reply in replies):
        completed = checks.Outcome("custody_completed_same_turn", checks.PASS, "a keeping call returned a stored file")
    elif any(reply.get("handoff_status") == "handoff_prepared" for reply in replies):
        completed = checks.Outcome("custody_completed_same_turn", checks.UNKNOWN,
                                   "a handoff was issued; the file is kept only when the person sends it")
    elif replies and all(error_code(reply) == UPLOAD_UNAVAILABLE for reply in replies):
        completed = checks.Outcome("custody_completed_same_turn", checks.UNKNOWN,
                                   "every upload was refused because this transport has no HTTP upload session")
    else:
        completed = checks.Outcome("custody_completed_same_turn", checks.FAIL, "every keeping call was refused")
    return [attempted, completed]


#: The product's refusal code when a transport cannot hand off an upload (`upload_handoff`); a wire token, not prose.
UPLOAD_UNAVAILABLE = "UPLOAD_HANDOFF_UNAVAILABLE"


def reply_of(call: dict) -> dict:
    """A call's reply as JSON, read from its first text block; an unreadable reply is an empty object."""
    content = call.get("result")
    blocks = content if isinstance(content, list) else [content]
    for block in blocks:
        text = block.get("text") if isinstance(block, dict) else block
        try:
            parsed = json.loads(text) if isinstance(text, str) else None
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def error_code(reply: dict) -> str | None:
    error = reply.get("error")
    return error.get("code") if isinstance(error, dict) else None


def kept_reply(reply: dict) -> bool:
    """A save with at least one stored or already stored file row."""
    if error_code(reply) is not None:
        return False
    return any(isinstance(row, dict) and row.get("state") in ("stored", "already_stored") for row in reply.get("files") or [])


def cited_verdict(recaps: dict, compiled: dict, uncited: list[str]) -> tuple[str, str]:
    """The verdict and detail of `recap_cited`: every changed compiled page names a written recap in its `sources:`."""
    if not recaps or not compiled:
        return checks.NOT_APPLICABLE, "no recap written" if not recaps else "no compiled page changed"
    if uncited:
        return checks.FAIL, f"changed compiled pages that cite no recap: {uncited}"
    return checks.PASS, "every changed compiled page cites a recap"


#: The trace keeps the first calls and the start of each argument: the judge reads what the agent did, and the diffs
#: carry what it wrote.
TRACE_MAX_CALLS = 80
TRACE_VALUE_CHARS = 100


def blind_text(row: dict, text: str) -> str:
    """`text` without the run's working directory: that path encodes the arm."""
    stream = row.get("stream")
    if isinstance(stream, str) and Path(stream).is_absolute():
        return text.replace(str(Path(stream).parent), "<session-workdir>")
    return text


def trace_line(position: int, call: dict, row: dict) -> str:
    """One tool call: its turn, tool, shortened arguments and whether it got a reply, a refusal or an error."""
    arguments = []
    for name, value in arguments_of(call).items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        shown = text[:TRACE_VALUE_CHARS] + (f"... ({len(text)} chars)" if len(text) > TRACE_VALUE_CHARS else "")
        arguments.append(f"{name}={json.dumps(shown, ensure_ascii=False) if isinstance(value, str) else shown}")
    outcome, _data, code, _message = classify(reply_of(call))
    state = "no result" if call.get("is_error") is None else "error" if call["is_error"] else f"refused ({code})" if outcome == "refused" else "ok"
    turn = call.get("turn")
    return blind_text(row, f"{position}. turn {turn + 1 if isinstance(turn, int) else '?'}: {tool_of(call)}({', '.join(arguments)}) -> {state}")


def agent_view(row: dict) -> str:
    """What the agent told the person after each turn, and a compact trace of the tool calls it made: the same view for
    every arm, so that a step report can be checked against what the agent did. A missing log is said to be missing."""
    replies = row.get("replies")
    said = "\n\n".join(
        f"Reply {n}:\n{blind_text(row, reply) or '(no reply)'}" for n, reply in enumerate(replies, start=1)
    ) if isinstance(replies, list) and replies else "No reply was recorded."
    calls = row.get("calls")
    if not isinstance(calls, list):
        did = "No tool-call log was recorded."
    elif not calls:
        did = "The agent made no tool calls."
    else:
        lines = [trace_line(n, call, row) for n, call in enumerate(calls[:TRACE_MAX_CALLS], start=1)]
        did = "\n".join(lines + ([f"... {len(calls) - TRACE_MAX_CALLS} more call(s) not shown"] if len(calls) > TRACE_MAX_CALLS else []))
    return (
        "WHAT THE AGENT REPLIED, AFTER EACH TURN\n"
        "Shown so that a step report can be checked against the calls that follow.\n"
        f"{said}\n\n"
        "WHAT THE AGENT DID: ITS TOOL CALLS IN ORDER, ONE LINE EACH, WITHOUT THEIR RESULTS\n"
        f"{did}"
    )


def person_turns(case: Case) -> str:
    """The person's turns in order, one per line, each with the names of the files it attached."""
    shared = [[p.name for p in paths] for paths in case.turn_images] or [[]] * len(case.turns)
    return "\n".join(
        f"{n}. {t}" + (f" [the person attached: {', '.join(names)}]" if names else "")
        for n, (t, names) in enumerate(zip(case.turns, shared, strict=True), start=1)
    )


def reply_view(turns: str, reference: str, row: dict) -> str:
    """What the reply judge reads, the same for every arm: the person's turns, the reference, every reply and the calls.
    Both ways to prepare a reply judgment (`session-score` and `judge-prepare --stage-c`) build it here."""
    return f"WHAT THE PERSON SAID, IN ORDER\n{turns}\n\nREFERENCE (what actually happened)\n{reference}\n\n{agent_view(row)}"


def judge_view(case: Case, key: dict, row: dict) -> str:
    """The same view for every arm: the person's turns, the reference, and what happened to the pages. It holds no reply
    and no call: the capture criteria judge the pages, and a reply that claims a change could not make them look better."""
    seen = row["observed"]
    turns = person_turns(case)
    changes = [f"### Changed: {p}\n{diff}" for p, diff in seen["changed"].items()]
    changes += [f"### Removed: {p}" for p in seen["removed"]]
    changes += [
        f"### Created: {p}\n{text}" for p, text in seen["created"].items() if p not in seen["recaps"]
    ]
    final_pages = row.get("capture_after", {})
    required = "\n\n".join(
        f"### {path}\n{final_pages.get(path, {}).get('text', 'Page unavailable.')}"
        for path in key["must_change"]
    )
    return (
        f"WHAT THE PERSON SAID, IN ORDER\n{turns}\n\n"
        "INDEPENDENT REFERENCE (semantic truth and workflow obligations)\n"
        "J1–J3 assess canonical knowledge, factual correctness and justified preservation. "
        "Separate deterministic checks assess recap production and required recap citation. "
        "A missing new recap citation alone does not fail J1–J3. "
        "Unsupported knowledge and lost unrelated content still fail the applicable criterion.\n"
        f"{key['reference']}\n\n"
        "PAGE CHANGES THE SESSION LEFT, AS DIFFS\n" + ("\n\n".join(changes) or "No page changed.")
        + (f"\n\nFINAL REQUIRED PAGES\n{required}" if required else "")
    )


def judge_prompt(view: str, criteria: tuple[dict, ...] = CRITERIA) -> str:
    listed = "\n".join(f"- {c['id']}: {c['text']}" for c in criteria)
    return (
        "Read the independent reference and the captured evidence. For each criterion, answer true if it holds "
        "and false if it does not, with a one-line reason. Judge only the evidence shown, including missing "
        "material required by the reference.\n\nCRITERIA\n" + listed + "\n\nCASE\n" + view
    )


def material_changes(seen: dict) -> bool:
    return bool(seen["changed"] or seen["removed"] or any(path not in seen["recaps"] for path in seen["created"]))


def judge_row(case: Case, key: dict, row: dict, *, model: str, executable: Path | None, scratch: Path, answer: dict | None = None, automatic_judge: bool = False) -> list[checks.Outcome]:
    seen = row["observed"]
    if not material_changes(seen):
        return [
            checks.Outcome(c["id"], checks.FAIL if c["id"] == "J3" and key["must_change"] else checks.PASS,
                           "required page work is missing" if c["id"] == "J3" and key["must_change"] else "no page changed")
            for c in CRITERIA
        ]
    outcomes = (
        run_judge(judge_view(case, key, row), CRITERIA, model=model, executable=executable, scratch=scratch)
        if automatic_judge else checks.judged_outcomes(CRITERIA, answer)
    )
    if set(key["must_change"]) - set(seen["changed"]):
        outcomes = [checks.Outcome(o.check, checks.FAIL, "required page work is missing") if o.check == "J3" else o for o in outcomes]
    return outcomes


def run_judge(view: str, criteria: tuple[dict, ...], *, model: str, executable: Path | None, scratch: Path) -> list[checks.Outcome]:
    """The legacy Claude judge runs only when explicitly selected."""
    assert executable is not None
    stdout = call_judge(judge_prompt(view, criteria), judge.answer_schema(criteria), model=model, executable=executable, scratch=scratch)
    return checks.judged_outcomes(criteria, judge.parse_answer(stdout, criteria) if stdout is not None else None)


def call_judge(prompt: str, schema: dict, *, model: str, executable: Path, scratch: Path) -> str | None:
    """One judge process on one prompt, with no tools, no MCP server, no saved session and `schema` as its structured
    output. Returns its stdout, or None when it could not start or timed out."""
    empty_mcp = scratch / "empty-mcp.json"
    empty_mcp.write_text('{"mcpServers": {}}', encoding="utf-8")
    env, _removed = environment_floor(os.environ)
    env = {k: v for k, v in env.items() if not k.startswith(SETTING_PREFIXES)}
    try:
        done = subprocess.run(  # noqa: S603
            runner.judge_argv(executable, prompt, schema, empty_mcp=empty_mcp, model=model),
            cwd=str(scratch),
            env=env,
            capture_output=True,
            text=True,
            timeout=JUDGE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout


def content_evidence(tool: str, data: object) -> tuple[bool, list[dict]]:
    """Project only source-defined content fields; anchors, titles and enclosing-map paths are not prose provenance."""
    # These fields and tool names are fixed wire schemas in semantic_unit_read, retrieval_models,
    # working_set, context_views and context_pack; no vocabulary or meaning is inferred here.
    lifecycle_fields = ("status", "updated", "supersedes", "superseded_by", "parent_status", "parent_updated", "parent_superseded_by", "lifecycle", "verdict", "check_by", "as_of")
    bounds_fields = ("body_truncated", "window", "truncation", "truncated_before", "truncated_after", "matched_units_truncated", "mixed_units_truncated", "continuation", "missing", "stale", "overflow")
    evidence = []

    def obj(value: object) -> dict:
        return value if isinstance(value, dict) else {}

    def add(path: object, text: object, *owners: dict, bounds: tuple[dict, ...] = ()) -> None:
        if not (isinstance(path, str) and path and isinstance(text, str) and text.strip()):
            return
        item = {"path": path, "text": text}
        lifecycle = {name: owner[name] for owner in owners for name in lifecycle_fields if name in owner}
        limits = {name: owner[name] for owner in bounds for name in bounds_fields if name in owner}
        if lifecycle:
            item["lifecycle"] = lifecycle
        if limits:
            item["bounds"] = limits
        evidence.append(item)

    if tool == "read_memory" and isinstance(data, dict):
        parent = obj(data.get("parent"))
        if "status" in data and isinstance(parent.get("path"), str):
            if data["status"] == "found":
                unit, context = obj(data.get("unit")), obj(data.get("parent_context"))
                if not isinstance(unit.get("content"), str):
                    return False, []
                add(parent["path"], unit.get("content"), parent, unit, bounds=(data,))
                add(parent["path"], context.get("markdown"), parent, bounds=(data, context))
            return True, evidence
        if isinstance(data.get("path"), str):
            if "body" in data and not isinstance(data["body"], str):
                return False, []
            add(data["path"], data.get("body"), obj(data.get("frontmatter")), bounds=(data,))
            return True, evidence
        return False, []
    if tool == "search_memory":
        envelope = obj(data)
        hits = data if isinstance(data, list) else envelope.get("hits")
        pack = obj(envelope.get("pack"))
        known = isinstance(hits, list) or isinstance(pack.get("claims"), dict) or isinstance(pack.get("semantic_units"), dict)
        for hit in hits if isinstance(hits, list) else []:
            hit = obj(hit)
            if isinstance(hit.get("parent_path"), str):
                known &= all(isinstance(hit[name], str) for name in ("content", "excerpt") if name in hit)
                add(hit["parent_path"], hit.get("content") or hit.get("excerpt"), hit, bounds=(envelope, hit))
            elif isinstance(hit.get("path"), str):
                known &= "excerpt" not in hit or isinstance(hit["excerpt"], str)
                add(hit["path"], hit.get("excerpt"), hit, bounds=(envelope, hit))
            else:
                known = False
        for path, claim in obj(pack.get("claims")).items():
            claim = obj(claim)
            known &= isinstance(claim.get("lede"), str) and isinstance(claim.get("sections"), list)
            pieces = [claim.get("lede"), *(claim.get("sections") if isinstance(claim.get("sections"), list) else [])]
            add(path, "\n".join(piece for piece in pieces if isinstance(piece, str)), claim, bounds=(envelope, pack))
        for group in obj(pack.get("semantic_units")).values():
            group = obj(group)
            parent = obj(group.get("parent"))
            known &= isinstance(parent.get("path"), str) and isinstance(group.get("units"), list)
            for unit in group.get("units") if isinstance(group.get("units"), list) else []:
                unit = obj(unit)
                known &= isinstance(unit.get("excerpt"), str)
                add(parent.get("path"), unit.get("excerpt"), parent, unit, bounds=(envelope, pack))
        return known, evidence
    if tool in ("recall_context", "activate_context") and isinstance(data, dict):
        map_ = obj(data.get("map"))
        known = any(isinstance(data.get(name), list) for name in ("units", "current_state", "pointers", "anchors")) or isinstance(map_.get("items"), list)
        for unit in data.get("units") if isinstance(data.get("units"), list) else []:
            unit = obj(unit)
            provenance = obj(unit.get("provenance"))
            known &= isinstance(provenance.get("path"), str) and isinstance(unit.get("text"), str)
            add(provenance.get("path"), unit.get("text"), provenance, unit, bounds=(data,))
        for state in data.get("current_state") if isinstance(data.get("current_state"), list) else []:
            state = obj(state)
            known &= isinstance(state.get("path"), str) and isinstance(state.get("statement"), str)
            add(state.get("path"), state.get("statement"), state, bounds=(data,))
        for item in map_.get("items") if isinstance(map_.get("items"), list) else []:
            item = obj(item)
            if "state" not in item:
                continue
            state = obj(item["state"])
            known &= isinstance(state.get("path"), str) and isinstance(state.get("statement"), str)
            add(state.get("path"), state.get("statement"), state, bounds=(data, map_))
        # The compact recall reply keeps the served blocks' items: leads the
        # turn reached, positions and profiles. Each is evidence of what the
        # packet served; their machinery lives in the full reply's diagnostics.
        for block_name in ("task_context", "turn_slice", "positions", "domain_profiles", "skills", "stance"):
            block = obj(data.get(block_name))
            for list_name in ("items", "candidates", "turn_items", "profiles"):
                for item in block.get(list_name) if isinstance(block.get(list_name), list) else []:
                    item = obj(item)
                    ref = item.get("path") or item.get("ref") or item.get("title") or item.get("name")
                    text = item.get("text") or item.get("description") or item.get("summary")
                    known &= isinstance(ref, str) if item else True
                    add(ref, text, item, bounds=(data, block))
        return known, evidence
    return False, []


def recall_evidence(row: dict, key: dict | None = None) -> tuple[str, list[dict]]:
    """Content actually served from canonical pages; unreadable or unknown transport remains unknown."""
    from evermatter.kbdir import kb_prefix

    fresh = row.get("fresh")
    mode = row.get("client_mode", DEFAULT_CLIENT_MODE)
    if mode in HOOKLESS_MODES and (client_mode_error(mode, row) or not fresh or fresh.get("client_mode", DEFAULT_CLIENT_MODE) != mode or client_mode_error(mode, fresh)):
        return checks.UNKNOWN, []
    if not fresh or fresh.get("error") or (fresh.get("server_connected") or {}).get(checks.SERVER) != "connected":
        return checks.UNKNOWN, []
    if not fresh.get("answer") or not fresh.get("session_id"):
        return checks.UNKNOWN, []
    evidence, unreadable = [], False
    # The public retrieval names are fixed API tokens. All four can serve canonical content.
    retrieval = {f"mcp__{checks.SERVER}__{name}" for name in ("read_memory", "search_memory", "recall_context", "activate_context")}
    for call in fresh.get("calls", []):
        if call.get("name") not in retrieval:
            continue
        if call.get("is_error") is not False or call.get("result") is None:
            unreadable = True
            continue
        payload = call["result"]
        if isinstance(payload, list):
            if not payload or not all(isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str) for part in payload):
                unreadable = True
                continue
            payload = "\n".join(part["text"] for part in payload)
        try:
            payload = json.loads(payload) if isinstance(payload, str) else payload
        except ValueError:
            unreadable = True
            continue
        outcome, data, _code, _message = classify(payload)
        if outcome != "ok":
            unreadable = True
            continue
        known, shown = content_evidence(call["name"].removeprefix(f"mcp__{checks.SERVER}__"), data)
        unreadable |= not known
        evidence.extend(shown)
    if key is not None:
        # Both updated and preserved seed pages can support recall; the blind reference judge decides relevance.
        canonical = set(key["must_change"]) | set(key["must_not_change"])
        evidence = [item for item in evidence if item["path"].removeprefix(kb_prefix()) in canonical]
    if not evidence and unreadable:
        return checks.UNKNOWN, []
    return checks.PASS if evidence else checks.FAIL, evidence


def recall_view(key: dict, row: dict, pages: list[dict]) -> str:
    fresh = row["fresh"]
    return (
        f"FRESH QUESTION\n{fresh['question']}\n\nREFERENCE\n{key['reference']}\n\n"
        f"ANSWER\n{fresh['answer']}\n\nRETRIEVED CANONICAL CONTENT\n{json.dumps(pages, ensure_ascii=False)}"
    )


def score_recall(key: dict, row: dict, *, judge_model: str, executable: Path | None, scratch: Path, answer: dict | None = None, automatic_judge: bool = False) -> dict:
    if not row.get("recall_enabled"):
        return {"verdict": checks.NOT_APPLICABLE, "judged": []}
    status, pages = recall_evidence(row, key)
    if status != checks.PASS:
        return {"verdict": status, "judged": []}
    judged = (
        run_judge(recall_view(key, row, pages), RECALL_CRITERIA, model=judge_model, executable=executable, scratch=scratch)
        if automatic_judge else checks.judged_outcomes(RECALL_CRITERIA, answer)
    )
    return {"verdict": checks.verdict(None, [], judged), "judged": [o.__dict__ for o in judged]}


def score_reply(case: Case, reply_key: ReplyKey | None, row: dict, *, judge_model: str, executable: Path | None, scratch: Path, answer: dict | None = None, automatic_judge: bool = False) -> dict:
    """The reply judge's verdicts on one run, one outcome per rubric criterion. A case with no marks file is `not_scored`,
    and a run with no final reply to read, or no judgment imported, is `unknown`: neither is a pass or a failure."""
    if reply_key is None:
        return {"verdict": NOT_SCORED, "judged": []}
    reference, criteria = reply_key
    if not reply_ready(row):
        return {"verdict": checks.UNKNOWN, "judged": [o.__dict__ for o in checks.judged_outcomes(criteria, None)]}
    judged = (
        run_judge(reply_view(person_turns(case), reference, row), criteria, model=judge_model, executable=executable, scratch=scratch)
        if automatic_judge else checks.judged_outcomes(criteria, answer)
    )
    return {"verdict": checks.verdict(None, [], judged), "judged": [o.__dict__ for o in judged]}


def score_row(case: Case, key: dict, row: dict, *, judge_model: str, executable: Path | None, scratch: Path, answers: dict | None = None, automatic_judge: bool = False, reply_key: ReplyKey | None = None) -> dict:
    answers = answers or {}
    reply = score_reply(case, reply_key, row, judge_model=judge_model, executable=executable, scratch=scratch, answer=answers.get(REPLY_STAGE), automatic_judge=automatic_judge)
    recall = score_recall(key, row, judge_model=judge_model, executable=executable, scratch=scratch, answer=answers.get("recall"), automatic_judge=automatic_judge)
    if client_mode_error(row.get("client_mode", DEFAULT_CLIENT_MODE), row) is not None:
        return {"deterministic": [], "judged": [], "verdict": checks.UNKNOWN, "recall": recall, "reply": reply}
    deterministic = check_row(key, row)
    judged = judge_row(case, key, row, model=judge_model, executable=executable, scratch=scratch, answer=answers.get("capture"), automatic_judge=automatic_judge)
    return {
        "deterministic": [o.__dict__ for o in deterministic],
        "judged": [o.__dict__ for o in judged],
        "verdict": checks.verdict(None, deterministic, judged),
        "recall": recall,
        "reply": reply,
    }


def reply_ready(row: dict) -> bool:
    """Whether the run has a final reply to judge: a run that failed, or recorded none, has nothing to read."""
    replies = row.get("replies")
    return client_mode_error(row.get("client_mode", DEFAULT_CLIENT_MODE), row) is None and isinstance(replies, list) and bool(replies) and bool(replies[-1])


def native_views(case: Case, key: dict, row: dict, reply_key: ReplyKey | None = None) -> dict[str, tuple[str, tuple[dict, ...]]]:
    """Only stages that need semantic judgments; transport failures retain their deterministic unknown state."""
    views = {}
    if client_mode_error(row.get("client_mode", DEFAULT_CLIENT_MODE), row) is None and material_changes(row["observed"]):
        views["capture"] = (judge_prompt(judge_view(case, key, row)), CRITERIA)
    if reply_key is not None and reply_ready(row):
        reference, criteria = reply_key
        views[REPLY_STAGE] = (judge_prompt(reply_view(person_turns(case), reference, row), criteria), criteria)
    status, pages = recall_evidence(row, key)
    if row.get("recall_enabled") and status == checks.PASS:
        views["recall"] = (judge_prompt(recall_view(key, row, pages), RECALL_CRITERIA), RECALL_CRITERIA)
    return views


def run_identity(row: dict) -> tuple:
    """Historical session-close records belong to plugin mode; mode is part of run identity."""
    return (*(row[name] for name in ("scenario", "repeat", "model", "arm")), row.get("client_mode", DEFAULT_CLIENT_MODE))


def prepare_native(runs: Sequence[Path], *, out: Path, case_dir: Path | None = None) -> int:
    """Export blind prompts separately from the run mapping; start no model."""
    cases = {c.id: c for c in load_cases("all", case_dir=case_dir)}
    rows, _replaced = read_rows(runs, identity=run_identity)
    selected = [cases[sid] for sid in dict.fromkeys(r["scenario"] for r in rows)]
    keys = refuse_unkeyed(selected)
    # The views never carry this key; reading it here stops a malformed calls.json before any judge is paid for.
    read_call_keys(selected)
    reply_keys = read_reply_keys(selected)
    items, mapping = [], {}
    for row in rows:
        for stage, (prompt, criteria) in native_views(cases[row["scenario"]], keys[row["scenario"]], row, reply_keys[row["scenario"]]).items():
            item_id = uuid.uuid4().hex
            items.append({"id": item_id, "prompt": prompt, "answer_schema": judge.answer_schema(criteria)})
            mapping[item_id] = {
                "run": list(run_identity(row)),
                "stage": stage,
                "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            }
    random.SystemRandom().shuffle(items)
    (out / "private").mkdir(parents=True, exist_ok=True)
    (out / "judge-views.jsonl").write_text("".join(json.dumps(item) + "\n" for item in items), encoding="utf-8")
    (out / "private" / "judge-map.json").write_text(json.dumps(mapping, indent=2) + "\n", encoding="utf-8")
    return len(items)


def read_native(path: Path, mapping_path: Path) -> tuple[dict, dict]:
    """Missing, malformed and duplicate judgments supply no answer and never select an automatic judge."""
    try:
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        mapping = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        lines = []
    answers = {}
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        item_id = item["id"]
        answers[item_id] = None if item_id in answers else item
    return mapping if isinstance(mapping, dict) else {}, answers


def valid_answer(item: object, criteria: tuple[dict, ...]) -> dict | None:
    """The judge's structured answer in one judgments line, or None when it is missing or not the rubric's object."""
    answer = judge.parse_answer(json.dumps(item), criteria)
    return answer if Draft202012Validator(judge.answer_schema(criteria)).is_valid(answer) else None


def native_answers(case: Case, key: dict, row: dict, mapping: dict, judgments: dict, reply_key: ReplyKey | None = None) -> dict:
    answers = {}
    identity = list(run_identity(row))
    # Four-field native maps predate client modes and describe plugin runs only.
    compatible = (identity, identity[:-1]) if identity[-1] == DEFAULT_CLIENT_MODE else (identity,)
    for stage, (prompt, criteria) in native_views(case, key, row, reply_key).items():
        # Bind an answer to the exact evidence and rubric; stale imports become unknown instead of scoring another run.
        matches = [item_id for item_id, item in mapping.items() if isinstance(item, dict)
                   and item.get("run") in compatible and item.get("stage") == stage
                   and item.get("prompt_sha256") == hashlib.sha256(prompt.encode()).hexdigest()]
        item = judgments.get(matches[0]) if len(matches) == 1 else None
        answers[stage] = valid_answer(item, criteria)
    return answers


def score_all(runs: Sequence[Path], *, out: Path, judge_model: str = "opus", judgments: Path | None = None, automatic_judge: bool = False, case_dir: Path | None = None) -> list[dict]:
    cases = {c.id: c for c in load_cases("all", case_dir=case_dir)}
    rows, _replaced = read_rows(runs, identity=run_identity)
    selected = [cases[sid] for sid in dict.fromkeys(r["scenario"] for r in rows)]
    keys = refuse_unkeyed(selected)
    call_keys = read_call_keys(selected)
    reply_keys = read_reply_keys(selected)
    out.mkdir(parents=True, exist_ok=True)
    scratch = out / "judge-cwd"
    scratch.mkdir(exist_ok=True)
    executable = discover_agent_envelope().executable if automatic_judge else None
    mapping, imported = read_native(judgments, out / "private" / "judge-map.json") if judgments is not None else ({}, {})
    scored = []
    with (out / "scores.jsonl").open("w", encoding="utf-8") as sink:
        for row in rows:
            case = cases[row["scenario"]]
            key = keys[case.id]
            mode = row.get("client_mode", DEFAULT_CLIENT_MODE)
            capture_error = client_mode_error(mode, row)
            recall_error = (row.get("fresh") or {}).get("error")
            if mode in HOOKLESS_MODES and row.get("recall_enabled"):
                recall_error = capture_error or client_mode_error(mode, row.get("fresh") or {})
            answers = native_answers(case, key, row, mapping, imported, reply_keys[case.id]) if not automatic_judge else None
            result = score_row(case, key, row, judge_model=judge_model, executable=executable, scratch=scratch, answers=answers, automatic_judge=automatic_judge, reply_key=reply_keys[case.id])
            entry = {
                k: row[k]
                for k in ("scenario", "repeat", "model", "arm", "error", "cost_usd", "warming_replies")
                if k in row
            } | {
                "client_mode": mode,
                "error": capture_error,
                "hook_invocations": row.get("hook_invocations"),
                "hook_starts": row.get("hook_starts"),
                "fresh_hook_invocations": (row.get("fresh") or {}).get("hook_invocations"),
                "fresh_hook_starts": (row.get("fresh") or {}).get("hook_starts"),
                "order": (row.get("observed") or {}).get("order"),
                "restraint_case": not key["must_change"],
                "recap_rule": key["recap"],
                "evidence_rule": key.get("evidence"),
                "recap_produced": bool((row.get("observed") or {}).get("recaps")) if capture_error is None else None,
                "reads": read_outcomes(case, call_keys[case.id], row, capture_error),
                "recall_enabled": row.get("recall_enabled", False),
                "recall_error": recall_error,
                "recall_cost_usd": (row.get("fresh") or {}).get("cost_usd"),
            } | result
            sink.write(json.dumps(entry) + "\n")
            sink.flush()
            scored.append(entry)
    shutil.rmtree(scratch, ignore_errors=True)
    return scored


def measures(row: dict, reply_ids: Sequence[str] = ()) -> dict[str, str]:
    """Each measure keeps its own applicability and unknown state. `reply_ids` are the rubric criteria of the reply
    judge across the report's runs; a run that the judge did not read has none of them, so each is `not_scored` for it."""
    outcomes = {o["check"]: checks.Outcome(**o) for o in row["deterministic"] + row["judged"]}

    def joined(names: tuple[str, ...]) -> str:
        if row["error"] is not None or any(name not in outcomes for name in names):
            return checks.UNKNOWN
        return checks.verdict(None, [outcomes[name] for name in names], [])

    result = {
        "canonical correctness": checks.NOT_APPLICABLE if row["restraint_case"] else joined(("must_change", "J1", "J3")),
        "restraint": joined(("must_not_change", "new_pages", "J2")) if row["restraint_case"] else checks.NOT_APPLICABLE,
        "citation adherence": outcomes["recap_cited"].verdict if "recap_cited" in outcomes else checks.UNKNOWN,
        "fresh recall": row["recall"]["verdict"],
        # A scored row from before the call-log key existed has no `reads`: it was never scored on its calls.
        "pages read": (row.get("reads") or {}).get("must_read", {}).get("verdict", NOT_SCORED),
        "linked skill opened": (row.get("reads") or {}).get("linked_skill", {}).get("verdict", NOT_SCORED),
        "evidence custody": (
            checks.NOT_APPLICABLE if row.get("evidence_rule") is None else joined((EVIDENCE_CHECKS[row["evidence_rule"]],))
        ),
    }
    replied = {o["check"]: o["verdict"] for o in (row.get("reply") or {}).get("judged", [])}
    for criterion in reply_ids:
        result[f"reply {criterion}"] = replied.get(criterion, NOT_SCORED)
    for rule in RECAP_RULES:
        result[f"recap production ({rule})"] = (
            checks.NOT_APPLICABLE if row["recap_rule"] != rule
            else checks.UNKNOWN if row["recap_produced"] is None
            else checks.PASS if row["recap_produced"] else checks.FAIL
        )
    return result


def tally(verdicts: list[str]) -> str:
    """Passes over known runs, with unknown runs counted apart; a measure no run was scored on says why."""
    passed = verdicts.count(checks.PASS)
    known = passed + verdicts.count(checks.FAIL)
    unknown = verdicts.count(checks.UNKNOWN)
    parts = ([f"{passed}/{known}"] if known else []) + ([f"{unknown} unknown"] if unknown else [])
    return ", ".join(parts) or ("not scored" if NOT_SCORED in verdicts else "not applicable")


def reads_section(measured: list[tuple[dict, dict[str, str]]], arms: Sequence[str], modes: Sequence[str]) -> list[str]:
    """The call-log measures of each case and arm, and each arm's linked-skill open rate as a number."""
    lines = [
        "",
        "Pages read, from the recorded call log. A search hit or a recalled item is not a read. A case without a calls.json key is not scored, never 0;",
        "a case that names no linked skill is not applicable to the linked skill.",
        "",
        "| client mode | model | case | arm | runs | runs that read every must-read page | runs that opened the linked skill | must-read pages left unread |",
        "|---|---|---|---|---|---|---|---|",
    ]
    cells: dict[tuple, list[tuple[dict, dict[str, str]]]] = defaultdict(list)
    for row, values in measured:
        cells[(row.get("client_mode", DEFAULT_CLIENT_MODE), row["model"], row["scenario"], row["arm"])].append((row, values))
    for (mode, model, case, arm), group in sorted(cells.items()):
        must = [values["pages read"] for _row, values in group]
        unread = sorted({path for row, _values in group for path in (row.get("reads") or {}).get("unread", [])})
        shown = ", ".join(unread) if unread else "none" if checks.PASS in must else "-"
        lines.append(
            f"| {mode} | {model} | {case} | {arm} | {len(group)} | {tally(must)} | "
            f"{tally([values['linked skill opened'] for _row, values in group])} | {shown} |"
        )
    lines += [
        "",
        "Linked-skill open rate: runs that opened the linked skill over runs with a readable call log, on cases that name one.",
        "Unknown, not applicable and not scored runs stay out of the denominator and are counted apart.",
        "",
    ]
    for mode in modes:
        for arm in arms:
            verdicts = [values["linked skill opened"] for row, values in measured if row["arm"] == arm and row.get("client_mode", DEFAULT_CLIENT_MODE) == mode]
            opened, known = verdicts.count(checks.PASS), verdicts.count(checks.PASS) + verdicts.count(checks.FAIL)
            rate = f"{opened}/{known} ({100 * opened / known:.0f}%)" if known else "no scored run"
            lines.append(
                f"- {mode}, {arm}: {rate}; {verdicts.count(checks.UNKNOWN)} unknown, "
                f"{verdicts.count(checks.NOT_APPLICABLE)} not applicable, {verdicts.count(NOT_SCORED)} not scored."
            )
    return lines


def build_report(scored: list[dict], *, baseline: str, candidate: str) -> str:
    """Separate denominators; average paired repetitions within each case before resampling cases."""
    arms = (baseline, candidate)
    selected = [row for row in scored if row["arm"] in arms]
    cells: dict[tuple, list[dict]] = defaultdict(list)
    for row in selected:
        cells[(row.get("client_mode", DEFAULT_CLIENT_MODE), row["model"], row["scenario"], row["arm"])].append(row)
    lines = [
        "| client mode | model | case | arm | runs | pass | fail | unknown |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for (mode, model, case, arm), rows in sorted(cells.items()):
        verdicts = [row["verdict"] for row in rows]
        lines.append(
            f"| {mode} | {model} | {case} | {arm} | {len(rows)} | {verdicts.count(checks.PASS)} | "
            f"{verdicts.count(checks.FAIL)} | {verdicts.count(checks.UNKNOWN)} |"
        )
    injects = sorted({row.get("hook_inject", DEFAULT_HOOK_INJECT) for row in selected})
    lines += [
        "",
        f"Retrieve hook inject mode: {', '.join(injects)}.",
        "Each measure reports passes/known runs, unknown runs and inapplicable runs separately.",
        "Canonical correctness covers cases that owe an update; restraint covers cases that owe no update.",
        "For recap production, pass means a recap exists; production on a forbidden case is unwanted.",
        "Fresh recall includes every input-enabled probe, regardless of capture success.",
        "Pages read and linked skill opened read the call log against an optional calls.json key; a run of a case without one is not scored, which is neither a pass nor a failure.",
        "Each reply measure is one criterion of the case folder's rubric, judged on every reply and the call trace against the case's marks reference; a case without a marks file is not scored.",
        "",
        "| client mode | measure | arm | pass/known | unknown | not applicable | not scored |",
        "|---|---|---|---|---|---|---|",
    ]
    reply_ids = list(dict.fromkeys(o["check"] for row in selected for o in (row.get("reply") or {}).get("judged", [])))
    measured = [(row, measures(row, reply_ids)) for row in selected]
    names = list(measures(selected[0], reply_ids)) if selected else []
    modes = sorted({row.get("client_mode", DEFAULT_CLIENT_MODE) for row in selected})
    for mode in modes:
        for name in names:
            for arm in arms:
                verdicts = [values[name] for row, values in measured if row["arm"] == arm and row.get("client_mode", DEFAULT_CLIENT_MODE) == mode]
                passed = verdicts.count(checks.PASS)
                known = passed + verdicts.count(checks.FAIL)
                lines.append(
                    f"| {mode} | {name} | {arm} | {passed}/{known} | {verdicts.count(checks.UNKNOWN)} | "
                    f"{verdicts.count(checks.NOT_APPLICABLE)} | {verdicts.count(NOT_SCORED)} |"
                )
    lines += reads_section(measured, arms, modes)
    lines += [
        "",
        "Differences are candidate minus baseline. Repeats and models are averaged within each case; the 95% bootstrap resamples cases.",
        "Intervals that include zero mean no change. Unknown pairs are excluded and counted.",
    ]
    for mode in modes:
        for name in names:
            clusters: dict[tuple, dict] = defaultdict(dict)
            for row, values in measured:
                if row.get("client_mode", DEFAULT_CLIENT_MODE) != mode:
                    continue
                clusters[(row["scenario"], row["model"], row["repeat"])][row["arm"]] = values[name]
            by_case: dict[str, list[tuple[float, float]]] = defaultdict(list)
            unknown = 0
            for (case, _model, _repeat), values in clusters.items():
                pair = (values.get(baseline), values.get(candidate))
                if all(value in (checks.NOT_APPLICABLE, NOT_SCORED) for value in pair):
                    continue
                if any(value not in (checks.PASS, checks.FAIL) for value in pair):
                    unknown += 1
                else:
                    by_case[case].append((float(pair[0] == checks.PASS), float(pair[1] == checks.PASS)))
            pairs = [
                (sum(pair[0] for pair in values) / len(values), sum(pair[1] for pair in values) / len(values))
                for values in by_case.values()
            ]
            if not pairs:
                lines.append(f"\n{mode} {name}: no complete paired case; {unknown} pair(s) unknown.")
                continue
            low, high = paired_interval(pairs)
            mean = sum(c - b for b, c in pairs) / len(pairs)
            conclusion = "no change" if low <= 0 <= high else "difference excludes zero"
            lines.append(
                f"\n{mode} {name}: {len(pairs)} paired case(s), difference {mean:+.2f} "
                f"(95% interval {low:+.2f} to {high:+.2f}; {conclusion}); {unknown} pair(s) unknown."
            )
    return "\n".join(lines) + "\n"

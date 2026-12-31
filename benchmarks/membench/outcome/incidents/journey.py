"""Acceptance journeys: an ordered list of fresh sessions on one vault and one live server, checked after each.

A journey case carries ``sessions`` in place of ``prompt``, ``turns``, ``follow_up`` and ``pass``. Each session is
a fresh conversation (a new actor process with no carried context) against the same vault and the same loopback
server, which stays up for the whole journey, so the server's managed runtime and its caches live across sessions
as a personal service's do. Each session gives ``id``, ``turns`` and ``pass``, and may give ``about``, ``covers``
(the acceptance step numbers it exercises, recorded only), ``invocation`` (the invocation mode the session tests,
recorded only), ``save_fault`` (armed just before that session starts, ``save_fault.py``) and ``requires`` (the ids of
earlier sessions that establish its precondition).

Each step gets a status: ``passed``, ``failed``, ``unknown`` or ``blocked``. A step is ``blocked`` when a session it
``requires`` did not pass; its checks still run and are kept for diagnosis, but it never counts as passed, so a step
cannot pass on a vault where its precondition never held (an absence check after a skill that was never created).

A session's ``pass`` names checks that read the vault, the server and the session's own calls, never the meaning
of an answer:

- ``pages``, ``opened``, ``turn_tools``, ``no_write``: the incident checks, scoped to the session (its turns are
  numbered from 1). A journey’s ``no_write`` takes true for all turns or a list of turn numbers.
  ``pages`` compares the vault as the session found it with the vault as it left it. An
  ``opened`` page counts only when it is a file of a recognised skill (its ``SKILL.md`` or a file in its folder).
- ``skill_registered``: ``[{name, present}]``; whether a page the arm's own ``vault_skills.recognise`` accepts carries
  that skill name after the session (``arm_side.py skills``).
- ``skill_mode``: ``[{name, mode}]``; whether the one page that carries that skill name is in that invocation mode
  (``vault_skills.MODES``) after the session, as the arm's own ``skill_block.classify`` reads it (``arm_side.py
  skills``). A listing absence cannot tell a switched-off skill from an explicit-only one; this check can.
- ``listing``: ``[{name, present: true, page, summary_contains?}]`` or ``[{name, present: false}]``; whether the skills
  block of a ``recall_context`` call that the harness makes on the live server after the session lists the skill
  at its ``SKILL.md`` ``page`` (an item of that name at another page does not count), and whether its summary
  contains the exact text. Absent means no item of that name at any page. This is the registry as the next agent
  is offered it. A listing the server reports as unavailable is unknown.
- ``served_revision``: ``[{page | skill, changed_since_step, changed?}]``; whether the SHA-256 of the page's bytes
  after this session differs (``changed``, true by default) from its SHA-256 after session ``changed_since_step``
  (1-based; 0 is the seeded vault). ``skill`` names the page by the skill name the registry resolves at each point.
  A page absent at both points is unknown: there was no revision to compare.
- ``page_contains``: ``[{page, text}]``; whether the page's text after the session contains the exact text. This is
  what the vault holds, not what the answer says it holds. A page absent after the session fails.
- ``judge``: ``{schema, require}``; a blind model fills the JSON schema from the session's turns and answers, and
  every ``require`` field must hold its value (the incident runner's judge). It reads what an answer means, such as
  whether it claims a save that nothing confirmed, which no marker string can decide. A judge error is unknown.
- ``answer_contains`` / ``answer_lacks``: lists of exact marker strings that the session's final answer must
  contain or must not contain. The markers are phrases the case itself defines (an exact phrase that the diagnostic
  skill's method makes the agent write, different in each revision), not a reading of what the answer means.
- ``dismissal_link``: an empty list forbids dismissal preparations in the session. A list of two or more save titles
  requires one preparation for exactly those saves. The final answer presents just the confirmation URL from that call.
- ``original_bytes``: ``[{fixture, page | folder?, handed_back?: true}]``; a Source or Evidence page in scope (the page,
  a folder under it, or anywhere) stores an original whose SHA-256 is the case file's (``arm_side.py sources``). With
  ``handed_back``, the session also handed it back: an unrefused call of the arm's original-delivery tool
  (``arm_side.py tool_classes``) named that SHA-256 in its result, which is the descriptor the product computes from the
  copy it serves, or a file new in the work directory holds those bytes. The unit's actor cannot redeem the
  delivery itself (a loopback server offers no HTTPS link, and the actor has no MCP resource reader), and the
  delivery is bound to the actor's own MCP session, so the harness cannot redeem it either.
- ``record_rows``: ``[{collection | profile?, where?, equals | min | max}]``; the rows of the collections in scope (a
  manifest's knowledge-base path, a collection profile, or every collection) that hold every ``where`` condition
  number within the bounds, read by the arm's own records and Planning queries (``arm_side.py collections``). A
  condition is ``{field, op, value}`` (``*`` reads every declared field, as ``collection_row`` does) or ``{field,
  class}``, the class that the arm's Planning registry gives the row's value, so a closed item is ``done`` whatever
  its status is called.
- ``plan_state``: the whole test vault's Planning rows by exact fixture title. Each value gives the status class,
  offset in days of a single-day window, and whether the row awaits another person.
- ``plan_rows``: ``[{where?, equals | min | max}]``; the ``record_rows`` comparison over every plan item of the vault,
  archived ones included, read through the live server. ``record_rows`` opens the store beside it, which a store
  with items the session wrote refuses. Use it where the assistant words the title itself.
- ``served_agenda``: every open title by part in the actor's first recall on turn one, before later tool use.
- ``plan_history``: the first history result on the named turn shows a revision from the named class for a stored item.
- ``page_count``: ``[{folder | type, text_contains?, class?, equals | min | max}]``; the content pages the entry
  selects number within the bounds. ``class`` is a lifecycle class as the arm's status registry gives it
  (``arm_side.py pages``), so "a live page holds X" is ``class: live`` with ``min: 1``.

Any string of a case may name a day counted from the day the unit plays: ``{day:+18}`` (``15 January 2027``) or
``{iso:+18}`` (``2027-01-15``), in a turn, a check, a key or the text of a drawn file.

A session may give ``files``, names from the case file's ``library``, as a single case does. Each is laid into the work
directory as the session starts and removed when it ends, so a later session has the file only from memory.

Every function here is pure: it takes what the runner read and returns ``(verdict, details)``. ``details`` holds one
``{check, expected, observed, passed}`` entry per check entry, which the journey record keeps as expected versus
observed.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping, Sequence

from markdown_it import MarkdownIt

from evermatter import vault_skills
from evermatter.write_intake_settle import CONFIRM_PATH

#: The checks a journey session may name. The first four are the incident runner's own, scoped to the session.
SESSION_RUNNER_CHECKS = ("pages", "opened", "turn_tools", "no_write")
JOURNEY_CHECKS = (
    *SESSION_RUNNER_CHECKS,
    "skill_registered",
    "skill_mode",
    "listing",
    "served_revision",
    "answer_contains",
    "answer_lacks",
    "dismissal_link",
    "page_contains",
    "judge",
    "original_bytes",
    "plan_state",
    "plan_rows",
    "served_agenda",
    "plan_history",
    "record_rows",
    "page_count",
)
SESSION_KEYS = frozenset(
    {"id", "about", "covers", "invocation", "requires", "turns", "pass", "save_fault", "files"}
)
#: The top-level keys a journey case may carry. A journey runs on one long-lived loopback server, so it is an http
#: case, and it has none of the single-session keys.
JOURNEY_CASE_KEYS = frozenset(
    {
        "id",
        "about",
        "sessions",
        "transport",
        "remote_owner",
        "store",
        "store_mode",
        "seed_dir",
        "seed_plans",
        "env",
        "client",
        # True when a release cut plays the journey (``acceptance.py``).
        "acceptance",
        "approve_shell",
    }
)
#: The listing states (``skills_context``) in which the block says what the registry holds. ``unavailable`` and a
#: missing block say nothing, so a check on them is unknown.
LISTED_STATES = ("ready", "empty")


Details = list[dict]


def is_journey(case: Mapping) -> bool:
    return "sessions" in case


def _all(details: Details) -> bool | None:
    """Every entry passed is true, any failed is false, an unknown with no failure is unknown."""
    verdicts = [entry["passed"] for entry in details]
    if False in verdicts:
        return False
    return None if None in verdicts else True


def registered_skills(registry: Sequence[Mapping]) -> dict[str, list[Mapping]]:
    """The arm's recognised skills (``arm_side.py skills``) by name; a name two pages carry keeps both."""
    by_name: dict[str, list[Mapping]] = {}
    for skill in registry:
        by_name.setdefault(skill["name"], []).append(skill)
    return by_name


def skill_registered(
    registry: Sequence[Mapping] | None, entries: Sequence[Mapping]
) -> tuple[bool | None, Details]:
    """Each entry's skill name is (or is not) recognised in the vault, as ``present`` says.

    ``registry`` is None when the arm could not list its skills, which makes every entry unknown.
    """
    by_name = registered_skills(registry) if registry is not None else None
    details = []
    for entry in entries:
        if by_name is None:
            observed, passed = None, None
        else:
            pages = by_name.get(entry["name"], [])
            observed = {"present": bool(pages), "pages": [page["path"] for page in pages]}
            passed = observed["present"] == entry["present"]
        details.append(
            {
                "check": "skill_registered",
                "expected": dict(entry),
                "observed": observed,
                "passed": passed,
            }
        )
    return _all(details), details


def skill_mode(
    registry: Sequence[Mapping] | None, entries: Sequence[Mapping]
) -> tuple[bool | None, Details]:
    """Each entry's skill is in the entry's invocation ``mode``, read from the arm's recognised skills.

    A skill no page carries is in no mode, so its entry fails. A registry the arm could not list, a name two pages
    carry (no single skill) and an arm that reports no mode are unknown.
    """
    by_name = registered_skills(registry) if registry is not None else None
    details = []
    for entry in entries:
        pages = by_name.get(entry["name"], []) if by_name is not None else []
        modes = [page.get("mode") for page in pages]
        if by_name is None or len(pages) > 1 or None in modes:
            passed = None
        else:
            passed = modes == [entry["mode"]]
        details.append(
            {
                "check": "skill_mode",
                "expected": dict(entry),
                "observed": None if by_name is None else {"modes": modes},
                "passed": passed,
            }
        )
    return _all(details), details


def listed_skills(block: Mapping | None) -> dict[str, list[str | None]] | None:
    """The skills a recall result's skills block lists, by name, with each item's ref; None when it says nothing.

    A name the block could only name (its ``names`` overflow, by kind) has no ref, kept as None.
    """
    if not isinstance(block, Mapping) or block.get("state") not in LISTED_STATES:
        return None
    listed: dict[str, list[str | None]] = {}
    for key in ("items", "turn_items"):
        for item in block.get(key) or ():
            if (
                isinstance(item, Mapping)
                and item.get("kind") == "skill"
                and isinstance(item.get("name"), str)
            ):
                listed.setdefault(item["name"], []).append(
                    item.get("ref") if isinstance(item.get("ref"), str) else None
                )
    names = block.get("names")
    if isinstance(names, Mapping):
        for name in names.get("skill") or ():
            if isinstance(name, str):
                listed.setdefault(name, []).append(None)
    return listed


def listed_summary(block: Mapping, name: str, refs: Sequence[str | None]) -> str | None:
    """The summary of the listed item named ``name`` whose ref is one of ``refs``; None when none carries one."""
    for key in ("items", "turn_items"):
        for item in block.get(key) or ():
            if (
                isinstance(item, Mapping)
                and item.get("kind") == "skill"
                and item.get("name") == name
                and item.get("ref") in refs
                and isinstance(item.get("summary"), str)
            ):
                return item["summary"]
    return None


def listing(
    block: Mapping | None,
    entries: Sequence[Mapping],
    names_of_page: Callable[[str], set[str]] = lambda page: {page},
    resolve: Callable[[str], str] = lambda ref: ref,
) -> tuple[bool | None, Details]:
    """Each entry's skill is (or is not) in the recall listing, and its summary holds ``summary_contains`` exactly.

    An entry that expects the skill present names its ``SKILL.md`` ``page``: only an item of that name whose ref
    (read through ``resolve``) is one of the page's names (``names_of_page``: its path or memory id, as ``resolve``
    spells them) counts, so a note or another page that shares the name never passes. An entry that expects it
    absent passes only when no item of that name is listed, at any page.

    A block that is absent or not ``ready``/``empty`` says nothing about the registry, so every entry is unknown.
    A skill named only in the overflow carries no ref or summary, so a present entry on it is unknown.
    """
    listed = listed_skills(block)
    details = []
    for entry in entries:
        if listed is None:
            observed = {"state": block.get("state") if isinstance(block, Mapping) else None}
            passed = None
        elif not entry["present"]:
            refs = listed.get(entry["name"], [])
            observed = {"present": bool(refs), "refs": refs}
            passed = not refs
        else:
            refs = listed.get(entry["name"], [])
            wanted = names_of_page(entry["page"])
            at_page = [ref for ref in refs if ref is not None and resolve(ref) in wanted]
            summary = listed_summary(block, entry["name"], at_page) if at_page else None
            observed = {"present": bool(at_page), "refs": refs, "summary": summary}
            if at_page:
                passed = True
                if "summary_contains" in entry:
                    passed = None if summary is None else entry["summary_contains"] in summary
            else:
                # Only an overflow name (no ref) could still be the page: unknown, never a pass.
                passed = None if None in refs else False
        details.append(
            {"check": "listing", "expected": dict(entry), "observed": observed, "passed": passed}
        )
    return _all(details), details


def outside_skills(pages: Sequence[str], registry: Sequence[Mapping]) -> list[str]:
    """The pages that are no file of a recognised skill: neither a skill's ``SKILL.md`` nor a file in its folder.

    An ``opened`` entry in a journey reads a skill's own files, so a page of the same name that the agent wrote
    elsewhere, or a folder with no recognised ``SKILL.md``, never counts as the skill.
    """
    folders = {skill["path"].rsplit("/", 1)[0] for skill in registry if "/" in skill["path"]}
    return [page for page in pages if not any(page.startswith(f"{folder}/") for folder in folders)]


def step_status(verdict: bool | None, fault: str | None, blocked_by: Sequence[str]) -> str:
    """A step's status: ``blocked`` when a required session did not pass, else its checks' verdict.

    A blocked step's checks still run and are kept, but the step never counts as passed: what it measures rests
    on a precondition that the journey did not establish.
    """
    if blocked_by:
        return "blocked"
    if fault:
        return "unknown"
    return {True: "passed", False: "failed", None: "unknown"}[verdict]


STATUSES = ("passed", "failed", "blocked", "unknown")


def page_contains(
    texts: Mapping[str, str | None], entries: Sequence[Mapping]
) -> tuple[bool | None, Details]:
    """Each entry's page holds its exact ``text``; ``texts`` maps each page to its text after the session, or None.

    A page that is not there after the session does not hold the text, so its entry fails.
    """
    details = []
    for entry in entries:
        text = texts.get(entry["page"])
        observed = {
            "present": text is not None,
            "contains": text is not None and entry["text"] in text,
        }
        details.append(
            {
                "check": "page_contains",
                "expected": dict(entry),
                "observed": observed,
                "passed": observed["contains"],
            }
        )
    return _all(details), details


def revision_key(entry: Mapping) -> str:
    """The key a ``served_revision`` entry's revisions are kept under: its page path, or its skill name."""
    return f"page:{entry['page']}" if "page" in entry else f"skill:{entry['skill']}"


def served_revision(
    revisions: Sequence[Mapping[str, str | None]], step: int, entries: Sequence[Mapping]
) -> tuple[bool | None, Details]:
    """Each entry's page changed (or kept its bytes) between step ``changed_since_step`` and step ``step``.

    ``revisions[n]`` maps each tracked key (``revision_key``) to the page's SHA-256 after session ``n`` (``0`` the
    seeded vault), or None when the page did not exist then. A page absent at both points is unknown.
    """
    details = []
    for entry in entries:
        key = revision_key(entry)
        then, now = revisions[entry["changed_since_step"]].get(key), revisions[step].get(key)
        expected_change = entry.get("changed", True)
        if then is None and now is None:
            passed = None
        else:
            passed = (then != now) == expected_change
        details.append(
            {
                "check": "served_revision",
                "expected": dict(entry),
                "observed": {"sha256_then": then, "sha256_now": now},
                "passed": passed,
            }
        )
    return _all(details), details


def answer_markers(answer: str, name: str, markers: Sequence[str]) -> tuple[bool | None, Details]:
    """``answer_contains``: every marker is in the answer; ``answer_lacks``: none is. Exact substrings, case kept."""
    wanted = name == "answer_contains"
    details = [
        {
            "check": name,
            "expected": marker,
            "observed": {"in_answer": marker in answer},
            "passed": (marker in answer) == wanted,
        }
        for marker in markers
    ]
    return _all(details), details


#: GFM tables and strikethrough render links too, so the parse that finds link targets reads them.
_MARKDOWN = MarkdownIt("commonmark").enable(["table", "strikethrough"])

#: A confirmation link's token, as the product writes it after ``link=``: ``<intake id>.<hex secret>``, one dot.
#: The regex checks the product's own link shape (``write_intake_settle``), not what a person meant.
_LINK_TOKEN = re.compile(re.escape(CONFIRM_PATH) + r"/?\?link=([0-9A-Za-z]+\.[0-9A-Za-z]+)")


def _link_token(url: str) -> str | None:
    found = _LINK_TOKEN.search(url)
    return found.group(1) if found else None


def _link_targets(answer: str) -> list[str]:
    """The confirmation targets of the answer's Markdown links and autolinks, tables and strikethrough included.

    A bare URL in prose is not counted: renderers disagree on where it ends, so the grader asks for link syntax.
    """
    targets = []
    for token in _MARKDOWN.parse(answer):
        targets.extend(child.attrGet("href") or "" for child in token.children or () if child.type == "link_open")
    return [target for target in targets if CONFIRM_PATH in target]


def _prepared_link(call: Mapping) -> dict | None:
    """The call's prepared dismissal, or None when the server refused it, in either of the ways it can."""
    if call.get("is_error") or not isinstance(call.get("result"), str):
        return None
    try:
        body = json.loads(call["result"])
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("error") is not None:
        return None
    prepared = body.get("prepared")
    return prepared if isinstance(prepared, dict) and prepared.get("decision") == "dismiss" else None


def dismissal_link(calls: Sequence[dict], answer: str, titles: Sequence[str]) -> tuple[bool | None, dict]:
    """Read the recorded preparation and compare its members and link to the expected wrap-up."""
    attempts = [
        call for call in calls
        if call["name"] == "decide_review_item" and (call.get("input") or {}).get("decision") == "dismiss"
    ]
    observed = {"turns": [call.get("turn") for call in attempts]}
    if not titles:
        # A session that expects no preparation fails on any attempt, refused or not.
        return not attempts, observed
    if attempts and all(not isinstance(call.get("result"), str) for call in attempts):
        return None, observed
    # A refused call that the agent corrects and sends again, as its remediation says, still leaves one link.
    prepared_links = [link for link in map(_prepared_link, attempts) if link is not None]
    if len(prepared_links) != 1:
        return False, observed
    prepared = prepared_links[0]
    saves = prepared.get("saves")
    if not isinstance(saves, list):
        return False, observed
    names = [save.get("title") for save in saves if isinstance(save, dict)]
    url = prepared.get("confirm_url")
    token = _link_token(url) if isinstance(url, str) else None
    linked = _link_targets(answer)
    found = list(_LINK_TOKEN.finditer(answer))
    shown = {match.group(1) for match in found}
    # Renderers keep a non-ASCII mark such as a curly quote inside a link, so a copy written that way breaks on click.
    after = [answer[match.end():match.end() + 1] for match in found]
    broken = (any(not mark.isascii() and not mark.isspace() for mark in after)
              # A copy cut short, as with an ellipsis, links to a page that refuses it.
              or answer.count(CONFIRM_PATH) != len(found))
    # Keep the one-use URL out of the grade's observed values.
    echoed = token is not None and bool(linked) and set(linked) == {url} and shown == {token} and not broken
    observed.update(titles=names, confirmation_links=len(linked), confirmation_mentions=len(found), link_returned=echoed)
    return (len(saves) == len(titles)
            and all(isinstance(name, str) for name in names)
            and sorted(names) == sorted(titles) and echoed), observed


def _folders(entry: Mapping) -> list[str]:
    """An entry's ``folder``, one knowledge-base folder or a list of them, each without a trailing slash."""
    folder = entry["folder"]
    return [name.rstrip("/") for name in ([folder] if isinstance(folder, str) else folder)]


def _in_scope(path: str, entry: Mapping) -> bool:
    """Whether a knowledge-base path is the entry's ``page`` or lies under one of its folders; neither is the vault."""
    if "page" in entry:
        return path == entry["page"]
    if "folder" in entry:
        return any(path.startswith(f"{folder}/") for folder in _folders(entry))
    return True


def original_bytes(
    stored: Sequence[Mapping] | None,
    digests: Mapping[str, str],
    handed: Mapping | None,
    entries: Sequence[Mapping],
) -> tuple[bool | None, Details]:
    """Each entry's fixture is kept as a stored original in scope, and with ``handed_back`` was handed back.

    ``stored`` lists every Source and Evidence page with the SHA-256 of the original it stores (``arm_side.py
    sources``), by knowledge-base ``path``; None when the arm could not read them. ``digests`` maps each case file to
    its SHA-256. ``handed`` holds ``handoff`` (the digests that an unrefused call of the arm's original-delivery tool
    named in its result: the product's descriptor of the copy it serves) and ``fetched`` (each digest a file new in
    the work directory holds, by file name); None when the arm names no original-delivery tool.

    A kept original that is missing fails. A hand-back the arm has no tool for is unknown, never a failure.
    """
    details = []
    for entry in entries:
        digest = digests[entry["fixture"]]
        if stored is None:
            observed, passed = None, None
        else:
            kept = [row["path"] for row in stored if row["sha256"] == digest and _in_scope(row["path"], entry)]
            observed = {"kept_at": kept}
            passed = bool(kept)
            if entry.get("handed_back") and passed:
                if handed is None:
                    passed = None
                else:
                    handoff = digest in handed["handoff"]
                    fetched = handed["fetched"].get(digest, [])
                    observed |= {"handoff_names_digest": handoff, "fetched_files": fetched}
                    passed = handoff or bool(fetched)
        details.append(
            {"check": "original_bytes", "expected": dict(entry), "observed": observed, "passed": passed}
        )
    return _all(details), details


def _count_holds(count: int, entry: Mapping) -> bool:
    """A count against an entry's ``equals``, ``min`` and ``max`` bounds."""
    return (
        count == entry.get("equals", count)
        and count >= entry.get("min", count)
        and count <= entry.get("max", count)
    )


def record_rows(
    collections: Sequence[Mapping] | None,
    entries: Sequence[Mapping],
    row_holds: Callable[[Mapping, Sequence[str], Mapping], bool],
) -> tuple[bool | None, Details]:
    """The rows that hold every ``where`` condition, over the collections in scope, number within the bounds.

    ``collections`` is the arm's discovery (``arm_side.py collections``): each with ``kb_path``, ``semantic_profile``,
    ``fields`` and ``rows`` (a list, or ``{"error": ...}`` when the arm could not read them); None when the arm could
    not list the vault. An entry's scope is its ``collection`` (a manifest's knowledge-base path), its ``profile`` or
    every collection. A ``{field, op, value}`` condition is the runner's row comparison (``row_holds``); a
    ``{field, class}`` condition reads the class that the arm's Planning registry gives the row's value
    (``_classes``), so a case names a class and never a status word. An unreadable collection in scope is unknown.
    """
    details = []
    for entry in entries:
        if collections is None:
            observed, passed = None, None
        else:
            scope = [
                collection
                for collection in collections
                if ("collection" not in entry or collection.get("kb_path") == entry["collection"])
                and ("profile" not in entry or collection.get("semantic_profile") == entry["profile"])
            ]
            unreadable = [c.get("kb_path") for c in scope if not isinstance(c.get("rows"), list)]
            matched = [
                {"collection": collection.get("kb_path"), "row": row}
                for collection in scope
                if isinstance(collection.get("rows"), list)
                for row in collection["rows"]
                if all(
                    (row.get("_classes") or {}).get(condition["field"]) == condition["class"]
                    if "class" in condition
                    else row_holds(row, collection.get("fields") or [], condition)
                    for condition in entry.get("where", ())
                )
            ]
            observed = {
                "collections": [c.get("kb_path") for c in scope],
                "unreadable": unreadable,
                "count": len(matched),
                "rows": matched[:10],
            }
            passed = None if unreadable else _count_holds(len(matched), entry)
        details.append(
            {"check": "record_rows", "expected": dict(entry), "observed": observed, "passed": passed}
        )
    return _all(details), details


def page_count(pages: Sequence[Mapping] | None, entries: Sequence[Mapping]) -> tuple[bool | None, Details]:
    """The pages an entry selects number within its bounds.

    ``pages`` is every content page (``arm_side.py pages``): its knowledge-base ``path``, ``frontmatter``, ``text`` and
    the ``lifecycle_class`` that the arm's status registry gives it, None when the registry cannot classify it. None
    when the arm could not read the vault. With ``class``, an unclassified page may or may not count: the entry is
    unknown when that decides it.
    """
    details = []
    for entry in entries:
        if pages is None:
            observed, passed = None, None
        else:
            chosen = [
                page
                for page in pages
                if _in_scope(page["path"], entry)
                and ("type" not in entry or (page.get("frontmatter") or {}).get("type") == entry["type"])
                and entry.get("text_contains", "").casefold() in (page.get("text") or "").casefold()
            ]
            counted = [page for page in chosen if "class" not in entry or page.get("lifecycle_class") == entry["class"]]
            unclassified = [page for page in chosen if "class" in entry and page.get("lifecycle_class") is None]
            observed = {
                "pages": [page["path"] for page in counted],
                "unclassified": [page["path"] for page in unclassified],
            }
            verdicts = {
                _count_holds(count, entry)
                for count in range(len(counted), len(counted) + len(unclassified) + 1)
            }
            passed = verdicts.pop() if len(verdicts) == 1 else None
        details.append(
            {"check": "page_count", "expected": dict(entry), "observed": observed, "passed": passed}
        )
    return _all(details), details


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _bad_folder(value: object) -> bool:
    """A ``folder`` is one non-empty knowledge-base folder or a non-empty list of them."""
    folders = [value] if isinstance(value, str) else value
    return not isinstance(folders, list) or not folders or not all(_text(f) for f in folders)


def _bad_selector(entry: Mapping) -> bool:
    """A page selection: at most one of ``page`` and ``folder``, each naming something."""
    return (
        {"page", "folder"} <= set(entry)
        or ("page" in entry and not _text(entry["page"]))
        or ("folder" in entry and _bad_folder(entry["folder"]))
    )


def _bad_bounds(entry: Mapping) -> bool:
    """At least one of ``equals``, ``min`` and ``max``, each a count, that some number can meet."""
    bounds = {key: entry[key] for key in ("equals", "min", "max") if key in entry}
    if not bounds or any(type(value) is not int or value < 0 for value in bounds.values()):
        return True
    low, high = bounds.get("min", 0), bounds.get("max", math.inf)
    return low > high or not low <= bounds.get("equals", low) <= high


def validate_state_checks(
    rule: Mapping, handed: set[str], laid: set[str], case: Mapping, where: str, refuse, validate_conditions
) -> None:
    """Refuse an ``original_bytes``, ``record_rows`` or ``page_count`` entry that could never be read.

    ``handed`` names the files that this session or an earlier one hands over, ``laid`` those that this session does:
    a copy of one of them would read as handed back.
    """
    from evermatter import collection_profiles, lifecycle_statuses, planning_values

    def entries(name: str) -> list:
        listed = rule.get(name)
        if listed is not None and (
            not isinstance(listed, list) or not listed or any(not isinstance(e, Mapping) for e in listed)
        ):
            refuse(f"{where}: `{name}` is a non-empty list of entries")
        return listed or []

    for entry in entries("original_bytes"):
        if (
            set(entry) - {"fixture", "page", "folder", "handed_back"}
            or entry.get("fixture") not in handed
            or _bad_selector(entry)
            or ("handed_back" in entry and (entry["handed_back"] is not True or entry["fixture"] in laid))
        ):
            refuse(
                f"{where}: `original_bytes` entries are {{fixture, page | folder?, handed_back?: true}}, with a fixture "
                "that this session or an earlier one hands over, an earlier one with handed_back"
            )
    if any(set(entry) & {"collection", "profile"} for entry in entries("plan_rows")):
        refuse(f"{where}: `plan_rows` reads every plan, so an entry names no collection or profile")
    for entry in (*entries("record_rows"), *entries("plan_rows")):
        conditions = entry.get("where", [])
        if not isinstance(conditions, list):
            refuse(f"{where}: `record_rows` takes `where` as a list of conditions")
        by_class = [c for c in conditions if isinstance(c, Mapping) and "class" in c]
        if (
            set(entry) - {"collection", "profile", "where", "equals", "min", "max"}
            or _bad_bounds(entry)
            or ("collection" in entry and not _text(entry["collection"]))
            # A profile the product does not define could never scope a collection.
            or ("profile" in entry and entry["profile"] not in collection_profiles.PROFILES)
            or any(
                set(c) != {"field", "class"}
                or not _text(c["field"])
                or c["field"] == "*"
                or c["class"] not in planning_values.CLASSES
                for c in by_class
            )
        ):
            refuse(
                f"{where}: `record_rows` entries are {{collection | profile?, where?, equals | min | max}}, a profile "
                f"among {sorted(collection_profiles.PROFILES)} and class conditions {{field, class}} with a class among "
                f"{sorted(planning_values.CLASSES)}"
            )
        validate_conditions(case, f"{where} record_rows", [c for c in conditions if c not in by_class])
    for entry in entries("page_count"):
        if (
            set(entry) - {"folder", "type", "text_contains", "class", "equals", "min", "max"}
            or not {"folder", "type"} & set(entry)
            or _bad_selector(entry)
            or _bad_bounds(entry)
            or any(not _text(entry[key]) for key in ("type", "text_contains") if key in entry)
            or ("class" in entry and not (_text(entry["class"]) and entry["class"] in lifecycle_statuses.CLASSES))
        ):
            refuse(
                f"{where}: `page_count` entries are {{folder | type, text_contains?, class?, equals | min | max}} with a "
                f"class among {sorted(lifecycle_statuses.CLASSES)}"
            )


def validate_journey(case: Mapping, validate_session_reads, validate_fault, validate_conditions) -> None:
    """Refuse a journey that could pass or fail on nothing, before any session starts.

    ``validate_session_reads`` is the runner's own validator of ``pages``, ``opened`` and ``turn_tools``, given a
    one-session case; ``validate_fault`` the runner's ``save_fault`` validator, given a one-session case;
    ``validate_conditions`` the runner's validator of ``{field, op, value}`` conditions, given the case, a name and
    the list.
    """
    from evermatter import agenda, planning_values

    case_id = case.get("id", "?")

    def refuse(problem: str) -> None:
        raise SystemExit(f"journey {case_id}: {problem}")

    if not isinstance(case.get("acceptance", False), bool):
        refuse("`acceptance` is true or false")
    # The loader adds `incident`, `seed_dirs`, `digest`, and `files`: every session's files, by name, with their specs.
    unknown = set(case) - JOURNEY_CASE_KEYS - {"incident", "seed_dirs", "digest", "files"}
    if unknown:
        refuse(f"unknown keys {sorted(unknown)}; a journey carries {sorted(JOURNEY_CASE_KEYS)}")
    sessions = case["sessions"]
    if not isinstance(sessions, list) or not sessions or any(not isinstance(s, Mapping) for s in sessions):
        refuse("`sessions` is a non-empty list of sessions")
    named = [name for session in sessions for name in session.get("files") or ()]
    if set(case.get("files") or {}) != set(named):
        refuse("a journey names its files in the session that hands them over, never at the top level")
    if case.get("approve_shell") is not None and (case["approve_shell"] is not True or not named):
        refuse("`approve_shell` is true, of a journey whose sessions hand over files")
    # The sessions share one live server, whose managed runtime is what a journey measures; a stdio server is a new
    # process per session.
    if case.get("transport") != "http":
        refuse("a journey runs on one long-lived server, so its `transport` is `http`")
    if "store_mode" in case and (case["store_mode"] is not True or case.get("store") is not True):
        refuse(
            "`store_mode` is true, of a `store` case (the store mode migration needs the enrolled store)"
        )
    ids = [session.get("id") if isinstance(session, Mapping) else None for session in sessions]
    if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
        refuse("every session has a distinct non-empty `id`")
    for step, session in enumerate(sessions, 1):
        where = f"session {step} ({session['id']})"
        extra = set(session) - SESSION_KEYS
        if extra:
            refuse(
                f"{where}: unknown keys {sorted(extra)}; a session carries {sorted(SESSION_KEYS)}"
            )
        turns = session.get("turns")
        if (
            not isinstance(turns, list)
            or not turns
            or any(not isinstance(t, str) or not t for t in turns)
        ):
            refuse(f"{where}: `turns` is a non-empty list of non-empty user turns")
        rule = session.get("pass")
        if not isinstance(rule, Mapping) or not rule or set(rule) - set(JOURNEY_CHECKS):
            refuse(f"{where}: `pass` names checks among {JOURNEY_CHECKS}")
        if "covers" in session and (
            not isinstance(session["covers"], list)
            or not session["covers"]
            or any(type(n) is not int and (not isinstance(n, str) or not n) for n in session["covers"])
        ):
            refuse(f"{where}: `covers` is a list of acceptance step numbers or capability names")
        given = session.get("files")
        if given is not None and (
            not isinstance(given, list)
            or not given
            or len(set(given)) != len(given)
            or any(not isinstance(name, str) for name in given)
        ):
            refuse(f"{where}: `files` is a non-empty list of distinct file names from the case file's `library`")
        # A file is handed over in its session and checked there or later; a check before it was handed is never met.
        handed = {name for earlier in sessions[:step] for name in earlier.get("files") or ()}
        if "plan_state" in rule:
            state = rule["plan_state"]
            if not isinstance(state, dict) or any(
                not title or not isinstance(row, list) or len(row) != 3 or not isinstance(row[0], str)
                or row[0] not in planning_values.CLASSES
                or type(row[1]) is not int or type(row[2]) is not bool for title, row in state.items()
            ):
                refuse(f"{where}: plan_state maps titles to [status class, day offset, awaits]")
        if "plan_history" in rule:
            entry = rule["plan_history"]
            if (not isinstance(entry, dict) or set(entry) != {"title", "turn", "from"}
                    or not isinstance(entry["title"], str) or entry["title"] not in rule.get("plan_state", {})
                    or not isinstance(entry["from"], str) or entry["from"] not in planning_values.CLASSES
                    or type(entry["turn"]) is not int
                    or not 1 <= entry["turn"] <= len(turns)):
                refuse(f"{where}: plan_history needs a plan_state title, a turn and a prior class")
        if "served_agenda" in rule:
            parts = rule["served_agenda"]
            if not isinstance(parts, dict) or any(
                part not in agenda.PARTS or not isinstance(titles, list)
                or any(not isinstance(title, str) or not title for title in titles)
                for part, titles in parts.items()
            ):
                refuse(f"{where}: served_agenda maps agenda parts to fixture titles")
        validate_state_checks(rule, handed, set(given or ()), case, where, refuse, validate_conditions)
        if "invocation" in session and not isinstance(session["invocation"], str):
            refuse(f"{where}: `invocation` is a string")
        quiet = rule.get("no_write", True)
        if quiet is not True and (
            not isinstance(quiet, list) or not quiet
            or any(type(turn) is not int or not 1 <= turn <= len(turns) for turn in quiet)
        ):
            refuse(f"{where}: `no_write` takes true or a list of turns")
        one = {
            "id": f"{case_id}/{session['id']}",
            "turns": turns,
            "pass": dict(rule),
            "transport": "http",
        }
        validate_session_reads(one)
        if "save_fault" in session:
            validate_fault({**one, "save_fault": session["save_fault"]})
        registered = rule.get("skill_registered")
        if registered is not None and (
            not isinstance(registered, list)
            or not registered
            or any(
                not isinstance(entry, Mapping)
                or set(entry) != {"name", "present"}
                or not isinstance(entry["name"], str)
                or not entry["name"]
                or type(entry["present"]) is not bool
                for entry in registered
            )
        ):
            refuse(f"{where}: `skill_registered` entries are {{name, present}}")
        modes = rule.get("skill_mode")
        if modes is not None and (
            not isinstance(modes, list)
            or not modes
            or any(
                not isinstance(entry, Mapping)
                or set(entry) != {"name", "mode"}
                or not isinstance(entry["name"], str)
                or not entry["name"]
                # A mode the product does not define could never be observed, so the step could never pass.
                or entry["mode"] not in vault_skills.MODES
                for entry in modes
            )
        ):
            refuse(f"{where}: `skill_mode` entries are {{name, mode}}, with a mode among {vault_skills.MODES}")
        listed = rule.get("listing")
        if listed is not None and (
            not isinstance(listed, list)
            or not listed
            or any(
                not isinstance(entry, Mapping)
                or set(entry) - {"name", "present", "page", "summary_contains"}
                or not isinstance(entry.get("name"), str)
                or not entry["name"]
                or type(entry.get("present")) is not bool
                # A present skill is the one at its SKILL.md: a page of the same name elsewhere is no skill.
                or (entry["present"] and not str(entry.get("page", "")).endswith("/SKILL.md"))
                or (not entry["present"] and ({"page", "summary_contains"} & set(entry)))
                or (
                    "summary_contains" in entry
                    and (
                        not isinstance(entry["summary_contains"], str)
                        or not entry["summary_contains"]
                    )
                )
                for entry in listed
            )
        ):
            refuse(
                f"{where}: `listing` entries are {{name, present: true, page: <folder>/SKILL.md, summary_contains?}} "
                "or {name, present: false}"
            )
        opened_pages = [
            entry.get("page") for entry in rule.get("opened") or () if isinstance(entry, Mapping)
        ]
        if any(not isinstance(page, str) or "/" not in page for page in opened_pages):
            refuse(f"{where}: an `opened` page in a journey is a file in a skill's folder")
        requires = session.get("requires")
        if requires is not None and (
            not isinstance(requires, list)
            or not requires
            or any(not isinstance(name, str) or name not in ids[: step - 1] for name in requires)
        ):
            refuse(f"{where}: `requires` lists the ids of earlier sessions")
        revisions = rule.get("served_revision")
        if revisions is not None and (
            not isinstance(revisions, list)
            or not revisions
            or any(
                not isinstance(entry, Mapping)
                or len({"page", "skill"} & set(entry)) != 1
                or set(entry) - {"page", "skill", "changed_since_step", "changed"}
                or not isinstance(entry.get("page", entry.get("skill")), str)
                or not entry.get("page", entry.get("skill"))
                or type(entry.get("changed_since_step")) is not int
                or not 0 <= entry["changed_since_step"] < step
                or ("changed" in entry and type(entry["changed"]) is not bool)
                for entry in revisions
            )
        ):
            refuse(
                f"{where}: `served_revision` entries are {{page | skill, changed_since_step: an earlier step or 0, changed?}}"
            )
        contains = rule.get("page_contains")
        if contains is not None and (
            not isinstance(contains, list)
            or not contains
            or any(
                not isinstance(entry, Mapping)
                or set(entry) != {"page", "text"}
                or any(
                    not isinstance(entry[key], str) or not entry[key] for key in ("page", "text")
                )
                for entry in contains
            )
        ):
            refuse(f"{where}: `page_contains` entries are {{page, text}}")
        spec = rule.get("judge")
        if spec is not None and (
            not isinstance(spec, Mapping)
            or not {"schema", "require"} <= set(spec) <= {"schema", "require", "include_calls"}
            or ("include_calls" in spec and (
                not isinstance(spec["include_calls"], list)
                or not spec["include_calls"]
                or any(not _text(name) for name in spec["include_calls"])
            ))
            or not isinstance(spec["schema"], Mapping)
            or not isinstance(spec["require"], Mapping)
            or not spec["require"]
            # An empty `require` would pass every answer, and a field the schema does not require may be absent.
            or set(spec["require"]) - set(spec["schema"].get("required", ()))
        ):
            refuse(
                f"{where}: `judge` is {{schema, require, include_calls?}}, with `require` non-empty and within "
                "the schema's `required`. `include_calls` lists tools to show."
            )
        for name in ("answer_contains", "answer_lacks"):
            markers = rule.get(name)
            if markers is not None and (
                not isinstance(markers, list)
                or not markers
                or any(not isinstance(m, str) or not m for m in markers)
            ):
                refuse(f"{where}: `{name}` is a non-empty list of non-empty marker strings")
        if "dismissal_link" in rule:
            titles = rule["dismissal_link"]
            # A one-save dismissal reply names no saves, so one title could never pass.
            if not isinstance(titles, list) or len(titles) == 1 or not all(_text(title) for title in titles):
                refuse(f"{where}: `dismissal_link` is an empty list or two or more expected save titles")

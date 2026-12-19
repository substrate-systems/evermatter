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
  numbered from 1, and ``pages`` compares the vault as the session found it with the vault as it left it). An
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

Every function here is pure: it takes what the runner read and returns ``(verdict, details)``. ``details`` holds one
``{check, expected, observed, passed}`` entry per check entry, which the journey record keeps as expected versus
observed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from evermatter import vault_skills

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
    "page_contains",
    "judge",
)
SESSION_KEYS = frozenset(
    {"id", "about", "covers", "invocation", "requires", "turns", "pass", "save_fault"}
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
        "env",
        "client",
        # True when a release cut plays the journey (``acceptance.py``).
        "acceptance",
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


def validate_journey(case: Mapping, validate_session_reads, validate_fault) -> None:
    """Refuse a journey that could pass or fail on nothing, before any session starts.

    ``validate_session_reads`` is the runner's own validator of ``pages``, ``opened`` and ``turn_tools``, given a
    one-session case; ``validate_fault`` the runner's ``save_fault`` validator, given a one-session case.
    """
    case_id = case.get("id", "?")

    def refuse(problem: str) -> None:
        raise SystemExit(f"journey {case_id}: {problem}")

    if not isinstance(case.get("acceptance", False), bool):
        refuse("`acceptance` is true or false")
    # The loader adds `incident`, `seed_dirs`, `digest` and an empty `files`; a journey seeds from `seed_dir` alone.
    unknown = set(case) - JOURNEY_CASE_KEYS - {"incident", "seed_dirs", "digest", "files"}
    if unknown or case.get("files"):
        refuse(f"unknown keys {sorted(unknown)}; a journey carries {sorted(JOURNEY_CASE_KEYS)}")
    # The sessions share one live server, whose managed runtime is what a journey measures; a stdio server is a new
    # process per session.
    if case.get("transport") != "http":
        refuse("a journey runs on one long-lived server, so its `transport` is `http`")
    if "store_mode" in case and (case["store_mode"] is not True or case.get("store") is not True):
        refuse(
            "`store_mode` is true, of a `store` case (the store mode migration needs the enrolled store)"
        )
    sessions = case["sessions"]
    if not isinstance(sessions, list) or not sessions:
        refuse("`sessions` is a non-empty list")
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
            or any(type(n) is not int for n in session["covers"])
        ):
            refuse(f"{where}: `covers` is a list of acceptance step numbers")
        if "invocation" in session and not isinstance(session["invocation"], str):
            refuse(f"{where}: `invocation` is a string")
        if "no_write" in rule and rule["no_write"] is not True:
            refuse(f"{where}: `no_write` is true")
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
            # A journey's judge reads the session's turns and answers only; the incident judge's extra views
            # (calls, rows, sources) read a single session's state that a journey step does not assemble.
            or set(spec) != {"schema", "require"}
            or not isinstance(spec["schema"], Mapping)
            or not isinstance(spec["require"], Mapping)
            or not spec["require"]
            # An empty `require` would pass every answer, and a field the schema does not require may be absent.
            or set(spec["require"]) - set(spec["schema"].get("required", ()))
        ):
            refuse(
                f"{where}: `judge` is {{schema, require}}, with `require` non-empty and within the schema's `required`"
            )
        for name in ("answer_contains", "answer_lacks"):
            markers = rule.get(name)
            if markers is not None and (
                not isinstance(markers, list)
                or not markers
                or any(not isinstance(m, str) or not m for m in markers)
            ):
                refuse(f"{where}: `{name}` is a non-empty list of non-empty marker strings")

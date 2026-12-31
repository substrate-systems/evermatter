"""`supersede_note` with `by`: an existing note takes the place of an older one, and no third note is written."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

import pytest
from granted_writer import grant_writer
from test_governance_egress import SCOPE_ID
from test_sensitivity_capture import agent  # noqa: F401  the fixture calls a tool as an agent does
from test_working_set_withheld_twins import _withhold
from test_write_intake import (  # noqa: F401  the queue's own fixtures and helpers
    _code_and_message,
    _command,
    _Hold,
    _queue_one_save_and_hold_the_replay,
    _refused_before_queueing,
    _remember_kwargs,
    _send,
    _wait_for_state,
    drainer,
    managers,
)
from test_write_no_loss import _kept_rows

from evermatter import (
    access,
    commands,
    context_refs,
    page_ids,
    page_names,
    semantic_writes,
    write_intake,
    write_intake_kept,
)
from evermatter import find as find_module
from evermatter import replace as replace_module
from evermatter.cli_ops import OpError
from evermatter.governance import principal
from evermatter.vault import LogWritePlan, parse_frontmatter, read_log_entries

FOLDER = "Knowledge Base/Notes/Insights"
OLD, NEW, THIRD, EXTRA = (f"{FOLDER}/{name}.md" for name in ("Retry policy", "Retry budget", "Retry ladder", "Retry count"))
WHY = "The budget settles what the policy left open."
CALL = {"note": "Retry policy", "by": NEW, "why": WHY}


def _links(*paths: str) -> str:
    return json.dumps([f"[[{path.removesuffix('.md')}]]" for path in paths])


def _write(root: Path, path: str, *, status: str = "active", kind: str = "insight", extra: str = "") -> str:
    """A saved note with one observation, titled by its file name."""
    title, page = Path(path).stem, root / path
    number = sum(map(ord, title)) % 10**12
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: {kind}\ntitle: {title}\nstatus: {status}\ncreated: 2026-05-01\nupdated: 2026-05-01\n"
        f"exomem_id: 00000000-0000-4000-8000-{number:012d}\n{extra}---\n\n# {title}\n\n"
        f"## Observations\n\n- [finding] {title} keeps a slow queue from filling the workers #reliability\n",
        encoding="utf-8",
    )
    find_module.clear_cache()
    return path


@pytest.fixture
def notes(vault: Path) -> Path:
    for path in (OLD, NEW, THIRD, EXTRA):
        _write(vault, path)
    return vault


def _pages(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*.md"))}


def _front(root: Path, path: str) -> dict:
    return parse_frontmatter((root / path).read_text(encoding="utf-8"), strict=True)[0]


def _body(root: Path, path: str) -> str:
    return parse_frontmatter((root / path).read_text(encoding="utf-8"), strict=True)[1]


def _revisions(call: Callable[..., dict], title: str) -> list[dict]:
    return _done(call("read_page", {"page": title, "part": "history"}))["revision_history"]["revisions"]


def _link(path: str) -> str:
    return f"[[{path.removesuffix('.md')}]]"


def _message(reply: dict) -> str:
    assert "error" in reply, reply
    error = reply["error"]
    return error if isinstance(error, str) else f"{error['code']}: {error['message']} {error.get('remediation') or ''}"


def _done(reply: dict) -> dict:
    assert "error" not in reply, reply
    return reply


def _refused(root: Path, call: Callable[..., dict], arguments: dict) -> str:
    """The refusal of a call that changes no page, which its preview gives too."""
    before = _pages(root)
    refusal = _message(call("supersede_note", arguments))
    preview = _message(call("supersede_note", {**arguments, "preview": True}))
    assert _pages(root) == before
    assert preview.partition(" (")[0].split(".")[0] == refusal.replace("Not saved: ", "").partition(" (")[0].split(".")[0]
    return refusal


# --- the replacement itself -------------------------------------------------------------------


def test_an_existing_note_takes_the_place_of_an_older_one(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    """Catches the third note, a changed text, a second revision, and a log entry that names no older note."""
    before = _pages(notes)
    bodies = {path: _body(notes, path) for path in (OLD, NEW)}

    _done(agent("supersede_note", CALL))

    older, newer = _front(notes, OLD), _front(notes, NEW)
    assert (older["status"], older["superseded_by"]) == ("superseded", [_link(NEW)])
    assert (newer["status"], newer["supersedes"]) == ("active", _link(OLD))
    assert {path: _body(notes, path) for path in (OLD, NEW)} == bodies
    after = _pages(notes)
    assert set(after) - set(before) <= {"Knowledge Base/log.md"}
    assert {path for path in before if after[path] != before[path]} <= {OLD, NEW, "Knowledge Base/log.md", "Knowledge Base/index.md"}
    entries = read_log_entries(notes, NEW)
    assert [(entry["op"], entry["summary"].partition("\n")[0]) for entry in entries] == [
        ("replace", f"> Supersedes `{OLD.removesuffix('.md')}` via evermatter. {WHY}")]
    assert read_log_entries(notes, OLD) == []
    assert [WHY in json.dumps(revision) for revision in _revisions(agent, "Retry budget")].count(True) == 1
    assert _revisions(agent, "Retry policy") == []


def test_quoted_field_names_are_changed_and_not_added_a_second_time(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    for path in (OLD, NEW):
        page = notes / path
        page.write_text(page.read_text().replace("status:", '"status":').replace("updated:", "'updated':"))
    find_module.clear_cache()

    _done(agent("supersede_note", CALL))

    assert (_front(notes, OLD)["status"], _front(notes, NEW)["supersedes"]) == ("superseded", _link(OLD))
    assert all((notes / path).read_text().count("updated") == 1 for path in (OLD, NEW))


def test_a_value_of_several_lines_is_replaced_as_a_whole(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    for path in (OLD, NEW):
        page = notes / path
        text = re.sub(r"^status: (.*)$", r"status: >-\n  \1", page.read_text(), flags=re.MULTILINE)
        page.write_text(re.sub(r"^updated: (.*)$", r"updated:\n  \1", text, flags=re.MULTILINE))
    before = _front(notes, OLD)
    find_module.clear_cache()

    _done(agent("supersede_note", CALL))

    after = _front(notes, OLD)
    assert (after["status"], _front(notes, NEW)["status"]) == ("superseded", "active")
    assert {**before, **{key: after[key] for key in ("status", "superseded_by", "updated")}} == after
    assert all(str(_front(notes, path)["updated"]) > "2026-12-25" for path in (OLD, NEW))


def test_a_field_that_lends_its_value_to_another_refuses_the_call(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    page = notes / OLD
    page.write_text(page.read_text().replace("status: active\n", "status: &life active\naliases: [*life]\n"))
    find_module.clear_cache()

    refusal = _refused(notes, agent, CALL)

    assert "`status` field of the older note" in refusal and "nothing was written" in refusal


def test_a_field_name_in_yaml_s_long_form_is_changed_too(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    for path in (OLD, NEW):
        page = notes / path
        page.write_text(re.sub(r"^updated: ", "? updated\n: ", page.read_text(), flags=re.MULTILINE))
    find_module.clear_cache()

    _done(agent("supersede_note", CALL))

    assert _front(notes, OLD)["status"] == "superseded"
    assert all((notes / path).read_text().count("updated") == 1 for path in (OLD, NEW))


def test_a_reason_that_is_kept_nowhere_is_said_to_be_lost(
    notes: Path, agent: Callable[..., dict], monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """The newer note lists the older one already, so its history stays as it is, and the log takes no entry."""
    _write(notes, NEW, extra=f'supersedes: "{_link(OLD)}"\n')
    monkeypatch.setattr(replace_module, "plan_log_writes", lambda *_args, **_fields: LogWritePlan(()))

    for call in ({**CALL, "preview": True}, CALL):
        assert "the reason is not kept" in json.dumps(_done(agent("supersede_note", call)))
    assert _front(notes, OLD)["status"] == "superseded"


def test_a_vault_without_a_log_gets_one_with_the_entry_and_says_so(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    (notes / "Knowledge Base/log.md").unlink()

    for call in ({**CALL, "preview": True}, CALL):
        assert not (notes / "Knowledge Base/log.md").exists()
        assert "log.md was missing, so Evermatter built it again" in json.dumps(_done(agent("supersede_note", call)))
    assert WHY in (notes / "Knowledge Base/log.md").read_text(encoding="utf-8")
    assert WHY in json.dumps(_revisions(agent, "Retry budget"))


def test_a_log_entry_that_cannot_be_planned_refuses_the_call_and_its_preview(
    notes: Path, agent: Callable[..., dict], monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    def unplannable(*_args: object, **_fields: object) -> None:
        raise ValueError("the log changed its form")
    monkeypatch.setattr(replace_module, "plan_log_writes", unplannable)

    assert "LOG_PLAN_CONFLICT" in _refused(notes, agent, CALL)


def test_a_caller_who_may_not_write_the_log_adds_no_entry(
    notes: Path, agent: Callable[..., dict], writer_without: Callable[..., principal.RequestPrincipal],  # noqa: F811
) -> None:
    log = (notes / "Knowledge Base/log.md").read_bytes()
    with principal.request_scope(writer_without("Knowledge Base/log.md")):
        commands.op_replace_memory(notes, old_path=OLD, by=NEW, reason=WHY)

    assert _front(notes, OLD)["status"] == "superseded"
    assert (notes / "Knowledge Base/log.md").read_bytes() == log
    assert WHY in json.dumps(_revisions(agent, "Retry budget"))


def test_the_reply_names_both_notes(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    said = _done(agent("supersede_note", CALL))["user_summary"]

    assert "Retry policy" in said and "Retry budget" in said


def test_a_second_and_a_third_older_note_join_the_list(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    for title, why in (("Retry policy", WHY), ("Retry ladder", "It has no ladder."), ("Retry count", "It has no count.")):
        _done(agent("supersede_note", {"note": title, "by": NEW, "why": why}))

    assert _front(notes, NEW)["supersedes"] == [_link(OLD), _link(THIRD), _link(EXTRA)]
    timelines = [commands.op_review_memory(notes, mode="evolution", path=path)["timelines"] for path in (OLD, THIRD, EXTRA, NEW)]
    for [timeline] in timelines:
        told = [(version["path"], (version["transition"] or {}).get("reason", "").partition("\n")[0].partition("evermatter. ")[2])
                for version in timeline["versions"]]
        assert told == [(OLD, WHY), (THIRD, "It has no ladder."), (EXTRA, "It has no count."), (NEW, "")]


@pytest.mark.parametrize(
    ("held", "expected"),
    [("supersedes:\n", _link(OLD)), ("supersedes: null\n", _link(OLD)), ("supersedes: []\n", _link(OLD)),
     (f"supersedes: \"{_link(EXTRA)}\"\n", [_link(EXTRA), _link(OLD)]),
     (f"supersedes:\n- '{_link(EXTRA)}'\n", [_link(EXTRA), _link(OLD)])],
    ids=["empty", "null", "empty-list", "one-link", "list"],
)
def test_every_form_of_supersedes_takes_the_older_note(
    notes: Path, agent: Callable[..., dict], held: str, expected: object,  # noqa: F811
) -> None:
    _write(notes, NEW, extra=held)

    _done(agent("supersede_note", CALL))

    assert _front(notes, NEW)["supersedes"] == expected


@pytest.mark.parametrize("held", ["supersedes: {first: one}\n", "supersedes: 7\n"], ids=["mapping", "number"])
def test_a_supersedes_that_cannot_be_extended_is_refused(notes: Path, agent: Callable[..., dict], held: str) -> None:  # noqa: F811
    _write(notes, NEW, extra=held)

    refusal = _refused(notes, agent, CALL)

    assert refusal.startswith("INVALID_FRONTMATTER") and "supersedes" in refusal


@pytest.mark.parametrize(
    ("page", "extra", "line"),
    [(OLD, "status: draft\n", 8), (OLD, "superseded_by: []\nsuperseded_by: []\n", 9), (NEW, "updated: 2026-05-02\n", 8),
     (NEW, "supersedes: []\nsupersedes: []\n", 9), (NEW, f"supersedes: {_links(THIRD)}\ntitle: Another\n", 9)],
    ids=["older-status", "older-link", "newer-date", "newer-link", "newer-title-beside-a-list"],
)
def test_a_field_that_a_page_holds_twice_is_named_by_its_line(
    notes: Path, agent: Callable[..., dict], page: str, extra: str, line: int,  # noqa: F811
) -> None:
    _write(notes, page, extra=extra)

    assert f"duplicate key at line {line}" in _refused(notes, agent, CALL)


# --- who may take the place of whom -------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "extra", "said"),
    [("archived", "", "archived"), ("draft", "", "draft"), ("active", f"superseded_by: {_links(THIRD)}\n", "superseded_by"),
     ("superseded", f"superseded_by: {_links(THIRD)}\n", "Retry ladder")],
    ids=["archived", "draft", "live-with-a-successor", "replaced"],
)
def test_a_note_that_is_not_current_replaces_nothing(
    notes: Path, agent: Callable[..., dict], status: str, extra: str, said: str,  # noqa: F811
) -> None:
    _write(notes, NEW, status=status, extra=extra)

    assert said in _refused(notes, agent, CALL)


def test_an_older_note_with_a_leftover_successor_is_refused(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    _write(notes, OLD, extra=f"superseded_by: {_links(THIRD)}\n")

    refusal = _refused(notes, agent, CALL)

    assert "superseded_by" in refusal and "Retry policy" in refusal


def test_a_page_that_is_no_note_replaces_nothing(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    refusal = _refused(notes, agent, {**CALL, "by": "Knowledge Base/log.md"})

    assert refusal.startswith("INVALID_REPLACE") and "log.md is not a note" in refusal


def test_a_note_does_not_replace_itself(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    assert "same note" in _refused(notes, agent, {**CALL, "by": OLD})


@pytest.mark.parametrize("side", ["note", "by"])
def test_an_original_takes_no_part_in_a_replacement(notes: Path, agent: Callable[..., dict], side: str) -> None:  # noqa: F811
    article = _write(notes, "Knowledge Base/Sources/Articles/Queue article.md", kind="source")

    refusal = _refused(notes, agent, {**CALL, side: article})

    assert refusal.startswith("INVALID_REPLACE") and "append-only" in refusal


@pytest.mark.parametrize("side", ["note", "by"])
def test_a_profile_takes_no_part_in_a_replacement(notes: Path, agent: Callable[..., dict], side: str) -> None:  # noqa: F811
    profile = _write(notes, "Knowledge Base/Notes/Profile/Work habits.md", kind="profile")

    refusal = _refused(notes, agent, {**CALL, side: profile})

    assert refusal.startswith("PROFILE_SUPERSESSION_REFUSED")
    assert "edit_note" in refusal and "create_note" in refusal


def test_a_newer_note_that_is_read_only_is_refused(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    closed = _write(notes, "Knowledge Base/Notes/Closed/Retry rule.md")
    (notes / "Knowledge Base" / access.ACCESS_FILENAME).write_text("readonly:\n  - Notes/Closed/\n", encoding="utf-8")

    refusal = _refused(notes, agent, {**CALL, "by": closed})

    assert refusal.startswith("READONLY_PROTECTED")


def test_a_missing_newer_note_is_refused(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    refusal = _refused(notes, agent, {**CALL, "by": "No such note"})

    assert "NOT_FOUND" in refusal and "by" in refusal


def test_a_swapped_call_is_undone_and_the_right_one_lands(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    _done(agent("supersede_note", {**CALL, "note": "Retry budget", "by": OLD}))
    for note, fields in (("Retry budget", {"superseded_by": []}), ("Retry budget", {"status": "active"}),
                         ("Retry policy", {"supersedes": []})):
        # A note whose only link goes with the field needs the reason that it stands alone, as after any other edit.
        _done(agent("edit_note", {"action": "set_fields", "note": note, "fields": fields, "why": "Undo the swapped call.",
                                  "unlinked_reason": "No related note exists yet."}))

    _done(agent("supersede_note", CALL))

    older, newer = _front(notes, OLD), _front(notes, NEW)
    assert (older["status"], older["superseded_by"], older["supersedes"]) == ("superseded", [_link(NEW)], [])
    assert (newer["status"], newer["superseded_by"], newer["supersedes"]) == ("active", [], _link(OLD))
    [timeline] = commands.op_review_memory(notes, mode="evolution", path=OLD)["timelines"]
    assert [version["path"] for version in timeline["versions"]] == [OLD, NEW]


def test_another_writer_in_between_refuses_the_whole_call(notes: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches half a replacement: the newer note written while the older one changed under it."""
    real = semantic_writes.commit_existing
    changed = (notes / OLD).read_bytes() + b"\nA line of another writer.\n"

    def change_first(*args: object, **keywords: object) -> object:
        (notes / OLD).write_bytes(changed)
        return real(*args, **keywords)

    monkeypatch.setattr(semantic_writes, "commit_existing", change_first)
    before = (notes / NEW).read_bytes()

    with pytest.raises(Exception, match="MUTATION_BUSY"):
        commands.op_replace_memory(notes, old_path=OLD, by=NEW, reason=WHY)

    assert ((notes / OLD).read_bytes(), (notes / NEW).read_bytes()) == (changed, before)


# --- a repeat -------------------------------------------------------------------------------------


@pytest.mark.parametrize("later", [False, True], ids=["at-once", "after-the-newer-one-was-replaced"])
def test_a_repeat_succeeds_and_changes_nothing(notes: Path, agent: Callable[..., dict], later: bool) -> None:  # noqa: F811
    _done(agent("supersede_note", CALL))
    if later:
        _done(agent("supersede_note", {"note": "Retry budget", "by": THIRD, "why": "The ladder is simpler."}))
    before = _pages(notes)

    repeat = _done(agent("supersede_note", CALL))
    _done(agent("supersede_note", {**CALL, "preview": True}))

    assert _pages(notes) == before
    assert repeat["user_summary"].startswith("Already replaced -> Retry budget, was Retry policy"), repeat
    assert "graph_sync" not in repeat, repeat


def test_a_replaced_note_takes_no_other_successor(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    _done(agent("supersede_note", CALL))

    other = _refused(notes, agent, {**CALL, "by": THIRD})
    new = _refused(notes, agent, {
        "note": "Retry policy", "why": WHY, "title": "Retry rule", "content": "## Observations\n\n- [finding] One.\n",
        "type": "insight", "unlinked_reason": "A test note.",
    })

    assert other.startswith("ALREADY_SUPERSEDED") and new.startswith("ALREADY_SUPERSEDED")


# --- a successor that the caller may not see ----------------------------------------------------


def _reason_for(root: Path, by: str = NEW, *, caller: principal.RequestPrincipal | None = None) -> str:
    with principal.request_scope(caller or principal.owner_principal(surface="mcp")), pytest.raises(ValueError) as refused:
        commands.op_replace_memory(root, old_path=OLD, by=by, reason=WHY)
    return str(refused.value)


@pytest.fixture
def writer_without(notes: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., principal.RequestPrincipal]:
    """An assistant that may read and write every note of the vault but the named ones, which it may not see."""
    def grant(*hidden: str) -> principal.RequestPrincipal:
        _withhold(notes, *hidden, ceiling=0)
        return grant_writer(
            notes, tmp_path, monkeypatch, writable_paths=["**"], capture_paths=["Knowledge Base"], protected=[SCOPE_ID],
        )("external")
    return grant


def test_the_refusal_names_the_end_of_the_chain(notes: Path) -> None:
    _write(notes, NEW, status="superseded", extra=f"superseded_by: {_links(EXTRA)}\n")
    _write(notes, EXTRA, status="superseded", extra=f"superseded_by: {_links(THIRD)}\n")

    refusal = _reason_for(notes)

    assert "Retry ladder" in refusal and "Retry count" not in refusal


@pytest.mark.parametrize("hidden", [EXTRA, THIRD], ids=["on-the-way", "at-the-end"])
def test_the_refusal_names_no_successor_that_the_access_rules_exclude(notes: Path, hidden: str) -> None:
    _write(notes, NEW, status="superseded", extra=f"superseded_by: {_links(EXTRA)}\n")
    _write(notes, EXTRA, status="superseded", extra=f"superseded_by: {_links(THIRD)}\n")
    rules = f"excluded:\n  - {hidden.removeprefix('Knowledge Base/')}\n"
    (notes / "Knowledge Base" / access.ACCESS_FILENAME).write_text(rules, encoding="utf-8")

    refusal = _reason_for(notes)

    assert "not current" in refusal
    assert not any(word in refusal for word in ("Retry ladder", "Retry count", "superseded_by"))


@pytest.mark.parametrize(
    ("held_by", "state"), [(NEW, "active"), (NEW, "superseded"), (OLD, "active")],
    ids=["leftover-on-the-newer", "newer-replaced", "leftover-on-the-older"],
)
def test_a_restricted_caller_learns_of_no_withheld_successor(
    notes: Path, writer_without: Callable[..., principal.RequestPrincipal], held_by: str, state: str,
) -> None:
    _write(notes, held_by, status=state, extra=f"superseded_by: {_links(THIRD)}\n")

    refusal = _reason_for(notes, caller=writer_without(THIRD))

    assert "not current" in refusal
    assert "Retry ladder" not in refusal and "superseded_by" not in refusal


@pytest.mark.parametrize("by", [NEW, "Retry budget"], ids=["path", "title"])
def test_a_withheld_newer_note_reads_as_a_missing_one(
    notes: Path, writer_without: Callable[..., principal.RequestPrincipal], by: str,
) -> None:
    caller = writer_without(NEW)
    withheld = _reason_for(notes, by, caller=caller)
    (notes / NEW).unlink()
    find_module.clear_cache()

    assert _reason_for(notes, by, caller=caller) == withheld


# --- the fields of the call ----------------------------------------------------------------------


EMPTY = {"title": "", "content": " ", "type": None, "project": "", "projects": [], "sources": [], "tags": [],
         "fields": {}, "unlinked_reason": "", "vocabulary_decision": None}


@pytest.mark.parametrize(("field", "value"), [
    ("title", "Retry rule"), ("content", "New words."), ("type", "insight"), ("project", "larkfield"),
    ("projects", ["larkfield"]), ("sources", [OLD]), ("tags", ["reliability"]), ("unlinked_reason", "Alone."),
    ("fields", {"topics": ["queues"]}),
])
def test_a_field_of_a_new_note_beside_by_is_refused_by_its_name(
    notes: Path, agent: Callable[..., dict], field: str, value: object,  # noqa: F811
) -> None:
    refusal = _refused(notes, agent, {**CALL, field: value})

    assert refusal.startswith("INVALID_ARGUMENT") and f"`{field}" in refusal and "`by`" in refusal


def test_empty_fields_count_as_not_sent(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    _done(agent("supersede_note", {**CALL, **EMPTY}))

    assert _front(notes, OLD)["superseded_by"] == [_link(NEW)]


@pytest.mark.parametrize("extra", [
    {}, {"by": ""}, {"by": None, "title": " ", "content": ""}, {"by": [], "title": None, "content": {}},
], ids=["absent", "blank-by", "blank", "empty-containers"])
def test_a_new_note_without_title_and_content_is_refused_with_both_names(
    notes: Path, agent: Callable[..., dict], extra: dict,  # noqa: F811
) -> None:
    refusal = _refused(notes, agent, {"note": "Retry policy", "why": WHY, **extra})

    assert refusal.startswith("MISSING_ARGUMENT")
    assert "`title`" in refusal and "`content`" in refusal and "`by`" in refusal


def test_one_refusal_names_every_field_that_a_new_note_needs(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    refusal = _refused(notes, agent, {"note": "Retry policy"})

    assert "`title`, `content` and `why` are required. Or send `by` instead of `title` and `content`." in refusal


def test_a_preview_reports_both_changes_and_writes_nothing(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    before = _pages(notes)
    history = _revisions(agent, "Retry budget")

    reply = _done(agent("supersede_note", {**CALL, "preview": True}))

    assert "Retry policy" in json.dumps(reply) and "Retry budget" in json.dumps(reply)
    assert (_pages(notes), _revisions(agent, "Retry budget")) == (before, history)


# --- a call that waits ------------------------------------------------------------------------------


@pytest.mark.parametrize(("by", "code"), [
    ("Knowledge Base/_Governance/rules/first.yaml", "RESERVED_PATH"), ("evermatter://record/x/y", "INVALID_REFERENCE"),
    ("No such note", "NOT_FOUND"), ("Knowledge Base/Sources/Articles/Queue article.md", "INVALID_REPLACE"),
], ids=["reserved", "not-a-page", "missing", "append-only"])
def test_by_is_judged_before_the_call_is_queued(
    notes: Path, corpus_cache_on, managers, drainer, monkeypatch: pytest.MonkeyPatch, by: str, code: str,  # noqa: F811
) -> None:
    _write(notes, "Knowledge Base/Sources/Articles/Queue article.md", kind="source")
    find_module.shared_resolver(notes)
    _writer, holder = managers
    first, paused = _queue_one_save_and_hold_the_replay(notes, holder, monkeypatch)
    try:
        refusal = _refused_before_queueing(notes, "replace_memory", {"old_path": OLD, "by": by, "reason": WHY}, first=first)
    finally:
        paused.set()
    assert code in _code_and_message(refusal)[0]


def test_a_replay_judges_the_newer_note_again(
    notes: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _writer, holder = managers
    with _Hold(holder, notes):
        queued = _send(_command("replace_memory"), notes, {"old_path": OLD, "by": NEW, "reason": WHY})
        assert queued["state"] == "queued"
        _write(notes, NEW, status="superseded", extra=f"superseded_by: {_links(THIRD)}\n")
    before = (notes / OLD).read_bytes()

    refused = _wait_for_state(notes, queued["queued_write"]["ref"], "failed")

    assert "Retry ladder" in json.dumps(refused)
    assert (notes / OLD).read_bytes() == before


MOVED = f"{FOLDER}/Retry limit.md"
BY_PATH = {"old_path": OLD, "by": NEW, "reason": WHY}
BY_TITLE = {**BY_PATH, "by": "Retry budget"}


def _edit(root: Path, path: str, old: str, new: str) -> None:
    text = (root / path).read_text(encoding="utf-8")
    assert old in text
    (root / path).write_text(text.replace(old, new), encoding="utf-8")
    find_module.clear_cache()


def _let_another_note_take_the_name(root: Path) -> None:
    """The newer note moves and gets another title, and another note takes its path and its title."""
    (root / NEW).rename(root / MOVED)
    _edit(root, MOVED, "Retry budget", "Retry limit")
    _write(root, NEW)
    _edit(root, NEW, "exomem_id: 0", "exomem_id: 1")


def _after_arrival(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> None:
    """Make `change` once, when the call has arrived and has not yet waited for anything."""
    admission, left = write_intake.admission, [change]

    def changed(command, *arguments):
        if command.name == "replace_memory" and left:
            left.pop()()
        return admission(command, *arguments)

    monkeypatch.setattr(write_intake, "admission", changed)


def _linked(root: Path, newer: str) -> None:
    assert _front(root, OLD)["superseded_by"] == [_link(newer)]
    assert _front(root, newer)["supersedes"] == _link(OLD)


def _redeem(root: Path, row: dict, **overrides: str) -> dict:
    with principal.request_scope(principal.local_owner_principal(surface="mcp")):
        return commands.op_triage_memory(root, action="redeem-save", ref=row["ref"], overrides=overrides or None)


def _refused_while_busy(root: Path, holder, monkeypatch: pytest.MonkeyPatch, call: dict) -> dict:
    """The kept row of a call that the busy store refused."""
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "1")
    with _Hold(holder, root), pytest.raises(OpError) as refused:
        _send(_command("replace_memory"), root, call)
    assert refused.value.code == "MUTATION_BUSY"
    [row] = write_intake.read(root)["items"]
    return row


def test_a_note_that_takes_the_name_while_the_call_waits_is_not_linked(
    notes: Path, managers, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _after_arrival(monkeypatch, lambda: _let_another_note_take_the_name(notes))

    _send(_command("replace_memory"), notes, BY_PATH)

    _linked(notes, MOVED)
    assert "supersedes" not in _front(notes, NEW)


@pytest.mark.parametrize("by", [NEW, context_refs.vault_ref(NEW)], ids=["path", "address"])
def test_a_note_that_takes_the_name_of_a_queued_call_is_not_linked(
    notes: Path, managers, drainer, by: str,  # noqa: F811
) -> None:
    _writer, holder = managers
    with _Hold(holder, notes):
        queued = _send(_command("replace_memory"), notes, {**BY_PATH, "by": by})
        assert queued["state"] == "queued"
        _let_another_note_take_the_name(notes)

    _wait_for_state(notes, queued["queued_write"]["ref"], "applied")

    _linked(notes, MOVED)
    assert "supersedes" not in _front(notes, NEW)


@pytest.mark.parametrize("form", ["leaf", "wire"])
def test_a_note_that_takes_the_name_of_a_kept_call_is_not_linked(
    notes: Path, managers, monkeypatch: pytest.MonkeyPatch, form: str,  # noqa: F811
) -> None:
    """A typed tool's call is kept in the tool's own words, so the id must reach that form too."""
    _writer, holder = managers
    with write_intake_kept.wire_call("supersede_note", "replace_memory" if form == "wire" else "remember", CALL):
        row = _refused_while_busy(notes, holder, monkeypatch, BY_PATH)
    assert [kept["form"] for kept in _kept_rows(notes)] == [form]
    _let_another_note_take_the_name(notes)

    _redeem(notes, row)

    _linked(notes, MOVED)
    assert "supersedes" not in _front(notes, NEW)


def test_a_redeem_that_names_another_note_links_that_one(
    notes: Path, managers, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    _writer, holder = managers
    row = _refused_while_busy(notes, holder, monkeypatch, BY_PATH)

    with pytest.raises(OpError, match="“Retry ladder” is none of them"):
        _redeem(notes, row, by="Retry ladder")
    _redeem(notes, row, by=THIRD)

    _linked(notes, THIRD)


def test_a_replacement_waits_behind_an_earlier_edit_of_the_same_note(
    notes: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """Catches a call with `by` that overtakes the queue, after which the earlier edit fails."""
    _writer, holder = managers
    _first, paused = _queue_one_save_and_hold_the_replay(notes, holder, monkeypatch)
    try:
        edit = {"kind": "replace_string", "old_string": "a slow queue", "new_string": "every slow queue"}
        sent = [
            _send(_command("edit_memory"), notes, {"path": OLD, "why": "Wider.", "operation": edit}),
            _send(_command("replace_memory"), notes, BY_PATH),
        ]
        assert [reply["state"] for reply in sent] == ["queued", "queued"]
    finally:
        paused.set()

    for reply in sent:
        _wait_for_state(notes, reply["queued_write"]["ref"], "applied")
    assert "every slow queue" in _body(notes, OLD)
    _linked(notes, NEW)


def test_a_name_that_meant_no_note_on_arrival_links_none_later(
    notes: Path, managers, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    before = (notes / OLD).read_bytes()
    _after_arrival(monkeypatch, lambda: _write(notes, MOVED))

    with pytest.raises(OpError, match="can be another one than when the call arrived") as refused:
        _send(_command("replace_memory"), notes, {**BY_PATH, "by": MOVED})

    assert "evermatter://memory/" in str(refused.value)
    assert (notes / OLD).read_bytes() == before and "supersedes" not in _front(notes, MOVED)


def test_a_note_whose_own_save_still_waits_is_refused_before_the_call_is_queued(
    notes: Path, managers, drainer,  # noqa: F811
) -> None:
    """Its replay could not link that note, so a queued reply would promise a save that fails."""
    _writer, holder = managers
    note = _remember_kwargs(notes, 7)
    with _Hold(holder, notes):
        first = _send(_command("remember"), notes, note)["queued_write"]["ref"]
        refusal = _refused_before_queueing(notes, "replace_memory", {**BY_PATH, "by": note["title"]}, first=first)

    assert "NOT_FOUND" in str(refusal) and "Queued save 7" in str(refusal)
    assert "send this call again after that save" in str(refusal)


@pytest.mark.parametrize("state", ["idle", "queue", "answer budget"])
def test_a_title_is_refused_with_the_reference_to_send(
    notes: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch, state: str,  # noqa: F811
) -> None:
    """Defect: the older note of a title was linked, while the caller meant the one that it had just saved."""
    _writer, holder = managers
    applying, claim_head = threading.Event(), write_intake._claim_head  # noqa: SLF001
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: claim_head(root) if applying.is_set() else 0.05)
    if state != "idle":
        with _Hold(holder, notes):
            saved = _send(_command("remember"), notes, _remember_kwargs(notes, 7, title="Retry budget"))
        assert saved["state"] == "queued"
    if state == "answer budget":
        monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")

    with _Hold(holder, notes) if state == "queue" else nullcontext():
        for call in ({**BY_TITLE, "validate_only": True}, BY_TITLE):
            with pytest.raises(OpError, match="“Retry budget” is none of them") as refused:
                _send(_command("replace_memory"), notes, call)
            assert refused.value.code == "AMBIGUOUS_REFERENCE"
        assert _kept_rows(notes) == [] and _front(notes, OLD)["status"] == "active"
        [reference] = re.findall(r"evermatter://memory/[0-9a-f-]+", refused.value.remediation)
        landed = _send(_command("replace_memory"), notes, {**BY_TITLE, "by": reference})
    applying.set()

    if state == "queue":
        _wait_for_state(notes, landed["queued_write"]["ref"], "applied")
    _linked(notes, NEW)


def test_a_file_name_is_refused_as_a_title_is(notes: Path) -> None:
    _edit(notes, NEW, "title: Retry budget", "title: The budget of retries")

    for by in ("Retry budget", "The budget of retries"):
        with pytest.raises(OpError, match=f"“{by}” is none of them"):
            commands.op_replace_memory(notes, old_path=OLD, by=by, reason=WHY)


def test_a_short_id_names_the_newer_note(notes: Path, managers) -> None:  # noqa: F811
    stored = (notes / NEW).read_bytes()
    short = page_ids.page_id(_front(notes, NEW)["exomem_id"], NEW, hashlib.sha256(stored).hexdigest())

    _send(_command("replace_memory"), notes, {**BY_PATH, "by": short})

    _linked(notes, NEW)


def test_a_newer_note_that_is_gone_after_the_wait_is_named_as_the_caller_named_it(
    notes: Path, managers, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    before = (notes / OLD).read_bytes()
    _after_arrival(monkeypatch, lambda: ((notes / NEW).unlink(), find_module.clear_cache()))

    with pytest.raises(OpError, match=f"“{NEW}” is not there any more") as refused:
        _send(_command("replace_memory"), notes, BY_PATH)

    assert "0000-4000" not in str(refused.value) and (notes / OLD).read_bytes() == before


def test_a_newer_note_that_is_gone_at_the_replay_is_not_named_by_its_id(notes: Path, managers, drainer) -> None:  # noqa: F811
    _writer, holder = managers
    with _Hold(holder, notes):
        queued = _send(_command("replace_memory"), notes, BY_PATH)
        (notes / NEW).unlink()
        find_module.clear_cache()

    refused = json.dumps(_wait_for_state(notes, queued["queued_write"]["ref"], "failed")["error"])

    assert "the note in `by` is not there any more" in refused and "0000-4000" not in refused
    assert _front(notes, OLD)["status"] == "active"


@pytest.mark.parametrize("by", [NEW, context_refs.vault_ref(NEW)], ids=["path", "address"])
def test_a_queued_note_without_an_id_is_not_replaced_by_one_with_an_id_that_takes_its_path(
    notes: Path, managers, drainer, by: str,  # noqa: F811
) -> None:
    held = re.search(r"exomem_id: .*\n", (notes / NEW).read_text(encoding="utf-8")).group()
    _edit(notes, NEW, held, "")
    _writer, holder = managers
    with _Hold(holder, notes):
        queued = _send(_command("replace_memory"), notes, {**BY_PATH, "by": by})
        _let_another_note_take_the_name(notes)

    refused = json.dumps(_wait_for_state(notes, queued["queued_write"]["ref"], "failed")["error"])

    assert "TARGET_CHANGED" in refused
    assert _front(notes, OLD)["status"] == "active"


@pytest.mark.parametrize("identity", ["none", "shared"])
def test_a_newer_note_without_an_id_of_its_own_is_bound_by_its_path(
    notes: Path, managers, monkeypatch: pytest.MonkeyPatch, identity: str,  # noqa: F811
) -> None:
    held = re.search(r"exomem_id: .*\n", (notes / NEW).read_text(encoding="utf-8")).group()
    if identity == "none":
        _edit(notes, NEW, held, "")
    else:
        _edit(notes, THIRD, re.search(r"exomem_id: .*\n", (notes / THIRD).read_text(encoding="utf-8")).group(), held)
    carried = []
    admission = write_intake.admission
    monkeypatch.setattr(write_intake, "admission", lambda command, injected, arguments: (
        carried.append(arguments.get("by")) or admission(command, injected, arguments)))

    _send(_command("replace_memory"), notes, {**BY_PATH, "by": NEW.removeprefix("Knowledge Base/")})

    assert carried == [NEW]
    _linked(notes, NEW)


@pytest.mark.parametrize("busy", [False, True], ids=["idle", "queue"])
@pytest.mark.parametrize("by", [NEW, "Retry budget"], ids=["path", "title"])
def test_a_dispatched_call_refuses_a_withheld_note_as_a_missing_one(
    notes: Path, managers, drainer, writer_without: Callable[..., principal.RequestPrincipal], by: str,  # noqa: F811
    busy: bool,
) -> None:
    caller = writer_without(NEW)

    def refusal() -> str:
        with _Hold(managers[1], notes) if busy else nullcontext(), pytest.raises((ValueError, OpError)) as refused:
            _send(_command("replace_memory"), notes, {**BY_PATH, "by": by}, principal=caller)
        return str(refused.value)

    withheld = refusal()
    with principal.request_scope(caller):
        assert page_names.lasting_name(notes, by, field="by") == by
    (notes / NEW).unlink()
    find_module.clear_cache()

    assert refusal() == withheld


def test_the_check_of_a_waiting_call_reads_the_shape_of_the_call() -> None:
    refusal = commands.refusal_before_waiting(
        _command("replace_memory"), Path("."), {"old_path": OLD, "by": NEW, "title": "Retry rule", "reason": WHY})

    assert refusal is not None and "title" in str(refusal)

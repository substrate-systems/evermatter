"""`supersede_note` with `by`: an existing note takes the place of an older one, and no third note is written."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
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
    _send,
    _wait_for_state,
    drainer,
    managers,
)

from evermatter import access, commands, semantic_writes
from evermatter import find as find_module
from evermatter import replace as replace_module
from evermatter.governance import principal
from evermatter.vault import parse_frontmatter, read_log_entries

FOLDER = "Knowledge Base/Notes/Insights"
OLD, NEW, THIRD, EXTRA = (f"{FOLDER}/{name}.md" for name in ("Retry policy", "Retry budget", "Retry ladder", "Retry count"))
WHY = "The budget settles what the policy left open."
CALL = {"note": "Retry policy", "by": "Retry budget", "why": WHY}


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


def test_a_reason_that_is_kept_nowhere_is_said_to_be_lost(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    """The newer note lists the older one already, so its history stays as it is, and there is no log."""
    _write(notes, NEW, extra=f'supersedes: "{_link(OLD)}"\n')
    (notes / "Knowledge Base/log.md").unlink()

    for call in ({**CALL, "preview": True}, CALL):
        assert "the reason is not kept" in json.dumps(_done(agent("supersede_note", call)))
    assert _front(notes, OLD)["status"] == "superseded"


def test_a_vault_without_a_log_says_that_no_entry_was_written(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    (notes / "Knowledge Base/log.md").unlink()

    for call in ({**CALL, "preview": True}, CALL):
        assert "skipped log entry" in json.dumps(_done(agent("supersede_note", call)))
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
        _done(agent("supersede_note", {"note": title, "by": "Retry budget", "why": why}))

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
    assert "same note" in _refused(notes, agent, {**CALL, "by": "Retry policy"})


@pytest.mark.parametrize("side", ["note", "by"])
def test_an_original_takes_no_part_in_a_replacement(notes: Path, agent: Callable[..., dict], side: str) -> None:  # noqa: F811
    _write(notes, "Knowledge Base/Sources/Articles/Queue article.md", kind="source")

    refusal = _refused(notes, agent, {**CALL, side: "Queue article"})

    assert refusal.startswith("INVALID_REPLACE") and "append-only" in refusal


@pytest.mark.parametrize("side", ["note", "by"])
def test_a_profile_takes_no_part_in_a_replacement(notes: Path, agent: Callable[..., dict], side: str) -> None:  # noqa: F811
    _write(notes, "Knowledge Base/Notes/Profile/Work habits.md", kind="profile")

    refusal = _refused(notes, agent, {**CALL, side: "Work habits"})

    assert refusal.startswith("PROFILE_SUPERSESSION_REFUSED")
    assert "edit_note" in refusal and "create_note" in refusal


def test_a_newer_note_that_is_read_only_is_refused(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    closed = _write(notes, "Knowledge Base/Notes/Closed/Retry rule.md")
    (notes / "Knowledge Base" / access.ACCESS_FILENAME).write_text("readonly:\n  - Notes/Closed/\n", encoding="utf-8")

    refusal = _refused(notes, agent, {**CALL, "by": Path(closed).stem})

    assert refusal.startswith("READONLY_PROTECTED")


def test_a_missing_newer_note_is_refused(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    refusal = _refused(notes, agent, {**CALL, "by": "No such note"})

    assert "NOT_FOUND" in refusal and "by" in refusal


def test_a_swapped_call_is_undone_and_the_right_one_lands(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    _done(agent("supersede_note", {**CALL, "note": "Retry budget", "by": "Retry policy"}))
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
        _done(agent("supersede_note", {"note": "Retry budget", "by": "Retry ladder", "why": "The ladder is simpler."}))
    before = _pages(notes)

    repeat = _done(agent("supersede_note", CALL))
    _done(agent("supersede_note", {**CALL, "preview": True}))

    assert _pages(notes) == before
    assert repeat["user_summary"].startswith("Already replaced -> Retry budget, was Retry policy"), repeat
    assert "graph_sync" not in repeat, repeat


def test_a_replaced_note_takes_no_other_successor(notes: Path, agent: Callable[..., dict]) -> None:  # noqa: F811
    _done(agent("supersede_note", CALL))

    other = _refused(notes, agent, {**CALL, "by": "Retry ladder"})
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
    ("No such note", "NOT_FOUND"), ("Queue article", "INVALID_REPLACE"),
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


def test_the_check_of_a_waiting_call_reads_the_shape_of_the_call() -> None:
    refusal = commands.refusal_before_waiting(
        _command("replace_memory"), Path("."), {"old_path": OLD, "by": NEW, "title": "Retry rule", "reason": WHY})

    assert refusal is not None and "title" in str(refusal)

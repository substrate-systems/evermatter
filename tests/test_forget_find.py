"""`forget.find` on an invented family in a memory of a thousand pages, and its rules on small ones."""

from __future__ import annotations

import pytest
from forget_world import CASES, NOTES, every_byte, family, fill, page, state, write
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_vault_store_migration import build_indexes, migrate_apply
from test_vault_store_migration import vault as pages_vault  # noqa: F401 - a fixture

from evermatter import commands
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.forget import find as find_module
from evermatter.forget.find import find as search
from evermatter.governance.principal import (
    RequestPrincipal,
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.init import init_vault
from evermatter.writer_lease import invoke_command

COMMAND = next(command for command in commands.PRODUCT_COMMANDS if command.name == "find_statement")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A new memory with its log folder set elsewhere and no assistant's helper folder on the computer."""
    root = tmp_path / "vault"
    init_vault(root)
    logs = tmp_path / "logs elsewhere"
    logs.mkdir()
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(logs))
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(tmp_path / "helpers"))
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state root"))
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "leases"))
    return root


def find(root, *wordings, **arguments):
    with request_scope(owner_principal(surface="mcp")):
        return invoke_command(COMMAND, root, wordings=list(wordings), **arguments)


def parts(root, *wordings, **arguments):
    """Every reply of one search, each asked for with the `next` of the one before."""
    replies = [find(root, *wordings, **arguments)]
    while mark := replies[-1]["to_read"].get("next"):
        replies.append(find(root, *wordings, **arguments | {"next": mark}))
        assert len(replies) < 500
    return replies


def found(reply):
    return {entry["path"] for entry in reply["found"]}


def to_read(reply):
    return {entry["path"] for entry in reply["to_read"]["texts"]}


def test_every_planted_place_of_twenty_cases_is_found_in_a_memory_of_a_thousand_pages(home):
    """Defect: a place that keeps the words is left out, or a text that a link ties is not named for reading."""
    fill(home, 1000)
    with request_scope(owner_principal()), connection.open_writer(
            connection.store_path(home), lease_check=lambda: True) as handle, library_scope():
        cases = family(home, CollectionWriter(home, handle))
    assert len(cases) == len(CASES) == 20

    for case in cases:
        reply = find(home, case.statement)
        places = {(entry["path"], reference.get("table", "")) for entry, reference in
                  zip(reply["found"], reply["diagnostics"]["places"], strict=True)}
        missed = [kind for kind, place in case.planted.items() if place not in places]
        assert not missed, f"{case.statement}: {missed}"
        assert case.linked in found(reply) | to_read(reply), case.statement
        assert case.unlinked not in found(reply) | to_read(reply), case.statement
        assert case.lookalike_page not in found(reply) | to_read(reply), case.statement
        assert not any(case.lookalike in entry["text"] for entry in reply["found"]), case.statement
        assert any("no link to a found page were not read" in note for note in reply["notes"])
        assert reply["to_read"]["not_read"] == 0, case.statement


def test_find_changes_no_byte_of_the_memory_its_state_or_its_logs(home, tmp_path):
    with request_scope(owner_principal()), connection.open_writer(
            connection.store_path(home), lease_check=lambda: True) as handle, library_scope():
        family(home, CollectionWriter(home, handle))
    before = every_byte(tmp_path, state(home).parent)

    with request_scope(owner_principal()):
        assert search(home, ["Mira swims"])["found"]

    assert every_byte(tmp_path, state(home).parent) == before


def test_a_found_page_is_shown_whole_so_a_second_sentence_is_seen(home):
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims.\n\nThe water is her second home."))

    [entry] = find(home, "Mira swims")["found"]

    assert entry["kind"] == "page"
    assert "The water is her second home." in entry["text"]


def test_sixty_linked_texts_come_in_two_parts_and_the_second_call_gives_the_last_ten(home):
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    linked = {write(home, f"{NOTES}/letter-{number:02d}.md", page(f"Letter {number}", "She was wet. [[pool]]"))
              for number in range(60)}

    first = find(home, "Mira swims")
    assert len(first["to_read"]["texts"]) == 50
    assert first["to_read"]["not_read"] == 10
    second = find(home, "Mira swims", next=first["to_read"]["next"])

    assert len(second["to_read"]["texts"]) == 10
    assert second["to_read"]["not_read"] == 0 and "next" not in second["to_read"]
    assert to_read(first) | to_read(second) == linked


def test_a_read_between_two_parts_of_the_list_does_not_outdate_it(home, tmp_path):
    """Defect: reading a listed page adds a line to the log of reads, and that line outdates the rest of the list."""
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    for number in range(60):
        write(home, f"{NOTES}/letter-{number:02d}.md", page(f"Letter {number}", "She was wet. [[pool]]"))
    first = find(home, "Mira swims")
    (tmp_path / "logs elsewhere" / "reads.jsonl").write_text(f'{{"path": "{NOTES}/pool.md"}}\n')

    second = find(home, "Mira swims", next=first["to_read"]["next"])

    assert {f"{NOTES}/letter-{number:02d}.md" for number in range(50, 60)} <= to_read(second)


def test_a_list_that_changed_is_refused_and_the_refusal_says_to_start_again(home):
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    for number in range(60):
        write(home, f"{NOTES}/letter-{number:02d}.md", page(f"Letter {number}", "She was wet. [[pool]]"))
    mark = find(home, "Mira swims")["to_read"]["next"]
    (home / NOTES / "letter-07.md").unlink()
    # As after a restart: only then is the whole search made again.
    find_module._runs.clear()

    for outdated in (mark, "50", "first", "9999:0123456789abcdef"):
        with pytest.raises(OpError) as refusal:
            find(home, "Mira swims", next=outdated)
        assert refusal.value.code == "FORGET_NEXT_OUTDATED"
        assert "without `next`" in refusal.value.remediation


def test_links_tie_in_both_directions_and_by_id_path_and_file_name(home):
    identity = "0a1b2c3d-0000-4000-8000-00000000abcd"
    write(home, f"{NOTES}/Pool Days.md", page("Pool Days", "Mira swims. See [[plan]].", identity))
    tied = {
        write(home, f"{NOTES}/plan.md", page("Plan", "Monday, water.")),
        write(home, f"{NOTES}/by-id.md", page("By id", f"As in evermatter://memory/{identity}.")),
        write(home, f"{NOTES}/by-path.md", page("By path", "Moved to Notes/Insights/Pool Days.md today.")),
        write(home, f"{NOTES}/by-markdown.md", page("By link", "[there](Pool%20Days.md)")),
        write(home, f"{NOTES}/by-name.md", page("By name", "I read Pool Days.md again.")),
    }
    write(home, f"{NOTES}/apart.md", page("Apart", "Pool days are over. [[plan]]"))

    assert to_read(find(home, "Mira swims")) == tied


def test_a_known_page_is_read_and_its_links_are_followed(home):
    identity = "0a1b2c3d-0000-4000-8000-00000000abcd"
    known = write(home, f"{NOTES}/pool.md", page("Pool", "She is there every week.", identity))
    linked = write(home, f"{NOTES}/bag.md", page("Bag", "A towel. [[pool]]"))

    for reference in (known, known.removeprefix("Knowledge Base/"), f"evermatter://memory/{identity}"):
        reply = find(home, "Mira swims", known=[reference])
        assert to_read(reply) == {known, linked}, reference

    reply = find(home, "Mira swims", known=[known, "Notes/nowhere.md"])
    assert any(note.startswith("Known page 2 was not found") for note in reply["notes"])


def test_the_reply_leads_with_what_the_person_can_hear_and_carries_the_steps(home):
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))

    reply = find(home, "Mira swims")

    assert next(iter(reply)) == "summary"
    assert reply["summary"].startswith("I found the words in 1 place.")
    assert reply["summary"].endswith("Nothing was removed.")
    steps = " ".join(reply["next_steps"])
    for step in ("Drop lookalikes", "Mark the exact sentence", "that nobody marks", "not checked", "Ask the person before", "can find but not yet remove"):
        assert step in steps
    assert "in other words could still be there and was not read" in reply["strongest_answer"]
    [reference] = reply["diagnostics"]["places"]
    assert len(reference["check"]) == 64
    assert "check" not in reply["found"][0]


def test_no_reply_names_a_way_to_remove(home):
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))

    assert "forget.remove" not in repr(find(home, "Mira swims")) + (COMMAND.leaf.__doc__ or "")


def test_the_check_number_changes_with_its_place_and_not_when_a_log_grows(home, tmp_path):
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    log = tmp_path / "logs elsewhere" / "evermatter.log"
    log.write_text("one\nMira swims\n")

    def checks():
        reply = find(home, "Mira swims")
        return {entry["path"]: reference["check"] for entry, reference in
                zip(reply["found"], reply["diagnostics"]["places"], strict=True)}

    before = checks()
    with log.open("a") as grown:
        grown.write("two\n")
    assert checks() == before
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims. Often."))
    after = checks()
    assert after["evermatter.log"] == before["evermatter.log"]
    assert after[f"{NOTES}/pool.md"] != before[f"{NOTES}/pool.md"]


@pytest.mark.parametrize(("wordings", "code", "change"), [
    ([], "FORGET_WORDINGS_MISSING", "between one and ten"),
    ([f"wording {number}" for number in range(11)], "FORGET_WORDINGS_TOO_MANY", "second call"),
    (["Mira swims", "  \n"], "FORGET_WORDING_EMPTY", "leave that wording out"),
])
def test_a_refused_list_of_wordings_says_what_to_change_and_repeats_none(home, wordings, code, change):
    with pytest.raises(OpError) as refusal:
        find(home, *wordings)

    assert refusal.value.code == code
    assert change in refusal.value.remediation
    assert "Mira" not in str(refusal.value) + refusal.value.remediation


def test_a_very_short_word_is_searched_and_the_reply_says_that_it_finds_many_places(home):
    write(home, f"{NOTES}/tea.md", page("Neighbour", "Tea came late."))

    replies = parts(home, "Tea")
    reply = replies[0]

    assert f"{NOTES}/tea.md" in set().union(*map(found, replies))
    assert any("very short, so it finds many places" in note for note in reply["notes"])
    assert not any("very short" in note for note in find(home, "Tea came late")["notes"])


def test_every_caller_without_full_access_gets_one_refusal_before_anything_is_read(home, monkeypatch):
    """Defect: the refusal, or the work before it, differs by whether a page that the caller may not see holds the words."""
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    from evermatter.forget import folders

    monkeypatch.setattr(folders.Places, "__init__", lambda *_: pytest.fail("a refused call read the memory"))
    refusals = set()
    for principal in (
        RequestPrincipal(audience_id="external", surface="mcp"),
        RequestPrincipal(audience_id="team", surface="mcp"),
    ):
        for arguments in (
            {"wordings": ["Mira swims"]}, {"wordings": ["Nobody said this"]}, {"wordings": []},
            {"wordings": ["x"] * 11}, {"wordings": ["Mira swims"], "next": "50:0123456789abcdef"},
            {"wordings": ["Mira swims"], "known": [f"{NOTES}/pool.md"]},
        ):
            with request_scope(principal), pytest.raises(OpError) as refusal:
                invoke_command(COMMAND, home, **arguments)
            refusals.add((refusal.value.code, refusal.value.message, refusal.value.remediation, repr(refusal.value.details)))
    assert len(refusals) == 1
    [(code, *said)] = refusals
    assert code == "FORGET_OWNER_ONLY"
    assert not any(word in " ".join(said) for word in ("pool", "Mira", NOTES))


def test_a_memory_whose_pages_the_store_holds_is_searched_in_the_store_and_in_its_files(pages_vault):  # noqa: F811
    """Defect: only one of the two copies is found, or the search tables of the store flood the texts to read."""
    pool = write(pages_vault, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    bag = write(pages_vault, f"{NOTES}/bag.md", page("Bag", "A towel for [[pool]]."))
    build_indexes(pages_vault)
    assert migrate_apply(pages_vault) == 0
    write(pages_vault, bag, "changed on the disk alone, Mira swims")

    reply = find(pages_vault, "Mira swims")
    tables = {(reference.get("table"), entry["path"]) for entry, reference in
              zip(reply["found"], reply["diagnostics"]["places"], strict=True)}
    read = [entry for entry in reply["to_read"]["texts"] if entry["path"] == "collections.sqlite"]

    assert {(None, pool), (None, bag), ("store_pages", "collections.sqlite")} <= tables
    assert any("A towel for" in entry["text"] for entry in read)
    assert not any("lookup_key" in entry["text"] for entry in read)


def test_what_the_program_itself_keeps_of_a_page_it_wrote_changed_and_deleted_is_found(home):
    """Defect: the planted places have a form that the program does not write."""
    by_name = {command.name: command for command in commands.COMMANDS + commands.PRODUCT_COMMANDS}
    with request_scope(owner_principal(surface="mcp")):
        path = invoke_command(
            by_name["remember"], home, title="Pool days", status="draft",
            content="# Pool days\n\nMira swims every week.\n\n## Observations\n\n- [fact] The pool opens at seven\n",
        )["path"]
        invoke_command(
            by_name["edit"], home, path=path, why="reworded", old_string="Mira swims every week", new_string="She trains")
        kinds = {entry["kind"] for entry in find(home, "Mira swims")["found"]}
        assert "compiled history" in kinds and "page" not in kinds
        invoke_command(by_name["edit"], home, path=path, why="back", old_string="She trains", new_string="Mira swims often")
        invoke_command(by_name["delete"], home, path=path, confirm=True)

    entries = {entry["kind"]: entry for entry in find(home, "Mira swims")["found"]}

    assert "Mira swims often" in entries["bin entry"]["text"]
    assert "Mira swims every week" in entries["compiled history"]["text"]
    assert not any(entry["path"] == path for entry in entries.values())

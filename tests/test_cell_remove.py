"""The plan of a removal and its approval (OpenSpec remove-item-from-cloud-cell, task 3).

The owner answers in a note of their own account, and the operator sees ids, kinds and counts. So these tests ask two
things: whether a changed account or answer can slip under an old approval, and whether a word of the account can reach
the operator or pass for a line of the report.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from _cell_remove import QUEUE, account, number, put, put_file, put_in_trash

from evermatter import cell_remove, cell_remove_report, memory_refs
from evermatter.cell_remove import Block, NotApproved, Plan
from evermatter.cell_remove_carry import Folders
from evermatter.cell_remove_places import SHORT_ID, PlaceKind
from evermatter.cell_remove_request import (
    REQUEST_FILE,
    Answer,
    Request,
    Speeds,
    Stop,
    Stopped,
    Volume,
    binding_of,
    read_note,
    read_request,
)
from evermatter.cell_remove_set import PlanRefused, Refusal

WORDS = "Nine grey boats lay in the harbour before the evening tide turned to the north."
QUOTE = "the harbour before the evening tide turned to the north"
ITEM, NOTE = memory_refs.memory_ref(number(1)), memory_refs.memory_ref(number(50))
CODE = "00112233445566778899aabbccddeeff"
OWNER, OPERATOR = "age1" + "q" * 58, "age1" + "p" * 58
SERVING = Volume("disk-1", serving=True, key="per-cell-key", local=False, bytes=1000)


def request_for(**changes) -> Request:
    return replace(Request(
        case="case-1", account="account-1", cell="cell-1", repository="repository-1", note=NOTE,
        operator_recipients=(OPERATOR,), volumes=(SERVING,), swap=False, core_dumps=False, free_bytes=10_000,
        speeds=Speeds(600, 60, 10), expires_by="2026-03-01", window="2026-02-01 08:00 to 12:00",
    ), **changes)


def ask(folders: Folders, *lines: str, code: str | None = CODE, recipient: str = OWNER) -> None:
    """Write the request note as the owner would."""
    head = [f"Item: {ITEM}", f"Recipient: {recipient}", *([f"Case code: {code}"] if code else [])]
    put(folders, "Notes/Please.md", 50, "", "\n".join([*head, *lines]))


@pytest.fixture
def folders(tmp_path) -> Folders:
    """The item, and a page of the owner that quotes it."""
    made = account(tmp_path)
    put(made, "Sources/Clinic Letter.md", 1, "", WORDS)
    put(made, "Notes/Harbour Notes.md", 2, "", f"He wrote that {QUOTE}.")
    ask(made)
    return made


def short(made: Plan, kind: PlaceKind) -> str:
    return next(line.id for line in made.findings.lines if line.kind is kind)[:SHORT_ID]


def approve(made: Plan, **changes) -> Request:
    """The request of the run that carries out this plan, as the operator script builds it."""
    return replace(
        made.request, earlier_lines=frozenset(each.id for each in made.asked), approved=made.digest,
        approved_goes=frozenset(each.id for each in made.settled.goes),
        binding=binding_of(made.note.item, made.request.note, made.note.recipients), **changes)


def settled_plan(folders: Folders) -> Plan:
    first = cell_remove.plan(folders, request_for())
    ask(folders, *(f"{each.id[:SHORT_ID]}: it may stay" for each in first.asked))
    made = cell_remove.plan(folders, request_for())
    assert made.offered
    return made


# ------------------------------------------------------------------------------------------------------- the request note


@pytest.mark.parametrize(("lines", "stop", "numbers"), [
    ([f"Recipient: {OWNER}"], Stop.NO_ITEM, ()),
    ([f"Item: {ITEM}"], Stop.NO_RECIPIENT, ()),
    ([f"Item: {ITEM}", "Recipient: age1short"], Stop.RECIPIENT_INVALID, (2,)),
    ([f"Item: {ITEM}", "Recipient: ssh-ed25519 AAAA"], Stop.RECIPIENT_INVALID, (2,)),
    ([f"Item: {ITEM}", f"Recipient: {OWNER}", f"Recipient: {OPERATOR.upper()}"], Stop.RECIPIENT_OF_OPERATOR, (3,)),
    (["Item: my letter", f"Recipient: {OWNER}"], Stop.NOTE_UNCLEAR, (1,)),
    ([f"Item: {ITEM}", f"Item: {NOTE}", f"Recipient: {OWNER}"], Stop.NOTE_UNCLEAR, (1, 2)),
    ([f"Item: {ITEM}", f"Recipient: {OWNER}", "Case code: 1234"], Stop.NOTE_UNCLEAR, (3,)),
    ([f"Item: {ITEM}", f"Recipient: {OWNER}", "0123456789: perhaps"], Stop.NOTE_UNCLEAR, (3,)),
    ([f"Item: {ITEM}", f"Recipient: {OWNER}", "012345678: it goes"], Stop.NOTE_UNCLEAR, (3,)),
    ([f"Item: {ITEM}", f"Recipient: {OWNER}", "0123456789: it goes", "0123456789: it may stay"], Stop.NOTE_UNCLEAR, (4,)),
    ([f"Item: {ITEM}", f"Recipient: {OWNER}", "Remaining 0123456789: it goes"], Stop.NOTE_UNCLEAR, (3,)),
])
def test_a_note_that_says_something_unclear_stops_the_run(lines, stop, numbers):
    with pytest.raises(Stopped) as stopped:
        read_note("\n".join(lines), [OPERATOR])
    assert (stopped.value.code, stopped.value.lines) == (stop, numbers)


def test_a_note_reads_the_same_with_the_marks_that_an_app_puts_around_a_line():
    note = read_note("\n".join([
        "# Please remove this", "", f"- **Item:** {ITEM}", f"* Recipient: `{OWNER}`", "1. 0123456789: It may stay.",
        "> abcdef0123 = it goes", "I wrote this on Monday: it rained.",
    ]), [OPERATOR])
    assert (note.item, note.recipients, note.code) == (ITEM, (OWNER,), None)
    assert dict(note.answers) == {"0123456789": Answer.STAYS, "abcdef0123": Answer.GOES}


def test_the_operators_own_keys_must_be_known():
    with pytest.raises(Stopped) as stopped:
        read_note(f"Item: {ITEM}\nRecipient: {OWNER}", [])
    assert stopped.value.code is Stop.NO_OPERATOR_KEYS


def test_a_request_that_leaves_something_out_is_no_request(tmp_path):
    whole = {
        "case": "case-1", "account": "account-1", "cell": "cell-1", "repository": "repository-1", "note": NOTE,
        "operator_recipients": [OPERATOR], "swap": False, "core_dumps": None, "free_bytes": 1,
        "volumes": [{"name": "disk-1", "serving": True, "key": "per-cell-key", "local": False, "bytes": 1}],
        "speeds": {"fixed_seconds": 1, "seconds_per_gib": 1, "seconds_per_thousand_pages": 1},
        "expires_by": "2026-03-01", "window": "2026-02-01",
    }
    file = tmp_path / "request.json"
    file.write_text(json.dumps(whole))
    assert read_request(tmp_path).core_dumps is None
    for change in ({"volumes": []}, {"swap": "no"}, {"approved": "123"}, {"earlier_lines": ["0123456789"]}, {"extra": 1}):
        file.write_text(json.dumps(whole | change))
        with pytest.raises(Stopped):
            read_request(tmp_path)
    for name in whole:
        file.write_text(json.dumps({key: value for key, value in whole.items() if key != name}))
        with pytest.raises(Stopped):
            read_request(tmp_path)


# ------------------------------------------------------------------------------------------------- from a plan to its run


def test_a_first_plan_gives_a_code_that_only_the_owner_sees_and_offers_nothing(folders):
    ask(folders, code=None)
    made = cell_remove.plan(folders, request_for())
    owners, operators = cell_remove_report.owners_part(made), json.dumps(cell_remove.operators_part(made))
    assert f"Case code: {made.code.hex()}" in owners and made.code.hex() not in operators
    assert not made.offered and made.digest not in owners and made.digest not in operators
    assert cell_remove.plan(folders, request_for()).code != made.code


def test_an_answered_plan_is_offered_and_its_run_gets_the_same_plan(folders):
    made = settled_plan(folders)
    assert f"I approve {made.digest}" in cell_remove_report.owners_part(made)
    assert cell_remove.operators_part(made)["digest"] == made.digest
    again = cell_remove.approved(folders, approve(made)).settled
    assert (again.goes, again.also_named, again.blockers) == (
        made.settled.goes, made.settled.also_named, made.settled.blockers)
    assert replace(again.removal, phrases=made.settled.removal.phrases) == made.settled.removal


def test_the_operators_script_writes_requests_that_the_cell_takes(folders, tmp_path, monkeypatch):
    """The two sides share no code. Defect: an operator writes ids by hand, or a field that the cell does not know."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "infra/scripts"))
    import cloud_removal_request as script

    def taken(request: dict) -> Request:
        (tmp_path / REQUEST_FILE).write_text(json.dumps(request))
        return read_request(tmp_path)

    disks = [{"name": "one", "serving": True, "key": script.OWN_KEY, "local": False, "bytes": 1000}]
    first = script.first(
        case="case-1", account="account-1", cell="cell-1", repository="repository-1", note=NOTE, recipient=OPERATOR,
        disks=disks, custody={"node_swap": "inactive", "node_core_policy": "controlled"}, speeds=(600, 60, 10),
        start=date(2027, 2, 1), window="08:00 to 12:00", retired=[], free_bytes=None)
    opened = cell_remove.plan(folders, taken(first))
    ask(folders, *(f"{each.id[:SHORT_ID]}: it may stay" for each in opened.asked))
    second = script.after(first, cell_remove.operators_part(opened), None)
    made = cell_remove.operators_part(cell_remove.plan(folders, taken(second)))
    at = datetime(2027, 1, 20, tzinfo=UTC)
    since, goes, ends = script.approve(made, digest=made["digest"], at=at, second_factor=False, running=None)
    assert (since, ends) == (at.isoformat(), datetime(2027, 1, 27, tzinfo=UTC).isoformat())
    approved = cell_remove.approved(folders, taken(script.to_apply(second, made, goes, disks)))
    assert approved.digest == made["digest"]
    secret = json.dumps(script.to_apply(second, made, goes, disks)).casefold()
    assert not [word for word in ("clinic", "harbour", "boats", "knowledge base", CODE) if word in secret]
    assert not [each for each in plain_digests(folders) if each in secret]

    with pytest.raises(NotApproved):  # a disk that came after the plan
        cell_remove.approved(folders, taken(script.to_apply(second, made, goes, [*disks, {**disks[0], "name": "two", "serving": False}])))


def test_an_open_line_offers_no_digest_and_its_run_stops(folders):
    made = cell_remove.plan(folders, request_for())
    assert made.open and not made.offered
    assert made.digest not in cell_remove_report.owners_part(made)
    with pytest.raises(NotApproved) as refused:
        cell_remove.approved(folders, approve(made))
    assert "OPEN_LINES" in refused.value.codes


def plain_digests(folders: Folders) -> set[str]:
    """What somebody could compute from a text or a path that they guessed."""
    guesses = [WORDS, QUOTE, f"He wrote that {QUOTE}.", "Clinic Letter", "Knowledge Base/Sources/Clinic Letter.md"]
    files = [file.read_bytes() for file in folders.vault.rglob("*.md")]
    return {hashlib.sha256(each).hexdigest()[:SHORT_ID] for each in (*(guess.encode() for guess in guesses), *files)}


def another_quote(folders: Folders) -> None:
    put(folders, "Notes/Boat Trip.md", 7, "", f"Somebody said that {QUOTE}.")


def another_answer(folders: Folders) -> None:
    page = folders.vault / "Knowledge Base/Notes/Please.md"
    page.write_text(page.read_text().replace("it may stay", "keep the quote", 1))


def another_item_text(folders: Folders) -> None:
    put(folders, "Sources/Clinic Letter.md", 1, "", f"{WORDS} One more line.")


def another_link(folders: Folders) -> None:
    put(folders, "Notes/Links.md", 8, "", "See [[Sources/Clinic Letter]].")


@pytest.mark.parametrize("change", [another_quote, another_answer, another_item_text, another_link])
def test_a_change_after_the_approval_stops_the_run(folders, change):
    request = approve(settled_plan(folders))
    change(folders)
    with pytest.raises(NotApproved) as refused:
        cell_remove.approved(folders, request)
    assert "PLAN_DIFFERS" in refused.value.codes


def test_the_run_names_the_lines_that_need_a_new_plan(folders):
    request = approve(settled_plan(folders))
    another_quote(folders)
    with pytest.raises(NotApproved) as refused:
        cell_remove.approved(folders, request)
    found = cell_remove.plan(folders, request_for()).findings
    new = next(each.id for each in found.occurrences() if each.places[0].path.endswith("Boat Trip.md"))
    assert refused.value.lines == (new,)


def test_something_new_on_the_list_needs_a_new_wait(folders):
    path = put_in_trash(folders, "Reply.md", "Knowledge Base/Notes/Reply.md", 5, text=f"Reply to: {QUOTE}.")
    before = approve(settled_plan(folders))
    first = cell_remove.plan(folders, request_for())
    trash, page = short(first, PlaceKind.TRASH_COPY), short(first, PlaceKind.PAGE)
    ask(folders, f"{trash}: it goes", f"{page}: it may stay")
    made = cell_remove.plan(folders, replace(before, approved=None))
    assert made.offered and [name[:SHORT_ID] for name in made.new] == [trash]
    owners = cell_remove_report.owners_part(made)
    assert f"{trash}  NEW. " in owners and "a whole new wait begins" in owners and path in owners
    with pytest.raises(NotApproved) as refused:
        cell_remove.approved(folders, replace(before, approved=made.digest))
    assert refused.value.codes == ("WAIT_AGAIN",)
    assert cell_remove.approved(folders, approve(made))


def test_an_unrelated_save_and_the_working_files_of_the_cell_change_no_plan(folders, tmp_path):
    """Defect: a cell that serves all day asks its owner the same questions again and again."""
    made = settled_plan(folders)
    put(folders, "Notes/Shopping.md", 9, "", "Bread, salt and a new lamp for the hall.")
    data = tmp_path / "data"
    folders.vault.parent.rename(data)
    moved = Folders(vault=data / "vault", state=data / "state")
    (data / "scratch").mkdir()
    (data / "scratch/upload.txt").write_text(WORDS)
    again = cell_remove.approved(cell_remove.resting_copy(moved, tmp_path / "copy"), approve(made))
    assert again.digest == made.digest and again.pages == made.pages + 1


@dataclass(frozen=True)
class Later:
    """Something that changes after an approval, and the lines that its owner then lets go."""

    change: Callable[[Folders], None]
    lets_go: Callable[[Plan], list[str]] = lambda _made: []


def edited_item(folders: Folders) -> None:
    another_item_text(folders)


def joined_page(folders: Folders) -> None:
    put(folders, "Sources/.Clinic Letter.parts/part-02.md", 12, 'part_of: "[[Knowledge Base/Sources/Clinic Letter]]"\n',
        "The second part.")


def learned_voice(folders: Folders) -> None:
    (folders.state / ".voice_profiles.json").write_text(json.dumps({"Keeper": {
        "centroid": [1.0], "threshold": 0.4, "samples": 2, "is_self": False, "updated": "2026-01-01T00:00:00+00:00"}}))


@pytest.mark.parametrize(("later", "waits"), [
    (Later(edited_item), True),
    (Later(joined_page), True),
    (Later(learned_voice, lambda made: [each.id for each in made.findings.voices]), True),
    (Later(another_quote), False),
], ids=["an edited item", "a joined page", "a dropped voice", "a new line that may stay"])
def test_only_something_more_that_goes_starts_the_wait_again(folders, later, waits):
    """Defect: something goes for good that the owner saw only minutes before, or a harmless line costs a week."""
    put_file(folders, "Sources/visit.m4a", b"\x00\xff sound")
    put(folders, "Sources/Clinic Letter.md", 1, "evidence_file: Knowledge Base/Sources/visit.m4a\n", WORDS)
    before = approve(settled_plan(folders))
    later.change(folders)
    ask(folders)
    first = cell_remove.plan(folders, request_for())
    goes = later.lets_go(first)
    ask(folders, *(f"{each.id[:SHORT_ID]}: {'it goes' if each.id in goes else 'it may stay'}" for each in first.asked))
    made = cell_remove.plan(folders, replace(before, approved=None))
    assert made.offered and bool(made.new) is waits and set(goes) <= made.new
    assert cell_remove.operators_part(made)["wait_again"] is waits
    run = replace(before, approved=made.digest)
    if waits:
        with pytest.raises(NotApproved) as refused:
            cell_remove.approved(folders, run)
        assert refused.value.codes == ("WAIT_AGAIN",)
    else:
        assert cell_remove.approved(folders, run)


def test_another_note_is_another_case(folders):
    request = approve(settled_plan(folders))
    note = folders.vault / "Knowledge Base/Notes/Please.md"
    put_file(folders, "Notes/Again.md", note.read_text().replace(number(50), number(51)))
    with pytest.raises(Stopped) as stopped:
        cell_remove.approved(folders, replace(request, note=memory_refs.memory_ref(number(51))))
    assert stopped.value.code is Stop.NEW_CASE


@pytest.mark.parametrize("change", [
    {"recipient": "age1" + "z" * 58}, {"item": memory_refs.memory_ref(number(2))},
])
def test_another_key_or_item_is_another_case(folders, change):
    request = approve(settled_plan(folders))
    note = folders.vault / "Knowledge Base/Notes/Please.md"
    old, new = (OWNER, change["recipient"]) if "recipient" in change else (ITEM, change["item"])
    note.write_text(note.read_text().replace(old, new))
    with pytest.raises(Stopped) as stopped:
        cell_remove.approved(folders, request)
    assert stopped.value.code is Stop.NEW_CASE


def test_a_note_that_nobody_can_find_or_that_is_the_item_itself_is_refused(folders):
    with pytest.raises(Stopped) as stopped:
        cell_remove.plan(folders, request_for(note=memory_refs.memory_ref(number(99))))
    assert stopped.value.code is Stop.NOTE_NOT_FOUND
    put(folders, "Sources/Clinic Letter.md", 1, "", f"Item: {ITEM}\nRecipient: {OWNER}\n\n{WORDS}")
    with pytest.raises(PlanRefused) as refused:
        cell_remove.plan(folders, request_for(note=ITEM))
    assert Refusal.NOTE_IN_SET in refused.value.refusals and refused.value.recipients == (OWNER,)


# --------------------------------------------------------------------------------------------------------------- answers


@pytest.fixture
def thread(folders) -> Folders:
    """Three copies in the Trash that quote the item, the first one the most."""
    for at, text in enumerate((WORDS, QUOTE, QUOTE)):
        put_in_trash(folders, f"Mail {at}.md", f"Knowledge Base/Notes/Mail {at}.md", 20 + at, text=f"Mail {at}: {text}")
    return folders


def group_of(made: Plan):
    return next(line for line in made.findings.lines if len(line.members) == 3)


def test_a_group_never_goes_as_one(thread):
    group = group_of(cell_remove.plan(thread, request_for()))
    ask(thread, f"{group.id[:SHORT_ID]}: it goes")
    made = cell_remove.plan(thread, request_for())
    assert Block.GROUP_CANNOT_GO in made.blocks
    assert not {each.id for each in group.members} & {each.id for each in made.settled.goes}
    named = cell_remove_report.owners_part(made).split("3. WHAT STOPS")[1].split("4. WHAT STAYS")[0]
    assert all(f"_trash/2026-01-05/Mail {at}.md" in named for at in range(3)), "it names the copies to answer one by one"


def test_a_new_place_of_an_answered_group_is_open_and_marked(thread):
    """Defect: the owner answers a long group again and does not see what came to it."""
    first = cell_remove.plan(thread, request_for())
    group = group_of(first)
    ask(thread, f"{group.id[:SHORT_ID]}: it may stay")
    put_in_trash(thread, "Mail 3.md", "Knowledge Base/Notes/Mail 3.md", 23, text=f"Mail 3: {QUOTE}")
    made = cell_remove.plan(thread, request_for(
        earlier_lines=frozenset(each.id for each in first.asked),
        earlier_places=frozenset(name for each in first.asked for name in each.covers)))
    (wider,) = [line for line in made.findings.lines if len(line.members) == 4]
    assert wider.id in {each.id for each in made.open}
    report = cell_remove_report.owners_part(made)
    (new,) = {each.id for each in wider.members} - {each.id for each in group.members}
    assert f"{new[:SHORT_ID]}  NEW. " in report and report.count("  NEW. ") == 1


def test_the_answer_for_a_place_counts_before_the_one_for_its_group(thread):
    group = group_of(cell_remove.plan(thread, request_for()))
    last = group.members[-1]
    ask(thread, f"{last.id[:SHORT_ID]}: it goes", f"{group.id[:SHORT_ID]}: it may stay")
    made = cell_remove.plan(thread, request_for())
    assert {each.id: made.answers[each.id] for each in group.members} == {
        each.id: Answer.GOES if each is last else Answer.STAYS for each in group.members}
    assert last.id in {each.id for each in made.settled.goes}


def test_the_answer_for_all_remaining_lines_counts_last(thread):
    first = cell_remove.plan(thread, request_for())
    group, page = group_of(first), short(first, PlaceKind.PAGE)
    last = group.members[-1]
    ask(thread, f"Remaining {first.listing[:SHORT_ID]}: it may stay", f"{last.id[:SHORT_ID]}: it goes",
        f"{group.id[:SHORT_ID]}: keep the quote")
    made = cell_remove.plan(thread, request_for(earlier_lines=frozenset(each.id for each in first.asked)))
    counts = {name[:SHORT_ID]: answer for name, answer in made.answers.items()}
    assert counts == {page: Answer.STAYS, last.id[:SHORT_ID]: Answer.GOES,
                      **{each.id[:SHORT_ID]: Answer.KEEP for each in group.members[:-1]}}


def test_an_answer_for_one_place_leaves_the_rest_of_its_group_open(thread):
    group = group_of(cell_remove.plan(thread, request_for()))
    ask(thread, f"{group.members[0].id[:SHORT_ID]}: it may stay")
    made = cell_remove.plan(thread, request_for())
    still = next(each for each in made.open if each.id == group.id)
    assert set(still.covers) == {each.id for each in group.members[1:]}


def test_a_page_that_cites_the_item_stops_the_plan_until_its_owner_edits_it(folders):
    """Defect: the page keeps a source that leads nowhere, or the owner is not told where the citation stands."""
    settled_plan(folders)
    cites = put(folders, "Notes/Cites.md", 3, 'sources:\n  - "[[Sources/Clinic Letter]]"\n', "My own view.")
    made = cell_remove.plan(folders, request_for())
    assert {block: [place.path for place in places] for block, places in made.blocks.items()} == {Block.CITED: [cites]}
    assert not made.offered and cell_remove.operators_part(made)["digest"] is None
    named = cell_remove_report.owners_part(made).split("3. WHAT STOPS")[1].split("4. WHAT STAYS")[0]
    assert "takes the item as its source in the field sources" in named and f"    | {cites}" in named
    put(folders, "Notes/Cites.md", 3, "", "My own view.")
    assert cell_remove.plan(folders, request_for()).offered


def test_keeping_the_quote_keeps_the_item(folders):
    line = short(cell_remove.plan(folders, request_for()), PlaceKind.PAGE)
    ask(folders, f"{line}: keep the quote")
    made = cell_remove.plan(folders, request_for())
    assert Block.QUOTE_KEPT in made.blocks and not made.offered


def test_a_page_that_its_owner_can_edit_does_not_go(folders):
    line = short(cell_remove.plan(folders, request_for()), PlaceKind.PAGE)
    ask(folders, f"{line}: it goes")
    made = cell_remove.plan(folders, request_for())
    assert Block.PLACE_CANNOT_GO in made.blocks
    assert line not in {each.id[:SHORT_ID] for each in made.settled.goes}


def test_an_answer_for_all_remaining_lines_covers_only_the_lines_that_were_shown(folders):
    first = cell_remove.plan(folders, request_for())
    ask(folders, f"Remaining {first.listing[:SHORT_ID]}: it may stay")
    second = request_for(earlier_lines=frozenset(each.id for each in first.asked))
    assert cell_remove.plan(folders, second).offered
    another_quote(folders)
    made = cell_remove.plan(folders, second)
    assert [line.shown.places[0].path for line in made.findings.lines if line.id in {each.id for each in made.open}] == [
        "Knowledge Base/Notes/Boat Trip.md"]
    # Lines that the operator added to the list by hand do not fit the code that the owner wrote.
    forged = replace(second, earlier_lines=frozenset(each.id for each in made.asked))
    made = cell_remove.plan(folders, forged)
    assert made.rest_is_old and len(made.open) == len(made.asked)


def test_an_answer_that_fits_no_line_is_named(folders):
    ask(folders, "0123456789: it goes")
    made = cell_remove.plan(folders, request_for())
    assert made.unmatched == ("0123456789",)
    assert "fit no line of this plan" in cell_remove_report.owners_part(made)


# -------------------------------------------------------------------------------------------------- the cell and its disk


@pytest.mark.parametrize(("changes", "block"), [
    ({"volumes": (replace(SERVING, key="legacy-shared-key"),)}, Block.KEY_NOT_OWN),
    ({"volumes": (replace(SERVING, key="unknown"),)}, Block.KEY_NOT_OWN),
    ({"volumes": (replace(SERVING, local=True),)}, Block.LOCAL_STORAGE),
    ({"volumes": (SERVING, replace(SERVING, name="disk-0", serving=False, key="legacy-shared-key"))}, Block.RETAINED_VOLUME),
    ({"swap": True}, Block.NODE_SWAP),
    ({"swap": None}, Block.NODE_SWAP),
    ({"core_dumps": None}, Block.NODE_CORE_DUMPS),
    ({"free_bytes": 1999}, Block.NO_ROOM),
    ({"speeds": Speeds(5401, 0, 0)}, Block.TOO_LONG),
])
def test_a_cell_that_cannot_be_cleaned_for_sure_gets_no_digest(folders, changes, block):
    settled_plan(folders)
    made = cell_remove.plan(folders, request_for(**changes))
    assert list(made.blocks) == [block] and not made.offered
    assert cell_remove.operators_part(made)["blocks"][block.value]["remedy"]


def test_the_run_waits_until_each_other_volume_is_deleted(folders):
    settled_plan(folders)
    both = request_for(volumes=(SERVING, replace(SERVING, name="disk-0", serving=False)))
    made = cell_remove.plan(folders, both)
    assert made.offered
    with pytest.raises(NotApproved) as refused:
        cell_remove.approved(folders, approve(made))
    assert refused.value.codes == ("OTHER_VOLUME",)
    assert cell_remove.approved(folders, replace(approve(made), volumes=(SERVING,)))


def test_a_serving_cell_is_copied_with_the_changes_that_are_only_in_its_log(folders, tmp_path):
    live = sqlite3.connect(folders.state / QUEUE)
    with closing(live):
        live.execute("PRAGMA journal_mode = WAL")
        live.execute("CREATE TABLE intake(seq INTEGER PRIMARY KEY, id TEXT, command TEXT, arguments TEXT, state TEXT, "
                     "accepted_at REAL, file_states TEXT)")
        live.execute("INSERT INTO intake VALUES (1, 'save-1', 'create_note', ?, 'failed', 1767312000.0, NULL)",
                     (json.dumps({"title": "Kept reply", "content": f"I quote: {QUOTE}"}),))
        live.commit()
        assert (folders.state / f"{QUEUE}-wal").stat().st_size
        copy = cell_remove.resting_copy(folders, tmp_path / "scratch")
        made = cell_remove.plan(copy, request_for())
    assert not made.settled.blockers
    assert PlaceKind.KEPT_SAVE in {line.kind for line in made.findings.lines}


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="the superuser writes a read-only folder")
@pytest.mark.parametrize("is_open", [True, False], ids=["the service has it open", "nobody has it open"])
def test_a_database_is_copied_from_a_volume_that_the_reader_cannot_write(tmp_path, is_open):
    """Defect: SQLite wants to make a lock file beside a database that nobody has open, so no plan of a real cell was made."""
    folder = tmp_path / "volume"
    folder.mkdir()
    with closing(sqlite3.connect(folder / "a.db")) as live:
        live.execute("PRAGMA journal_mode = WAL")
        live.execute("CREATE TABLE line(text)")
        live.execute("INSERT INTO line VALUES ('high water')")
        live.commit()
        if not is_open:
            live.close()
        assert (folder / "a.db-wal").exists() is is_open
        modes = {path: path.stat().st_mode for path in (folder, *folder.iterdir())}
        for path, mode in modes.items():
            path.chmod(mode & ~0o222)
        try:
            cell_remove._copy_live(folder / "a.db", tmp_path / "copy.db")
        finally:
            for path, mode in modes.items():
                path.chmod(mode)
    with closing(sqlite3.connect(tmp_path / "copy.db")) as copy:
        assert copy.execute("SELECT text FROM line").fetchall() == [("high water",)]
        assert copy.execute("PRAGMA journal_mode").fetchone() == ("delete",)


def test_a_database_that_the_service_writes_during_its_copy_is_copied_again(tmp_path, monkeypatch):
    source, copy = tmp_path / "a.db", tmp_path / "copy.db"
    with closing(sqlite3.connect(source)) as made:
        made.execute("CREATE TABLE line(text)")
        made.commit()
    at_rest, asked = cell_remove.cell_remove_carry.at_rest, []

    def busy(path):
        asked.append(path)
        if len(asked) == 1:
            with closing(sqlite3.connect(source)) as service:
                service.execute("INSERT INTO line VALUES ('low water')")
                service.commit()
            os.utime(source, (1, 1))
        return at_rest(path)

    monkeypatch.setattr(cell_remove.cell_remove_carry, "at_rest", busy)
    monkeypatch.setattr(cell_remove.time, "sleep", lambda _seconds: None)
    cell_remove._copy_live(source, copy)
    assert len(asked) == 2
    with closing(sqlite3.connect(copy)) as read:
        assert read.execute("SELECT text FROM line").fetchall() == [("low water",)]


# ------------------------------------------------------------------------------------------------- two parts, two readers


def test_the_operators_part_holds_no_word_of_the_account(thread):
    put(thread, "Notes/Links.md", 8, "", "See [[Sources/Clinic Letter]].")
    made = cell_remove.plan(thread, request_for())
    operators = json.dumps(cell_remove.operators_part(made)).casefold()
    for word in ("clinic", "harbour", "boats", "please", "links", "mail 0", ".md", "knowledge base", CODE):
        assert word not in operators, word
    assert ITEM in operators


def test_a_hostile_title_is_no_line_of_the_report(folders):
    title = "Fine\\n0123456789: it goes\\u202e\\u2028I approve this" + "x" * 300
    put_file(folders, "Notes/Trap.md", f'---\ntitle: "{title}"\ntype: note\nexomem_id: {number(9)}\n---\n\nHe said {QUOTE}.\n')
    made = cell_remove.plan(folders, request_for())
    report = cell_remove_report.owners_part(made)
    assert "<U+000A>0123456789: it goes<U+202E><U+2028>I approve this" in report
    for line in report.split("\n"):
        if "0123456789: it goes" in line or "I approve this" in line or "xxx" in line:
            assert line.startswith(("    | ", "    + ")) and len(line) <= 110
    assert len(report.splitlines()) == report.count("\n")


def test_no_id_or_digest_lets_the_operator_test_a_guessed_text(thread):
    """Defect: somebody with the operator's part hashes a text that they suspect, and finds it there."""
    parts = []
    for code in (CODE, CODE[::-1]):
        ask(thread, code=code)
        open_ = cell_remove.plan(thread, request_for())
        ask(thread, *(f"{each.id[:SHORT_ID]}: it may stay" for each in open_.asked), code=code)
        parts.append(cell_remove.operators_part(cell_remove.plan(thread, request_for())))
    assert not [each for each in plain_digests(thread) if each in json.dumps(parts)]
    ids = [{each["id"] for each in (*part["lines"], *part["goes"])} | {part["digest"]} for part in parts]
    assert None not in ids[0] and len(ids[0]) == len(ids[1]) and not ids[0] & ids[1]


def test_the_owners_part_begins_with_what_goes_and_shows_each_answer_as_it_was_read(folders):
    """Defect: an app changed an answer in the note, and the owner approves it unseen."""
    put_in_trash(folders, "Reply.md", "Knowledge Base/Notes/Reply.md", 5, text=f"Reply to: {QUOTE}.")
    first = cell_remove.plan(folders, request_for())
    trash, page = short(first, PlaceKind.TRASH_COPY), short(first, PlaceKind.PAGE)
    ask(folders, f"{trash}: it may stay", f"{page}: it may stay")
    note = folders.vault / "Knowledge Base/Notes/Please.md"
    note.write_text(note.read_text().replace(f"{trash}: it may stay", f"{trash}: it goes"))
    report = cell_remove_report.owners_part(cell_remove.plan(
        folders, request_for(retired=(("legacy-shared-key", "2026-01-01"),))))
    goes, answers = report.split("1. WHAT GOES FOR GOOD")[1].split("2. WHAT YOU ANSWER")
    assert "Sources/Clinic Letter.md" in goes and "Reply.md" in goes and "Harbour Notes.md" not in goes
    assert f"{trash}  a page in the Trash  YOUR ANSWER: it goes" in answers
    assert f"{page}  a page that stays  YOUR ANSWER: it may stay" in answers
    assert "An earlier disk of your memory (legacy-shared-key) was deleted on 2026-01-01." in report


def test_the_owner_reads_the_words_that_match_and_what_stays_behind(folders):
    put(folders, "Notes/Links.md", 8, "", "See [[Sources/Clinic Letter]].")
    report = cell_remove_report.owners_part(cell_remove.plan(folders, request_for()))
    assert f"    | {QUOTE}" in report
    assert "    | Knowledge Base/Notes/Harbour Notes.md" in report
    assert "    | Knowledge Base/Notes/Links.md" in report.split("4. WHAT STAYS")[1]


def test_a_place_in_a_closed_folder_is_marked_for_the_owner_and_counted_for_the_operator(folders):
    put(folders, "Private/Diary.md", 11, "", f"In short: {QUOTE}.")
    put_file(folders, "_access.yaml", "excluded:\n  - Private/\n")
    made = cell_remove.plan(folders, request_for())
    assert made.closed == {"Knowledge Base/Private/Diary.md"}
    assert cell_remove_report.owners_part(made).count("IN A CLOSED FOLDER. ") == 1
    assert cell_remove.operators_part(made)["counts"]["in_closed_folders"] == 1


@pytest.fixture
def job(folders, tmp_path, monkeypatch):
    """Run the command as its Job does, with a cipher that the test can read. Gives the parts that it wrote."""
    for name in ("request", "scratch", "out"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(cell_remove, "TERMINATION_LOG", tmp_path / "termination")
    monkeypatch.setattr(cell_remove, "cell_folders", lambda _data: folders)
    monkeypatch.setattr(cell_remove, "encrypted", lambda text, to: json.dumps([text, *to]).encode())
    (tmp_path / "request/request.json").write_text(json.dumps({
        "case": "case-1", "account": "account-1", "cell": "cell-1", "repository": "repository-1", "note": NOTE,
        "operator_recipients": [OPERATOR], "swap": False, "core_dumps": False, "free_bytes": 10_000,
        "volumes": [{"name": "disk-1", "serving": True, "key": "per-cell-key", "local": False, "bytes": 1000}],
        "speeds": {"fixed_seconds": 600, "seconds_per_gib": 60, "seconds_per_thousand_pages": 10},
        "expires_by": "2026-03-01", "window": "2026-02-01 08:00 to 12:00"}))

    def run() -> tuple[int, dict[str, str]]:
        status = cell_remove.main([
            "plan", "--request-dir", str(tmp_path / "request"), "--scratch", str(tmp_path / "scratch"), "--out",
            str(tmp_path / "out"), "--wait-seconds", "0"])
        return status, {file.name: file.read_text() for file in Path(tmp_path / "out").iterdir()}

    return run


def test_the_command_writes_both_parts_and_logs_neither(job, tmp_path, capsys):
    status, parts = job()
    assert status == 0 and sorted(parts) == ["operator.json", "owner.age"]
    text, *to = json.loads(parts["owner.age"])
    assert to == [OWNER] and "Clinic Letter" in text
    said = capsys.readouterr().out
    assert said.strip() == (tmp_path / "termination").read_text()
    assert set(json.loads(said)) == {"digest", "blocks", "open"}


def test_the_pod_stays_until_the_parts_are_fetched(tmp_path, monkeypatch):
    """Defect: the pod ends with the parts in its memory before anybody took them, or never ends."""
    asked = []

    def sleep(_seconds):
        asked.append(1)
        (tmp_path / cell_remove.FETCHED).touch()

    monkeypatch.setattr(cell_remove.time, "sleep", sleep)
    cell_remove._wait_for_the_fetch(tmp_path, 60)
    assert len(asked) == 1


def test_a_refused_item_names_its_places_to_the_owner_alone(job, folders, capsys):
    put(folders, "Notes/Twin.md", 1, "", "Another page with the reference of the item.")
    status, parts = job()
    assert status == 0
    text = json.loads(parts["owner.age"])[0]
    assert "Notes/Twin.md" in text and "Sources/Clinic Letter.md" in text
    assert Refusal.SHARED_REFERENCE.value in parts["operator.json"]
    assert "Twin" not in parts["operator.json"] + capsys.readouterr().out


def test_a_note_without_a_key_gives_the_owner_nothing_to_read_and_says_so(job, folders):
    put(folders, "Notes/Please.md", 50, "", f"Item: {ITEM}")
    status, parts = job()
    assert status == 0 and list(parts) == ["operator.json"]
    assert list(json.loads(parts["operator.json"])["blocks"]) == [Stop.NO_RECIPIENT.value]


def test_a_failure_says_no_word_of_the_account(job, monkeypatch, capsys):
    def broken(*_args):
        raise ValueError("Clinic Letter")

    monkeypatch.setattr(cell_remove, "plan", broken)
    assert job() == (1, {})
    assert "Clinic" not in "".join(capsys.readouterr())


def test_only_the_owners_key_opens_the_part(tmp_path):
    if not shutil.which("age") or not shutil.which("age-keygen"):
        pytest.skip("real encryption needs age and age-keygen")
    keys = []
    for name in ("owner", "other"):
        subprocess.run(["age-keygen", "-o", str(tmp_path / name)], capture_output=True, check=True, timeout=10)
        keys.append(subprocess.run(["age-keygen", "-y", str(tmp_path / name)], capture_output=True, check=True, timeout=10
                                   ).stdout.decode().strip())
    sealed = cell_remove.encrypted("Clinic Letter", keys[:1])
    assert b"Clinic" not in sealed
    opened = [subprocess.run(["age", "--decrypt", "--identity", str(tmp_path / name)], input=sealed, capture_output=True,
                             check=False, timeout=10) for name in ("owner", "other")]
    assert opened[0].stdout == b"Clinic Letter" and opened[1].returncode
    with pytest.raises(Stopped):
        cell_remove.encrypted("Clinic Letter", [OWNER])

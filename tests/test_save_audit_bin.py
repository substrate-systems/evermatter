"""What the daily audit says of a page that a save put into the bin or took out of it (`save_audit_bin`).

Python's own tools make each right save, and the test leaves beside it what the core leaves, as in `test_save_audit_moves`,
whose vault and helpers stand here too. For a wrong save Python plans the right one, and the test commits something else.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any, NamedTuple

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_save_audit import audited, room, spoil  # noqa: F401 - a fixture among them
from test_save_audit_asked import judged
from test_save_audit_moves import (  # noqa: F401 - a fixture among them
    COMMAND,
    Harbour,
    _put,
    buoy,
    elsewhere,
    harbour,
    identity,
    made,
    made_wrong,
    note,
    unjudged,
    without_names,
)
from test_vault_store_default_migration import vault_root  # noqa: F401 - a fixture
from test_vault_store_read_write import rows

from evermatter import (
    context_refs,
    kbdir,
    memory_refs,
    runtime_resources,
    save_audit,
    save_audit_bin,
    save_audit_moves,
    save_check,
    save_route,
)
from evermatter.collection_store import connection
from evermatter.save_audit import JUDGED
from evermatter.save_audit_names import OTHER_FOLDER, OTHER_NAME, OTHER_TARGET, TAKEN_NAME
from evermatter.save_audit_others import OTHER_PAGE, SECOND_PAGE
from evermatter.vault_store import write

pytestmark = pytest.mark.timeout(900)

DELETE, RECOVER = "files.delete", "files.recover"


def deleting(path: str, **more: Any) -> dict[str, Any]:
    return {"path": path, "confirm": True, **more}


def entry_of(harbour: Harbour, path: str) -> str:  # noqa: F811
    """Where the page that was deleted last at ``path`` stands in the bin."""
    return rows(harbour.root, "SELECT path FROM store_audit WHERE from_path = ? ORDER BY revision DESC, seq DESC LIMIT 1", path)[0][0]


# --- into the bin ---------------------------------------------------------------------------------


def test_a_right_deletion_has_no_difference(harbour):  # noqa: F811
    """Catches a rule that blames a deletion which Python itself made: one that takes a link to another page with the same file
    name for a link to this one, one that misses the caller's leave for a link, and one that judges a page by its later life."""
    at = harbour.at
    pier, rope, keel, bell, old = at("Pier"), at("Rope"), at("Harbour/Keel"), at("Fog bell"), at("Old chart")
    harbour.write({
        **buoy(harbour, "A", 100), rope: note("Rope", "It is forty metres long.", 1),
        pier: note("Pier", "It is long.", 2),
        at("Pier log"): note("Pier log", f"See [[{pier}|the pier]] and the [[Pier]].\n\nThen [[{pier.removesuffix('.md')}#Pier]].", 3),
        keel: note("Keel", "It is long.", 4), at("Quay/Keel"): note("Another keel", "It is short.", 5),
        at("Keel log"): note("Keel log", "Somebody saw the [[Keel]].", 6),
        bell: note("Fog bell", "It rings.", 7), at("Fog log"): note("Fog log", f"It rang as [[{harbour.notes}FOG BELL]].", 8),
        old: note("Old chart", "It has no buoys.", 9, front='superseded_by: "[[Ledger]]"\n'),
        at("Plain"): "# Plain\n\nThis page has no header.\n", at("Skiff"): note("Skiff", "It is green.", 10),
    })
    log = f" /{kbdir.managed_relative(at('Pier log')).removesuffix('.md')} "
    asked = [
        deleting(rope),
        deleting(pier, expected_dead_inbound=[log]),
        deleting(at("Buoy A"), force_orphan=True, expected_dead_inbound=[at("Chart A")]),
        deleting(keel),  # the name led to two pages, so no link breaks
        deleting(bell, force_orphan=True),
        deleting(old, force_superseded=True),
        deleting(at("Plain")),
        deleting(at("Skiff"), force_orphan=True),
    ]
    for arguments in asked:
        made(harbour, DELETE, arguments, asked={"path": kbdir.managed_relative(arguments["path"])})
    harbour.write({rope: note("Rope", "It is a new one.", 11)})
    made(harbour, DELETE, deleting(rope))
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({}, {}, len(asked) + 1), {})
    assert unjudged(audit) == {save_audit_moves.PATH_USED: 1}


#: By judged argument: what the caller asked for beside a deletion of "Buoy N" that Python made with ``given``, and what to find.
DELETE_LIES: dict[str, tuple[dict[str, Any], dict[str, Any], set[str]]] = {
    "path": ({}, {"path": "Rope {}"}, {OTHER_TARGET}),
    "confirm": ({}, {"confirm": False}, {save_audit_bin.NOT_CONFIRMED}),
    "force_orphan": ({}, {"force_orphan": False}, {save_audit_bin.LINK_BROKEN, save_audit_bin.SIDE_FILE}),
    "force_superseded": (
        {"force_superseded": True}, {"force_superseded": False}, {save_audit_bin.NOT_ALLOWED, save_audit_bin.SIDE_FILE}),
    "expected_dead_inbound": ({"expected_dead_inbound": ["Chart {}"]}, {"expected_dead_inbound": []}, {save_audit_bin.SIDE_LINKS}),
}


def test_a_deletion_that_does_not_fit_its_request_is_found(harbour):  # noqa: F811
    """Catches a rule that does not read an argument which `JUDGED` says that it judges."""
    assert DELETE_LIES.keys() == {*JUDGED[DELETE].arguments}
    pages, expected = {}, {}
    for number, (letter, name) in enumerate(zip("ABCDEFG", DELETE_LIES, strict=False)):
        pages |= buoy(harbour, letter, 100 + 10 * number)
        if name == "force_superseded":
            own = harbour.at(f"Buoy {letter}")
            pages[own] = pages[own].replace("status: active\n", f'status: active\nsuperseded_by: "[[Rope {letter}]]"\n')
    harbour.write(pages)

    def filled(value: Any, letter: str) -> Any:
        if isinstance(value, list):
            return [filled(each, letter) for each in value]
        return harbour.at(value.format(letter)) if isinstance(value, str) else value

    for letter, (given, asked, classes) in zip("ABCDEFG", DELETE_LIES.values(), strict=False):
        given, asked = ({name: filled(value, letter) for name, value in each.items()} for each in (given, asked))
        expected[made(harbour, DELETE, deleting(harbour.at(f"Buoy {letter}"), force_orphan=True, **given), asked=asked)] = classes
    found, unchecked, _ = judged(audited(harbour.root))
    assert ({token: {*classes} for token, classes in found.items()}, unchecked) == (expected, {})


def _went_with(change: write.StoreChange, harbour: Harbour, alter: Callable[[str], str]) -> write.StoreChange:  # noqa: F811
    """The ``change`` with what ``alter`` makes of the text of the page that it takes away."""
    (move,) = change.moves
    return replace(change, moves=(replace(move, body=alter(harbour.text(move.src)).encode()),))


def _went_to(change: write.StoreChange, alter: Callable[[str], str]) -> write.StoreChange:
    """The ``change`` with another place in the bin, for the page and the file beside it."""
    (move,), (beside,) = change.moves, change.binary_moves
    return replace(change, moves=(replace(move, dst=alter(move.dst)),), binary_moves=(replace(beside, dst=alter(beside.dst)),))


def _another_second(path: str) -> str:
    folder, _, name = path.rpartition("/")
    return f"{folder}/{'000001' if name.startswith('000000') else '000000'}{name[6:]}"


def _without_a_link(stated: dict[str, Any], _harbour: Harbour, _letter: str) -> None:  # noqa: F811
    stated["inbound_remaining_at_trash"].pop()
    stated["inbound_link_count_at_trash"] -= 1


def _with_a_link(stated: dict[str, Any], harbour: Harbour, letter: str) -> None:  # noqa: F811
    link = {"path": harbour.at(f"Rope {letter}"), "line_number": 12, "context": f"See [[Buoy {letter}]].", "raw_target": f"Buoy {letter}"}
    stated["inbound_remaining_at_trash"].append(link)
    stated["inbound_link_count_at_trash"] += 1


class Fault(NamedTuple):
    """What a wrong core does in the place of Python's plan for the deletion of "Buoy N", and what to find."""

    found: str
    change: Callable[[write.StoreChange, Harbour, str], write.StoreChange] = lambda change, _at, _n: change
    #: What it writes into the file beside the page.
    beside: Callable[[dict[str, Any], Harbour, str], None] = lambda _stated, _at, _n: None
    #: How many links the reply says that the deletion broke. Two pages lead to a buoy.
    links: int = 2


DELETE_FAULTS: dict[str, Fault] = {
    "a lost byte": Fault(save_audit_moves.MOVED_TEXT, lambda change, at, _n: _went_with(
        change, at, lambda text: text.replace("off the pier", "off the pie"))),
    "a second page that goes": Fault(save_audit_moves.NOT_MOVED, lambda change, at, n: replace(
        change, moves=(*change.moves, write.PageMove(at.at(f"Rope {n}"), at.at(f"Ropes {n}"))))),
    "a second page that changes": Fault(OTHER_PAGE, lambda change, at, n: _put(
        change, at.at(f"Rope {n}"), at.text(at.at(f"Rope {n}")).replace("forty", "fifty"))),
    "a second page that nobody had": Fault(SECOND_PAGE, lambda change, at, n: _put(
        change, at.at(f"Wind {n}"), note(f"Wind {n}", "It blows.", 900))),
    "another name in the bin": Fault(
        save_audit_bin.BIN_PLACE, lambda change, _at, _n: _went_to(change, lambda path: path.replace("Buoy", "Boy"))),
    "another moment in the bin": Fault(save_audit_bin.SIDE_FILE, lambda change, _at, _n: _went_to(change, _another_second)),
    "a file that names another page": Fault(
        save_audit_bin.SIDE_FILE, beside=lambda stated, at, n: stated.update(original_path=at.at(f"Rope {n}"))),
    "a file that does not name a link": Fault(save_audit_bin.SIDE_LINKS, beside=_without_a_link, links=1),
    "a file that names a link that is not there": Fault(save_audit_bin.SIDE_LINKS, beside=_with_a_link, links=3),
    "a reply that counts a link too few": Fault(save_audit_bin.SAID_LINKS, links=1),
}


def test_a_wrong_deletion_is_found(harbour, monkeypatch):  # noqa: F811
    """Catches a deletion that loses a byte or takes a second page along, and one whose way back leads elsewhere."""
    monkeypatch.setattr(save_audit, "KEPT_EXAMPLES", 3 * len(DELETE_FAULTS))
    letters = dict(zip(DELETE_FAULTS, "ABCDEFGHIJKLMNOP", strict=False))
    harbour.write({path: text for number, letter in enumerate(letters.values())
                   for path, text in buoy(harbour, letter, 100 + 10 * number).items()})
    expected = {}
    for name, fault in DELETE_FAULTS.items():
        letter, files = letters[name], {}

        def altered(change: write.StoreChange, fault: Fault = fault, letter: str = letter, files: dict = files) -> write.StoreChange:
            (move,) = change.binary_moves
            stated = json.loads(files[move.src])
            fault.beside(stated, harbour, letter)
            files[move.src] = raw = json.dumps(stated, indent=2).encode()
            beside = replace(move, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
            return fault.change(replace(change, binary_moves=(beside,)), harbour, letter)

        token = made_wrong(harbour, DELETE, deleting(harbour.at(f"Buoy {letter}"), force_orphan=True), monkeypatch, altered,
                           {"inbound_link_count": fault.links, "inbound_ignored_count": 0}, files)
        expected[token] = (name, [fault.found])
    found, unchecked, _ = judged(audited(harbour.root))
    assert unchecked == {}
    assert {name: found.get(token) for token, (name, _) in expected.items()} == {name: classes for name, classes in expected.values()}


def test_a_deletion_whose_side_file_is_gone_is_judged_by_the_links_of_today(harbour):  # noqa: F811
    """Catches an audit that calls a deletion right, or wrong, by a file that somebody changed since."""
    harbour.write({**buoy(harbour, "A", 100), **buoy(harbour, "B", 200)})
    right, wrong = (made(harbour, DELETE, deleting(harbour.at(f"Buoy {letter}"), force_orphan=True), asked={"force_orphan": asked})
                    for letter, asked in (("A", True), ("B", False)))
    for letter in "AB":
        (harbour.root / f"{entry_of(harbour, harbour.at(f'Buoy {letter}'))}.meta.json").write_text("{}", encoding="utf-8")
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({wrong: [save_audit_bin.LINK_BROKEN]}, {}, 2), {}), right
    assert unjudged(audit) == {save_audit_bin.SIDE_UNREAD: 2}
    assert audit["commands"][COMMAND]["rows"]["unjudged"]["store_meta.untold_name"] == 2


@pytest.mark.parametrize(("found", "statement"), [
    (save_audit_moves.ROWS_LEFT, "INSERT INTO store_unit_ids(id, parent_path, parent_ref, anchor) VALUES ('an address', :old, :ref, 'finding')"),
    # A trail that says that another page had this place in the bin before.
    (TAKEN_NAME, "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) "
                 "SELECT min(revision), :new, 'write', origin, sha256, reason, at FROM store_audit WHERE path = :old"),
])
def test_what_a_deletion_left_behind_is_found(harbour, found, statement):  # noqa: F811
    """Catches a page in the bin whose rows still stand at the path that it left, and one that took the place of another."""
    harbour.write(buoy(harbour, "A", 100))
    old = harbour.at("Buoy A")
    token = made(harbour, DELETE, deleting(old, force_orphan=True))
    assert judged(audited(harbour.root)) == ({}, {}, 1)
    ref = context_refs.stored(memory_refs.memory_ref(identity(100)))
    spoil(harbour.writer, (statement, {"old": old, "new": entry_of(harbour, old), "ref": ref}))
    assert judged(audited(harbour.root))[0] == {token: [found]}


def test_a_deleted_page_keeps_its_earlier_name_in_the_access_rows(harbour):  # noqa: F811
    """Catches a deletion after which a rule for the page's own path no longer reaches it in the bin: its class is then lost."""
    harbour.write(buoy(harbour, "A", 100))
    old = harbour.at("Buoy A")
    made(harbour, DELETE, deleting(old, force_orphan=True))
    sound = audited(harbour.root)["commands"][COMMAND]["rows"]
    assert sound["checked"] and not sound["different"], sound
    spoil(harbour.writer, *without_names(old))
    assert audited(harbour.root)["commands"][COMMAND]["rows"]["different"] == 1


# --- out of the bin -------------------------------------------------------------------------------


def drafts(pages: dict[str, str]) -> dict[str, str]:
    """The ``pages`` as notes that are no current ones yet. Python commits the review of a current one before it brings the note
    back, so the core leaves such a note to Python."""
    return {path: text.replace("status: active", "status: draft") for path, text in pages.items()}


def binned(harbour: Harbour, path: str) -> str:  # noqa: F811
    """Delete the page at ``path``, and give its place in the bin."""
    made(harbour, DELETE, deleting(path, force_orphan=True))
    return entry_of(harbour, path)


def test_a_right_recovery_has_no_difference(harbour):  # noqa: F811
    """Catches a rule that blames a page which Python itself brought back: to its own place, to another one, as the earlier of
    two that had one path, and before it went again."""
    at = harbour.at
    rope, own, keel, pier = at("Rope"), at("Buoy A"), at("Keel"), at("Pier")
    harbour.write(drafts({
        **buoy(harbour, "A", 100), rope: note("Rope", "It is forty metres long.", 1), keel: note("Keel", "It is long.", 2),
        pier: note("Pier", "It is the first one.", 3)}))
    made(harbour, RECOVER, {"trash_path": binned(harbour, rope)})
    time.sleep(1)  # else the next deletion can take the place in the bin that this page left
    binned(harbour, rope)
    made(harbour, RECOVER, {"path": (entry := binned(harbour, own))}, asked={"path": kbdir.managed_relative(entry)})
    made(harbour, RECOVER, {"trash_path": binned(harbour, keel), "path": at("Rope"), "restore_path": at("Harbour/Keelson")})
    first = binned(harbour, pier)
    harbour.write(drafts({pier: note("Pier", "It is the second one.", 4)}))
    second = binned(harbour, pier)
    made(harbour, RECOVER, {"trash_path": first})
    made(harbour, RECOVER, {"trash_path": second, "restore_path": at("Quay/Second pier")})
    assert "the first one" in harbour.text(pier) and "the second one" in harbour.text(at("Quay/Second pier"))
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({}, {}, 11), {})
    # The file beside each of five pages went when its page came back, four times to the path that the page had left.
    assert unjudged(audit) == {save_audit_bin.SIDE_UNREAD: 5, save_audit_moves.PATH_USED: 4}


#: What the caller asked for beside a recovery of "Buoy N" that Python made with ``given``, and what to find.
RECOVER_LIES: list[tuple[dict[str, Any], dict[str, Any], str]] = [
    ({}, {"trash_path": "rope"}, OTHER_TARGET),
    ({"trash_path": None, "path": "buoy"}, {"path": "rope"}, OTHER_TARGET),
    ({}, {"restore_path": "Marks/Buoy {}"}, OTHER_FOLDER),
    ({"restore_path": "Marks/Mark {}"}, {"restore_path": None}, OTHER_NAME),
]


def test_a_recovery_that_does_not_fit_its_request_is_found(harbour):  # noqa: F811
    """Catches a rule that does not read an argument which `JUDGED` says that it judges."""
    assert {name for _given, asked, _found in RECOVER_LIES for name in asked} == {*JUDGED[RECOVER].arguments}
    harbour.write(drafts({
        path: text for number, letter in enumerate("ABCD") for path, text in buoy(harbour, letter, 100 + 10 * number).items()}))
    expected = {}
    for letter, (given, asked, found) in zip("ABCD", RECOVER_LIES, strict=True):
        entries = {"buoy": binned(harbour, harbour.at(f"Buoy {letter}")), "rope": binned(harbour, harbour.at(f"Rope {letter}"))}
        given, asked = ({name: value and (entries.get(value) or harbour.at(value.format(letter))) for name, value in each.items()}
                        for each in (given, asked))
        arguments = {name: value for name, value in {"trash_path": entries["buoy"], **given}.items() if value is not None}
        expected[made(harbour, RECOVER, arguments, asked=asked)] = [found]
    assert judged(audited(harbour.root))[:2] == (expected, {})


RECOVER_FAULTS: dict[str, tuple[str, Callable[[write.StoreChange, Harbour, str], write.StoreChange]]] = {
    "a lost byte": (save_audit_moves.MOVED_TEXT, lambda change, at, _n: _went_with(
        change, at, lambda text: text.replace("off the pier", "off the pie"))),
    "another name": (OTHER_NAME, lambda change, at, n: replace(change, moves=(replace(change.moves[0], dst=at.at(f"Boy {n}")),))),
    "a second page that comes back": (save_audit_moves.NOT_MOVED, lambda change, at, n: replace(
        change, moves=(*change.moves, write.PageMove(entry_of(at, at.at(f"Rope {n}")), at.at(f"Rope {n}"))))),
    "a second page that changes": (OTHER_PAGE, lambda change, at, n: _put(
        change, at.at(f"Chart {n}"), at.text(at.at(f"Chart {n}")).replace("The buoy", "The boy"))),
    "a file that stays in the bin": (save_audit_bin.SIDE_FILE, lambda change, _at, _n: replace(change, binary_deletes=())),
}


def test_a_wrong_recovery_is_found(harbour, monkeypatch):  # noqa: F811
    """Catches a recovery that loses a byte, brings a second page back or leaves the record of the deletion behind."""
    monkeypatch.setattr(save_audit, "KEPT_EXAMPLES", 5 * len(RECOVER_FAULTS))
    letters = dict(zip(RECOVER_FAULTS, "ABCDEFGH", strict=False))
    harbour.write(drafts({path: text for number, letter in enumerate(letters.values())
                          for path, text in buoy(harbour, letter, 100 + 10 * number).items()}))
    expected = {}
    for name, (found, alter) in RECOVER_FAULTS.items():
        letter = letters[name]
        entry, _rope = binned(harbour, harbour.at(f"Buoy {letter}")), binned(harbour, harbour.at(f"Rope {letter}"))
        token = made_wrong(harbour, RECOVER, {"trash_path": entry}, monkeypatch,
                           lambda change, alter=alter, letter=letter: alter(change, harbour, letter), {})
        expected[token] = (name, [found])
    found, unchecked, _ = judged(audited(harbour.root))
    assert unchecked == {}
    assert {name: found.get(token) for token, (name, _) in expected.items()} == {name: classes for name, classes in expected.values()}


def test_a_page_that_somebody_changed_in_the_bin_is_not_proved(harbour):  # noqa: F811
    """Catches an audit that calls a recovery right although the page came back with another text than it was deleted with."""
    harbour.write(drafts(buoy(harbour, "A", 100)))
    entry = binned(harbour, harbour.at("Rope A"))
    harbour.write({entry: harbour.text(entry).replace("forty", "fifty")})
    made(harbour, RECOVER, {"trash_path": entry})
    audit = audited(harbour.root)
    assert judged(audit) == ({}, {}, 2)
    assert unjudged(audit) == {save_audit_bin.CHANGED_IN_BIN: 1, save_audit_bin.SIDE_UNREAD: 1, save_audit_moves.PATH_USED: 1}


# --- right after the commit -----------------------------------------------------------------------


@pytest.fixture
def is_on(harbour, monkeypatch) -> Callable[[], bool]:  # noqa: F811
    """The saves of these commands go to the core. The answer is whether they still do once every save has had its check."""
    monkeypatch.setattr(connection, "wal_reset_fixed", lambda *_: True)
    monkeypatch.setattr(runtime_resources, "memory_short", lambda _floor: False)
    monkeypatch.setenv(save_audit.SETTING, "on")
    save_route.switch([COMMAND], "on")

    def after_the_checks() -> bool:
        while save_check.check_now(harbour.root, stop=threading.Event()) == 0.0:
            pass
        assert save_check.status(harbour.root)["waiting"] == 0
        return save_route.is_on(COMMAND)

    return after_the_checks


def test_the_checks_after_right_saves_leave_the_switch_on(harbour, is_on):  # noqa: F811
    """Catches a check that turns the command off for a page that Python itself deleted, brought back, moved or classified."""
    harbour.write(drafts(buoy(harbour, "A", 100)))
    made(harbour, "files.move", {"old_path": harbour.at("Buoy A"), "new_path": harbour.at("Marks/Mark A")})
    made(harbour, "files.classify", {"path": harbour.at("Chart A"), "sensitivity": ["health"], "reason": "It names the crew."})
    assert is_on()
    entry = binned(harbour, harbour.at("Marks/Mark A"))
    assert is_on()
    made(harbour, RECOVER, {"trash_path": entry})
    assert is_on()
    found = save_check.status(harbour.root)
    assert found["differences"] == [] and {name: each["checked"] for name, each in found["commands"][COMMAND].items()}["asked"] == 4, found


@pytest.mark.parametrize("raw", [None, b"{}"], ids=["lost", "changed"])
def test_a_deletion_that_leaves_another_side_file_turns_the_command_off(harbour, is_on, raw):  # noqa: F811
    """Catches a core that records a file beside a page in the bin and leaves none there, or one with other bytes: nothing then
    says where the page was, and no later save changed it. Its owner can still bring the page back with its exact text."""
    harbour.write(drafts(buoy(harbour, "A", 100)))
    text = harbour.text(harbour.at("Buoy A"))
    entry = binned(harbour, harbour.at("Buoy A"))
    beside = harbour.root / f"{entry}.meta.json"
    beside.unlink()
    if raw is not None:
        beside.write_bytes(raw)
    assert not is_on()
    assert {name for each in save_check.status(harbour.root)["differences"] for name in each["classes"]} == {save_audit_bin.SIDE_LOST}
    made(harbour, RECOVER, {"trash_path": entry, "restore_path": harbour.at("Buoy A")})
    assert harbour.text(harbour.at("Buoy A")) == text


@pytest.mark.parametrize(("_case", "statement"), [
    ("a rename that waits", "INSERT INTO store_projection_queue(path, revision, operation, from_path, queued_at) "
                            "SELECT path, revision, 'move', :temporary, at FROM store_audit WHERE path = :beside"),
    ("a later change", "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) "
                       "SELECT max(revision) + 1, :beside, 'delete', 'external', sha256, reason, at FROM store_audit WHERE path = :beside"),
], ids=lambda value: value if value.startswith("a ") else "")
def test_a_side_file_that_has_a_reason_to_be_away_blames_nobody(harbour, is_on, _case, statement):  # noqa: F811
    """Catches a check that calls a deletion wrong while its file waits for its name, or after somebody else took the file away.
    It must not call it right either."""
    harbour.write(buoy(harbour, "A", 100))
    beside = f"{binned(harbour, harbour.at('Buoy A'))}.meta.json"
    (harbour.root / beside).unlink()
    spoil(harbour.writer, (statement, {"beside": beside, "temporary": f"{beside.rpartition('/')[0]}/.pending"}))
    assert is_on()
    asked = save_check.status(harbour.root)["commands"][COMMAND]["asked"]
    assert asked["different"] == 0 and asked["unjudged"][save_audit_bin.SIDE_UNREAD] == 1


def test_a_bin_that_a_person_emptied_before_the_check_blames_nobody(harbour, is_on):  # noqa: F811
    """Catches a check that calls a deletion wrong because somebody emptied the bin by hand before the check ran."""
    harbour.write(buoy(harbour, "A", 100))
    entry = binned(harbour, harbour.at("Buoy A"))
    for name in (entry, f"{entry}.meta.json"):
        (harbour.root / name).unlink()
    assert is_on()
    asked = save_check.status(harbour.root)["commands"][COMMAND]["asked"]
    assert asked["different"] == 0 and asked["unjudged"][save_audit_bin.SIDE_UNREAD] == 1

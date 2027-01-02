"""What the daily audit says of a page that a save took to another place (`save_audit_moves`).

Python's own tool makes each right move, in a vault of either layout, and the test leaves beside it what the core leaves. For a
wrong one Python plans the move, and the test commits something else in its place, as a wrong core does, or keeps another
request in the journal than the one that was carried out.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_save_audit import audited, commit, room, spoil  # noqa: F401 - a fixture among them
from test_save_audit_asked import judged
from test_save_audit_files import Mark, marked
from test_vault_store_default_migration import (  # noqa: F401 - a fixture among them
    _recording_backup,
    vault_root,
)
from test_vault_store_read_write import rows

from evermatter import (
    commands,
    kbdir,
    page_lineage,
    public_surface,
    save_audit,
    save_audit_moves,
    save_settle,
    vault,
)
from evermatter.collection_store import connection, preview
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.init import init_vault
from evermatter.kbdir import Layout
from evermatter.save_audit import JUDGED
from evermatter.save_audit_names import OTHER_FOLDER, OTHER_NAME, OTHER_TARGET, TAKEN_NAME
from evermatter.save_audit_others import OTHER_PAGE, SECOND_PAGE
from evermatter.vault_store import (
    default_migration,
    derivation,
    projector,
    sensitivity_lineage,
    write,
)

pytestmark = pytest.mark.timeout(900)

COMMAND = "manage_memory_file"


class Harbour(NamedTuple):
    """A vault of one layout with its pages in the store, and the writer that holds the store."""

    root: Path
    writer: CollectionWriter
    #: The folder of the notes, and that of the captured pages.
    notes: str
    sources: str

    def at(self, name: str) -> str:
        return f"{self.notes}{name}.md"

    def write(self, pages: Mapping[str, str]) -> None:
        commit(self.writer, "a save of Python", *(each for path, text in pages.items() for each in (path, text.encode())))
        self.settle()

    def settle(self) -> None:
        """Let the store derive the rows of the last save, and the projector write its files."""
        derivation.drain(self.root, self.writer)
        assert projector.drain(self.root, self.writer) == {}

    def text(self, path: str) -> str:
        (body,), = rows(self.root, "SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", path)
        return body


@pytest.fixture(params=[Layout.NESTED, Layout.ROOT], ids=["nested", "root"])
def harbour(request, vault_root, monkeypatch) -> Iterator[Harbour]:  # noqa: F811
    init_vault(vault_root, vault_layout=request.param)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault_root))
    vault.resolve_vault()  # this binds the layout, as a service does at its start
    notes, sources = ("Insights/", "Sources/") if request.param is Layout.ROOT else (
        "Knowledge Base/Notes/Insights/", "Knowledge Base/Sources/")
    # The store took this page over from a file, so its trail does not have the text.
    imported = vault_root / notes / "Ledger.md"
    imported.parent.mkdir(parents=True, exist_ok=True)
    imported.write_text(note("Ledger", f"It names the [[{notes}Skiff]].", 999), encoding="utf-8")
    _recording_backup(monkeypatch, [])
    default_migration.migrate_by_default(vault_root, why="drill")
    with connection.open_writer(connection.store_path(vault_root), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault_root, handle)
        bound = preview._BOUND.set((vault_root.resolve(), writer, False))
        try:
            yield Harbour(vault_root, writer, notes, sources)
        finally:
            preview._BOUND.reset(bound)


def note(title: str, text: str, number: int, *, front: str = "", kind: str = "insight") -> str:
    """A note with an identity of its own by ``number``. It leads to the ledger, for a note that leads nowhere cannot come back
    from the bin."""
    return (f"---\ntitle: {title}\ntype: {kind}\nstatus: active\ncreated: 2026-03-02\nupdated: 2026-03-02\n{front}"
            f"exomem_id: {identity(number)}\n---\n\n# {title}\n\n{text}\n\nThe [[Ledger]] has it.\n\n## Observations\n\n- [finding] {title} holds #harbor\n")


def identity(number: int) -> str:
    return f"5f0c1a00-0000-4000-8000-{number:012d}"


def called(root: Path, operation: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Python's own reply to a call of the write door."""
    door = public_surface.DOORS["write"]
    spelled = public_surface.public_surface().unspell(door, {"operation": operation, "arguments": dict(arguments)})
    assert spelled is not None, f"the door does not take {operation} with {arguments}"
    name, given = spelled
    product = next(each for each in commands.product_commands_for("mcp") if each.name == name)
    with request_scope(owner_principal(surface="mcp")):
        return product.leaf(root, **given)  # on the thread that has the writer, as the store thread runs it


def planned(
    root: Path, operation: str, arguments: Mapping[str, Any], monkeypatch, files: dict[str, bytes],
) -> write.StoreChange:
    """What Python would commit for a call of the write door. It commits nothing. ``files`` gets the bytes of each file that
    waited for the commit."""
    changes: list[write.StoreChange] = []

    def kept(_writer, change: write.StoreChange, **_more: Any) -> None:
        changes.append(change)
        files.update({move.src: (root / move.src).read_bytes() for move in change.binary_moves})
        raise vault.PathGuardError("PATH_GUARD_CHANGED", "an invented end before the commit")

    with monkeypatch.context() as patch, contextlib.suppress(Exception):
        patch.setattr(write, "commit", kept)
        called(root, operation, arguments)
    assert changes, f"Python committed nothing for {operation} with {arguments}"
    return changes[0]


def left_by_core(
    harbour: Harbour, operation: str, arguments: Mapping[str, Any], leaf: Mapping[str, Any], mark: Mark, *, command: str = COMMAND,
) -> str:
    """Leave what the core leaves with the first save since ``mark``: its outcome, its reply and its journal. The journal has
    ``arguments`` for what the caller asked."""
    root = harbour.root
    trail = rows(root, "SELECT path, revision, from_path FROM store_audit WHERE revision > ? AND path IS NOT NULL ORDER BY seq",
                 mark.revision)
    # The log takes one entry of a page and an operation in a second. So a second link on a page that keeps its bytes may have
    # no row in the trail, and the history of the links names its commit.
    revision = trail[0][1] if trail else rows(
        root, "SELECT max(revision) FROM store_relationship_history WHERE revision > ?", mark.revision)[0][0]
    assert revision is not None, f"Python said that it saved {operation}, and the store has neither a page nor a link of it"
    stands = {path for path, in rows(root, "SELECT path FROM store_pages")}
    trail = [(path, came_from) for path, at, came_from in trail if at == revision]
    moved = [(came_from, path) for path, came_from in trail if came_from in mark.pages]
    beside = next((path for path, _ in trail if path.endswith(".md.meta.json")), None)
    is_binned = beside is not None and any(beside == f"{new}.meta.json" for _old, new in moved)
    ends = {new for _old, new in moved}
    wrote = sorted({path for path, _ in trail} & stands - (ends if is_binned else set()))
    intents: list[dict[str, Any]] = [{
        "wrote": wrote, "governed": None,
        # The core does not say of a page of a registry that it is new.
        "created": [path for path in wrote if path not in mark.pages and path not in ends] if command == COMMAND else [],
        **({"moved": [list(moved[0])]} if len(moved) == 1 else {"moved": [list(each) for each in moved]} if moved else {})}]
    if beside is not None:
        intents.append({"binned" if is_binned else "unbinned": moved[0][0 if is_binned else 1], "beside": beside})
    paths = [*moved[0]] if moved and beside is None else None
    if paths or command != COMMAND:
        own: dict[str, Any] = {"paths": paths or []}
    else:
        own = {"path": moved[0][0 if is_binned else 1] if moved else leaf.get("path", next(iter(wrote), None))}
    result = {"terminal": {**own, "leaf_result": dict(leaf), "mutated": True}, "intents": intents, "revision": revision}
    with harbour.writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?), (?, ?)", (
            save_settle.OUTCOME + mark.token, save_settle.SAVED, save_settle.RESULT + mark.token, json.dumps(result)))
    harbour.settle()
    folder = connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME)
    folder.mkdir(mode=0o700, exist_ok=True)
    earlier = sorted({*wrote, *(old for old, _new in moved)} & mark.pages.keys())  # a page that moved stands there under its old path
    lines = [{"token": mark.token, "command": command, "args": {"operation": operation, "arguments": dict(arguments)}},
             *({"path": page, **dict(zip(("revision", "sha256", "body"), mark.pages[page], strict=True))} for page in earlier)]
    (folder / f"{mark.token}.jsonl").write_text("".join(f"{json.dumps(line)}\n" for line in lines), encoding="utf-8")
    return mark.token


def made(harbour: Harbour, operation: str, arguments: Mapping[str, Any], *, asked: Mapping[str, Any] | None = None) -> str:
    """Have Python carry a call out, and leave what the core leaves with it. Its journal has ``asked`` for the arguments that
    differ."""
    mark = marked(harbour.root)
    leaf = called(harbour.root, operation, arguments)
    return left_by_core(harbour, operation, {**arguments, **(asked or {})}, leaf, mark)


def made_wrong(
    harbour: Harbour, operation: str, arguments: Mapping[str, Any], monkeypatch, alter: Callable[[write.StoreChange], write.StoreChange],
    leaf: Mapping[str, Any], files: dict[str, bytes] | None = None,
) -> str:
    """A core that commits what ``alter`` makes of Python's plan for a call. ``files`` has the bytes of each file that waits for
    the commit, which ``alter`` may change."""
    files = {} if files is None else files
    change = alter(planned(harbour.root, operation, arguments, monkeypatch, files))
    for path, data in files.items():
        (harbour.root / path).write_bytes(data)  # Python took it away with its plan
    mark = marked(harbour.root)
    write.commit(harbour.writer, replace(change, reason=COMMAND, expect={}))
    return left_by_core(harbour, operation, arguments, leaf, mark)


def unjudged(audit: Mapping[str, Any]) -> dict[str, int]:
    """What the audit could not say of the saves, by its reason, without the arguments that no rule reads."""
    left = audit["commands"][COMMAND]["asked"]["unjudged"]
    return {reason: count for reason, count in left.items() if not reason.startswith("request.")}


def elsewhere(audit: Mapping[str, Any]) -> dict[str, Any]:
    """What the audit found wrong beside the requests: in the texts, in the rows, and in what a week has to keep."""
    found = {f"{command} {check}": each["classes"] for command, checks in audit["commands"].items()
             for check, each in checks.items() if check != "asked" and each["different"]}
    return {**found, **({"kept": audit["kept"]} if audit["kept"]["different"] else {})}


# --- moves ----------------------------------------------------------------------------------------


def moving(old: str, new: str, **more: Any) -> dict[str, Any]:
    return {"old_path": old, "new_path": new, **more}


def test_a_right_move_has_no_difference(harbour):
    """Catches a rule that blames a move which Python itself made, one that takes each page with the same file name for the one
    that moved, and one that judges a page by what a later save made of it."""
    at = harbour.at
    oil, grease, stowed, fat = at("Winch oil"), at("Winch grease"), at("Winches/Winch grease"), at("Winch fat")
    keel, other_keel, long_keel = at("Harbour/Keel"), at("Quay/Keel"), at("Harbour/Long keel")
    bell, horn = at("Fog bell"), at("Fog horn")
    bare = oil.removesuffix(".md")
    harbour.write({
        oil: note("Winch oil", f"Oil it weekly, as [[{bare}#Observations|below]] says.", 1),
        at("Chart"): note("Chart", f"See [[{bare}]], [[{oil}|the oil]] and [[ {bare} #Observations | there ]], not `[[{bare}]]`.", 2),
        at("Log"): note("Log", "Done as the [[Winch oil]] says, not as [[Winch oil two]] does.", 3, front='seen_at: "[[Winch oil]]"\n'),
        at("Prose"): note("Prose", f"It stands in `{oil}`, not at https://example.org/{oil}.", 4),
        f"{harbour.sources}Articles/A letter.md": note("A letter", f"Somebody named {oil} once.", 5, kind="source"),
        at("Plain"): "# Plain\n\nThis page has no header, and leads to [[Winch oil]].\n",
        keel: note("Keel", "It is long.", 6), other_keel: note("Another keel", "It is short.", 7),
        at("Keel log"): note("Keel log", "Somebody saw the [[Keel]].", 8), at("Keel list"): note("Keel list", f"One is [[{keel}]].", 9),
        bell: note("Fog bell", "It rings.", 10), at("Fog log"): note("Fog log", f"It rang as [[{harbour.notes}FOG BELL]].", 11),
    })
    asked = [
        moving(oil, grease),  # each kind of link follows, by the path and by the name
        moving(grease, stowed),  # a bare name leads there as before
        moving(at("Plain"), at("Plainer")),
        moving(stowed, fat, update_wikilinks=False),
        moving(keel, long_keel),  # the name led to two pages, so a link with nothing else stays
        moving(fat, oil),
        moving(bell, horn),
    ]
    for arguments in asked:
        # A caller may leave the folder of the vault out of a path.
        made(harbour, "files.move", arguments, asked={name: kbdir.managed_relative(arguments[name]) for name in ("old_path", "new_path")})
    assert "[[Keel]]" in harbour.text(at("Keel log")) and "Long keel]]" in harbour.text(at("Keel list"))
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({}, {}, len(asked)), {})
    assert unjudged(audit) == {save_audit_moves.LINK_CASE: 1, save_audit_moves.PATH_USED: 1}


#: By judged argument: what the caller asked beside a move of "Buoy N" to "Marks/Mark N" that Python made, and what to find.
LIES: dict[str, tuple[dict[str, Any], set[str]]] = {
    "old_path": ({"old_path": "Chart {}"}, {OTHER_TARGET}),
    "new_path": ({"new_path": "Marks/Marks {}"}, {OTHER_NAME}),
    "new_path in another folder": ({"new_path": "Buoys/Mark {}"}, {OTHER_FOLDER}),
    "update_wikilinks": ({"update_wikilinks": False}, {OTHER_PAGE, save_audit_moves.MOVED_TEXT}),
}


def buoy(harbour: Harbour, letter: str, number: int) -> dict[str, str]:
    """The pages of a move: "Buoy N", which leads to itself, one page for each way to lead there, and one that does not."""
    at, own = harbour.at, harbour.at(f"Buoy {letter}")
    return {
        own: note(f"Buoy {letter}", f"It lies off the pier, as [[{own}#Observations]] says.", number),
        at(f"Chart {letter}"): note(f"Chart {letter}", f"The buoy is [[{own.removesuffix('.md')}|here]].", number + 1),
        at(f"Log {letter}"): note(f"Log {letter}", f"Somebody saw the [[Buoy {letter}]].", number + 2),
        at(f"Prose {letter}"): note(f"Prose {letter}", f"It is in {own} now.", number + 3),
        at(f"Rope {letter}"): note(f"Rope {letter}", "It is forty metres long.", number + 4),
    }


def test_a_move_that_does_not_fit_its_request_is_found(harbour):
    """Catches a rule that does not read an argument which `JUDGED` says that it judges."""
    assert {each.partition(" ")[0] for each in LIES} == {*JUDGED["files.move"].arguments}
    harbour.write({path: text for number, letter in enumerate("ABCDE") for path, text in buoy(harbour, letter, 100 + 10 * number).items()})
    expected = {}
    for letter, (asked, classes) in zip("ABCD", LIES.values(), strict=True):
        lie = {name: harbour.at(value.format(letter)) if isinstance(value, str) else value for name, value in asked.items()}
        expected[made(harbour, "files.move", moving(harbour.at(f"Buoy {letter}"), harbour.at(f"Marks/Mark {letter}")), asked=lie)] = classes
    # The links stayed, though nobody asked for that.
    expected[made(harbour, "files.move", moving(harbour.at("Buoy E"), harbour.at("Marks/Mark E"), update_wikilinks=False),
                  asked={"update_wikilinks": True})] = {save_audit_moves.LINK_LEFT, save_audit_moves.MOVED_TEXT}
    found, unchecked, _ = judged(audited(harbour.root))
    assert ({token: {*classes} for token, classes in found.items()}, unchecked) == (expected, {})


def _put(change: write.StoreChange, path: str, text: str | None) -> write.StoreChange:
    """The ``change`` with ``text`` for the page at ``path``, or without that page."""
    puts = [each for each in change.puts if each.rel != path]
    return replace(change, puts=(*puts, *([] if text is None else [write.PagePut(path, text.encode())])))


def _moved_with(change: write.StoreChange, alter: Callable[[str], str]) -> write.StoreChange:
    """The ``change`` with what ``alter`` makes of the text of the page that moves."""
    (move,) = change.moves
    return replace(change, moves=(replace(move, body=alter(move.body.decode()).encode()),))


def _stays(change: write.StoreChange, _harbour: Harbour, _letter: str) -> write.StoreChange:
    (move,) = change.moves
    return _put(replace(change, moves=()), move.src, page_lineage.append_entry(move.body.decode(), "Another page.md"))


def _text_put(change: write.StoreChange, path: str) -> str:
    return next(each.body for each in change.puts if each.rel == path).decode()


Alter = Callable[[write.StoreChange, Harbour, str], write.StoreChange]
#: What a wrong core commits in the place of Python's plan for the move of "Buoy N" to "Mark N", and what to find.
FAULTS: dict[str, tuple[Alter, str]] = {
    "a lost byte": (
        lambda change, _at, _n: _moved_with(change, lambda text: text.replace("off the pier", "off the pie")), save_audit_moves.MOVED_TEXT),
    "a lost line end": (lambda change, _at, _n: _moved_with(change, lambda text: text[:-1]), save_audit_moves.MOVED_TEXT),
    "a link of the page to itself that stays": (
        lambda change, at, n: _moved_with(change, lambda text: text.replace(f"Mark {n}#", f"Buoy {n}#")), save_audit_moves.MOVED_TEXT),
    "a page that stays": (_stays, save_audit_moves.NOT_MOVED),
    "a second page that moves": (
        lambda change, at, n: replace(change, moves=(*change.moves, write.PageMove(at.at(f"Rope {n}"), at.at(f"Ropes {n}")))),
        save_audit_moves.NOT_MOVED),
    "a second page that changes": (
        lambda change, at, n: _put(change, at.at(f"Rope {n}"), at.text(at.at(f"Rope {n}")).replace("forty", "fifty")), OTHER_PAGE),
    "a second page that nobody had": (
        lambda change, at, n: _put(change, at.at(f"Wind {n}"), note(f"Wind {n}", "It blows.", 900)), SECOND_PAGE),
    "a lost byte beside a link that follows": (
        lambda change, at, n: _put(change, at.at(f"Chart {n}"), _text_put(change, at.at(f"Chart {n}")).replace("The buoy", "The boy")),
        OTHER_PAGE),
    "a link by the path that stays": (lambda change, at, n: _put(change, at.at(f"Chart {n}"), None), save_audit_moves.LINK_LEFT),
    "a link by the name that stays": (lambda change, at, n: _put(change, at.at(f"Log {n}"), None), save_audit_moves.LINK_LEFT),
    "a path in a text that stays": (lambda change, at, n: _put(change, at.at(f"Prose {n}"), None), save_audit_moves.LINK_LEFT),
}


def test_a_wrong_move_is_found(harbour, monkeypatch):
    """Catches a move that loses a byte, leaves a link behind or changes a page that it has nothing to do with, while the rows of
    the store follow from its wrong text."""
    monkeypatch.setattr(save_audit, "KEPT_EXAMPLES", 3 * len(FAULTS))
    letters = dict(zip(FAULTS, "ABCDEFGHIJKLMNOP", strict=False))
    harbour.write({path: text for number, letter in enumerate(letters.values())
                   for path, text in buoy(harbour, letter, 100 + 10 * number).items()})
    expected = {}
    for fault, (alter, found) in FAULTS.items():
        letter = letters[fault]
        arguments = moving(harbour.at(f"Buoy {letter}"), harbour.at(f"Mark {letter}"))
        token = made_wrong(harbour, "files.move", arguments, monkeypatch,
                           lambda change, alter=alter, letter=letter: alter(change, harbour, letter), arguments)
        expected[token] = (fault, [found])
    found, unchecked, _ = judged(audited(harbour.root))
    assert unchecked == {}
    assert {fault: found.get(token) for token, (fault, _) in expected.items()} == {fault: classes for fault, classes in expected.values()}


def test_a_link_by_a_name_that_two_pages_had_must_not_follow(harbour, monkeypatch):
    """Catches a core that leads a name to the page that moved, although it was the name of two pages, and an audit that calls
    such a link one that was left behind."""
    at = harbour.at
    first, second, log = at("Harbour/Keel"), at("Quay/Keel"), at("Keel log")
    harbour.write({first: note("Keel", "It is long.", 1), second: note("Another keel", "It is short.", 2),
                   log: note("Keel log", "Somebody saw the [[Keel]].", 3)})
    arguments = moving(first, at("Harbour/Long keel"))
    followed = harbour.text(log).replace("[[Keel]]", "[[Long keel]]")
    token = made_wrong(harbour, "files.move", arguments, monkeypatch, lambda change: _put(change, log, followed), arguments)
    assert judged(audited(harbour.root)) == ({token: [OTHER_PAGE]}, {}, 1)


#: What stands in a store beside a right move of "Buoy A" to "Mark A" that must not, by what the audit says of it.
SPOILED: dict[str, Callable[[str, str], Sequence[tuple[str, tuple[Any, ...]]]]] = {
    save_audit_moves.ROWS_LEFT: lambda old, new: [("UPDATE inbound_links SET source_path = ? WHERE source_path = ?", (old, new))],
    # A trail that says that a page came to the new path with the first save, and went nowhere since.
    TAKEN_NAME: lambda old, new: [(
        "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) "
        "SELECT min(revision), ?, 'write', origin, sha256, reason, at FROM store_audit WHERE path = ?", (new, old))],
}


@pytest.mark.parametrize("found", SPOILED)
def test_a_row_that_a_move_left_behind_is_found(harbour, found):
    """Catches a page that the store still finds at the path that it left, and one that took the place of another page."""
    harbour.write(buoy(harbour, "A", 100))
    old, new = harbour.at("Buoy A"), harbour.at("Mark A")
    token = made(harbour, "files.move", moving(old, new))
    assert judged(audited(harbour.root)) == ({}, {}, 1)
    spoil(harbour.writer, *SPOILED[found](old, new))
    assert judged(audited(harbour.root))[0] == {token: [found]}


def without_names(path: str) -> list[tuple[str, tuple[str]]]:
    """What takes from the access rows each name by which a rule or a link can mean the page that had ``path``."""
    names = sorted(sensitivity_lineage.page_names(path, None, None, ()))
    return [("DELETE FROM sensitivity_names WHERE lookup_key = ?", (name,)) for name in names]


def test_a_page_keeps_its_earlier_name_in_the_access_rows_after_a_move(harbour):
    """Catches a move after which a rule for the old name no longer reaches the page: its class is then lost."""
    harbour.write(buoy(harbour, "A", 100))
    old = harbour.at("Buoy A")
    made(harbour, "files.move", moving(old, harbour.at("Mark A")))
    sound = audited(harbour.root)["commands"][COMMAND]["rows"]
    assert sound["checked"] and not sound["different"], sound
    spoil(harbour.writer, *without_names(old))
    assert audited(harbour.root)["commands"][COMMAND]["rows"]["different"] == 1


def test_a_move_with_an_earlier_text_that_only_its_journal_knows_is_not_proved(harbour):
    """Catches an audit that calls a move proved from a text that a wrong core could have made up. A store that took over a vault
    of files has no trail for the pages that it found there."""
    skiff, ledger = harbour.at("Skiff"), harbour.at("Ledger")
    harbour.write({skiff: note("Skiff", "It is green.", 1)})
    made(harbour, "files.move", moving(skiff, harbour.at("Dory")))
    assert "Dory]]" in harbour.text(ledger)
    audit = audited(harbour.root)
    assert judged(audit) == ({}, {}, 1)
    assert unjudged(audit) == {save_audit_moves.NO_WITNESS: 1}

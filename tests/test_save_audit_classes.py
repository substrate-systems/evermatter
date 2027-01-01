"""What the daily audit says of a page whose classes of sensitivity a save changed (`save_audit_classes`).

Python's own tool makes each right change, in a vault of either layout, and the test leaves beside it what the core leaves. For
a wrong one the test commits other pages than Python planned, or leaves another record or another reply.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_save_audit import audited, room  # noqa: F401 - a fixture
from test_save_audit_asked import judged
from test_save_audit_moves import (  # noqa: F401 - a fixture among them
    Harbour,
    _put,
    elsewhere,
    harbour,
    identity,
    made,
    made_wrong,
    note,
    unjudged,
)
from test_vault_store_default_migration import vault_root  # noqa: F401 - a fixture
from test_vault_store_read_write import rows
from write_conformance import planted

from evermatter import (
    kbdir,
    page_ids,
    pointer_write,
    private_state,
    read_gate,
    record_formats,
    save_audit,
    save_audit_classes,
    save_audit_moves,
    save_door,
    save_route,
    sensitivity_classes,
    vault,
)
from evermatter.save_audit import JUDGED
from evermatter.save_audit_names import OTHER_TARGET, OTHER_VERSION
from evermatter.save_audit_others import OTHER_PAGE, SECOND_PAGE
from evermatter.vault_store import write

pytestmark = pytest.mark.timeout(900)

CLASSIFY = "files.classify"
REASON = "It names the crew."


def pages(harbour: Harbour, *names: str, front: str = "", first: int = 100) -> dict[str, str]:  # noqa: F811
    """A note for each of ``names``. Each leads to "Quay", because a note that leads nowhere must say why before it changes."""
    header = f"sources: []\ntags: [harbor]\n{front}"
    return {harbour.at(name): note(name, "It lies beside [[Quay]].", number, front=header if name != "Quay" else "")
            for number, name in enumerate(("Quay", *names), first)}


def classifying(path: str, classes: Sequence[str] | None = None, **more: Any) -> dict[str, Any]:
    return {"path": path, "reason": REASON, **({} if classes is None else {"sensitivity": [*classes]}), **more}


def record_of(harbour: Harbour, path: str) -> str:  # noqa: F811
    """The last record of a change of the classes of ``path``."""
    records = [json.loads(each.read_bytes()) for each in private_state.store(harbour.root, pointer_write.STORE).glob("*.json")]
    return max((record["at"], record["id"]) for record in records if record["page"] == path)[1]


def file_of(harbour: Harbour, record: str) -> Path:  # noqa: F811
    return private_state.store(harbour.root, pointer_write.STORE) / f"{record}.json"


def classes_of(text: str) -> list[str]:
    return [*sensitivity_classes.classes_of(vault.parse_frontmatter(text)[0])]


def sha256_of(harbour: Harbour, path: str) -> str:  # noqa: F811
    return vault.content_hash(harbour.text(path))


def test_a_right_change_of_classes_has_no_difference(harbour):  # noqa: F811
    """Catches a rule that blames a page which Python itself classified: by another spelling of a class, of a captured page, to
    no class, back to what it had, and one whose record the core did not come to publish."""
    at = harbour.at
    letter = f"{harbour.sources}Letter of the pilot.md"
    harbour.write({**pages(harbour, "Punt", front="sensitivity:\n  - health\n  - financial\n", first=200),
                   **pages(harbour, "Skiff", "Barge", "Raft"),
                   letter: "---\ntype: source\ntitle: Letter of the pilot\n---\n\n# Letter of the pilot\n\nThe bell rang.\n"})
    made(harbour, CLASSIFY, classifying(at("Skiff"), ["health"]), asked={"path": kbdir.managed_relative(at("Skiff"))})
    made(harbour, CLASSIFY, classifying(at("Barge"), ["Identity", "health", "identity"], expected_hash=sha256_of(harbour, at("Barge"))))
    assert classes_of(harbour.text(at("Barge"))) == ["identity", "health"]
    short = page_ids.page_id(identity(101), at("Skiff"), sha256_of(harbour, at("Skiff")))
    made(harbour, CLASSIFY, classifying(at("Skiff"), [], expected_hash=short))
    made(harbour, CLASSIFY, classifying(at("Skiff"), revert_record=record_of(harbour, at("Skiff"))))
    made(harbour, CLASSIFY, classifying(at("Punt"), ["financial"], reason="  It names\n the crew. "))
    made(harbour, CLASSIFY, classifying(letter, ["financial"]))
    made(harbour, CLASSIFY, classifying(letter, revert_record=record_of(harbour, letter)))
    assert "sensitivity" not in harbour.text(letter)
    made(harbour, CLASSIFY, classifying(at("Raft"), ["health"]))
    kept = file_of(harbour, record_of(harbour, at("Raft")))
    kept.rename(kept.with_name(f"{kept.stem}.pending.json"))
    audit = audited(harbour.root)
    assert (judged(audit), elsewhere(audit)) == (({}, {}, 8), {})
    assert unjudged(audit) == {}


def test_the_audit_reads_the_records_where_the_service_has_the_core_leave_them(harbour, monkeypatch, tmp_path):  # noqa: F811
    """Catches a service that grants the core another folder for the records, or for the journals, than its audit reads. Every
    right change of classes is then blamed, and the command goes back to Python for good."""
    granted: dict[str, Any] = {}
    monkeypatch.setattr(save_door, "serve", lambda *_: None)
    monkeypatch.setattr(read_gate, "frame_paths", lambda *_: {})
    lock = SimpleNamespace(lock_path=tmp_path / "boundary.lock", metadata_path=tmp_path / "boundary.json")
    manager = SimpleNamespace(
        store_grant=lambda: (("store", "instance", 1), 1.0), _mutation_coordinator_for=lambda _root: lock,
        config=SimpleNamespace(enabled=False, state_dir=tmp_path))
    client = SimpleNamespace(is_open=True, grant=lambda **given: granted.update(given))
    route = SimpleNamespace(root=harbour.root, client=client, _turn=nullcontext(), is_silent=lambda: False)
    save_route.Route.grant(route, manager)

    path = harbour.at("Skiff")
    harbour.write(pages(harbour, "Skiff"))
    made(harbour, CLASSIFY, classifying(path, ["health"]))
    made(harbour, CLASSIFY, classifying(path, revert_record=record_of(harbour, path)))
    left = {"journal": save_audit.journals_of(harbour.root), "pointer_writes": private_state.store(harbour.root, pointer_write.STORE)}
    for name, folder in left.items():  # Python and the test stand in for the core, which writes where its grant says
        files = {file.name: file.read_bytes() for file in folder.iterdir()}
        assert files, f"no file of the {name} stands in for the core"
        for file in files:
            (folder / file).unlink()
        for file, content in files.items():
            (granted[name] / file).write_bytes(content)
    audit = audited(harbour.root)
    assert (judged(audit), unjudged(audit)) == (({}, {}, 2), {})


def test_each_fault_planted_in_a_right_change_of_classes_is_found(harbour, tmp_path):  # noqa: F811
    """Catches a part of the page, or of the record that takes the change back, that the rules neither compare nor say that
    they leave."""
    harbour.write(pages(harbour, "Skiff", "Barge"))
    made(harbour, CLASSIFY, classifying(harbour.at("Skiff"), ["health"]))
    made(harbour, CLASSIFY, classifying(harbour.at("Barge"), ["identity", "health"]))
    made(harbour, CLASSIFY, classifying(harbour.at("Barge"), revert_record=record_of(harbour, harbour.at("Barge"))))
    window = save_audit.Report(0, 1 << 47)
    found, without = planted.planted(harbour.root, save_audit.Order(
        vault=str(harbour.root), store=str(save_audit._copy(harbour.root, tmp_path, threading.Event())),
        journals=str(save_audit.journals_of(harbour.root)), since_ms=window.since_ms, until_ms=window.until_ms, base_seq=0,
        base_head=None, pages=save_audit.PAGES, own_pages=save_audit.OWN_PAGES, seconds=600))
    assert without == {}
    (faults,) = found.values()
    assert {fault: count["missed"] for fault, count in faults.items() if count["missed"]} == {}
    records = {fault: (count["planted"], count["found"]) for fault, count in faults.items() if fault.startswith("record ")}
    assert records == dict.fromkeys((
        "record lost", "record with another reason", "record of another page", "record of a change to another text",
        "record that restores other classes", "record without a way back", "record of another day"), (3, 3))


def test_what_no_longer_stands_for_a_change_is_not_called_right(harbour):  # noqa: F811
    """Catches an audit that is sure of a text that only the journal has, of a class that no registry has, and of a change that
    was to take back one whose record is gone."""
    at = harbour.at
    overlay = sensitivity_classes.registry_path(harbour.root).relative_to(harbour.root).as_posix()
    harbour.write({**pages(harbour, "Skiff", "Barge"),
                   overlay: "schema_version: 1\nentries:\n  night-watch:\n    label: Night watch\n"})
    made(harbour, CLASSIFY, classifying(at("Ledger"), ["health"]))
    made(harbour, CLASSIFY, classifying(at("Skiff"), ["night-watch"]))
    first = made(harbour, CLASSIFY, classifying(at("Barge"), ["health"]))
    gone = record_of(harbour, at("Barge"))
    made(harbour, CLASSIFY, classifying(at("Barge"), revert_record=gone))
    file_of(harbour, gone).unlink()
    harbour.write({overlay: "schema_version: 1\nentries:\n  day-watch:\n    label: Day watch\n"})
    audit = audited(harbour.root)
    assert judged(audit) == ({first: [save_audit_classes.RECORD_MISSING]}, {}, 4)
    assert unjudged(audit) == {
        save_audit_moves.NO_WITNESS: 1, save_audit_classes.CLASS_UNKNOWN: 1, save_audit_classes.RECORD_GONE: 1}


#: What the caller asked for beside a change to the class "health" that Python made, and what to find.
LIES: list[tuple[dict[str, Any], list[str]]] = [
    ({"path": "Quay"}, [OTHER_TARGET]),
    ({"sensitivity": ["financial"]}, [save_audit_classes.OTHER_CLASSES]),
    ({"sensitivity": ["identity"]}, [save_audit_classes.OTHER_CLASSES, save_audit_classes.NO_SAVE]),
    ({"sensitivity": None, "revert_record": "the first change"}, [save_audit_classes.OTHER_TEXT]),
    ({"reason": "It names nobody."}, [save_audit_classes.RECORD]),
    ({"expected_hash": "0" * 64}, [OTHER_VERSION]),
    ({"validate_only": True}, [save_audit_classes.NO_SAVE]),
]


def test_a_change_of_classes_that_does_not_fit_its_request_is_found(harbour):  # noqa: F811
    """Catches a rule that does not read an argument which `JUDGED` says that it judges."""
    assert {name for asked, _found in LIES for name in asked} == {*JUDGED[CLASSIFY].arguments}
    names = [f"Skiff {letter}" for letter in "ABCDEFG"]
    harbour.write(pages(harbour, *names))
    expected = {}
    for name, (asked, found) in zip(names, LIES, strict=True):
        path = harbour.at(name)
        made(harbour, CLASSIFY, classifying(path, ["identity"]))  # the change that a caller can take back
        told = {**asked, **({"path": harbour.at(asked["path"])} if "path" in asked else {}),
                **({"revert_record": record_of(harbour, path)} if "revert_record" in asked else {})}
        expected[made(harbour, CLASSIFY, classifying(path, ["health"]), asked=told)] = found
    assert judged(audited(harbour.root)) == (expected, {}, 2 * len(LIES))


class Left(NamedTuple):
    """What a wrong core leaves with a change that was to add the class "health" to "identity"."""

    #: The classes that the page gets, and what else the core makes of its text.
    has: tuple[str, ...] = ("identity", "health")
    text: Callable[[str], str] = str
    #: What it writes to other pages: a name and what it makes of the text of that page.
    others: tuple[tuple[str, Callable[[str], str]], ...] = ()
    #: What it makes of the right record, or None for no record.
    record: Callable[[dict[str, Any]], dict[str, Any]] | None = dict
    #: What the reply has instead.
    said: dict[str, Any] = {}


FAULTS: dict[str, tuple[str, Left]] = {
    "a lost byte": (save_audit_classes.OTHER_TEXT, Left(text=lambda text: text.replace("lies beside", "lie beside"))),
    "a new date": (save_audit_classes.OTHER_TEXT, Left(text=lambda text: text.replace("updated: 2026-03-02", "updated: 2026-03-04"))),
    "another class": (save_audit_classes.OTHER_CLASSES, Left(has=("identity", "financial"))),
    "a class lost": (save_audit_classes.OTHER_CLASSES, Left(has=("health",))),
    "a class that was not set": (f"{save_audit_classes.OTHER_CLASSES} {save_audit_classes.RECORD_MISSING}", Left(
        has=("identity",), record=None)),
    "a second page that changes": (OTHER_PAGE, Left(others=(("Quay", lambda text: text.replace("holds", "held")),))),
    "a second page that is new": (SECOND_PAGE, Left(others=(("Pier", lambda _text: note("Pier", "It is long.", 900)),))),
    "no record": (save_audit_classes.RECORD_MISSING, Left(record=None)),
    "a record with another reason": (save_audit_classes.RECORD, Left(record=lambda record: {**record, "reason": "No reason."})),
    "a record that restores another text": (save_audit_classes.RECORD, Left(record=lambda record: {
        **record, "spans": [{**span, "before": span["before"].replace("identity", "financial")} for span in record["spans"]]})),
    "a record of another day": (save_audit_classes.RECORD, Left(record=lambda record: {**record, "at": "2026-03-02T08:00:00+00:00"})),
    "a reply with other classes": (save_audit_classes.SAID, Left(said={"previous_classes": []})),
    "a reply with another way back": (save_audit_classes.SAID, Left(said={
        "revert_with": {"operation": "classify", "path": "Quay", "revert_record": "0" * 32}})),
}


def leave_wrong(harbour: Harbour, name: str, left: Left, right: str, arguments: dict[str, Any], monkeypatch) -> str:  # noqa: F811
    """Commit what ``left`` makes of a change of the page ``name`` that was to have the text ``right``."""
    path = harbour.at(name)
    before, after = harbour.text(path), left.text(right)
    record = pointer_write.new_record_id()
    if left.record is not None:
        try:
            proved = pointer_write.plan(
                harbour.root, path, before, after, pointer_write.Declared(fields={sensitivity_classes.FIELD}), reason=REASON)
        except pointer_write.PointerWriteError:  # a wrong core does not see that it changed more, and records the right change
            proved = pointer_write.plan(
                harbour.root, path, before, right, pointer_write.Declared(fields={sensitivity_classes.FIELD}), reason=REASON)
        private_state.write_record(
            private_state.store(harbour.root, pointer_write.STORE), record, left.record(pointer_write.record_document(proved, record)),
            temp_suffix=".tmp")
    leaf = {"path": path, "changed": True, "previous_classes": classes_of(before), "sensitivity": {"classes": classes_of(after)},
            "pointer_write": record,
            "revert_with": {"operation": "classify", "path": path, "revert_record": record}, **left.said}

    def altered(change: write.StoreChange) -> write.StoreChange:
        change = _put(change, path, after)
        for other, alter in left.others:
            held = rows(harbour.root, "SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", harbour.at(other))
            change = _put(change, harbour.at(other), alter(held[0][0] if held else ""))
        return change

    return made_wrong(harbour, CLASSIFY, arguments, monkeypatch, altered, leaf)


def test_a_wrong_change_of_classes_is_found(harbour, monkeypatch):  # noqa: F811
    """Catches a core that changes more of a page than its classes, gives it others, or leaves no way back."""
    monkeypatch.setattr(save_audit, "KEPT_EXAMPLES", 3 * len(FAULTS))
    names = {fault: f"Skiff {number}" for number, fault in enumerate(FAULTS)}
    harbour.write(pages(harbour, *names.values(), front="sensitivity: [identity]\n"))
    expected = {}
    for fault, (found, left) in FAULTS.items():
        right = record_formats.splice_markdown_frontmatter(
            harbour.text(harbour.at(names[fault])), {sensitivity_classes.FIELD: [*left.has]})
        token = leave_wrong(
            harbour, names[fault], left, right, classifying(harbour.at(names[fault]), ["identity", "health"]), monkeypatch)
        expected[token] = (fault, found.split())
    found, unchecked, _ = judged(audited(harbour.root))
    assert unchecked == {}
    assert {fault: found.get(token) for token, (fault, _) in expected.items()} == {fault: classes for fault, classes in expected.values()}


@pytest.mark.parametrize("alter", [
    lambda text, _first: text.replace("lies beside", "lie beside"),
    lambda _text, first: first,
], ids=["a lost byte", "the text before an earlier change"])
def test_a_page_that_does_not_get_back_its_text_is_found(harbour, monkeypatch, alter):  # noqa: F811
    """Catches a way back that ends at another text than the one before the change that the caller named."""
    harbour.write(pages(harbour, "Skiff"))
    path = harbour.at("Skiff")
    first = harbour.text(path)
    made(harbour, CLASSIFY, classifying(path, ["health"]))
    second = harbour.text(path)
    made(harbour, CLASSIFY, classifying(path, ["health", "financial"]))
    token = leave_wrong(harbour, "Skiff", Left(text=lambda right: alter(right, first)), second,
                        classifying(path, revert_record=record_of(harbour, path)), monkeypatch)
    assert judged(audited(harbour.root))[:2] == ({token: [save_audit_classes.OTHER_TEXT]}, {})

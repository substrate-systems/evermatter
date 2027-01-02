"""The daily audit judges a source and evidence by what their requests asked for (`save_audit_files`).

Python's own tools make each save here, on a store of their own, and the test leaves what the core leaves beside it. So a
right save is one that Python made, and the audit must have nothing to say of it. A wrong one is the same save with a
request that asked for something else. `write_conformance.planted` plants faults in the saves that the core itself makes.
"""

# ruff: noqa: F811 - fixtures imported from other modules are redefined as test arguments
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import re
import sqlite3
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest
import yaml
from test_document_containers import container_bytes
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_save_audit import (  # noqa: F401 - a fixture among them
    audited,
    exported,
    room,
    spoil,
)
from test_save_audit import commit as committed
from test_save_audit_asked import judged
from test_save_audit_kept import copied, replaced
from test_vault_store_default_migration import (  # noqa: F401 - a fixture among them
    _recording_backup,
    vault_root,
)
from test_vault_store_migration import vault  # noqa: F401 - a fixture
from test_vault_store_read_write import rows, stored, writer  # noqa: F401 - fixtures
from test_vault_store_write_path import served  # noqa: F401 - a fixture
from write_conformance import planted

from evermatter import (
    cli_ops,
    client_artifacts,
    commands,
    duplicates,
    held_uploads,
    media_previews,
    memory_refs,
    page_lineage,
    public_surface,
    public_tools,
    save_audit,
    save_audit_saves,
    save_protocol,
    save_route,
    save_settle,
    schema,
    source_taxonomy,
    writer_lease,
)
from evermatter import save_audit_files as files
from evermatter.collection_store import connection, preview
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.init import init_vault
from evermatter.kbdir import Layout
from evermatter.save_audit import JUDGED
from evermatter.save_audit_names import OTHER_FOLDER, OTHER_NAME, PLACE, PLACE_NUMBER, TAKEN_NAME
from evermatter.save_audit_pages import ASKED_TEXT, HEADER_LINE, Clock
from evermatter.vault_store import default_migration, derivation, projector, write

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def commit(writer, command: str, page: str, text: str) -> None:
    committed(writer, command, page, text.encode())


class Upload(NamedTuple):
    """A file that the caller sent up, and what its handle in the request says beside its address."""

    name: str
    data: bytes
    content_type: str | None = None
    said: Mapping[str, Any] = {}


@pytest.fixture(autouse=True)
def _uploads_are_the_callers(monkeypatch):
    monkeypatch.setattr(held_uploads, "_bindings", lambda: ("invented owner",))


def asked_of(root: Path, command: str, wire: Mapping[str, Any], *uploads: Upload) -> dict[str, Any]:
    """The request of the tool, with a handle of each of the ``uploads``."""
    handles = []
    for upload in uploads:
        held = held_uploads.hold(
            root, io.BytesIO(upload.data), lane=command.removeprefix("save_"), filename=upload.name,
            content_type=upload.content_type, max_bytes=1 << 20)["file"]
        handles.append({"download_url": held["download_url"], "file_id": held["file_id"], **upload.said})
    return {**wire, "files": handles} if handles else dict(wire)


def called(root: Path, command: str, wire: dict[str, Any], **more: Any) -> dict[str, Any]:
    """Python's own reply to a call of the tool."""
    name, arguments = getattr(public_tools, f"_{command}")(wire, public_surface._CONTEXT)
    product = next(each for each in commands.product_commands_for("mcp") if each.name == name)
    injected = (root, schema.load_source_schema(root)) if product.needs_schema else (root,)
    with request_scope(owner_principal(surface="mcp")):
        return writer_lease.invoke_command(product, *injected, **arguments, **more)


class Mark(NamedTuple):
    """The token of a save that begins now, the last revision before it, and each page with its revision, hash and text."""

    token: str
    revision: int
    pages: dict[str, tuple[int, str, str]]


def marked(root: Path) -> Mark:
    save_audit.note_release(root)
    pages = {path: (revision, sha256, body) for path, revision, sha256, body in rows(
        root, "SELECT path, revision, sha256, CAST(body AS TEXT) FROM store_pages")}
    (last,), = rows(root, "SELECT max(revision) FROM store_audit")
    return Mark(save_protocol.new_token(), last, pages)


def but_for(wire: Mapping[str, Any], asked: Mapping[str, Any] | None) -> dict[str, Any]:
    """The request ``wire`` with the arguments ``asked``, where one of the handle is spelled ``files.NAME``."""
    told = {**wire, **{name: value for name, value in (asked or {}).items() if "." not in name}}
    if handle := {name.partition(".")[2]: value for name, value in (asked or {}).items() if "." in name}:
        told["files"] = [{**told["files"][0], **handle}]
    return told


def kept(
    root: Path, writer, command: str, wire: Mapping[str, Any], upload: Upload | None = None, *,
    asked: Mapping[str, Any] | None = None,
) -> str:
    """Have Python keep what ``wire`` asks for, and leave what the core leaves with such a save. Its journal has ``asked`` for
    the arguments that differ."""
    mark, wire = marked(root), asked_of(root, command, wire, *([] if upload is None else [upload]))
    return left_of(root, writer, command, but_for(wire, asked), called(root, command, dict(wire)), mark)


@contextmanager
def routed(monkeypatch, command: str) -> Iterator[dict[int, tuple[Mark, dict[str, Any]]]]:
    """The route puts each file of a call of ``command`` to a core that keeps none, so Python does. Gives for each file by its
    number the store as it was then, after the files before it, and the request that the route made."""
    calls: dict[int, tuple[Mark, dict[str, Any]]] = {}

    def part(_manager, root, _public, index, call, state, _reason, **_claim) -> None:
        assert calls or state is not None, "the core would not be asked for this call"
        calls[index] = marked(root), json.loads(json.dumps(call))

    with monkeypatch.context() as route:
        route.setattr(save_route, "is_on", lambda each: each == command)
        route.setattr(save_route, "_save_part", part)
        yield calls


def batched(
    root: Path, writer, monkeypatch, command: str, wire: Mapping[str, Any], uploads: list[Upload], *,
    asked: Mapping[int, Mapping[str, Any]] | None = None, by_core: int | None = None,
) -> list[str]:
    """Have Python keep a call of several files, and leave what the core leaves with each of the first ``by_core``, or with
    all. ``asked`` has by the number of a file what its journal says that differs."""
    wire = asked_of(root, command, wire, *uploads)
    with routed(monkeypatch, command) as calls:
        leaf = called(root, command, dict(wire), idempotency_key=uuid.uuid4().hex)
    assert [*calls] == [*range(len(uploads))], leaf
    return [left_of(root, writer, command, but_for(call, (asked or {}).get(index)), {"files": [leaf["files"][index]]}, mark)
            for index, (mark, call) in [*calls.items()][:by_core]]


def left_of(root: Path, writer, command: str, args: Mapping[str, Any], leaf: dict[str, Any], mark: Mark) -> str:
    """Leave what the core leaves with a save of one text or one file, to which Python replied with ``leaf``."""
    trail = rows(root, "SELECT path, revision, sha256 FROM store_audit WHERE revision > ? AND path IS NOT NULL", mark.revision)
    file = leaf["files"][0] if leaf.get("files") else leaf
    path = file.get("stored_path") or file.get("path")
    revision = next((revision for each, revision, _ in trail if each == path), None)
    assert revision is not None, f"Python made no save at {path}: {leaf}, {trail}"
    if command == "save_source" and file is leaf:  # the result of the core names the source, and the reply of the tool does not
        identity = re.search(r"(?m)^\w+_id: (\S+)$", _text_at(root, path))
        leaf = {**leaf, "source": {"path": path, "ref": memory_refs.memory_ref(identity[1])}}
    placed = {each: sha256 for each, sha256 in rows(root, "SELECT path, sha256 FROM store_binaries WHERE revision = ?", revision)}
    pages = [each for each, at, _ in trail if at == revision and each not in placed]
    return left_behind(root, writer, command, args, path, leaf, revision, pages, placed, mark)


def left_behind(root, writer, command, args, path, leaf, revision, pages, placed, mark) -> str:
    """The outcome, the result and the journal of a save of the core that wrote ``pages`` and ``placed`` files."""
    token, before = mark.token, mark.pages
    result = {"terminal": {"path": path, "leaf_result": leaf, "mutated": True},
              "intents": [{"wrote": pages, "created": [each for each in pages if each not in before]}], "revision": revision}
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?), (?, ?)", (
            save_settle.OUTCOME + token, save_settle.SAVED, save_settle.RESULT + token, json.dumps(result)))
    for page in pages:
        exported(writer, page)
    folder = connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME)
    folder.mkdir(mode=0o700, exist_ok=True)
    lines = [{"token": token, "command": command, "args": args},
             *({"path": page, **dict(zip(("revision", "sha256", "body"), before[page], strict=True))} for page in pages if page in before),
             *({"original": each, "sha256": sha256, "inode": 1} for each, sha256 in placed.items())]
    (folder / f"{token}.jsonl").write_text("".join(f"{json.dumps(line)}\n" for line in lines), encoding="utf-8")
    return token


BUOY = {"title": "The buoy count", "source_kind": "app-note"}
QUAY = {"scope": "Harbour", "category": "surveys"}
FULL = {**BUOY, "url": "https://buoys.invalid/count?page=2", "tags": ["Tide", "rope", "Tide"], "why": "The mooring\nplan needs it.",
        "projects": ["winch", "anchor", "winch"], "domain": "seamanship", "document_form": "abstract"}
TRACKS = [{"name": "Skipper", "channel": 0, "single_voice": True}, {"name": "Pilot", "channel": 1}]
CARD = "Paid with 4111 1111 1111 1111 on Monday."

#: Requests of every kind that the core takes, each with what the audit cannot judge of a right save.
RIGHT: dict[str, tuple[str, dict[str, Any], Upload | None, tuple[str, ...]]] = {
    "a text": ("save_source", {**BUOY, "content": "Four buoys lie off the pier.\n\nOne has a bell."}, None, ()),
    "a text with all that a request can say": ("save_source", {**FULL, "content": "Three buoys."}, None, ()),
    "a text with a title that another one has": ("save_source", {**BUOY, "content": "Five buoys."}, None, ()),
    "a text with other line ends": ("save_source", {**BUOY, "title": "Line ends", "content": "One.\r\nTwo.\r\n"}, None, ("line_ends",)),
    "a text with a number that Python does not keep": ("save_source", {**BUOY, "title": "A receipt", "content": CARD}, None, ()),
    "a text with a title that is no file name": (
        "save_source", {**BUOY, "title": "Tides: *high* / low? " + "and the wind over the bay " * 9, "content": "Six."}, None, ()),
    "a text with spaces around what a request says": (
        "save_source", {**BUOY, "title": "  The spare rope ", "content": "\n\n  A rope.  \n", "why": " \n It is spare.\n", "url": " https://rope.invalid ",
                        "tags": [], "projects": None, "domain": None}, None, ()),
    "a text with its hash": ("save_source", {
        **BUOY, "title": "The hash", "content": "A hash.", "options": {"expected_sha256": hashlib.sha256(b"A hash.").hexdigest()}}, None, ()),
    "a text of a new kind": ("save_source", {**BUOY, "title": "Knots", "source_kind": "knot-table", "content": "A bowline."}, None, ()),
    "a file": ("save_source", {**BUOY, "title": "The winch log"}, Upload("winch.txt", b"The winch turns.\n", "text/plain"),
               ("content_type", "file_name")),
    "a file with all that a request can say": (
        "save_source", {**FULL, "title": "The anchor log"},
        Upload("anchor log.txt", b"The anchor holds.\n", None, {"file_name": "Anchor: log.txt", "mime_type": "Text/Plain; charset=utf-8"}), ()),
    "a page of Markdown": ("save_source", {**BUOY, "title": "A page"}, Upload("page.md", b"# Page\n", None, {"file_name": "page.md"}), ()),
    "a photo": ("save_source", {**BUOY, "title": "The pier"}, Upload("pier.png", PNG, None, {"file_name": "pier.png", "mime_type": "image/png"}), ("preview_setting",)),
    "a talk": ("save_source", {**BUOY, "title": "The briefing"},
               Upload("talk.mp3", b"ID3 no sound", None, {"file_name": "talk.mp3", "diarize": True}), ()),
    "a talk on two tracks": (
        "save_source", {**BUOY, "title": "The call"}, Upload("call.wav", b"RIFF no sound", None, {
            "file_name": "call.wav", "tracks": TRACKS}), ()),
    "a text as evidence": ("save_evidence", {**QUAY, "name": "winch.log", "text": "The winch turns.\n"}, None, ()),
    "a text as evidence with all that a request can say": ("save_evidence", {
        **QUAY, "name": "rope.txt", "text": "Forty metres.\r\nTwo ends.", "title": "The new rope", "domain": "seamanship",
        "description": "The rope of the pier.\n\n" + CARD}, None, ()),
    "a table of text as evidence": ("save_evidence", {**QUAY, "name": "tide.csv", "text": "day,height\n1,4\n2,5\n"}, None, ()),
    "a tree of text as evidence": ("save_evidence", {**QUAY, "name": "tide.json", "text": '{"height": 4}'}, None, ()),
    "a text with a number that Python does not keep as evidence": ("save_evidence", {**QUAY, "name": "receipt.txt", "text": CARD}, None, ()),
    "a file as evidence": ("save_evidence", dict(QUAY), Upload("bell.pdf", b"%PDF-1.4 no page", "application/pdf"), ("content_type", "file_name")),
    "a photo as evidence": (
        "save_evidence", {**QUAY, "description": "The bell of the pier. It is cracked.", "domain": "seamanship"},
        Upload("bell.png", PNG, None, {"file_name": "bell.png", "mime_type": "image/png"}), ("preview_setting",)),
    "a table as evidence": ("save_evidence", {**QUAY, "title": "The heights"}, Upload(
        "height.csv", b"day,height\n1,4\n", "text/csv", {"file_name": "height.csv"}), ("content_type", "inspected_text")),
    "a tree as evidence": ("save_evidence", dict(QUAY), Upload(
        "height.json", b'{"height": 5}', None, {"file_name": "height.json"}), ("content_type", "inspected_text")),
    "a file of an unknown kind as evidence": ("save_evidence", dict(QUAY), Upload(
        "height.dat", b"\x00\x01", None, {"file_name": "height.dat"}), ()),
    "a text as evidence under a name that no file can have": (
        "save_evidence", {**QUAY, "name": "wind: north/east?.txt", "text": "Six knots."}, None, ()),
    "a text as evidence in a folder with another spelling": (
        "save_evidence", {"scope": "harbour", "category": "Surveys", "name": "fog.txt", "text": "Thick fog."}, None, ()),
    "a talk as evidence": ("save_evidence", dict(QUAY), Upload(
        "horn.mp3", b"ID3 no horn", None, {"file_name": "horn.mp3", "diarize": False}), ("content_type",)),
}


def with_known_words(root: Path, writer) -> None:
    """The words of the cases in the vault's registries, by a save of Python itself: the core hands a request with a new kind,
    domain, form or project back, so it never writes a registry."""
    (last,), = rows(root, "SELECT max(revision) FROM store_audit")
    called(root, "save_source", {**FULL, "source_kind": "knot-table", "title": "The harbour plan", "content": "A plan."})
    for page, in rows(root, "SELECT path FROM store_pages WHERE revision > ?", last):
        exported(writer, page)


def _with_other_words(root: Path, writer) -> None:
    """A registry that a person changed by hand since: a domain has another folder, and a kind gave way to another one."""
    path = source_taxonomy.registry_path(root).relative_to(root).as_posix()
    held = yaml.safe_load(_text_at(root, path))
    held["domains"]["seamanship"]["path_label"] = "Ships"
    held["source_kinds"]["knot-table"] |= {"status": "deprecated", "replaced_by": "app-note"}
    commit(writer, "an editor", path, yaml.safe_dump(held, sort_keys=False))


@pytest.mark.parametrize("has_other_words", [False, True], ids=["", "with a registry that changed since"])
def test_a_right_save_has_no_difference(served, writer, has_other_words):
    """Catches a rule that blames a save which Python itself made, and one that leaves more unsettled than it must."""
    with_known_words(served, writer)
    tokens = {kept(served, writer, command, wire, upload): case for case, (command, wire, upload, _left) in RIGHT.items()}
    if has_other_words:
        _with_other_words(served, writer)
    made = audited(served)
    classes, unchecked, checked = judged(made)
    assert ({tokens[token]: found for token, found in classes.items()}, unchecked, checked) == ({}, {}, len(RIGHT))
    left = {command: {reason: count for reason, count in checks["asked"]["unjudged"].items() if not reason.startswith("request.")}
            for command, checks in made["commands"].items()}
    expected = {each: Counter(reason for command, *_, reasons in RIGHT.values() for reason in reasons if command == each)
                for each in ("save_source", "save_evidence")}
    if has_other_words:  # the kind of one page and its folder; a domain keeps the folder that the vault has for it
        expected["save_source"] += Counter(header=1, settings_changed_since=1)
    assert left == expected


HORN = Upload("horn.wav", b"RIFF no horn", None, {"file_name": "horn.wav"})
BOX = Upload("box.crate", b"\x00 no box", None, {"file_name": "box.crate"})  # nobody knows the type of such a file
NOTED = {**FULL, "content": "Seven buoys."}

#: By command and judged argument: a right save, and the request that it does not fit, with the difference to find. The media
#: worker takes up a source with a recording at once and marks its page, which then shows no more what exactly was wrong.
WRONG: dict[str, dict[str, tuple[dict[str, Any], Upload | None, dict[str, Any], tuple[str, ...]]]] = {
    "save_source": {
        "title": (NOTED, None, {"title": "The buoy counts"}, (OTHER_NAME, HEADER_LINE, ASKED_TEXT)),
        "source_kind": (NOTED, None, {"source_kind": "contract"}, (OTHER_FOLDER, HEADER_LINE)),
        "content": (NOTED, None, {"content": "Eight buoys."}, (ASKED_TEXT,)),
        "url": (NOTED, None, {"url": "https://buoys.invalid/count?page=3"}, (HEADER_LINE,)),
        "files.file_id": (BUOY, HORN, {"files.file_id": "another-upload"}, (files.FILE_ID,)),
        "files.mime_type": (BUOY, HORN, {"files.mime_type": "audio/wav"}, (files.PAGE_OTHER,)),
        "files.file_name": (BUOY, HORN, {"files.file_name": "bell.wav"}, (files.PAGE_OTHER,)),
        "files.diarize": (BUOY, HORN, {"files.diarize": True}, (files.PAGE_OTHER,)),
        "files.tracks": (BUOY, HORN, {"files.tracks": TRACKS}, (files.PAGE_OTHER,)),
        "domain": (NOTED, None, {"domain": "weather"}, (OTHER_FOLDER, HEADER_LINE)),
        "projects": (NOTED, None, {"projects": ["anchor", "winch"]}, (HEADER_LINE,)),
        "tags": (NOTED, None, {"tags": ["Tide"]}, (HEADER_LINE,)),
        "why": (NOTED, None, {"why": "The mooring plan needs it."}, (ASKED_TEXT,)),
        "document_form": (NOTED, None, {"document_form": "transcript"}, (HEADER_LINE,)),
        "options": (BUOY, HORN, {"options": {"expected_sha256": "0" * 64}}, (files.FILE_BYTES,)),
    },
    "save_evidence": {
        "scope": (QUAY, HORN, {"scope": "Lighthouse"}, (OTHER_FOLDER,)),
        "category": (QUAY, HORN, {"category": "receipts"}, (OTHER_FOLDER,)),
        "name": ({**QUAY, "name": "rope.log", "text": "Forty metres."}, None, {"name": "ropes.log"}, (OTHER_NAME,)),
        "text": ({**QUAY, "name": "bell.log", "text": "One bell."}, None, {"text": "Two bells."}, (files.FILE_BYTES, HEADER_LINE, ASKED_TEXT)),
        "files.file_id": (QUAY, HORN, {"files.file_id": "another-upload"}, (files.FILE_ID,)),
        "files.mime_type": (QUAY, BOX, {"files.mime_type": "application/x-invented"}, (files.FILE_TYPE_LOST,)),
        "files.file_name": (QUAY, HORN, {"files.file_name": "bell.wav"}, (OTHER_NAME,)),
        "files.diarize": (QUAY, HORN, {"files.diarize": True}, (HEADER_LINE,)),
        "files.tracks": (QUAY, HORN, {"files.tracks": TRACKS}, (HEADER_LINE,)),
        "description": ({**QUAY, "description": "The horn of the pier."}, HORN, {"description": "The horn of the quay."}, (HEADER_LINE, ASKED_TEXT)),
        "title": ({**QUAY, "title": "The horn"}, HORN, {"title": "The horns"}, (HEADER_LINE, ASKED_TEXT)),
        "domain": ({**QUAY, "domain": "seamanship"}, HORN, {"domain": "weather"}, (HEADER_LINE,)),
    },
}


def test_a_save_that_does_not_fit_its_request_is_found(served, writer):
    """Catches a rule that does not read an argument which `JUDGED` says that it judges."""
    assert {command: {*wrong} for command, wrong in WRONG.items()} == {
        command: {*JUDGED[command].arguments} for command in WRONG}
    with_known_words(served, writer)
    expected = {}
    for command, wrong in WRONG.items():
        for number, (argument, (wire, upload, asked, classes)) in enumerate(wrong.items()):
            if upload is not None:  # neither one name in one folder of evidence nor one file is kept twice
                name = f"horn{number}{Path(upload.name).suffix}"
                upload = upload._replace(name=name, data=b"RIFF %s %d" % (command.encode(), number), said={"file_name": name})
            if "content" in wire:
                wire = {**wire, "content": f"{wire['content']} {number}"}
            token = kept(served, writer, command, wire, upload, asked=asked)
            expected[token] = (command, argument, {*classes})
    found, unchecked, _ = judged(audited(served))
    assert unchecked == {}
    assert {each[:2]: {*found.get(token, ())} for token, each in expected.items() if {*found.get(token, ())} != each[2]} == {}


def test_a_save_that_lacks_its_file_or_its_page_is_found(served, writer):
    """Catches a rule that is silent where nothing stands that it could compare: a text for a file, a file for a text, a page
    whose file was never placed, and a file whose page was never written."""
    handle = {"file_id": "an-upload", "download_url": "https://uploads.invalid/1", "file_name": "horn.wav"}
    expected = {
        kept(served, writer, "save_source", {**BUOY, "title": "The horn"}, HORN, asked={"files": None, "content": "Two calls."}): files.FILE_KIND,
        kept(served, writer, "save_source", {**BUOY, "content": "Two calls."}, asked={"content": None, "files": [handle]}): files.FILE_KIND}
    day = dt.date.today().isoformat()
    for command, wire, folder in (("save_source", BUOY, f"Sources/App notes/{day}-the-"), ("save_evidence", QUAY, "Evidence/Harbour/surveys/")):
        for name, is_placed in (("bell.wav", True), ("whistle.wav", False)):
            path, mark = f"Knowledge Base/{folder}{name}", marked(served)
            data = f"RIFF {command} {name}".encode()
            sha256, args = hashlib.sha256(data).hexdigest(), asked_of(served, command, wire, Upload(name, data, None, {"file_name": name}))
            if is_placed:
                (served / path).parent.mkdir(parents=True, exist_ok=True)
                (served / path).write_bytes(data)
                write.commit(writer, write.StoreChange(
                    write.Origin.GOVERNED, command, binaries=(write.BinaryRecord(path, sha256, len(data)),)))
            else:
                commit(writer, command, f"{path}.md", f"---\ntitle: {name}\n---\n# {name}\n\nIt has no file.\n")
            (revision,), = rows(served, "SELECT revision FROM store_audit WHERE path = ?", path if is_placed else f"{path}.md")
            leaf = {"files": [{"file_id": args["files"][0]["file_id"], "outcome": "stored", "stored_path": path, "size": len(data),
                               "hash": sha256, "content_type": None}]}
            token = left_behind(served, writer, command, args, path, leaf, revision, [] if is_placed else [f"{path}.md"],
                                {path: sha256} if is_placed else {}, mark)
            expected[token] = files.FILE_PAGE if is_placed else files.FILE_KIND
    found, unchecked, _ = judged(audited(served))
    assert unchecked == {}
    assert {token: found.get(token) for token, fault in expected.items() if fault not in found.get(token, ())} == {}


def test_a_save_that_shows_what_no_rule_reads_is_neither_blamed_nor_checked(served, writer):
    """Catches a rule that compares the page of an unpacked file, or a text that came in an option, with a request that does
    not say what is in them."""
    crate = Upload("crate.asice", container_bytes([("list.docx", b"no list")]), None, {"file_name": "crate.asice"})
    kept(served, writer, "save_source", BUOY, crate)
    kept(served, writer, "save_evidence", QUAY, crate)
    kept(served, writer, "save_source", {**BUOY, "title": "The passages", "options": {"passages": [{"key": "first", "text": "Nine buoys."}]}})
    assert judged(audited(served)) == ({}, {files.UNPACKED: 2, files.NO_ARGUMENT_RULE: 1}, 0)


def _table(name: str) -> Upload:
    return Upload(name, f"part,count\n{name},4\n".encode(), "text/csv", {"file_name": name})


def _photo(name: str) -> Upload:
    return Upload(name, PNG + name.encode(), "image/png", {"file_name": name, "mime_type": "image/png"})


@pytest.mark.parametrize("command, wire", [
    ("save_source", {**FULL, "title": "The morning round"}),
    ("save_evidence", {**QUAY, "title": "The morning round", "domain": "seamanship"}),
])
def test_each_file_of_a_call_of_several_is_judged_by_a_request_of_its_own(served, writer, monkeypatch, command, wire):
    """Catches a rule that blames each file for what the call says once, such as its title, one that blames a right file for
    a wrong one beside it, and one that takes a file which Python kept for one of the core's."""
    with_known_words(served, writer)
    batched(served, writer, monkeypatch, command, wire, [_table("winch.csv"), _table("anchor.csv"), _photo("pier.png")])
    wrong = batched(served, writer, monkeypatch, command, wire, [_table("rope.csv"), _table("bell.csv"), _table("lamp.csv")],
                    asked={1: {"files.file_id": "another-upload", "files.file_name": "mast.csv"}})
    # Beside the page of a photo, which waits to be derived again, the core keeps no other file.
    batched(served, writer, monkeypatch, command, wire, [_photo("quay.png"), _table("quay.csv")], by_core=1)
    found, unchecked, checked = judged(audited(served))
    assert ([*found], unchecked, checked) == ([wrong[1]], {}, 7), found
    assert files.FILE_ID in found[wrong[1]]


def test_a_call_of_several_files_with_one_hash_reaches_no_core(served, monkeypatch):
    """Catches a part whose journal has a hash that only another file of its call can have: Python refuses the call before."""
    first, second = _table("winch.csv"), _table("anchor.csv")
    wire = {**BUOY, "options": {"expected_sha256": hashlib.sha256(first.data).hexdigest()}}
    before = rows(served, "SELECT count(*) FROM store_binaries")
    with routed(monkeypatch, "save_source") as calls, pytest.raises((ValueError, cli_ops.OpError), match="ONE_FILE"):
        called(served, "save_source", asked_of(served, "save_source", wire, first, second), idempotency_key=uuid.uuid4().hex)
    assert (calls, rows(served, "SELECT count(*) FROM store_binaries")) == ({}, before)


def _page_of(root: Path, token: str) -> str:
    """The page that a save wrote, as its result names it."""
    (raw,), = rows(root, "SELECT value FROM store_meta WHERE key = ?", save_settle.RESULT + token)
    return next(each for each in json.loads(raw)["intents"][0]["wrote"] if "/_" not in each and each.removeprefix("Knowledge Base/").count("/") > 1)


def _text_at(root: Path, page: str) -> str:
    return rows(root, "SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", page)[0][0]


def _read(root: Path, writer, page: str) -> None:
    """What the media worker makes of a page once it read the file: its words, the engine, and what a camera wrote down."""
    text = _text_at(root, page).replace("extracted_by: pending", "extracted_by: an-engine\ncamera: Bench 4", 1)
    assert "an-engine" in text
    commit(writer, "media", page, f"{text.rstrip()}\n\n## Extracted text\n\nThe horn sounds twice.\n")


def _moved(root: Path, writer, page: str, body: bytes | None = None) -> None:
    """The file and its page under other names."""
    file = page.removesuffix(".md")
    (sha256, size), = rows(root, "SELECT sha256, size FROM store_binaries WHERE path = ?", file)
    folder, _, name = file.rpartition("/")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "an invented tidying", moves=(write.PageMove(page, f"{folder}/moved/old {name}.md", body=body),),
        binary_moves=(write.BinaryMove(file, f"{folder}/moved/old {name}", sha256, size),)))


def _moved_by_a_tool(root: Path, writer, page: str) -> None:
    """As `_moved`, by a move that notes on the page where it was. No new page then takes the name that it left."""
    _moved(root, writer, page, page_lineage.append_entry(_text_at(root, page), page).encode())


def _taken_back(_root: Path, writer, page: str) -> None:
    file = page.removesuffix(".md")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "undo", deletes=(write.PageDelete(page),),
        binary_deletes=(write.BinaryDelete(file),) if "." in file.rpartition("/")[2] else ()))


def _without_its_file(root: Path, writer, page: str) -> None:
    """The page without the file, whose length the store then does not know any more."""
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "an invented tidying", binary_deletes=(write.BinaryDelete(page.removesuffix(".md")),)))
    _tagged(root, writer, page)


def _tagged(root: Path, writer, page: str) -> None:
    commit(writer, "edit_note", page, _text_at(root, page).replace("captured:", "favourite: true\ncaptured:", 1))


def _with_other_line_ends(root: Path, writer, page: str) -> None:
    commit(writer, "an editor", page, _text_at(root, page).replace("\n", "\r\n"))


def _rewritten(root: Path, writer, page: str) -> None:
    """The page that a person wrote anew, which says no more when it was made."""
    _captured(root, writer, page, "2020-01-01T00:00:00Z")


def _captured(root: Path, writer, page: str, moment: str) -> None:
    commit(writer, "an editor", page, re.sub("(?m)^captured: .*$", f"captured: {moment}", _text_at(root, page), count=1))


def _cited(root: Path, _writer, page: str) -> None:
    """A note by Python that cites the source, which gives the source a line."""
    held = _text_at(root, page)
    product = next(each for each in commands.product_commands_for("mcp") if each.name == "remember")
    with request_scope(owner_principal(surface="mcp")):
        writer_lease.invoke_command(
            product, root, title=f"What {page[-30:-3]} says", content="## Claim\n\nThe pier is long.", note_type="insight",
            sources=[f"[[{page.removesuffix('.md')}]]"], relation_disposition="reviewed_none", relation_review_reason="An invented one.")
    assert _text_at(root, page) != held


#: What became of a page after its save, whether the page still proves that a right save was right, and whether it still
#: proves that a wrong one was wrong.
LATER: dict[str, tuple[Callable[..., None], bool, bool]] = {
    "read by the media worker": (_read, True, True), "moved with its file": (_moved, True, True), "taken back": (_taken_back, False, False),
    "tagged by hand": (_tagged, True, True), "given other line ends": (_with_other_line_ends, True, True),
    "rewritten": (_rewritten, True, False), "without its file": (_without_its_file, True, False), "cited by a note": (_cited, True, True),
}


@pytest.mark.parametrize("asked", [{}, {"title": "Another title"}], ids=["right", "wrong"])
def test_a_page_that_changed_since_its_save_is_judged_only_where_it_still_proves_what_the_save_left(served, writer, asked):
    """Catches a rule that blames a right save for what the media worker, a person or a citing note did to the page later, and
    one that calls a wrong save right because the page changed."""
    with_known_words(served, writer)
    expected, unproved = {}, 0
    for number, (case, (change, *proves)) in enumerate(LATER.items()):
        for command, wire, data in (
            ("save_source", {**FULL, "title": f"Horn {number}"}, "RIFF no horn %d"),
            ("save_evidence", {**QUAY, "title": "The horn"}, "RIFF a horn %d"),
            ("save_source", {**FULL, "title": f"Text {number}", "content": f"The horn sounds {number} times."}, None),
            ("save_source", {**FULL, "title": f"Lines {number}", "content": f"The horn sounds\r\n{number} times."}, None),
        ):
            is_source, has_other_ends = command == "save_source", "\r" in wire.get("content", "")
            if case == "cited by a note" and not is_source or data is None and change in (_read, _moved, _without_its_file):
                continue
            name = f"horn {number}.wav"
            token = kept(served, writer, command, wire, data and Upload(name, (data % number).encode(), None, {"file_name": name}), asked=asked)
            change(served, writer, _page_of(served, token))
            is_proved = proves[bool(asked)] and not has_other_ends  # the page of a source keeps them, and the audit cannot
            # A source under another name is wrong wherever its page went; the title of evidence is on its page alone.
            expected[token] = f"{command}, {wire['title']}: {case}", [
                *[files.PAGE_OTHER] * is_proved, *[OTHER_NAME] * is_source] if asked else []
            unproved += not is_proved and not (asked and is_source)
    classes, unchecked, _checked = judged(audited(served))
    assert {case: classes.get(token, []) for token, (case, _) in expected.items()} == dict(expected.values())
    assert unchecked == {"changed_since": unproved}


def test_a_moment_that_a_person_set_by_hand_blames_no_save(served, writer):
    """Catches a rule that takes the moment on a page for the one of its save: a person set it to another one, near enough to
    the commit to be true. A wrong save goes unseen there, because its page is then no proof."""
    right = 0
    for number, seconds in enumerate((-600, -2, -1, 1, 2, 600)):
        name = f"horn {number}.wav"
        horn = Upload(name, name.encode(), None, {"file_name": name})
        tokens = [kept(served, writer, "save_source", {**BUOY, "title": f"Horn {number}"}, horn),
                  kept(served, writer, "save_source", {**BUOY, "title": f"Text {number}", "content": f"Horn {number}."}),
                  kept(served, writer, "save_evidence", {**QUAY, "title": "The horn"}, horn)]
        right += len(tokens)
        if abs(seconds) == 600:
            horn = horn._replace(name=f"wrong {name}", data=b"RIFF " + horn.data, said={"file_name": f"wrong {name}"})
            tokens.append(kept(served, writer, "save_evidence", {**QUAY, "title": "The horn"}, horn, asked={"title": "The bell"}))
        for page in (_page_of(served, token) for token in tokens):
            stated = dt.datetime.fromisoformat(re.search("(?m)^captured: (.*)$", _text_at(served, page))[1])
            _captured(served, writer, page, f"{stated + dt.timedelta(seconds=seconds):%Y-%m-%dT%H:%M:%SZ}")
    assert judged(audited(served)) == ({}, {"changed_since": 2}, right)


def test_a_name_that_another_page_had_is_no_fault(served, writer):
    """Catches a rule that asks which names are taken now: a right save then looks numbered for nothing."""
    wire = {**BUOY, "title": "The bell"}
    bell = Upload("bell.wav", b"RIFF a bell", None, {"file_name": "bell.wav"})
    first, second = kept(served, writer, "save_source", wire, bell), kept(
        served, writer, "save_source", wire, bell._replace(data=b"RIFF two bells"))
    _taken_back(served, writer, _page_of(served, first))
    third = kept(served, writer, "save_source", wire, bell._replace(data=b"RIFF three bells"))
    beside = [kept(served, writer, "save_source", {**wire, "content": f"Bell {number}."}) for number in range(3)]
    _taken_back(served, writer, _page_of(served, beside[0]))
    names = [_page_of(served, token).rpartition("/")[2] for token in (first, second, third, *beside)]
    assert len({*names}) >= 4, names
    assert judged(audited(served)) == ({}, {"changed_since": 2}, 4)


@pytest.mark.parametrize(("change", "numbers"), [
    pytest.param(_without_its_file, ("-2", "-2-2"), id="a page without its file"),
    pytest.param(_moved_by_a_tool, ("-2", "-2-2"), id="a page that moved with its file"),
    # Without a note of its earlier place on the page that moved, the name is free.
    pytest.param(_moved, ("", "-2"), id="a page that moved without a note of it"),
])
def test_a_file_whose_name_ends_in_two_numbers_is_right(served, writer, change, numbers):
    """Catches a rule that knows one number at the end of a name. Where the name beside a file has a page and no file, Python
    numbers the title, and it numbers the next file of that title behind the first number."""
    tokens = []
    for number in range(3):
        tokens.append(kept(served, writer, "save_source", {**BUOY, "title": "The bell"}, HORN._replace(data=b"RIFF bell %d" % number)))
        if not number:
            page = _page_of(served, tokens[0])
            change(served, writer, page)
            derivation.drain(served, writer)
            projector.drain(served, writer)  # moves the file, as the service does
            (served / page.removesuffix(".md")).unlink(missing_ok=True)
    assert [_page_of(served, token).partition("-the-bell")[2] for token in tokens] == [f"{each}.wav.md" for each in ("", *numbers)]
    made = audited(served)
    assert judged(made) == ({}, {}, 3)
    if change is _without_its_file:  # the trail has each step
        assert PLACE_NUMBER not in made["commands"]["save_source"]["asked"]["unjudged"]


def test_a_file_name_that_a_person_wrote_on_the_page_blames_no_save(served, writer):
    """Catches a rule that takes the ending of a file from a page that a person changed since. The request does not say how
    the file was called, so only the page as the save left it does."""
    for number, name in enumerate(("The horn of the pier", "horn.WAV", "horn.mp3")):
        token = kept(served, writer, "save_source", {**BUOY, "title": f"Horn {number}"}, HORN._replace(data=b"RIFF %d" % number, said={}))
        text = _text_at(served, page := _page_of(served, token))
        assert text != (changed := re.sub("(?m)^original_filename: .*$", f"original_filename: {name}", text))
        commit(writer, "an editor", page, changed)
    assert judged(audited(served)) == ({}, {"changed_since": 3}, 0)


def test_the_saves_of_a_store_that_took_over_a_vault_are_judged_whole(served, writer, monkeypatch):
    """Catches a rule that leaves a save unsettled because the trail does not say whether its place was free. A store that took
    over a vault says that of no new page, and the core would then get none of these saves (`save_audit.mostly_unjudged`)."""
    assert rows(served, f"SELECT count(*) FROM store_audit WHERE {write.RESETS_EVERY_LIFE}") != [(0,)]
    with_known_words(served, writer)
    for number in range(3):
        horn = HORN._replace(name=f"horn {number}.wav", data=b"RIFF %d" % number,
                             said={"file_name": f"horn {number}.wav", "mime_type": "audio/wav"})
        kept(served, writer, "save_source", {**FULL, "title": "The round", "content": f"Round {number}."})
        kept(served, writer, "save_source", {**BUOY, "title": "The round"}, horn)
        kept(served, writer, "save_evidence", {**QUAY, "name": f"round {number}.log", "text": f"Round {number}.\n"})
        kept(served, writer, "save_evidence", {**QUAY, "title": "The round"}, horn)
    made = audited(served)
    assert judged(made) == ({}, {}, 12)
    assert {each: checks["asked"]["unjudged"] for each, checks in made["commands"].items()} == {"save_evidence": {}, "save_source": {}}
    assert made["judged_by_request"] == dict.fromkeys(
        ("save_evidence files", "save_evidence text", "save_source files", "save_source text"),
        {"saves": 3, "judged": 3, "partly": 0, "different": 0})
    monkeypatch.setattr(save_audit, "TELLING_SAVES", 3)
    assert save_audit._mostly_unjudged([{**made, "release": save_audit.__version__}]) == []


def _written_over(root: Path, writer, command: str, args: Mapping[str, Any], earlier: str, says: Mapping[str, str], page: str, data: bytes | None) -> str:
    """Leave what a wrong core leaves that writes over ``page`` and over the file beside it, which then has ``data``. It writes
    what the save ``earlier`` wrote, with other words in the places that ``says`` names, and with an identity of its own."""
    mark, identity, path = marked(root), str(uuid.uuid4()), page if data is None else page.removesuffix(".md")
    text = re.sub(r"(?m)^(\w+_id): .*$", rf"\1: {identity}", _text_at(root, _page_of(root, earlier)), count=1)
    for old, new in says.items():
        text = text.replace(old, new)
    ref, placed, leaf = memory_refs.memory_ref(identity), {}, {"path": page}
    if data is None:
        leaf["source"] = {"path": page, "ref": ref}
    else:
        placed = {path: hashlib.sha256(data).hexdigest()}
        leaf = {"files": [{"stored_path": path, "file_id": args["files"][0]["file_id"], "outcome": "stored", "size": len(data),
                           "hash": placed[path], "content_type": None, "ref": ref}]}
        (root / path).write_bytes(data)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, command, puts=(write.PagePut(page, text.encode()),),
        binaries=tuple(write.BinaryRecord(each, sha256, len(data)) for each, sha256 in placed.items())))
    (revision,), = rows(root, "SELECT max(revision) FROM store_audit WHERE path = ?", page)
    return left_behind(root, writer, command, args, path, leaf, revision, [page], placed, mark)


def test_a_save_over_a_page_that_came_with_the_vault_is_found(vault, request):
    """Catches a rule that takes the silence of the trail for a free name. A store that took over a vault has no row for the
    page that gave way, and the journal of the save has its last copy."""
    pages = [f"Knowledge Base/Sources/App notes/{dt.date.today().isoformat()}-the-bell.md", "Knowledge Base/Evidence/Harbour/surveys/pier.dat.md"]
    for page in pages:
        (vault / page).parent.mkdir(parents=True, exist_ok=True)
        (vault / page).write_text("---\ntitle: The old one\ntype: source\n---\n# The old one\n\nThis is the only copy.\n")
    (vault / pages[1]).with_suffix("").write_bytes(b"old")
    root, writer = request.getfixturevalue("served"), request.getfixturevalue("writer")
    bell, quay = {**BUOY, "title": "The bell", "content": "It rings."}, Upload("quay.dat", b"\x01\x02", None, {"file_name": "quay.dat"})
    right = [kept(root, writer, "save_source", bell), kept(root, writer, "save_evidence", QUAY, quay)]
    pier = quay._replace(name="pier.dat", data=b"\x03\x04", said={"file_name": "pier.dat"})
    says = {"quay.dat": "pier.dat", hashlib.sha256(quay.data).hexdigest(): hashlib.sha256(pier.data).hexdigest()}
    wrong = [
        _written_over(root, writer, "save_source", {**bell, "content": "It sounds."}, right[0], {"It rings.": "It sounds."}, pages[0], None),
        _written_over(root, writer, "save_evidence", asked_of(root, "save_evidence", QUAY, pier), right[1], says, pages[1], pier.data)]
    assert judged(audited(root)) == ({token: [TAKEN_NAME] for token in wrong}, {}, 4)


def test_a_save_beside_pages_and_files_that_came_with_the_vault_is_right(vault, monkeypatch, request):
    """Catches a rule that knows only the pages of the store's trail: a store that took over a vault has no row for its pages."""
    folder, day = vault / "Knowledge Base/Sources/App notes", dt.date.today().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}-the-old-bell.md").write_text("---\ntitle: The old bell\ntype: source\n---\n# The old bell\n\nIt rang.\n")
    (folder / f"{day}-the-old-horn.wav").write_bytes(b"RIFF an old horn")
    (vault / "Knowledge Base/Evidence/harbour/Surveys").mkdir(parents=True)
    (vault / "Knowledge Base/Evidence/harbour/Surveys/pier.dat").write_bytes(b"\x01")
    root, writer = request.getfixturevalue("served"), request.getfixturevalue("writer")
    kept(root, writer, "save_source", {**BUOY, "title": "The old bell", "content": "It rings."})
    kept(root, writer, "save_source", {**BUOY, "title": "The old horn"}, HORN)
    kept(root, writer, "save_evidence", QUAY, HORN)
    assert judged(audited(root)) == ({}, {}, 3)


def test_a_file_that_a_save_left_without_landing_blames_no_other_save(served, writer):
    """Catches a rule that takes a file for one of the core's: `save_settle.Settled.left` is a file whose save was cancelled,
    and the sweep gives it a row and a page later."""
    day, title = dt.date.today().isoformat(), {**BUOY, "title": "The bell"}
    lefts = {"save_source": f"Knowledge Base/Sources/App notes/{day}-the-bell.wav", "save_evidence": "Knowledge Base/Evidence/Harbour/surveys/bell.wav"}
    tokens = []
    for number, (command, wire, name) in enumerate((("save_source", title, "x.wav"), ("save_evidence", QUAY, "horn.wav"))):
        file, data = served / lefts[command], b"RIFF the left bell %d" % number
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        token, sha256 = save_protocol.new_token(), hashlib.sha256(data).hexdigest()
        with writer.handle.transaction() as tx:
            tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (save_settle.OUTCOME + token, save_settle.CANCELLED))
        journals = connection.store_path(served).with_name(save_audit.JOURNAL_DIRNAME)
        journals.mkdir(mode=0o700, exist_ok=True)
        (journals / f"{token}.jsonl").write_text("".join(f"{json.dumps(line)}\n" for line in (
            {"token": token, "command": command, "args": wire}, {"original": lefts[command], "sha256": sha256, "inode": 1})))
        bell = Upload("bell.wav", data, None, {"file_name": name})
        # The same bytes and title once more, while no row of the store knows of the file.
        tokens.append(kept(served, writer, command, wire, bell))
        write.commit(writer, write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "an outside change", binaries=(write.BinaryRecord(lefts[command], sha256, len(data)),)))
        tokens.append(kept(served, writer, command, wire, bell._replace(data=b"RIFF bell %d" % number, said={"file_name": f"2{name}"})))
        page = _text_at(served, _page_of(served, tokens[-2]))
        commit(writer, "media", f"{lefts[command]}.md", re.sub(r"(?m)^(\w+_id): .*$", rf"\1: {uuid.uuid4()}", page))
        tokens.append(kept(served, writer, command, wire, bell._replace(data=b"RIFF bells %d" % number, said={"file_name": f"3{name}"})))
    assert [_page_of(served, token).rpartition("/")[2] for token in tokens] == [
        *(f"{day}-the-bell-{number}.wav.md" for number in (2, 3, 4)), "horn.wav.md", "2horn.wav.md", "3horn.wav.md"]
    assert judged(audited(served)) == ({}, {}, 6)


def test_a_store_that_was_put_back_blames_no_save_made_since(stored, tmp_path):
    """Catches a rule that finds a number wrong because the page that had the name went with the newer store."""
    wire = {**BUOY, "title": "The bell"}
    with serving(stored) as writer:
        kept(stored, writer, "save_source", wire, HORN)
        copied(stored, tmp_path / "older.sqlite")
        kept(stored, writer, "save_source", wire, HORN._replace(data=b"RIFF two horns"))
    replaced(stored, tmp_path / "older.sqlite")
    with serving(stored) as writer:
        kept(stored, writer, "save_source", wire, HORN._replace(data=b"RIFF three horns"))
        kept(stored, writer, "save_evidence", QUAY, HORN)
        assert judged(audited(stored)) == ({}, {}, 3)


@contextmanager
def serving(root: Path) -> Iterator[CollectionWriter]:
    """The store of ``root`` with its writer bound to this thread, as the fixture `served` has it."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        writer = CollectionWriter(root, handle)
        token = preview._BOUND.set((root.resolve(), writer, False))
        try:
            yield writer
        finally:
            preview._BOUND.reset(token)


@pytest.mark.parametrize(("style", "names"), [
    (None, ["-the-bell.md", "-the-bell-2.md", "-the-bell-3.md"]), ("slug", ["-the-bell.md", "-the-bell-2.md", "-the-bell-3.md"]),
    ("title", ["-The bell.md", "-The bell (2).md", "-The bell (3).md"])])
def test_the_number_of_a_source_is_right_in_a_vault_without_a_knowledge_folder(vault_root, monkeypatch, style, names):  # noqa: F811
    """Catches a rule that numbers a source as a note of such a vault. A source has a name of the title's own style, and the
    number that goes with it, only where somebody chose that style."""
    init_vault(vault_root, vault_layout=Layout.ROOT)
    if style is not None:
        with (vault_root / "_Schema/project-keys.yaml").open("a", encoding="utf-8") as keys:
            keys.write(f"\nfilename_style: {style}\n")
    _recording_backup(monkeypatch, [])
    default_migration.migrate_by_default(vault_root, why="drill")
    with serving(vault_root) as handle:
        tokens = [kept(vault_root, handle, "save_source", {**BUOY, "title": "The bell", "content": f"Bell {number}."}) for number in range(3)]
        assert [_page_of(vault_root, token).rpartition("/")[2][10:] for token in tokens] == names
        assert judged(audited(vault_root)) == ({}, {}, 3)


@pytest.mark.parametrize(("then", "now"), [("slug", "title"), ("title", "slug")])
def test_a_service_that_starts_with_another_style_blames_no_number(vault_root, monkeypatch, then, now):  # noqa: F811
    """Catches a rule that tries the words of each style with the number of today's. The setting can be a variable of the
    service, and no file says that it changed."""
    init_vault(vault_root, vault_layout=Layout.ROOT)
    _recording_backup(monkeypatch, [])
    default_migration.migrate_by_default(vault_root, why="drill")
    monkeypatch.setenv("EVERMATTER_FILENAME_STYLE", then)
    with serving(vault_root) as handle:
        for number in range(3):
            kept(vault_root, handle, "save_source", {**BUOY, "title": "The bell", "content": f"Bell {number}."})
        monkeypatch.setenv("EVERMATTER_FILENAME_STYLE", now)
        made = audited(vault_root)
    assert (judged(made), made["commands"]["save_source"]["asked"]["unjudged"]) == (({}, {}, 3), {PLACE: 3})


def test_a_save_of_another_release_is_not_judged(served, writer, monkeypatch):
    """Catches an audit that blames the right saves of yesterday because an upgrade changed what Python writes."""
    kept(served, writer, "save_source", FULL, HORN)
    kept(served, writer, "save_evidence", QUAY, HORN)
    time.sleep(0.01)
    monkeypatch.setattr(save_audit, "__version__", "0.0.2")
    save_audit.note_release(served)
    assert judged(audited(served)) == ({}, {save_audit.ANOTHER_RELEASE: 2}, 0)


@pytest.mark.parametrize("is_asked", [True, False])
def test_a_preview_is_asked_for_by_a_setting_and_not_by_the_request(served, writer, monkeypatch, is_asked):
    """Catches an audit that blames each photo of the day on which the owner switched previews on or off, and one that calls a
    photo right whose page lost the line."""
    monkeypatch.setattr(media_previews.media_engines, "preview_generation_enabled", lambda: is_asked)
    photo = Upload("pier.png", PNG, None, {"file_name": "pier.png"})
    tokens = [kept(served, writer, "save_source", BUOY, photo), kept(served, writer, "save_evidence", QUAY, photo)]
    assert all((media_previews._INTENT_DIGEST in _text_at(served, _page_of(served, token))) == is_asked for token in tokens)
    made = audited(served)
    assert judged(made) == ({}, {}, 2)
    # No record says what the setting was at the save.
    assert {command: checks["asked"]["unjudged"].get(files.PREVIEW, 0) for command, checks in made["commands"].items()} == {
        "save_source": 1, "save_evidence": 1}


def test_a_file_that_the_vault_had_already_is_kept_twice(served, writer):
    """Catches a retry that stores a file again: Python answers with the page that the first one has."""
    bell, horn = HORN._replace(name="bell.wav", data=b"RIFF my bell", said={"file_name": "bell.wav"}), HORN
    twins = [(command, *(kept(served, writer, command, wire, each) for each in (bell, horn)))
             for command, wire in (("save_source", BUOY), ("save_evidence", QUAY))]
    for _command, earlier, _later in twins:
        # The bytes that the later save kept, where the file of the earlier one stands.
        spoil(writer, ("UPDATE store_binaries SET sha256 = (SELECT sha256 FROM store_binaries WHERE path LIKE '%horn.wav') "
                       "WHERE path = ?", (_page_of(served, earlier).removesuffix(".md"),)))
    found, unchecked, _ = judged(audited(served))
    assert ({later: found.get(later) for *_, later in twins}, unchecked) == ({later: [files.FILE_TWICE] for *_, later in twins}, {})


def test_a_file_that_came_with_the_vault_is_kept_twice_or_named(vault, request):
    """Catches a rule that is silent where a store that took over a vault does not know since when the page beside a file
    stands: a person changed it since the save."""
    names = ("winch", "anchor")
    olds = {name: f"Knowledge Base/Sources/App notes/old {name}.wav" for name in names}
    for name, old in olds.items():
        (vault / old).parent.mkdir(parents=True, exist_ok=True)
        (vault / old).write_bytes(f"RIFF {name.upper()}".encode())  # files with one hash have one length
        (vault / f"{old}.md").write_text(f"---\ntitle: The old {name}\ntype: source\n---\n# The old {name}\n\nIt turned.\n")
    root, writer = request.getfixturevalue("served"), request.getfixturevalue("writer")
    tokens = [kept(root, writer, "save_source", {**BUOY, "title": f"The {name}"}, Upload(
        f"{name}.wav", f"RIFF {name}".encode(), None, {"file_name": f"{name}.wav"})) for name in names]
    for name, old in olds.items():  # Python answers such a call with the old page, so the old file gets the bytes only now
        assert rows(root, "SELECT count(*) FROM store_binaries WHERE path = ?", old) == [(1,)]
        spoil(writer, ("UPDATE store_binaries SET sha256 = ? WHERE path = ?", (hashlib.sha256(f"RIFF {name}".encode()).hexdigest(), old)))
    commit(writer, "an editor", f"{olds['anchor']}.md", _text_at(root, f"{olds['anchor']}.md") + "\nIt is spare.\n")
    made = audited(root)
    assert judged(made) == ({tokens[0]: [files.FILE_TWICE]}, {}, 2)
    assert made["commands"]["save_source"]["asked"]["unjudged"] == {files.KEPT_BEFORE: 1}


def test_a_text_that_the_vault_had_already_is_kept_twice(served, writer, monkeypatch):
    """Catches a retry that stores a text again: Python answers with the page that the first one has. And a rule that takes a
    later page for an earlier one, one that a person changed since for a proof, or the same words with other line ends, which
    are another text to both writers, for the same."""
    monkeypatch.setattr(duplicates, "find_duplicate", lambda *_arguments, **_options: duplicates.DuplicateLookup())
    tokens = [kept(served, writer, "save_source", {**BUOY, "title": title, "content": content}) for title, content in (
        ("The bell", "It rings."), ("The bell once more", "It rings."), ("The horn", "It sounds."), ("The horn once more", "It sounds."),
        ("The gong", "It is struck.\nTwice."), ("The gong by mail", "It is struck.\r\nTwice."))]
    _tagged(served, writer, _page_of(served, tokens[2]))
    derivation.drain(served, writer)
    made = audited(served)
    assert judged(made) == ({tokens[1]: [files.TEXT_TWICE]}, {}, 6)
    assert made["commands"]["save_source"]["asked"]["unjudged"] == {files.KEPT_BEFORE: 1, "line_ends": 1}


def test_a_second_file_that_nobody_asked_for_is_found(served, writer):
    """Catches a core that places a file which no page and no reply names. Only the journal has it."""
    tokens = [kept(served, writer, "save_source", {**BUOY, "content": "Two calls."}), kept(served, writer, "save_source", BUOY, HORN),
              kept(served, writer, "save_evidence", QUAY, HORN)]
    folder = connection.store_path(served).with_name(save_audit.JOURNAL_DIRNAME)
    for token in tokens:
        with (folder / f"{token}.jsonl").open("a", encoding="utf-8") as journal:
            journal.write(json.dumps({"original": f"{_page_of(served, token)[:-3]} copy", "sha256": "0" * 64, "inode": 2}) + "\n")
    assert judged(audited(served)) == (dict.fromkeys(tokens, [files.FILE_UNASKED]), {}, 3)


def test_the_file_of_a_save_is_found_without_a_scan_of_the_trail(served, writer):
    """Catches a lookup whose cost grows with the whole history of the store, once for each save."""
    token, asked = kept(served, writer, "save_source", BUOY, HORN), []
    ((raw,),) = rows(served, "SELECT value FROM store_meta WHERE key = ?", save_settle.RESULT + token)
    save = save_audit_saves._read_result(token, raw.encode())
    with closing(sqlite3.connect(f"{connection.store_path(served).as_uri()}?mode=ro", uri=True)) as conn:
        conn.set_trace_callback(asked.append)
        assert files.KeptFiles.file_of(SimpleNamespace(_conn=conn), save, save.revision).path == save.path
        conn.set_trace_callback(None)
        plans = [step for statement in asked for *_, step in conn.execute(f"EXPLAIN QUERY PLAN {statement}")]
    assert plans and not [step for step in plans if step.startswith("SCAN store_audit")], plans


def test_a_file_whose_row_in_the_store_has_another_hash_is_found(served, writer):
    """Catches a store that answers for other bytes than the save placed."""
    tokens = [kept(served, writer, "save_source", BUOY, HORN), kept(served, writer, "save_evidence", QUAY, HORN)]
    spoil(writer, ("UPDATE store_binaries SET sha256 = ?", ("0" * 64,)))
    made = audited(served)
    assert made["stopped"] is None, f"the audit ended early: {made['stopped']}"
    assert {each["token"]: each["check"] for each in made["examples"]} == dict.fromkeys(tokens, "pages"), made


@pytest.mark.parametrize("at", [None, dt.datetime(2026, 12, 29, 15, tzinfo=dt.UTC).timestamp()], ids=["no moment", "the 29th"])
def test_a_name_with_no_day_in_it_has_no_right_day(at):
    """Catches a rule that compares days as texts: this one stands between the 29th and the 30th."""
    days = {day: Clock(at, []).right_day(day) == day for day in ("2026-12-2x", "2026-W53-2", "", "2026-12-29", "2026-12-30")}
    assert days == {"2026-12-2x": False, "2026-W53-2": False, "": False, "2026-12-29": True, "2026-12-30": True}


@pytest.mark.timeout(900)  # some thousand judgements, which outlast a minute on a busy machine
def test_each_fault_planted_in_a_right_save_is_found_or_named(served, writer, tmp_path, monkeypatch):
    """Catches a part of a page, of its file or of the place of both that the rules neither compare nor say that they leave."""
    # The pages are as the saves left them: the media worker did not take up the files yet.
    monkeypatch.setattr(client_artifacts, "_schedule_media", lambda *_arguments, **_options: None)
    with_known_words(served, writer)
    for command, wire, upload, _left in RIGHT.values():
        kept(served, writer, command, wire, upload)
    window, stop = save_audit.Report(0, 1 << 47), threading.Event()
    store = save_audit._copy(served, tmp_path, stop)
    found, without = planted.planted(served, save_audit.Order(
        vault=str(served), store=str(store), journals=str(connection.store_path(served).with_name(save_audit.JOURNAL_DIRNAME)),
        since_ms=window.since_ms, until_ms=window.until_ms, base_seq=0, base_head=None, pages=save_audit.PAGES,
        own_pages=save_audit.OWN_PAGES, seconds=600))
    print(json.dumps([found, without], indent=1))
    assert without == {}
    assert {(command, fault): count["missed"] for command, faults in found.items() for fault, count in faults.items()
            if count["missed"]} == {}
    assert {command: {"file with other bytes", "file under another name", "header entry lost", "line lost"} - {
        fault for fault, count in faults.items() if count["found"]} for command, faults in found.items()} == {
            "save_source": set(), "save_evidence": set()}

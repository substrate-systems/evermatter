"""The engine checks a classification of a page, answers one that saves nothing, and gives every other one back.

Three comparisons with Python. The pointer write: the page with another value of one field, and the spans that prove it,
over headers in many forms. The answer to a call that changes nothing, and to a preview, from the engine's own process
beside a vault in both layouts. And the calls that go back, each by the name of its reason, with no row and no file changed.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_note_classify.py``. The first one
needs the engine's test binary, and the others the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import difflib
import functools
import hashlib
import itertools
import json
import os
import sqlite3
import subprocess
import time
import unicodedata
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import time_machine
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_read_page_parity import call, save, store_vault
from write_conformance import planned, served

from evermatter import (
    classify_page,
    init,
    kbdir,
    pointer_write,
    read_engine_client,
    record_formats,
    save_protocol,
    save_route,
    save_state,
    sensitivity_classes,
)
from evermatter import server as server_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance import principal
from evermatter.vault_store import read

COMMAND, FIELD = "manage_memory_file", sensitivity_classes.FIELD
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
pytestmark = pytest.mark.timeout(400)

# ---------------------------------------------------------------- the pointer write

#: What stands above the field and below it.
ABOVE = ("", "type: source\n", "type: source\ntitle: Größe der Möwe 🛶 # so\n\n", "# first\nlist:\n  - a\n  - b # so\n")
BELOW = ("", "last: 1\n", "\n# last\n", "tags: [a, b]\nmore: |\n  one\n\n  two\n\n", "'quoted key': \"a: b\"\n")
#: The field's own lines. None is a page that has no such field.
FORMS = (
    None, "@:\n", "@: \n", "@:   # so\n", "@: []\n", "@: [ ]  \n", "@: [tide]\n", "@: [tide, 'deck-log']   # so\n",
    '@:  ["a, ]", \'it\'\'s\', it\'s, a#b]\n', "@:\n- tide\n", "@:\n  - tide\n  - \"deck-log\"\n", "@:\n- tide\n\n- deck-log  \n",
    "@:\n    - tide\n    - deck-log # so\n", "@: \n- 'it''s' # so\n", "@:\n- a#b\n- c - d\n",
)
#: The forms that Python can change and the engine gives back. Python refuses the others that go back.
LEFT = {
    "@: tide\n", "@: null\n", "@: ~\n", "@: {a: b}\n", "@: [tide,\n  deck-log]\n", "@: [[tide]]\n", "'@': [tide]\n", "@: |\n  tide\n",
    "@: [1, tide]\n", "@: [2026-03-06]\n", "@:\n- tide\n  and more\n", "@:\n- [tide]\n", "@:\n- a: b\n", "@: !!seq [tide]\n",
    "@:\n- 1\n", "@:\n  # so\n  - tide\n", "@:\n- tide # so\n- deck-log\n", "@: &a [tide]\n", "@: [tide]\n@: [tide]\n",
}
VALUES: tuple[list[str], ...] = ([], ["deck-log"], ["yes", "a: b", "2026-03-06", "größe"])


def _pages() -> Iterator[dict[str, Any]]:
    for above, form, below in itertools.product(ABOVE, (*FORMS, *sorted(LEFT)), BELOW):
        lines = above + (form or "").replace("@", FIELD) + below
        # The value and the ends of the page go in turn, so that each stands beside each of the others.
        for turn, (start, end) in enumerate((("", "\n\n# Kai\n\nWords.  \n"), ("\ufeff", ""), ("", "\n# Kai — no end"))):
            text = f"{start}---\n{lines}---{end}"
            for each in (text, text.replace("\n", "\r\n")):
                yield {"text": each, "field": FIELD, "items": VALUES[(len(lines) + turn) % len(VALUES)], "form": form}


def _by_python(root: Path, page: dict[str, Any]) -> dict[str, Any] | str:
    try:
        after = record_formats.splice_markdown_frontmatter(page["text"], {FIELD: page["items"]})
        write = pointer_write.plan(root, "Quay.md", page["text"], after, pointer_write.Declared(fields={FIELD}), reason="So.")
    except (record_formats.FrontmatterSpliceError, pointer_write.PointerWriteError) as error:
        return error.code
    return {"after": after, "spans": [span.as_dict() for span in write.spans]}


def test_the_field_of_a_page_is_written_and_proven_as_python_does_it(binary: str, tmp_path: Path) -> None:  # noqa: F811
    """Catches a changed byte, and a record by which nobody can take the change back."""
    pages = list(_pages())
    (tmp_path / "pages.json").write_text(json.dumps(pages), encoding="utf-8")
    subprocess.run(  # noqa: S603
        [binary, "--ignored", "--exact", "pointer::proof::change_the_pages"], check=True, timeout=120, capture_output=True,
        env={**os.environ, "EVERMATTER_POINTER_PAGES": str(tmp_path)})
    made = json.loads((tmp_path / "made.json").read_text(encoding="utf-8"))
    wrong, equal, left = [], 0, set()
    for page, ours in zip(pages, made, strict=True):
        theirs = _by_python(tmp_path, page)
        if "refused" in ours:
            left.add(page["form"])
            # A header without a line has no line end that a new field could take.
            is_empty = page["text"].lstrip("\ufeff").splitlines()[:2] == ["---", "---"]
            if page["form"] not in LEFT and not isinstance(theirs, str) and not is_empty:
                wrong.append((page["text"], "the engine gives it back"))
        elif ours == theirs:
            equal += 1
        else:
            wrong.append((page["text"], page["items"], theirs, ours))
    assert not wrong, f"{len(wrong)} of {len(pages)}: {wrong[:4]}"
    assert equal > len(pages) // 3, equal
    assert left >= LEFT, LEFT - left


# ---------------------------------------------------------------- the calls


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


#: Pages with a header of their own, which no writer of notes makes.
_LINES = "type: insight\ntitle: {}\nstatus: active\ncreated: 2026-03-06\nupdated: 2026-03-06\n"
_BODY = "\n# {0}\n\nIt is wet, says [[Quay]].\n\n## Observations\n\n- [finding] {0} is wet #harbor\n"


def _written(title: str, field: str) -> str:
    lines = f"evermatter_id: {uuid.uuid5(uuid.NAMESPACE_URL, title)}\n{_LINES.format(title)}"
    return f"---\n{lines}{field}---\n{_BODY.format(title)}"


WRITTEN = {
    "windows": _written("Windows", "sensitivity:\n- health\n- financial\n").replace("\n", "\r\n"),
    "block": _written("Block", "# größe\nsensitivity:\n    - 'health' # so\ntags: [harbor]\n"),
    "retired": _written("Retired", "sensitivity: [legal-hold]\n"),
    "unended": _written("Unended", "sensitivity: []\n").rstrip("\n"),
    "bare": "# Bare\n\nIt is wet.\n", "scalar": _written("Scalar", "sensitivity: health\n"),
    "mixed": _written("Mixed", "sensitivity: [health, 1]\n"), "broken": _written("Broken", "sensitivity: [health\n"),
    "folded": _written("Folded", "sensitivity: [health,\n  financial]\n"),
}


async def _save(client: Client, tool: str, arguments: dict[str, Any]) -> str:
    reply = await call(client, tool, arguments)
    return reply.get("path") or reply["result"]["path"]


async def _fill(root: Path) -> dict[str, str]:
    """The pages of the comparison, by a short name."""
    async def note(title: str, content: str, **options: Any) -> str:
        return await _save(client, "create_note", {
            "title": title, "type": "insight", "content": content, "tags": ["harbor"], "unlinked_reason": "standalone", **options})

    async def source(title: str, words: str) -> str:
        return await _save(client, "save_source", {"title": title, "source_kind": "letter", "content": words})

    async def classified(path: str, classes: list[str]) -> None:
        await call(client, COMMAND, {"operation": "classify", "path": path, "sensitivity": classes, "reason": "An invented reason"})

    body = "The quay is long.\n\n## Observations\n\n- [finding] {} #harbor\n"
    async with Client(server_module.build_server(require_auth=False)) as client:
        paths = {
            "letter": await source("Letter from the keeper", "The bell rang.\n"),
            "other_letter": await source("Letter from the pilot", "The lamp is lit.\n"),
            "plain": await note("Größe of the quay", body.format("The quay takes six boats")),
            "apart": await note("Tide table", body.format("The tide table hangs inside")),
            "cited": await note("Quay", body.format("Six boats lie at the quay")),
        }
        paths["derived"] = await note(
            "Lamp and bell", body.format("Both work at night"), sources=[f"[[{paths['letter']}]]", f"[[{paths['other_letter']}]]"])
        for number in range(3):
            paths[f"cites_{number}"] = await note(
                f"Berth {number}", body.format(f"Berth {number} lies beside [[Quay]]"))
        for name, all_classes in (("one", [["health"]]), ("two", [["health"], ["financial", "identity"]]), ("cleared", [["health"], []])):
            paths[name] = await note(f"Rope {name}", body.format(f"The {name} rope holds"))
            for classes in all_classes:
                await classified(paths[name], classes)
        await classified(paths["other_letter"], ["identity"])
        # A class out of force stays on the page that has it.
        overlay = "schema_version: 1\nentries:\n  legal-hold:\n    label: Legal hold\n    status: deprecated\n"
        await asyncio.to_thread(save, root, sensitivity_classes.registry_path(root).relative_to(root).as_posix(), overlay)
        folder = paths["plain"].rpartition("/")[0]
        for name, text in WRITTEN.items():
            paths[name] = f"{folder}/{name.title()}.md"
            await asyncio.to_thread(save, root, paths[name], text)
    return paths


@pytest.fixture(params=[kbdir.Layout.ROOT, kbdir.Layout.NESTED], ids=["root", "nested"])
def harbor(request, tmp_path, monkeypatch, coordinator_url) -> Iterator[SimpleNamespace]:  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", request.param)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        paths = asyncio.run(_fill(root))
        yield SimpleNamespace(root=root, store=connection.store_path(root), paths=paths)


class _Asked:
    """The engine beside one vault, asked without the door."""

    def __init__(self, at: SimpleNamespace):
        self.at = at
        self.core = served.Core(at.store)
        self._kept = save_state.Kept(at.root)
        with closing(sqlite3.connect(f"{at.store.as_uri()}?mode=ro", uri=True)) as store:
            made = planned.frame(at.store, store, {}, {}, self.core.private, save={})
        grant = {**made["grant"], "boundary": self.core._boundary, "journal": Path(made["grant"]["journal"])}  # noqa: SLF001
        # A busy machine can make the first call to a new process wait too long.
        assert any(not self.core.client.grant(**grant) for _attempt in range(10))
        self.store = made["store"]

    def state(self, places: list[str] | None = None) -> dict[str, Any]:
        def ask() -> dict[str, Any]:
            with principal.request_scope(principal.owner_principal(surface="library")), \
                    read.snapshot(self.at.root, join_request=False) as view:
                return self._kept.at(view, save_route._PORTED[COMMAND], places or ())  # noqa: SLF001

        return _patiently(ask)

    def __call__(self, arguments: dict[str, Any], operation: str = "files.classify", state: Any = None) -> save_protocol.SaveReply:
        root, wire = self.at.root, {"operation": operation, "arguments": arguments}
        # Half a second is a clock that a float holds as it is, so that Python can be given the same one.
        given = save_protocol.Given.here(request_id=str(uuid.uuid4()), receipt_id=None)
        given = dataclasses.replace(given, at_ns=given.at_ns // 10**9 * 10**9 + 5 * 10**8)
        self.at_ns = given.at_ns
        frame = {
            "principal": read_engine_client.principal_frame(root, principal.owner_principal(surface="mcp")),
            "given": given, "store": self.store,
            "digests": {"governance": "g"}, "budget_ms": 20_000, "confirm": lambda _fencing_token: "g",
        }
        ask = functools.partial(self.core.client.save, COMMAND, wire, **frame)
        reply = ask(token=save_protocol.new_token(), state=state or self.state())
        if state is None and reply.reason == save_protocol.UNPLACED:
            reply = ask(token=save_protocol.new_token(), state=self.state(reply.unplaced))
        return reply


@pytest.fixture
def asked(harbor) -> Iterator[_Asked]:
    made = _Asked(harbor)
    yield made
    made.core.close()


def _everything(at: SimpleNamespace) -> tuple[str, dict[str, str]]:
    """Each row of the store, and the bytes of each file of the vault."""
    with closing(sqlite3.connect(f"file:{at.store}?mode=ro", uri=True)) as store:
        rows = _sha("\n".join(store.iterdump()))
    files = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(at.root.rglob("*")) if path.is_file()}
    records = at.store.parent.rglob("pointer-writes/*")
    return rows, {**files, **{str(path): "a record" for path in records}}


def _hash(at: SimpleNamespace, path: str) -> str:
    with closing(sqlite3.connect(f"{at.store.as_uri()}?mode=ro", uri=True)) as store:
        return store.execute("SELECT sha256 FROM store_pages WHERE path = ?", [path]).fetchone()[0]


def _patiently(ask: Callable[[], Any]) -> Any:
    """The server that made the pages gives the store back a moment after its last call."""
    for _attempt in range(100):
        try:
            return ask()
        except OpError as error:
            if error.code != "COLLECTION_STORE_BUSY":
                raise
        time.sleep(0.2)
    raise AssertionError("the store stayed busy")


def _python(at: SimpleNamespace, arguments: dict[str, Any], at_ns: int, reply: Any) -> dict[str, Any]:
    """Python's own answer at the clock that the engine was given, with the id that the engine took of those it got."""
    token = ((reply or {}).get("semantic") or {}).get("transition_token", "")
    named = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))["transition_id"] if token else str(uuid.uuid4())

    def ask() -> dict[str, Any]:
        with time_machine.travel(at_ns / 1e9, tick=False), patch.object(uuid, "uuid4", lambda: uuid.UUID(named)):
            return classify_page.classify(at.root, **arguments)

    return json.loads(json.dumps(_patiently(ask), ensure_ascii=False, default=str))


#: The calls that Python answers without a save, by the page and the arguments. A class that the page has already changes
#: nothing, in any spelling; each other one is a preview.
SAME = {
    "none": ("plain", {"sensitivity": []}), "one": ("one", {"sensitivity": ["Health", "health"]}),
    "two": ("two", {"sensitivity": ["financial", "identity"]}), "emptied": ("cleared", {"sensitivity": []}),
    "source": ("letter", {"sensitivity": []}), "source with one": ("other_letter", {"sensitivity": ["identity"]}),
    # Python looks at the guard only where it writes.
    "an old guard": ("one", {"sensitivity": ["health"], "expected_hash": "0" * 64}),
    "Windows": ("windows", {"sensitivity": ["health", "financial"]}), "block": ("block", {"sensitivity": ["health"]}),
    "retired": ("retired", {"sensitivity": ["legal-hold"]}), "folded": ("folded", {"sensitivity": ["health", "financial"]}),
    "asked first": ("one", {"sensitivity": ["health"], "validate_only": True}),
}
PREVIEWS = {
    "another order": ("two", {"sensitivity": ["identity", "financial"]}),
    "one more": ("one", {"sensitivity": ["health", "financial"]}), "cleared": ("two", {"sensitivity": []}),
    "set where it was cleared": ("cleared", {"sensitivity": ["health"]}), "cited": ("cited", {"sensitivity": ["identity"]}), "alone": ("apart", {"sensitivity": ["identity"]}), "citing": ("cites_0", {"sensitivity": ["health"]}),
    "Windows": ("windows", {"sensitivity": ["identity"]}), "Windows, cleared": ("windows", {"sensitivity": []}),
    "block": ("block", {"sensitivity": ["health", "identity"]}), "retired and more": ("retired", {"sensitivity": ["health", "legal-hold"]}),
    "no last line end": ("unended", {"sensitivity": ["financial"]}),
    "derived": ("derived", {"sensitivity": ["health", "identity"]}),
}


@needs_engine
def test_a_call_that_saves_nothing_gets_the_answer_of_python(harbor, asked: _Asked) -> None:
    """Catches another word, order or hash in an answer, and an answer that writes something."""
    before = _everything(harbor)
    wrong, answered = {}, 0
    calls = [*((name, False, call) for name, call in SAME.items()), *((name, True, call) for name, call in PREVIEWS.items())]
    for name, is_preview, (page, more) in calls:
        path = harbor.paths[page]
        arguments = {"path": path, "reason": "An \"invented\"  reason \\ größe", **more}
        name = f"{name}, asked first" if is_preview else name
        if is_preview:
            arguments["validate_only"] = True
            arguments["expected_hash"] = _hash(harbor, path)
        reply = asked(arguments)
        if reply.status != "answered":
            wrong[name] = (reply.status, reply.reason, reply.skew)
            continue
        answered += 1
        theirs = _python(harbor, arguments, asked.at_ns, reply.reply)
        if json.dumps(reply.reply, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
            ours, his = (json.dumps(made, ensure_ascii=False, indent=1).splitlines() for made in (reply.reply, theirs))
            wrong[name] = list(difflib.unified_diff(ours, his, lineterm="", n=1))
    assert not wrong, json.dumps(wrong, indent=1, ensure_ascii=False)
    assert answered == len(calls)
    assert _everything(harbor) == before


_SET = {"sensitivity": ["identity"]}
_FIRST = {**_SET, "validate_only": True}
#: The calls that go back, by the page, the arguments and the name of the reason.
BACK: dict[str, tuple[str, dict[str, Any], str]] = {
    # The engine can write no record beside the store, so each call that saves is Python's.
    "a save": ("plain", _SET, "args_unported"), "a save that clears": ("two", {"sensitivity": []}, "args_unported"),
    "a save of a source": ("letter", _SET, "args_unported"), "a revert": ("one", {"revert_record": "0" * 32}, "args_unported"),
    "a revert, asked first": ("one", {"revert_record": "0" * 32, "validate_only": True}, "args_unported"),
    # Python words each of these errors.
    "no reason": ("plain", {**_SET, "reason": " \n"}, "args_unported"), "neither": ("plain", {}, "args_unported"),
    "both": ("plain", {**_SET, "revert_record": "0" * 32}, "args_unported"),
    "a class of no registry": ("plain", {"sensitivity": ["low-tide"]}, "args_unported"),
    "a retired class that is new": ("one", {"sensitivity": ["health", "legal-hold"]}, "args_unported"),
    "another argument": ("plain", {**_SET, "content": "Oar"}, "args_unported"),
    "a page that moved on": ("plain", {**_FIRST, "expected_hash": "0" * 64}, "args_unported"),
    "no page": ("Insights/No such quay.md", _SET, "name_unresolved"), "a title": ("Quay", _SET, "name_unresolved"),
    "a step up": ("../Quay.md", _SET, "name_unresolved"),
    # What the engine reads in another way than Python, or not at all.
    "no header": ("bare", _SET, "page_unported"), "a text for a list": ("scalar", _SET, "page_unported"),
    "a number for a class": ("mixed", _SET, "page_unported"), "a broken header": ("broken", _SET, "page_unported"),
    "a list on two lines": ("folded", _FIRST, "page_unported"), "a source, asked first": ("letter", _FIRST, "page_unported"),
    "a review that lapsed": ("plain", _FIRST, "page_unported"),
    "a page beside the store": ("beside", _SET, "name_unresolved"),
}


@needs_engine
def test_each_other_call_goes_back_by_name_and_writes_nothing(harbor, asked: _Asked) -> None:
    """Catches a save without the record that takes it back, and an answer where Python gives an error."""
    harbor.paths["beside"] = harbor.paths["plain"].rpartition("/")[0] + "/Beside.md"
    (harbor.root / harbor.paths["beside"]).write_text(_written("Beside", ""), encoding="utf-8")
    before, wrong = _everything(harbor), {}

    def expect(name: str, reason: str, arguments: dict[str, Any], **more: Any) -> None:
        reply = asked({"reason": "An invented reason", **arguments}, **more)
        if (reply.status, reply.reason) != ("refused", reason):
            wrong[name] = (reply.status, reply.reason, reply.skew)

    for name, (page, more, reason) in BACK.items():
        expect(name, reason, {"path": harbor.paths.get(page, page), **more})
    path = harbor.paths["one"]
    same = {"path": path, "sensitivity": ["health"]}
    expect("another operation", "args_unported", same, operation="files.move")
    expect("another letter case", "name_unresolved", {**same, "path": path.replace("Rope", "ROPE")})
    decomposed = unicodedata.normalize("NFD", harbor.paths["plain"])
    assert decomposed != harbor.paths["plain"]
    expect("another form of the letters", "name_unresolved", {"path": decomposed, "sensitivity": []})

    state = asked.state()
    policy = {**state, "classify": {**state["classify"], "classes": None}}
    expect("a vault with a policy", "governance", same, state=policy)
    curated = {**state, "classify": {**state["classify"], "pointers": []}}
    expect("a curated tree", "page_unported", {**_FIRST, "path": harbor.paths["plain"]}, state=curated)
    read_only = {**state, "classify": {**state["classify"], "tiers": []}}
    expect("a page that nobody writes", "page_unported", same, state=read_only)
    with patch.object(read_engine_client, "principal_frame", lambda root, who, frame=read_engine_client.principal_frame: {
            **frame(root, who), "unrestricted": False}):
        expect("a caller with rules", "connector_boundary", same)
    assert not wrong, wrong
    assert _everything(harbor) == before


@needs_engine
def test_a_page_with_a_change_from_outside_is_given_back(harbor, asked: _Asked) -> None:
    """Catches an answer about bytes that the next save would not find."""
    same = {"path": harbor.paths["one"], "sensitivity": ["health"], "reason": "An invented reason"}
    assert asked(same).status == "answered"
    state = asked.state()
    with closing(sqlite3.connect(harbor.store)) as store, store:
        columns = [(name, kind) for _, name, kind, needed, default, _ in store.execute("PRAGMA table_info(store_held)")
                   if name != "path" and needed and default is None]
        names = ", ".join(["path", *(name for name, _ in columns)])
        values = [same["path"], *({"kind": "edit"}.get(name, 0 if "INT" in kind.upper() else "x") for name, kind in columns)]
        store.execute(f"INSERT INTO store_held ({names}) VALUES ({', '.join('?' * len(values))})", values)  # noqa: S608
    reply = asked(same, state=state)
    assert (reply.status, reply.reason) == ("refused", "path_held")

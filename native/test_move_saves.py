"""A page that moves with everything that links to it, asked of the engine itself: what the cases of the served door cannot
show (`write_conformance/cases_move.py` compares each row, file and reply with Python's).

Each call that goes back does so by the name of its reason, with no row and no file changed. And a process that dies before
the commit, after it, or while the projector writes leaves the page once, with every link on it, and the same call asked
again gets the same reply and saves nothing twice. The files are the projector's alone: the engine writes none.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_move_saves.py`` and the engine that
``EVERMATTER_READ_ENGINE_BINARY`` names.
"""

from __future__ import annotations

import asyncio
import functools
import sqlite3
import unicodedata
import uuid
from collections.abc import Iterator
from contextlib import closing
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_classify import _Asked, _everything, _patiently, _save, needs_engine
from test_read_page_parity import save, store_vault

from evermatter import (
    access,
    init,
    kbdir,
    path_mentions,
    read_engine_client,
    save_protocol,
    save_settle,
    save_state_move,
    semantic_writes,
    vault,
)
from evermatter import server as server_module
from evermatter.collection_store import connection
from evermatter.governance import principal
from evermatter.vault_store import projector

COMMAND = "manage_memory_file"
pytestmark = [pytest.mark.timeout(400), needs_engine]
UNIT = "\n\n## Observations\n\n- [finding] {} #harbor\n"


def _written(title: str, front: str = "", text: str = "It hangs on the wall.") -> str:
    """A page that another writer left."""
    return (f"---\ntype: insight\nevermatter_id: {uuid.uuid5(uuid.NAMESPACE_URL, title)}\ntitle: {title}\nstatus: active\n"
            f"created: 2026-03-06\nupdated: 2026-03-06\n{front}---\n\n# {title}\n\n{text}{UNIT.format(title)}")


async def _fill(root: Any) -> dict[str, str]:
    async with Client(server_module.build_server(require_auth=False)) as client:
        async def note(title: str, text: str) -> str:
            alone = {} if "[[" in text or title == "Bell rope" else {"unlinked_reason": "It stands alone."}
            return await _save(client, "create_note", {
                "title": title, "type": "insight", "content": text + UNIT.format(title), "tags": ["harbor"], **alone})

        # The first note of a store needs no reason. Without one it has no review once there is a second note, and Python
        # moves it.
        first = await note("Bell rope", "It is the first page.")
        paths = {"first": first, "chain": await note("Anchor chain", "It has forty links.")}
        chain, short = paths["chain"], paths["chain"].removesuffix(".md")
        paths |= {
            "path": await note("Chain by path", f"See [[{short}]] and [[{short}#Observations|its units]]."),
            "name": await note("Chain by name", "See [[Anchor chain]]."),
            "prose": await note("Chain in prose", f"It stands in {chain}, not at https://example.org/{chain}."),
            "lamp": await note("Oil lamp", "It burns at night."), "wick": await note("Lamp wick", "It is of cotton."),
            "letter": await _save(client, "save_source", {
                "title": "Letter on the winch", "source_kind": "letter", "content": "The winch is old.\n"}),
        }
        folder = chain.rpartition("/")[0]
        for name, text in {
            "winch": _written("Winch"), "windows": _written("Windows", text=f"See [[{folder}/Winch]].").replace("\n", "\r\n"),
            "marked": "\ufeff" + _written("Marked"), "untitled": "It has neither a header nor a title.\n",
        }.items():
            paths[name] = f"{folder}/{name.title()}.md"
            await asyncio.to_thread(save, root, paths[name], text)
    return {**paths, "folder": folder}


@pytest.fixture(params=[kbdir.Layout.ROOT, kbdir.Layout.NESTED], ids=["root", "nested"])
def harbor(request, tmp_path, monkeypatch, coordinator_url) -> Iterator[SimpleNamespace]:  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", request.param)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        paths = asyncio.run(_fill(root))
        yield SimpleNamespace(root=root, store=connection.store_path(root), paths=paths)


class _Mover(_Asked):
    """The engine beside one vault, asked for moves."""

    #: What the vault's own service says to the engine right before the commit.
    confirm = staticmethod(lambda _fencing_token: "g")

    def state(self, places: list[str] | None = None) -> dict[str, Any]:
        return {**super().state(places), "move": _patiently(lambda: save_state_move.at(self.at.root))}

    def request(self) -> dict[str, Any]:
        """What makes a call the same one when it is asked again."""
        return {"token": save_protocol.new_token(), "given": save_protocol.Given.here(request_id=str(uuid.uuid4()), receipt_id=None)}

    def move(self, old: str, new: str, *, request: Any = None, state: Any = None, operation: str = "files.move", **more: Any):
        frame = {"principal": read_engine_client.principal_frame(self.at.root, principal.owner_principal(surface="mcp")),
                 "store": self.store, "digests": {"governance": "g"}, "budget_ms": 20_000, "confirm": self.confirm,
                 "write_root": self.at.root}
        wire = {"operation": operation, "arguments": {"old_path": old, "new_path": new, **more}}
        ask = functools.partial(self.core.client.save, COMMAND, wire, **frame)
        request, places = request or self.request(), []
        reply = ask(**request, state=state or self.state())
        while state is None and reply.reason == save_protocol.UNPLACED and not set(reply.unplaced) <= set(places):
            places += reply.unplaced
            reply = ask(**request, state=self.state(places))
        return reply


@pytest.fixture
def asked(harbor) -> Iterator[_Mover]:
    made = _Mover(harbor)
    yield made
    made.core.close()


def _rows(at: SimpleNamespace, query: str, *values: Any) -> list[tuple]:
    with closing(sqlite3.connect(f"{at.store.as_uri()}?mode=ro", uri=True)) as store:
        return store.execute(query, values).fetchall()


def _text(at: SimpleNamespace, path: str) -> str:
    [(body,)] = _rows(at, "SELECT body FROM store_pages WHERE path = ?", path)
    return bytes(body).decode()


def _with_store(at: SimpleNamespace, work: Any) -> Any:
    """What ``work`` makes of the store's writer, as a service gives it that holds the store."""
    from evermatter.collection_store import preview
    from evermatter.collection_store.writer import CollectionWriter

    def served() -> Any:
        with connection.open_writer(at.store, lease_check=lambda: True) as handle:
            writer = CollectionWriter(at.root, handle)
            bound = preview._BOUND.set((at.root.resolve(), writer, False))  # noqa: SLF001
            try:
                return work(writer)
            finally:
                preview._BOUND.reset(bound)  # noqa: SLF001

    return _patiently(served)


def _drain(at: SimpleNamespace) -> None:
    assert _with_store(at, lambda writer: projector.drain(at.root, writer)) == {}


def _linking(at: SimpleNamespace) -> dict[str, str]:
    return {name: _text(at, at.paths[name]) for name in ("path", "name", "prose")}


def _stands_once(at: SimpleNamespace, new: str, before: dict[str, str]) -> None:
    """The page is at its new path alone, every link that led to it leads there, and nothing else in those pages changed."""
    old = at.paths["chain"]
    assert _rows(at, "SELECT path FROM store_pages WHERE path IN (?, ?)", old, new) == [(new,)]
    now = _linking(at)
    for name in ("path", "name"):
        made, count = semantic_writes.rewrite_wikilinks_for_move(before[name], old, new)
        assert (now[name], count > 0) == (made, True)
    # An address on the web keeps its path.
    assert (now["prose"], 1) == path_mentions.rewrite(before["prose"], [path_mentions.Rename(old, new, ())])
    assert f"https://example.org/{old}" in now["prose"]
    assert old in _text(at, new)  # its list of earlier places
    with closing(sqlite3.connect(f"{at.store.as_uri()}?mode=ro", uri=True)) as store:
        links = vault.store_inbound_wikilinks(store, [new, old])
    assert ({link.path for link in links[new]}, links[old]) == ({at.paths["path"], at.paths["name"]}, [])


def _asked_again(at: SimpleNamespace, mover: _Mover, new: str, request: dict[str, Any], first: save_protocol.SaveReply) -> None:
    """The same call: the engine saves nothing more, and the door finds the first reply under the call's token."""
    assert mover.move(at.paths["chain"], new, request=request).status != "saved"
    settled = _with_store(at, lambda _writer: save_settle.settle(at.root, request["token"]))
    assert (settled.saved, settled.result) == (True, first.terminal)


def _files_follow(at: SimpleNamespace, new: str) -> None:
    assert not (at.root / at.paths["chain"]).exists()
    for path in (new, *(at.paths[name] for name in ("path", "name", "prose"))):
        assert (at.root / path).read_text(encoding="utf-8") == _text(at, path), path


def test_a_page_moves_with_its_links_and_the_engine_writes_no_file(harbor, asked: _Mover) -> None:
    """Catches a link that lands nowhere, a file that the engine wrote, and a second save of one call."""
    new, request = f"{harbor.paths['folder']}/Iron/Iron chain.md", asked.request()
    files = _everything(harbor)[1]
    was = _linking(harbor)
    first = asked.move(harbor.paths["chain"], new, request=request)
    assert (first.status, first.reason) == ("saved", None), first
    _stands_once(harbor, new, was)
    leaf = first.terminal["leaf_result"]
    assert (leaf["wikilinks_updated"], leaf["path_mentions_updated"], len(leaf["files_touched"])) == (3, 1, 3)
    now, saved = _everything(harbor)[1], "SELECT path, sha256, (SELECT count(*) FROM store_audit) FROM store_pages ORDER BY path"
    rows = _rows(harbor, saved)
    assert {path: now.get(path) for path in files if not path.endswith(".json")} == {
        path: data for path, data in files.items() if not path.endswith(".json")}
    _asked_again(harbor, asked, new, request, first)
    assert _rows(harbor, saved) == rows
    _drain(harbor)
    _files_follow(harbor, new)


def test_a_process_that_dies_before_the_commit_leaves_nothing(harbor, asked: _Mover) -> None:
    before, new = _everything(harbor), f"{harbor.paths['folder']}/Iron/Iron chain.md"
    was = _linking(harbor)
    called = []

    def dies(_fencing_token: int) -> str:
        called.append(1)
        asked.core._process.kill()  # noqa: SLF001
        asked.core._process.wait()  # noqa: SLF001
        return "g"

    asked.confirm = dies
    try:
        assert asked.move(harbor.paths["chain"], new).status != "saved"
    except read_engine_client.ReadEngineError:
        pass
    assert called, "the engine never came as far as its commit"
    assert _everything(harbor) == before
    fresh = _Mover(harbor)
    try:
        assert fresh.move(harbor.paths["chain"], new).status == "saved"
    finally:
        fresh.core.close()
    _stands_once(harbor, new, was)


@pytest.mark.parametrize("written", [0, 1, 3])
def test_a_death_after_the_commit_ends_by_itself_and_the_same_call_gets_the_same_reply(
    harbor, asked: _Mover, written: int,
) -> None:
    """The engine dies once it answered, and the projector before it wrote ``written`` + 1 files of the save."""
    new, request = f"{harbor.paths['folder']}/Iron/Iron chain.md", asked.request()
    was = _linking(harbor)
    first = asked.move(harbor.paths["chain"], new, request=request)
    assert first.status == "saved"
    asked.core._process.kill()  # noqa: SLF001
    asked.core._process.wait()  # noqa: SLF001

    class Died(BaseException):
        pass

    whole, seen = projector.Projector._dispatch, []

    def dispatch(self: Any, *arguments: Any, **more: Any) -> Any:
        if len(seen) == written:
            raise Died
        seen.append(1)
        return whole(self, *arguments, **more)

    with patch.object(projector.Projector, "_dispatch", dispatch), pytest.raises(Died):
        _drain(harbor)
    assert len(seen) == written
    _stands_once(harbor, new, was)
    count = "SELECT count(*) FROM store_audit"
    audited = _rows(harbor, count)
    fresh = _Mover(harbor)
    try:
        _asked_again(harbor, fresh, new, request, first)
    finally:
        fresh.core.close()
    assert _rows(harbor, count) == audited
    _drain(harbor)
    _stands_once(harbor, new, was)
    _files_follow(harbor, new)


def test_there_and_back_leaves_each_link_as_it_was(harbor, asked: _Mover) -> None:
    old, new = harbor.paths["chain"], f"{harbor.paths['folder']}/Iron/Iron chain.md"
    linking = _linking(harbor)
    # The author's spelling of a link is Python's to choose: the way back gives what Python's own two rewrites give.
    there = {name: semantic_writes.rewrite_wikilinks_for_move(linking[name], old, new)[0] for name in ("path", "name")}
    back = {name: semantic_writes.rewrite_wikilinks_for_move(text, new, old)[0] for name, text in there.items()}
    assert asked.move(old, new).status == "saved"
    _drain(harbor)
    assert asked.move(new, old).status == "saved"
    assert _linking(harbor) == {**back, "prose": linking["prose"]}
    assert _rows(harbor, "SELECT path FROM store_pages WHERE path IN (?, ?)", old, new) == [(old,)]


def test_each_other_call_goes_back_by_name_and_writes_nothing(harbor, asked: _Mover) -> None:
    """Catches a save that Python refuses, words in another way, or makes with more than this one does."""
    paths, folder = harbor.paths, harbor.paths["folder"]
    (harbor.root / f"{folder}/Beside.md").write_text(_written("Beside"), encoding="utf-8")
    (harbor.root / f"{folder}/Oil can.md").write_text(_written("Oil can"), encoding="utf-8")
    base = folder.rpartition("Insights")[0]
    top = base.removesuffix("Notes/")
    lamp, to = paths["lamp"], f"{folder}/Lamps/Oil lamp.md"
    calls: dict[str, tuple[str, str, dict[str, Any], str]] = {
        "asked first": (lamp, to, {"validate_only": True}, "args_unported"),
        "another argument": (lamp, to, {"reason": "So."}, "args_unported"),
        "a change of kind": (lamp, to, {"fields": {"type": "pattern"}}, "args_unported"),
        "to the same place": (lamp, lamp, {}, "args_unported"),
        "no Markdown page": (lamp, to.replace(".md", ".txt"), {}, "args_unported"),
        "a step up": (lamp, f"{folder}/../Oil lamp.md", {}, "args_unported"),
        "a name of a device": (lamp, f"{folder}/con.md", {}, "args_unported"),
        "a mark in the name": (lamp, f"{folder}/Oil: lamp.md", {}, "args_unported"),
        "no such page": (f"{folder}/No such lamp.md", to, {}, "name_unresolved"),
        "a page beside the store": (f"{folder}/Beside.md", to, {}, "name_unresolved"),
        "a taken name": (lamp, paths["wick"], {}, "page_unported"),
        "a name taken beside the store": (lamp, f"{folder}/Oil can.md", {}, "page_unported"),
        "a name taken in another letter case": (lamp, paths["wick"].replace("Lamp wick", "LAMP wick"), {}, "case_twin"),
        "into the captured pages": (lamp, f"{top}Sources/Oil lamp.md", {}, "page_unported"),
        "into the evidence": (lamp, f"{top}Evidence/Oil lamp.md", {}, "page_unported"),
        "a captured page": (paths["letter"], f"{top}Sources/Letters/Letter on the winch.md", {}, "page_unported"),
        "into the schema": (lamp, f"{top}_Schema/Oil lamp.md", {}, "page_unported"),
        "into the recaps": (lamp, f"{top}Episodes/Oil lamp.md", {}, "page_unported"),
        "the shared log": (f"{top}log.md", f"{top}old log.md", {}, "page_unported"),
        "a linking page with other line ends": (paths["winch"], f"{folder}/Lamps/Winch.md", {}, "page_unported"),
        "a page with other line ends": (paths["windows"], f"{folder}/Lamps/Windows.md", {}, "page_unported"),
        "a page with a mark of the byte order": (paths["marked"], f"{folder}/Lamps/Marked.md", {}, "page_unported"),
        "a page whose review holds no longer": (paths["first"], f"{folder}/Lamps/Bell rope.md", {}, "page_unported"),
        "a page named by its file": (paths["untitled"], f"{folder}/Other.md", {}, "page_unported"),
    }
    decomposed = unicodedata.normalize("NFD", f"{folder}/Größe.md")
    calls["no such spelling"] = (decomposed, to, {}, "name_unresolved")
    before, wrong = _everything(harbor), {}

    def expect(name: str, wanted: str, *call: Any, **more: Any) -> None:
        reply = asked.move(*call, **more)
        if (reply.status, reply.reason) != ("refused", wanted):
            wrong[name] = (reply.status, reply.reason, reply.skew)

    for name, (old, new, more, wanted) in calls.items():
        expect(name, wanted, old, new, **more)
    state = asked.state()
    closed = {**state, "move": {**state["move"], "closed": ["Skills"]}}
    expect("a tree of another tool", "vault_layout", lamp, to, state=closed)
    apart = {**state, "move": {**state["move"], "originals_apart": True}}
    expect("files apart", "page_unported", lamp, to, state=apart)
    placed = asked.state([lamp, to])
    inputs = placed["inputs"]
    places = inputs["places"]
    for path, direction in ((lamp, "out of"), (to, "into")):
        shut = {**places["kinds"][places["paths"][path]], "tier": access.TIER_READONLY}
        protected = {**places, "kinds": [*places["kinds"], shut], "paths": {**places["paths"], path: len(places["kinds"])}}
        expect(f"{direction} a protected folder", "page_unported", lamp, to,
               state={**placed, "inputs": {**inputs, "places": protected}})
    blind = {**state, "move": {**state["move"], "searchable": False}}
    expect("a catalogue that finds no path", "index_missing", lamp, to, state=blind)
    with patch.object(read_engine_client, "principal_frame", lambda root, who, frame=read_engine_client.principal_frame: {
            **frame(root, who), "unrestricted": False}):
        expect("a caller with rules", "connector_boundary", lamp, to)
    assert not wrong, wrong
    assert _everything(harbor) == before
    assert asked.move(lamp, to).status == "saved", "none of the calls above was wrong for another reason"

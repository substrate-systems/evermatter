"""Browse one vault through Python and through the built read engine, and compare the replies.

Python is the oracle (`commands.op_browse_memory`): the engine gives the same JSON text, or it refuses by a named
reason. Each test names the cases that the engine must serve, so one that the engine no longer serves fails, and each
refusal that it expects, with its reason. Every vault is built in both layouts.

Run it as ``native/test_read_page_parity.py`` says.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from anyio.from_thread import start_blocking_portal
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import HARBOR, VESSELS, collection, published, written
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import engine_read, save, store_vault

from evermatter import (
    commands,
    init,
    kbdir,
    list_directory,
    overview,
    read_door_names,
    read_engine_browse_state,
    read_engine_client,
)
from evermatter import server as server_module
from evermatter.collection_store import capability, connection
from evermatter.governance.principal import library_scope

pytestmark = pytest.mark.timeout(400)

NOTE = "---\ntype: note\ntitle: A page\n---\n\nSee [[Other]] and [a site](https://example.com).\n"


class Shelf:
    """One vault, and one question put to Python and to the engine."""

    def __init__(self, root: Path, base: str, client) -> None:
        self.root, self.client = root, client
        #: The managed root and the slash after it, and a folder that the store holds no page of.
        self.base, self.loose = base, "Elsewhere" if base else "_Imports"
        self.served = 0

    def page(self, rel: str, text: str = NOTE) -> str:
        """Save a page in the store."""
        save(self.root, self.base + rel, text)
        return self.base + rel

    def file(self, path: str, data: bytes | str = b"", *, at: float | None = None) -> str:
        """Write a file beside the store."""
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data.encode() if isinstance(data, str) else data)
        if at is not None:
            os.utime(file, (at, at))
        return path

    def folder(self, path: str) -> str:
        (self.root / path).mkdir(parents=True, exist_ok=True)
        return path

    def python(self, args: dict) -> dict:
        with library_scope():
            return commands.op_browse_memory(self.root, **args)

    def engine(self, args: dict, change=lambda state: state, vault=lambda vault: vault) -> read_engine_client.EngineReply:
        """The engine's answer to a frame whose browse state or vault a test may change."""
        with library_scope():
            state = change(read_engine_browse_state.browse_frame_state(self.root))
        return engine_read(self.client, self.root, args, op="browse", state=lambda sent: {
            "read": {**sent["read"], "vault": vault(sent["read"]["vault"])}, "browse": state})

    def same(self, args: dict) -> dict:
        """Python's reply, which the engine must serve byte for byte."""
        for _attempt in range(50):
            # The file of a new page moves the page's time when it lands.
            asyncio.run(written(self.root))
            oracle, served = self.python(args), self.engine(args)
            if self.python(args) == oracle:
                break
            # The service took a new file in between the two answers.
            time.sleep(0.1)
        else:
            raise AssertionError("the vault never came to rest")
        assert (served.status, served.reason, served.intents) == ("served", None, []), (args, oracle)
        assert json.dumps(served.reply) == json.dumps(oracle), args
        assert read_door_names.unrecorded(self.command(args), args, served.reply, served.records) is self.undecided(oracle), args
        self.served += 1
        return oracle

    def command(self, _args: dict) -> str:
        """The command that a caller asks this of. The door knows by it what the reply names."""
        return "browse_memory"

    def undecided(self, _reply: dict) -> bool:
        """Whether the reply names something that the engine has no record of, so that the door hands the call back."""
        return False

    def refused(self, args: dict, reason: str, **frame) -> None:
        served = self.engine(args, **frame)
        assert (served.status, served.reason) == ("not_served", reason), args

    def pages(self, args: dict) -> list[dict]:
        """Every page of a listing, each compared, by the cursor of the page before."""
        found, cursor = [], None
        while True:
            page = self.same({**args, "mode": "list", **({"cursor": cursor} if cursor else {})})
            found.append(page)
            assert page["truncated"] is (page["next_cursor"] is not None)
            if (cursor := page["next_cursor"]) is None:
                return found


def names(*pages: dict) -> list[str]:
    return [entry["name"] for page in pages for entry in page["entries"]]


@pytest.fixture(params=["nested", "root"])
def shelf(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    nested = request.param == "nested"
    if not nested:
        monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.ROOT)
    _, socket_path = engine
    client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        assert kbdir.bound().layout.value == request.param
        # The store takes a write while a service has it, so one runs beside each test.
        with (start_blocking_portal() as portal,
              portal.wrap_async_context_manager(Client(server_module.build_server(require_auth=False))) as server):
            shelf = Shelf(root, "Knowledge Base/" if nested else "", client)
            shelf.collection = lambda path, text, rows: portal.call(collection, server, path, text, rows)
            yield shelf
        assert shelf.served, "no case was compared"


def test_a_listing_of_each_kind_of_folder_is_pythons(shelf):
    empty, folders = shelf.folder(f"{shelf.base}Shapes/Empty"), shelf.folder(f"{shelf.base}Shapes/Folders")
    for name in ("b", "A", "c"):
        shelf.folder(f"{folders}/{name}")
    shelf.page("Shapes/Deep/One/Two/leaf.md")
    shelf.page("Shapes/Deep/top.MD", "---\ntype: 5\n---\n")
    shelf.page("Shapes/Deep/gone.md")
    shelf.file(f"{shelf.base}Shapes/Deep/One/scan.pdf", b"%PDF", at=1_700_000_000)
    shelf.file(f"{shelf.loose}/Loose/plain.md", NOTE, at=1_600_000_000.5)
    shelf.file(f"{shelf.loose}/Loose/bytes.md", b"---\ntype: note\n---\n\xff")
    shelf.file(f"{shelf.loose}/Loose/open.md", "---\ntype: note\n")
    shelf.file(f"{shelf.loose}/Loose/windows.md", "\ufeff---\r\ntype: insight\r\n---\r\n")
    # A page that the store holds stays one entry, with or without its file.
    (shelf.root / f"{shelf.base}Shapes/Deep/gone.md").unlink(missing_ok=True)

    assert names(*shelf.pages({"path": empty})) == []
    assert names(*shelf.pages({"path": folders})) == ["A", "b", "c"]
    deep = f"{shelf.base}Shapes/Deep"
    assert names(*shelf.pages({"path": deep})) == ["One", "gone.md", "top.MD"]
    whole = shelf.pages({"path": f"{shelf.base}Shapes", "recursive": True})
    assert {"scan.pdf", "leaf.md", "Two", "Empty"} <= set(names(*whole))
    loose = {entry["name"]: entry for entry in shelf.same({"mode": "list", "path": f"{shelf.loose}/Loose"})["entries"]}
    assert {name: entry["frontmatter_type"] for name, entry in loose.items()} == {
        "plain.md": "note", "bytes.md": None, "open.md": None, "windows.md": "insight"}
    for path in ("", shelf.base.rstrip("/"), f"  /{deep} ", deep.replace("/", "\\")):
        for recursive in (False, True):
            assert shelf.pages({"path": path, "recursive": recursive})[0]["entries"]


def test_every_page_of_a_long_folder_continues_where_the_last_one_ended(shelf):
    folder = f"{shelf.base}Shapes/Long"
    for number in range(23):
        shelf.file(f"{folder}/{'Ab'[number % 2]}{number:02}.bin", b"x" * number)
    for number in range(4):
        shelf.page(f"Shapes/Long/a{number:02}.md")
        shelf.folder(f"{folder}/B{number}")
    args = {"path": folder}
    whole = shelf.same({**args, "mode": "list", "limit": 1000})
    assert len(whole["entries"]) == 31
    for limit in (1, 7, 30, 31, 0, -4):
        assert names(*shelf.pages({**args, "limit": limit})) == names(whole), limit
    # A cursor names the folder as the caller wrote it, so another spelling of the folder ends it.
    first = shelf.same({**args, "mode": "list", "limit": 2})["next_cursor"]
    shelf.same({"path": f" /{folder}", "mode": "list", "cursor": first})
    for other in ({"path": f"{shelf.base}Shapes"}, {**args, "recursive": True}):
        with pytest.raises(ValueError, match="INVALID_CURSOR"):
            shelf.python({**other, "mode": "list", "cursor": first})
        shelf.refused({**other, "mode": "list", "cursor": first}, "args_unported")
    after = json.dumps({"v": 1, "path": folder, "recursive": False, "after": [1, "a05", "a05"]}).encode()
    for cursor in ("", "%%%", first[:-2], base64.urlsafe_b64encode(after).decode().rstrip("=")):
        shelf.refused({**args, "mode": "list", "cursor": cursor}, "args_unported")


def test_hidden_names_and_links_are_left_out_as_python_leaves_them_out(shelf):
    folder = f"{shelf.base}Shapes/Hidden"
    shelf.page("Shapes/Hidden/seen.md")
    shelf.file(f"{folder}/.dot/below.txt", "x")
    shelf.file(f"{folder}/.file", "x")
    shelf.file(f"{folder}/_attachments/picture.png", b"x")
    shelf.file(f"{folder}/_trash/old.png", b"x")
    target = shelf.file(f"{shelf.loose}/target.txt", "x")
    (shelf.root / folder / "link.txt").symlink_to(shelf.root / target)
    (shelf.root / folder / "linked").symlink_to(shelf.root / shelf.loose, target_is_directory=True)
    os.mkfifo(shelf.root / folder / "pipe")
    os.link(shelf.root / target, shelf.root / folder / "twice.txt")
    for recursive in (False, True):
        plain = shelf.pages({"path": folder, "recursive": recursive})
        hidden = shelf.pages({"path": folder, "recursive": recursive, "include_hidden": True})
        assert ".dot" not in names(*plain) and "_attachments" not in names(*plain) and "_trash" in names(*plain)
        assert {".dot", ".file", "_attachments"} <= set(names(*hidden))
        assert not {"link.txt", "linked", "pipe", "twice.txt"} & set(names(*plain, *hidden))
    shelf.refused({"path": f"{folder}/linked", "mode": "list"}, "name_unresolved")


def test_letters_of_other_scripts_sort_and_spell_as_python_has_them(shelf):
    spelled = ["Õhtu", "õun", "Žanr", "Šokk", "Ülo", "Οδός", "ΟΔΟΣ", "άλφα", "ışık", "Iğdır", "straße", "caf\u00e9", "Zebra", "aeg"]
    folder = f"{shelf.base}Shapes/Scripts"
    for name in spelled:
        shelf.file(f"{folder}/{name}.bin", b"x")
        shelf.page(f"Shapes/Scripts/{name} page.md")
    # A decomposed letter is a name of its own on this disk.
    shelf.file(f"{folder}/cafe\u0301 two.bin", b"x")
    listed = shelf.same({"path": folder, "mode": "list"})
    assert len(listed["entries"]) == 2 * len(spelled) + 1
    assert names(*shelf.pages({"path": folder, "limit": 3})) == names(listed)
    shelf.same({"path": folder})
    # Python's lower case of this letter is two characters, and a listing sorts by it.
    turkish = f"{shelf.base}Shapes/Turkish"
    shelf.file(f"{turkish}/İzmir.bin", b"x")
    served = shelf.engine({"path": turkish, "mode": "list"})
    assert served.status == "served" or served.reason == "name_unresolved"
    if served.status == "served":
        assert json.dumps(served.reply) == json.dumps(shelf.python({"path": turkish, "mode": "list"}))


def test_a_name_that_the_rules_refuse_is_counted_or_named_as_python_does(shelf):
    folder = f"{shelf.loose}/Names"
    for name in ("a.txt", "m.txt", "z.txt"):
        shelf.file(f"{folder}/{name}", "x")
    assert "outcome" not in shelf.same({"path": folder, "mode": "list"})
    shelf.file(f"{folder}/b: colon.txt", "x")
    assert "whose name breaks" in shelf.same({"path": folder, "mode": "list"})["outcome"]
    shelf.file(f"{folder}/n dot.", "x")
    shelf.file(f"{folder}/c\u2100 account.txt", "x")
    one = shelf.same({"path": folder, "mode": "list"})
    assert one["diagnostics"]["skipped_entries"][0]["code"] == "UNSAFE_NAME" and list(one)[0] == "outcome"
    shelf.file(f"{folder}/d\u2100 account.txt", "x")
    shelf.file(f"{folder}/full\uff1acolon.txt", "x")
    shelf.folder(f"{folder}/bad: folder/within")
    for limit in (1, 2, 3, 1000):
        for recursive in (False, True):
            shelf.pages({"path": folder, "limit": limit, "recursive": recursive})
    shelf.same({"path": folder})
    assert shelf.same({"path": ""})["warnings"]


def test_reserved_names_are_left_out_in_silence(shelf):
    top = shelf.root / shelf.base
    shelf.file(f"{shelf.base}_Governance/x.txt", "x")
    shelf.refused({"path": shelf.base.rstrip("/"), "mode": "list"}, "governance")
    (top / "_Governance/x.txt").unlink()
    for reserved in (".exomem-batch-" + "0" * 32, "collections.sqlite", "_Approvals", "_Consolidation"):
        shelf.file(f"{shelf.base}{reserved}/x.txt" if not reserved.endswith("sqlite") else f"{shelf.base}{reserved}", "x")
    for hidden in (False, True):
        for recursive in (False, True):
            listed = shelf.pages({"path": shelf.base.rstrip("/"), "include_hidden": hidden, "recursive": recursive})
            assert not {"collections.sqlite", "_Approvals", "_Consolidation"} & set(names(*listed))
        shelf.same({"path": "", "include_hidden": hidden})


def test_a_folder_that_python_words_an_error_for_is_left_to_python(shelf):
    page = shelf.page("Shapes/page.md")
    shelf.same({"path": f"{shelf.base}Shapes", "mode": "list"})
    for mode in ("list", "overview"):
        for path in (page, f"{shelf.base}Missing", "../x", f"{shelf.base}Shapes/../Shapes", f"{shelf.base}_Governance"):
            shelf.refused({"path": path, "mode": mode}, "name_unresolved")
    if shelf.base:
        shelf.refused({"path": "knowledge base", "mode": "list"}, "name_unresolved")
    for args in ({"mode": "tree"}, {"mode": None}, {"limit": 5}, {"cursor": "x"}, {"mode": "list", "limit": "5"}, {"depth": 1}):
        shelf.refused(args, "args_unported")


def test_a_caller_or_a_vault_that_the_port_does_not_know_is_left_to_python(shelf):
    shelf.same({})
    for mode in ("list", "overview"):
        args = {"mode": mode}
        shelf.refused(args, "file_mode", vault=lambda vault: {**vault, "store_mode": False})
        shelf.refused(args, "held_fs", vault=lambda vault: {**vault, "held_fs": False})
        shelf.refused(args, "not_owner", change=lambda state: {**state, "release": {**state["release"], "whole": False}})
        shelf.refused(args, "vault_layout", change=lambda state: {**state, "layout": {**state["layout"], "kind": "unmanaged"}})
        shelf.refused(args, "surface", change=lambda state: {**state, "private_names": True})
        torn = shelf.engine(args, change=lambda _state: {})
        assert (torn.status, torn.reason) == ("error", "bad_frame")


def test_the_day_of_a_file_is_the_process_zones_and_of_the_overview_utcs(shelf, monkeypatch):
    folder = f"{shelf.loose}/Days"
    moments = [1_711_843_199, 1_711_843_200, 1_711_846_800, 1_698_537_600, 1_720_569_599.75, 1_720_569_599.9999999, 1_100_000_000]
    for number, moment in enumerate(moments):
        for hour in range(0, 24, 5):
            shelf.file(f"{folder}/{number} {hour}.bin", b"x", at=moment + hour * 3600)
    shelf.page("Shapes/dated.md")
    try:
        for zone in ("UTC", "Europe/Tallinn", "America/St_Johns", "Asia/Kolkata", "Pacific/Kiritimati"):
            monkeypatch.setenv("TZ", zone)
            time.tzset()
            assert len(shelf.same({"path": folder, "mode": "list"})["entries"]) == 35
            shelf.same({"path": f"{shelf.base}Shapes", "mode": "list"})
            shelf.same({"path": folder})
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    shelf.file(f"{folder}/early.bin", b"x", at=1000)
    shelf.refused({"path": folder, "mode": "list"}, "page_unported")


def test_a_header_type_is_the_text_of_its_value(shelf):
    folder = f"{shelf.base}Shapes/Types"
    values = ["note", "5", "0", "1.50", "true", "no", "2026-01-02", "''", "~", "'quoted: x'", "Õhtu"]
    for number, value in enumerate(values):
        shelf.page(f"Shapes/Types/{number:02}.md", f"---\ntitle: x\ntype: {value}\n---\nBody\n")
    listed = shelf.same({"path": folder, "mode": "list"})
    assert [entry["frontmatter_type"] for entry in listed["entries"]] == [
        "note", "5", None, "1.5", "True", None, "2026-01-02", None, None, "quoted: x", "Õhtu"]
    shelf.page("Shapes/Types/list.md", "---\ntype: [b, a]\n---\nBody\n")
    shelf.refused({"path": folder, "mode": "list"}, "page_unported")


def test_a_file_whose_release_depends_on_another_page_is_left_to_python(shelf):
    folder = f"{shelf.base}Shapes/Bound"
    shelf.file(f"{folder}/mail.bin", "x")
    shelf.page("Shapes/Bound/mail.bin.md", "---\ntype: note\n---\nBody\n")
    shelf.same({"path": folder, "mode": "list"})
    shelf.page("Shapes/Bound/mail.bin.md", "---\ntype: note\ncontainer_member: 1\n---\nBody\n")
    shelf.refused({"path": folder, "mode": "list"}, "governance")


def test_an_overview_counts_a_tree_as_python_counts_it(shelf):
    for number in range(19):
        for copy in range(number % 4):
            shelf.page(f"Shapes/Wide/f{number:02}/2026-01-{copy + 1:02}.md", NOTE * copy)
    shelf.folder(f"{shelf.base}Shapes/Wide/void")
    shelf.page("Shapes/Wide/f01/a/b/c/d/deep.md", "\ufeff\ufeff---\nx [[a]][b](c) [[d](e)]]\n")
    shelf.page("Shapes/Wide/f01/none.md", "no header\n")
    shelf.page("Shapes/Wide/empty.md", "")
    for name in ("empty.bin", "report.bin", "report 2.bin", "report 10.bin", "Lone 3.bin", "٣ day.bin", "٤ day.bin",
                 "x (conflicted copy 2026).bin", "y.sync-conflict-1.bin", ".hidden", "équal.bin"):
        shelf.file(f"{shelf.base}Shapes/Wide/{name}", b"" if name.startswith("empty") else b"same", at=1_650_000_000)
    shelf.file(f"{shelf.base}Shapes/Wide/big.bin", b"x" * 2_000_000, at=1_500_000_000)
    cap = overview.CONTENT_READ_CAP
    shelf.page("Shapes/Wide/f02/over.md", "---\n" + "[[a]]" * (cap // 5 + 1))
    shelf.page("Shapes/Wide/f02/at the cap.md", "[[a]]" + "x" * (cap - 5))
    shelf.file(f"{shelf.loose}/loose.md", b"---\n[[a]] \xff\xfe [b](c)", at=1_400_000_000)
    shelf.file(f"{shelf.base}Shapes/_trash/old.txt", "x")
    shelf.file(f"{shelf.base}Shapes/.git/config", "x")
    shelf.file(f"{shelf.base}Shapes/node_modules/x.js", "x")
    outside = shelf.file(f"{shelf.loose}/target.bin", "x")
    (shelf.root / f"{shelf.base}Shapes/Wide/report 4.bin").symlink_to(shelf.root / outside)
    (shelf.root / f"{shelf.base}Shapes/Wide/to").symlink_to(shelf.root / shelf.loose, target_is_directory=True)

    wide = f"{shelf.base}Shapes/Wide"
    seen = shelf.same({"path": wide})
    assert seen["tree"][0]["children_omitted"] == 3 and seen["skipped"]["oversized_files"] == 1
    assert seen["junk"]["counts"] == {"zero_byte": 16, "sync_conflicts": 4}
    assert {"pattern": "N day.bin", "count": 2} in seen["tree"][0]["name_patterns"]
    assert seen["largest"][0] == {"path": "big.bin", "bytes": 2_000_000}
    for path in ("", ".", wide, f"/{wide}/", f"{shelf.base}Shapes", f"{shelf.base}Shapes/Wide/f00", shelf.loose):
        if path.endswith("f00"):
            shelf.folder(path)
        for hidden in (False, True):
            shelf.same({"path": path, "include_hidden": hidden})
        for depth in (-1, 0, 1, 2, 5, 50):
            shelf.same({"path": path, "max_depth": depth, "samples": depth, "mode": "overview"})
    whole = shelf.same({})
    assert whole["kb"]["present"] and "_trash" in whole["skipped"]["dirs"] and not whole["warnings"]


def test_the_junk_and_the_ranks_stop_at_their_caps_with_exact_counts(shelf):
    folder = f"{shelf.base}Shapes/Junk"
    for number in range(27):
        shelf.file(f"{folder}/{number % 3}/{number:02}.bin", b"", at=1_600_000_000)
        shelf.file(f"{folder}/{number % 3}/c{number:02} conflicted copy.bin", b"four", at=1_600_000_000)
    seen = shelf.same({"path": folder})
    assert seen["junk"]["counts"] == {"zero_byte": 27, "sync_conflicts": 27}
    assert len(seen["junk"]["zero_byte"]) == 20 and len(seen["largest"]) == len(seen["oldest_unmodified"]) == 5
    shelf.same({})


def test_both_modes_hold_beside_a_collection_in_the_store(shelf, monkeypatch):
    """Python then asks for the release of each file, and drops the folders without one from the tree."""
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})
    shelf.page("Shapes/Near/page.md")
    shelf.file(f"{shelf.base}Shapes/Near/scan.bin", "x")
    shelf.folder(f"{shelf.base}Shapes/Near/void/within")
    before = shelf.same({"path": f"{shelf.base}Shapes"})
    assert "Near/void" in [row["path"] for row in before["tree"]]
    with closing(sqlite3.connect(f"file:{connection.store_path(shelf.root)}?mode=ro", uri=True)) as store:
        assert store.execute("SELECT count(*) FROM collections").fetchone() == (0,)

    shelf.collection(f"{shelf.base}Records/Works/_collection.md", HARBOR, VESSELS)
    asyncio.run(published(shelf.root))
    after = shelf.same({"path": f"{shelf.base}Shapes"})
    assert "Near/void" not in [row["path"] for row in after["tree"]]
    shelf.same({"path": f"{shelf.base}Shapes", "mode": "list", "recursive": True})
    # Python shows a file of the collection only while its bytes are the store's render, which it alone can prove.
    for args in ({}, {"path": f"{shelf.base}Records"}, {"path": f"{shelf.base}Records/Works", "mode": "list"}):
        shelf.refused(args, "collection_shape")
    assert names(shelf.same({"path": f"{shelf.base}Records", "mode": "list"})) == ["Works"]


def test_the_state_holds_what_pythons_own_answer_is_made_by():
    with library_scope():
        state = read_engine_browse_state.browse_frame_state("/nowhere")
    assert state["list"]["max_limit"] == commands._BROWSE_LIST_MAX_LIMIT  # noqa: SLF001
    assert state["list"]["cursor_chars"] == list_directory._MAX_CURSOR_CHARS  # noqa: SLF001
    assert state["overview"]["scope_note"] == overview.scope_note()
    json.dumps(state)

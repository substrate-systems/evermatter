"""List a folder, the trash and the held items through Python and through the built read engine, and compare the replies.

Python is the oracle (`commands.op_manage_memory_file` and `commands.op_review_memory`): the engine gives the same JSON
text, or it refuses by a named reason. Each test names the cases that the engine must serve, so one that the engine no
longer serves fails, and each refusal that it expects, with its reason. Every vault is built in both layouts.

Run it as ``native/test_read_page_parity.py`` says.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest
from anyio.from_thread import start_blocking_portal
from fastmcp import Client
from test_browse_parity import NOTE, Shelf, names
from test_hunt_Q1 import mounted
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import written
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import engine_read, store_media, store_vault

from evermatter import (
    commands,
    held_operation,
    init,
    kbdir,
    list_trash,
    read_engine_browse_state,
    read_engine_client,
    read_engine_lists_state,
)
from evermatter import server as server_module
from evermatter.governance.principal import library_scope
from evermatter.vault_store import held, projector

pytestmark = pytest.mark.timeout(400)

FOLDER = {"operation": "list"}
TRASH = {"operation": "trash-list"}
HELD = {"mode": "held"}
LISTS = [FOLDER, TRASH, HELD]


class Lists(Shelf):
    """One vault, and one list asked of Python and of the engine."""

    def python(self, args: dict) -> dict:
        tool = commands.op_review_memory if "mode" in args else commands.op_manage_memory_file
        with library_scope():
            return tool(self.root, **args)

    def command(self, args: dict) -> str:
        return "review_memory" if "mode" in args else "manage_memory_file"

    def undecided(self, reply: dict) -> bool:
        """The trash names a folder without a note as it names a file, and no record stands for a folder."""
        return any((self.root / path).is_dir() for path in reply.get("orphan_files", ()))

    def state(self) -> dict:
        with library_scope():
            return {"browse": read_engine_browse_state.browse_frame_state(self.root),
                    "lists": read_engine_lists_state.lists_frame_state()}

    def engine(self, args: dict, change=lambda state: state, vault=lambda vault: vault, **frame):
        state = change(self.state())
        return engine_read(self.client, self.root, args, op="lists", state=lambda sent: {
            "read": {**sent["read"], "vault": vault(sent["read"]["vault"])}, **state}, **frame)

    def note(self, day: str, name: str, meta: object = None, **fields) -> str:
        """Write the note of a trash entry: the fields that Python writes, or `meta` as it is."""
        if meta is None:
            meta = {"original_path": f"{self.base}Tools/{name}", "trashed_at": f"{day}T10:00:00Z", **fields}
        return self.file(f"{self.trash}/{day}/{name}.meta.json", meta if isinstance(meta, (str, bytes)) else json.dumps(meta))

    def entry(self, day: str, name: str, meta: object = None, **fields) -> str:
        """A trashed file and its note."""
        self.note(day, name, meta, **fields)
        return self.file(f"{self.trash}/{day}/{name}", "x")

    @property
    def trash(self) -> str:
        return f"{self.base}_trash"

    def store(self, work):
        """Do `work` with the store's writer, in one transaction."""
        def run():
            with held._bound_writer(self.root).handle.transaction() as tx:  # noqa: SLF001
                return work(tx)
        return store_media.on_store_thread(self.root, run)

    def hold(self, path: str, at: str = "2026-11-09T09:00:00Z", *, kind: str = "edit", revision: object = "now",
             sha: str | None = "ab" * 32) -> str:
        """Record a held item, as the projector records one."""
        def insert(tx):
            now = tx.execute("SELECT revision FROM store_pages WHERE path = ?", (path,)).fetchone()
            known = (now and now[0]) if revision == "now" else revision
            tx.execute("INSERT INTO store_held(path, kind, store_revision, sha256, detected_at) VALUES (?, ?, ?, ?, ?)",
                       (path, kind, known, sha, at))
        self.store(insert)
        return path

    def held_page(self, name: str, mine: bytes | None = b"The person's own text.\n", **facts) -> str:
        """A stored page whose file a person then changed or deleted."""
        path = self.page(name)
        asyncio.run(written(self.root))
        self.hold(path, **facts)
        if mine is None:
            (self.root / path).unlink()
        else:
            (self.root / path).write_bytes(mine)
        return path

    def fails(self, args: dict, code: str, reason: str) -> None:
        """Python words an error, so the engine leaves the call to it."""
        with pytest.raises(Exception, match=code):
            self.python(args)
        self.refused(args, reason)


@pytest.fixture(params=["nested", "root"])
def shelf(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    nested = request.param == "nested"
    if not nested:
        monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.ROOT)
    client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        assert kbdir.bound().layout.value == request.param
        # The store takes a write while a service has it, so one runs beside each test.
        with (start_blocking_portal() as portal,
              portal.wrap_async_context_manager(Client(server_module.build_server(require_auth=False)))):
            shelf = Lists(root, "Knowledge Base/" if nested else "", client)
            # The first save ends the start of the service, in which the store's gate is closed.
            shelf.page("Start/here.md")
            yield shelf
        assert shelf.served, "no case was compared"


def by_name(reply: dict) -> dict[str, dict]:
    return {entry["name"]: entry for entry in reply["entries"]}


def test_a_whole_folder_is_listed_as_python_lists_it(shelf):
    empty = shelf.folder(f"{shelf.base}Tools/Empty")
    shelf.page("Tools/Saws/One/Two/leaf.md")
    shelf.page("Tools/Saws/zebra.md", "---\ntype: insight\n---\nBody")
    shelf.page("Tools/Saws/plain.MD", "no header and no line end")
    shelf.page("Tools/Saws/nothing.md", "")
    shelf.page("Tools/Saws/header only.md", "---\ntype: 5\n---")
    shelf.page("Tools/Saws/twice.md.md", "---\ntype: note\n---\n")
    shelf.page("Tools/Saws/Õhtu.md")
    shelf.file(f"{shelf.base}Tools/Saws/Case.bin", "x")
    shelf.file(f"{shelf.base}Tools/Saws/case.bin", "xy")
    for name in ("caf\u00e9.bin", "cafe\u0301.bin", "\U0001f33f.bin", "Οδός.bin"):
        shelf.file(f"{shelf.base}Tools/Saws/{name}", "x")
    saws = f"{shelf.base}Tools/Saws"
    assert shelf.same({**FOLDER, "path": empty}) == {"path": empty, "entries": []}
    listed = shelf.same({**FOLDER, "path": saws})
    assert list(listed) == ["path", "entries"]
    kinds = {name: entry["frontmatter_type"] for name, entry in by_name(listed).items()}
    assert (kinds["zebra.md"], kinds["plain.MD"], kinds["nothing.md"], kinds["header only.md"], kinds["twice.md.md"],
            kinds["Case.bin"]) == ("insight", None, None, "5", "note", None)
    assert "leaf.md" in names(shelf.same({**FOLDER, "path": saws, "recursive": True}))
    for path in ("", shelf.base.rstrip("/"), f" /{saws} ", saws.replace("/", "\\")):
        for recursive in (False, True):
            assert shelf.same({**FOLDER, "path": path, "recursive": recursive})["entries"]
    assert shelf.same(FOLDER)["path"] == ""
    # Python finds no folder by a path that a slash ends, wherever the folder is.
    shelf.folder(f"{shelf.loose}/Near")
    for path in (f"{saws}/", f"/{saws}/ ", f"{saws}\\", f"{shelf.loose}/", f"{shelf.loose}/Near/", f"{saws}//"):
        for recursive in (False, True):
            shelf.fails({**FOLDER, "path": path, "recursive": recursive}, "NOT_FOUND", "name_unresolved")
    for path in ("/", "//", ".", "./"):
        shelf.refused({**FOLDER, "path": path}, "name_unresolved")


def test_a_folder_longer_than_a_page_comes_whole(shelf):
    folder = f"{shelf.loose}/Many"
    most = commands._BROWSE_LIST_MAX_LIMIT  # noqa: SLF001
    for number in range(most + 7):
        shelf.file(f"{folder}/{number:04}.bin", "")
    shelf.page("Tools/a.md")
    reply = shelf.same({**FOLDER, "path": folder})
    assert len(reply["entries"]) == most + 7 and "truncated" not in reply and "next_cursor" not in reply
    late = shelf.engine({**FOLDER, "path": folder}, budget_ms=lambda _budget: 610)
    assert (late.status, late.reason, late.reply) == ("not_served", "deadline", None)


def test_hidden_names_come_on_request_and_the_governance_folder_never(shelf):
    folder = f"{shelf.base}Tools"
    shelf.page("Tools/seen.md")
    shelf.file(f"{folder}/.dot/below.txt", "x")
    shelf.file(f"{folder}/.dot/below.md", NOTE)
    shelf.file(f"{folder}/_attachments/plan.png", "x")
    # A folder by this name in another letter case holds no policy, and Python hides it all the same.
    for name in ("_governance", "_GOVERNANCE"):
        shelf.file(f"{shelf.loose}/{name}/rule.bin", "x")
    shelf.file(f"{folder}/_GOVERNANCE/rule.bin", "x")
    target = shelf.file(f"{shelf.loose}/target.txt", "x")
    (shelf.root / folder / "link.txt").symlink_to(shelf.root / target)
    os.link(shelf.root / target, shelf.root / folder / "second.txt")
    for path in (folder, shelf.loose, ""):
        for recursive in (False, True):
            plain = shelf.same({**FOLDER, "path": path, "recursive": recursive})
            hidden = shelf.same({**FOLDER, "path": path, "recursive": recursive, "include_hidden": True})
            for reply in (plain, hidden):
                assert "_governance" not in json.dumps(reply).casefold() and "rule.bin" not in names(reply)
            assert ".dot" not in names(plain) and "_attachments" not in names(plain)
            if path == folder:
                assert {".dot", "_attachments"} <= set(names(hidden)) and "link.txt" not in names(hidden)
    for name in ("_Governance", "_governance", "_GOVERNANCE"):
        shelf.fails({**FOLDER, "path": f"{folder}/{name}", "include_hidden": True}, "NOT_FOUND", "name_unresolved")


def test_a_name_that_the_rules_refuse_is_told_of_the_whole_folder(shelf):
    folder = f"{shelf.loose}/Names"
    for name in ("a.txt", "b: colon.txt", "n dot.", "c\u2100 account.txt", "z.txt"):
        shelf.file(f"{folder}/{name}", "x")
    for recursive in (False, True):
        for hidden in (False, True):
            reply = shelf.same({**FOLDER, "path": folder, "recursive": recursive, "include_hidden": hidden})
            assert list(reply) == ["outcome", "path", "entries", "diagnostics"]
            assert "leaves out 2 entries" in reply["outcome"]


def test_a_folder_shows_each_change_at_once(shelf):
    shelf.page("Tools/a.md")
    args = {**FOLDER, "path": f"{shelf.base}Tools"}
    assert names(shelf.same(args)) == ["a.md"]
    shelf.page("Tools/b.md")
    added = shelf.file(f"{shelf.base}Tools/c.bin", "x")
    assert names(shelf.same(args)) == ["a.md", "b.md", "c.bin"]
    (shelf.root / added).write_text("longer")
    assert by_name(shelf.same(args))["c.bin"]["size_bytes"] == 6
    (shelf.root / added).unlink()
    assert names(shelf.same(args)) == ["a.md", "b.md"]


def test_a_folder_that_python_judges_in_another_way_is_left_to_python(shelf, request):
    page = shelf.page("Tools/page.md")
    tools = f"{shelf.base}Tools"
    good = {**FOLDER, "path": tools}
    shelf.same(good)
    shelf.fails({**FOLDER, "path": f"{shelf.base}Missing"}, "NOT_FOUND", "name_unresolved")
    shelf.fails({**FOLDER, "path": page}, "NOT_A_DIR", "name_unresolved")
    shelf.fails({**FOLDER, "path": "../x"}, "INVALID_PATH", "name_unresolved")
    # Each argument that a list does not read, also an empty one: Python has an error for some of them.
    for extra in ({"draft_id": ""}, {"validate_only": True}, {"relation_disposition": ""}):
        shelf.fails({**good, **extra}, "INVALID_FILE_OPERATION", "args_unported")
    for extra in ({"date": ""}, {"content": ""}, {"cursor": None}, {"limit": 5}, {"path": None}, {"recursive": None},
                  {"include_hidden": "yes"}, {"path": 5}, {"mode": "held"}):
        shelf.refused({**good, **extra}, "args_unported")
    for args in ({}, {"path": tools}, {"operation": None}, {"operation": "create"}, {"mode": "attention"}, {"mode": None}):
        shelf.refused(args, "args_unported")
    (shelf.root / shelf.base / "Linked").symlink_to(shelf.root / tools, target_is_directory=True)
    shelf.refused({**FOLDER, "path": f"{shelf.base}Linked"}, "name_unresolved")
    (shelf.root / shelf.loose).mkdir(exist_ok=True)
    os.mkdir(os.fsencode(shelf.root / shelf.loose) + b"/bytes")
    with open(os.fsencode(shelf.root / shelf.loose) + b"/bytes/\xff.bin", "wb"):
        shelf.refused({**FOLDER, "path": f"{shelf.loose}/bytes"}, "name_unresolved")
    shelf.page("Tools/odd.md", "---\ntype: &a note\n---\n")
    shelf.refused(good, "page_unported")


def test_a_caller_or_a_vault_that_the_lists_do_not_know_is_left_to_python(shelf):
    for args in LISTS:
        shelf.same(args)
        shelf.refused(args, "file_mode", vault=lambda vault: {**vault, "store_mode": False})
        shelf.refused(args, "held_fs", vault=lambda vault: {**vault, "held_fs": False})
        shelf.refused(args, "governance", vault=lambda vault: {**vault, "policy_empty": False})
        shelf.refused(args, "not_owner", principal=lambda who: {**who, "is_owner": False})
        shelf.refused(args, "connector_boundary", principal=lambda who: {**who, "unrestricted": False})

        def browse(**changes):
            return lambda state: {**state, "browse": {**state["browse"], **changes}}  # noqa: B023

        shelf.refused(args, "not_owner", change=lambda state: browse(
            release={**state["browse"]["release"], "whole": False})(state))
        shelf.refused(args, "vault_layout", change=lambda state: browse(
            layout={**state["browse"]["layout"], "kind": "unmanaged"})(state))
        shelf.refused(args, "surface", change=browse(private_names=True))
        torn = shelf.engine(args, change=lambda _state: {})
        assert (torn.status, torn.reason) == ("error", "bad_frame")


def many(shelf, args: dict) -> dict:
    """Give the list enough to do that a policy can land while it runs."""
    if args is HELD:
        path = shelf.held_page("Tools/a.md")
        with (shelf.root / path).open("r+b") as file:
            file.truncate(projector.HELD_BODY_LIMIT)
        return args
    folder = shelf.trash + "/2026-11-01" if args is TRASH else f"{shelf.loose}/Many"
    for number in range(2000):
        if args is TRASH:
            shelf.entry("2026-11-01", f"{number:04}.bin")
        else:
            shelf.file(f"{folder}/{number:04}.md", NOTE)
    return args if args is TRASH else {**args, "path": folder}


@pytest.mark.parametrize("asked", LISTS, ids=["list", "trash-list", "held"])
def test_a_policy_that_comes_while_a_list_runs_takes_the_reply_back(shelf, asked):
    """The rules are asked again after the walk: a policy that lands in between leaves the call to Python."""
    args = many(shelf, asked)
    shelf.same(args)
    # The frame is made before the policy, as it is when a policy lands during the call.
    frame, policy = shelf.state(), shelf.root / shelf.base / "_Governance"

    def ask():
        return shelf.engine(args, change=lambda _state: frame, vault=lambda vault: {**vault, "policy_empty": True})

    def lands(after: float) -> None:
        time.sleep(after)
        policy.mkdir(exist_ok=True)
        (policy / "rule.yaml").write_text("x")

    # A busy machine moves the moment, so a policy that came too early or too late is tried again.
    for _attempt in range(12):
        began = time.monotonic()
        assert ask().status == "served"
        took = time.monotonic() - began
        landing = threading.Thread(target=lands, args=(took / 2,))
        landing.start()
        reply = ask()
        landing.join()
        if reply.status != "served":
            assert (reply.status, reply.reason) == ("not_served", "governance")
            # A call that meets the policy at its door ends at once.
            if reply.timings["wall_ms"] > took * 250:
                return
        shutil.rmtree(policy)
    raise AssertionError("no policy that came during the walk took a reply back")


def bound(folder: Path):
    """The folder, mounted at its own place once more."""
    subprocess.run(["mount", "--bind", folder, folder], check=True)
    return folder


def test_a_folder_on_another_mount_is_left_to_python(shelf, request):
    page = shelf.held_page("Tools/Saws/a.md")
    shelf.entry("2026-11-01", "saw.bin")
    good = {**FOLDER, "path": f"{shelf.base}Tools"}
    for args in (good, TRASH, HELD):
        shelf.same(args)
    if not mounted(request):
        return
    for folder, left in (((shelf.root / page).parent, ({**good, "path": f"{good['path']}/Saws"}, {**good, "recursive": True}, HELD)),
                         (shelf.root / shelf.trash / "2026-11-01", (TRASH,)), (shelf.root / shelf.trash, (TRASH,))):
        bound(folder)
        try:
            for args in left:
                shelf.refused(args, "name_unresolved")
        finally:
            subprocess.run(["umount", "-l", folder], check=True)


def test_a_vault_without_trash_and_an_empty_one_list_nothing(shelf):
    nothing = {"entries": [], "count": 0, "orphan_sidecars": [], "orphan_files": []}
    shelf.page("Tools/a.md")
    assert shelf.same(TRASH) == nothing
    shelf.folder(shelf.trash)
    assert shelf.same(TRASH) == nothing and list(shelf.same(TRASH)) == list(nothing)
    shelf.folder(f"{shelf.trash}/2026-11-01")
    # A file beside the days is no day.
    shelf.file(f"{shelf.trash}/loose.bin", "x")
    assert shelf.same(TRASH) == nothing


def test_the_trash_lists_each_day_with_the_newest_first(shelf):
    shelf.page("Tools/a.md")
    early, late, day = "2026-11-01", "2026-11-02", "not a day"
    shelf.entry(early, "saw.bin", file_count_at_trash=None, inbound_link_count_at_trash=2, force_orphan_used=True)
    shelf.entry(early, "same a.bin", trashed_at="2026-11-01T09:00:00Z", force_superseded_used="no")
    shelf.entry(early, "same b.bin", trashed_at="2026-11-01T09:00:00Z", allow_curated_used=1)
    shelf.entry(early, "no time.bin", {"original_path": "Tools/x.bin"})
    shelf.entry(early, "bare.bin", {})
    shelf.file(f"{shelf.trash}/{late}/planer/inside.bin", "x")
    shelf.note(late, "planer", file_count_at_trash=1, inbound_link_count_at_trash="012")
    shelf.entry(late, "\u00d5htu \U0001f33f.bin", inbound_link_count_at_trash=3.9)
    shelf.entry(day, "vise.bin", trashed_at="later")
    reply = shelf.same(TRASH)
    assert reply["count"] == 8 and [entry["trash_path"].rsplit("/", 1)[1] for entry in reply["entries"]] == [
        "vise.bin", "\u00d5htu \U0001f33f.bin", "planer", "saw.bin", "same b.bin", "same a.bin", "no time.bin", "bare.bin"
    ]
    rows = {entry["trash_path"].rsplit("/", 1)[1]: entry for entry in reply["entries"]}
    assert (rows["planer"]["kind"], rows["planer"]["file_count"], rows["saw.bin"]["kind"]) == ("directory", 1, "file")
    assert (rows["saw.bin"]["force_orphan_used"], rows["same a.bin"]["force_superseded_used"],
            rows["same b.bin"]["allow_curated_used"], rows["bare.bin"]["force_orphan_used"]) == (True, True, True, False)
    assert [rows[name]["inbound_link_count_at_trash"] for name in ("saw.bin", "planer", "\u00d5htu \U0001f33f.bin")] == [2, 12, 3]
    counts = {name: shelf.same({**TRASH, "date": name})["count"] for name in (early, late, day, "2026-11-03", "", "2026-11-0")}
    assert counts == {early: 5, late: 2, day: 1, "2026-11-03": 0, "": 8, "2026-11-0": 0}
    assert shelf.same({**TRASH, "date": None})["count"] == 8


def test_the_trash_names_what_does_not_match(shelf):
    day = f"{shelf.trash}/2026-11-01"
    kept = shelf.page("Tools/saw.md")
    asyncio.run(written(shelf.root))
    with library_scope():
        gone = store_media.on_store_thread(shelf.root, lambda: commands.op_delete(shelf.root, kept, confirm=True))
    assert gone
    asyncio.run(written(shelf.root))
    shelf.file(f"{day}/b.bin", "x")
    shelf.file(f"{day}/a.bin", "x")
    shelf.folder(f"{day}/folder")
    shelf.entry("2026-11-01", "c.bin")
    reply = shelf.same(TRASH)
    assert {f"{day}/a.bin", f"{day}/b.bin", f"{day}/folder"} <= set(reply["orphan_files"])
    assert reply["orphan_files"] == sorted(reply["orphan_files"])
    # A page that Evermatter trashed is the store's, so Python names its note alone.
    assert len(reply["orphan_sidecars"]) == 1 and reply["orphan_sidecars"][0].endswith(".meta.json"), reply
    # The next answer shows each change.
    shelf.note("2026-11-01", "a.bin")
    (shelf.root / day / "b.bin").unlink()
    after = shelf.same(TRASH)
    assert after["count"] == 2 and f"{day}/a.bin" not in after["orphan_files"] + after["orphan_sidecars"]
    # An entry whose file is gone may have its bytes in the store of originals.
    (shelf.root / day / "a.bin").unlink()
    shelf.python(TRASH)
    shelf.refused(TRASH, "name_unresolved")


#: Notes that Python reads in a way of its own, or cannot read.
ODD_NOTES = [
    "{", "[]", '"text"', b"\xff", "\ufeff{}", '{"original_path": 5}', '{"trashed_at": null}', '{"trashed_at": ["x"]}',
    '{"original_path": "\\ud800"}', '{"file_count_at_trash": "3"}', '{"file_count_at_trash": 1.5}',
    '{"inbound_link_count_at_trash": true}', '{"inbound_link_count_at_trash": " 3"}',
    '{"force_orphan_used": []}', '{"allow_curated_used": {}}', '{"force_orphan_used": NaN}',
]


def test_a_note_that_python_reads_in_a_way_of_its_own_is_left_to_python(shelf):
    day = "2026-11-01"
    shelf.entry(day, "good.bin")
    shelf.entry("2026-11-02", "fine.bin")
    for meta in ODD_NOTES:
        shelf.entry(day, "odd.bin", meta)
        shelf.refused(TRASH, "page_unported")
        # The other days are not asked for it.
        assert shelf.same({**TRASH, "date": "2026-11-02"})["count"] == 1
        # The same entry with a note that says nothing is served, so the note alone refused it.
        shelf.entry(day, "odd.bin", {})
        assert shelf.same(TRASH)["count"] == 3


def test_a_trash_entry_that_python_judges_in_another_way_is_left_to_python(shelf):
    day = f"{shelf.trash}/2026-11-01"
    shelf.entry("2026-11-01", "good.bin")
    shelf.same(TRASH)
    # The store decides which pages there are: a file that it does not hold yet is no companion.
    beside = shelf.file(f"{day}/good.bin.md", "beside")
    shelf.same(TRASH)
    (shelf.root / beside).unlink()
    # A page beside the entry may belong to it.
    shelf.page("_trash/2026-11-01/good.bin.md", "beside")
    shelf.python(TRASH)
    shelf.refused(TRASH, "page_unported")
    shelf.entry("2026-11-02", "fine.bin")
    for extra in ({"path": ""}, {"recursive": False}, {"trash_path": None}, {"date": 5}, {"limit": None}):
        shelf.refused({**TRASH, **extra}, "args_unported")
    good = {**TRASH, "date": "2026-11-02"}
    day = shelf.root / shelf.trash / "2026-11-02"
    # Python lists no file that has a second name, so the note stands alone and may speak of a stored original.
    os.link(day / "fine.bin", day / "second.bin")
    shelf.python(good)
    shelf.refused(good, "name_unresolved")
    (day / "second.bin").unlink()
    shelf.same(good)
    os.link(day / "fine.bin.meta.json", day / "other.bin")
    shelf.same(good)
    (day / "other.bin").unlink()
    # A day that is a link is no day, and neither is a trash folder.
    (shelf.root / shelf.loose).mkdir(exist_ok=True)
    day.rename(shelf.root / shelf.loose / "day")
    day.symlink_to(shelf.root / shelf.loose / "day", target_is_directory=True)
    assert shelf.same(good)["count"] == 0
    day.unlink()
    trash = shelf.root / shelf.trash
    trash.rename(shelf.root / shelf.loose / "trash")
    trash.symlink_to(shelf.root / shelf.loose / "trash", target_is_directory=True)
    shelf.refused(TRASH, "name_unresolved")


def test_the_trash_holds_folders_of_pages_and_names_of_every_spelling(shelf):
    shelf.page("Tools/Saws/a.md")
    shelf.page("Tools/Saws/deep/b.md")
    asyncio.run(written(shelf.root))
    with library_scope():
        store_media.on_store_thread(
            shelf.root, lambda: commands.op_delete(shelf.root, f"{shelf.base}Tools/Saws", confirm=True, recursive=True))
    asyncio.run(written(shelf.root))
    assert "Saws" in json.dumps(shelf.same(TRASH))
    day = "2026-11-01"
    shelf.entry(day, "caf\u00e9.bin")
    shelf.entry(day, "Case.bin")
    shelf.entry(day, "case.bin")
    # Files of the disk at the paths of pages: the store holds no such page.
    for name in ("plain.MD", "twice.md.md", "empty.md"):
        shelf.file(f"{shelf.trash}/{day}/{name}", "")
    assert shelf.same({**TRASH, "date": day})["count"] == 3
    # Python opens this name by its composed spelling, which is another file here.
    shelf.entry("2026-11-02", "cafe\u0301.bin")
    shelf.python(TRASH)
    shelf.refused({**TRASH, "date": "2026-11-02"}, "name_unresolved")
    assert shelf.same({**TRASH, "date": day})["count"] == 3


def test_nothing_held_has_a_sentence_of_its_own(shelf):
    shelf.page("Tools/a.md")
    reply = shelf.same(HELD)
    assert reply["items"] == [] and reply["outcome"].startswith("Nothing is held")
    assert shelf.same({**HELD, "limit": None}) == shelf.same({**HELD, "limit": 1}) == reply


def test_each_held_item_shows_the_file_and_the_store_as_they_are_now(shelf):
    edited = shelf.held_page("Tools/Edited \u00d5 \U0001f33f.md", at="2026-11-09T09:00:03Z")
    one = shelf.same(HELD)
    assert one["outcome"].startswith("1 file needs a choice.") and one["items"][0]["path"] == edited
    assert one["items"][0]["choices"] == [held.KEEP_MINE, held.KEEP_STORE]
    deleted = shelf.held_page("Tools/Deleted.md", None, kind="delete", at="2026-11-09T09:00:02Z")
    # Two items of one time, in the order of the store: a capital letter first.
    shelf.held_page("Tools/b.md", b"", at="2026-11-09T09:00:01Z", sha=None)
    shelf.held_page("Tools/B2.md", b"---\ntype: note\n---", at="2026-11-09T09:00:01Z")
    moved = shelf.held_page("Tools/Moved.md", at="2026-11-09T09:00:04Z", revision=1)
    alone = shelf.hold(f"{shelf.base}Tools/Alone.MD", at="2026-11-09T09:00:05Z")
    shelf.hold(f"{shelf.base}Nowhere/gone.md", at="2026-11-09T09:00:06Z", revision=2)
    reply = shelf.same(HELD)
    rows = {row["path"]: row for row in reply["items"]}
    assert [row["path"].rsplit("/", 1)[1] for row in reply["items"]] == [
        "B2.md", "b.md", "Deleted.md", edited.rsplit("/", 1)[1], "Moved.md", "Alone.MD", "gone.md"]
    assert rows[deleted]["file"] == {"exists": False, "sha256": None, "size": None}
    assert rows[moved]["choices"] == [held.KEEP_STORE] and not rows[moved]["keep_mine_possible"]
    assert rows[alone]["store"] is None and rows[alone]["keep_mine_possible"]
    assert reply["outcome"].startswith("7 files need a choice.") and not reply["truncated"]
    short = shelf.same({**HELD, "limit": 2})
    assert (short["returned"], short["total"], short["truncated"]) == (2, 7, True)
    assert short["outcome"].endswith("Showing 2 of 7.")
    assert shelf.same({**HELD, "limit": 7})["truncated"] is False
    # The person changes the file again.
    (shelf.root / edited).write_bytes(b"Later text.")
    again = {row["path"]: row for row in shelf.same(HELD)["items"]}[edited]
    assert again["file"]["sha256"] == hashlib.sha256(b"Later text.").hexdigest()
    assert again["item_version"] != rows[edited]["item_version"]


def test_a_reply_names_a_record_for_each_item_that_it_counts(shelf):
    for number in range(3):
        shelf.held_page(f"Tools/{number}.md")
    shelf.same({**HELD, "limit": 1})
    served = shelf.engine({**HELD, "limit": 1})
    assert [record["path"] for record in served.records] == [f"{shelf.base}Tools/{number}.md" for number in range(3)]


def test_held_pages_with_names_of_every_spelling(shelf):
    for number, name in enumerate(("caf\u00e9.md", "cafe\u0301 two.md", "plain.MD", "twice.md.md", "A \"quoted\" one.md")):
        path = f"{shelf.base}Tools/{name}"
        shelf.file(path, b"---\ntype: note\n---" if number else b"")
        shelf.hold(path, revision=None, sha=None)
    served = shelf.same(HELD)
    assert served["total"] == 5 and all(row["file"]["exists"] for row in served["items"])


def test_a_held_file_above_the_size_limit_cannot_be_resolved(shelf):
    small = shelf.held_page("Tools/small.md", at="2026-11-09T09:00:09Z")
    for number, more in enumerate((0, 1, 2)):
        path = shelf.held_page(f"Tools/{number}.md")
        with (shelf.root / path).open("r+b") as file:
            file.truncate(projector.HELD_BODY_LIMIT + more)
    reply = shelf.same(HELD)
    assert [row["resolvable"] for row in reply["items"]] == [True, False, False, True]
    assert reply["items"][1]["choices"] == [] and "2 held items cannot be resolved here." in reply["outcome"]
    late = shelf.engine(HELD, budget_ms=lambda _budget: 610)
    assert (late.status, late.reason, late.reply) == ("not_served", "deadline", None)
    (shelf.root / f"{shelf.base}Tools/2.md").write_bytes(b"small")
    assert "1 held item cannot be resolved here." in shelf.same(HELD)["outcome"]
    assert small


def test_a_held_item_that_python_judges_in_another_way_is_left_to_python(shelf):
    page = shelf.held_page("Tools/a.md")
    shelf.same(HELD)
    for limit in (0, -1, held_operation._MAX_LIMIT + 1):  # noqa: SLF001
        shelf.fails({**HELD, "limit": limit}, "limit", "args_unported")
    for extra in ({"limit": "5"}, {"limit": True}, {"limit": 5.0}, {"path": None}, {"state": "open"}, {"query": ""}):
        shelf.refused({**HELD, **extra}, "args_unported")
    file = shelf.root / page
    mark = read_engine_lists_state.lists_frame_state()["held"]["relations_mark"].encode()
    for text in (b"x\n" + mark + b" sha256=0 -->\n", b"x" * (2**16 - 5) + mark):
        file.write_bytes(text)
        shelf.python(HELD)
        shelf.refused(HELD, "page_unported")
    file.write_bytes(b"plain")
    shelf.same(HELD)
    second = shelf.root / shelf.loose / "second.md"
    second.parent.mkdir(exist_ok=True)
    os.link(file, second)
    shelf.refused(HELD, "name_unresolved")
    second.unlink()
    shelf.same(HELD)
    file.unlink()
    file.symlink_to(shelf.root / shelf.loose)
    assert "unreadable" in shelf.python(HELD)["items"][0]["file"]
    shelf.refused(HELD, "name_unresolved")
    file.unlink()
    file.mkdir()
    shelf.refused(HELD, "name_unresolved")
    file.rmdir()
    shelf.same(HELD)
    binary = shelf.hold(f"{shelf.base}Tools/plan.png", at="2026-11-10T09:00:00Z")
    assert not shelf.python(HELD)["items"][1]["resolvable"]
    shelf.refused(HELD, "page_unported")
    shelf.store(lambda tx: tx.execute("DELETE FROM store_held WHERE path = ?", (binary,)))
    shelf.hold(f"{page}.relations.yaml", at="2026-11-10T09:00:00Z")
    shelf.refused(HELD, "page_unported")


def test_a_held_page_beside_another_spelling_of_its_name(shelf):
    """On a disk that keeps case the two are two files. A link that joins them is Python's to judge."""
    page = shelf.held_page("Tools/Case.md")
    twin = shelf.page("Tools/other.md")
    asyncio.run(written(shelf.root))
    other = f"{shelf.base}Tools/case.md"
    key = shelf.store(lambda tx: tx.execute("SELECT path_key FROM store_path_keys WHERE path = ?", (page,)).fetchone()[0])
    shelf.store(lambda tx: tx.execute("UPDATE store_path_keys SET path = ?, path_key = ? WHERE path = ?", (other, key, twin)))
    shelf.same(HELD)
    (shelf.root / other).write_bytes(b"another file")
    shelf.same(HELD)
    (shelf.root / other).unlink()
    (shelf.root / other).symlink_to(shelf.root / page)
    assert "shares one file" in shelf.python(HELD)["outcome"]
    shelf.refused(HELD, "name_unresolved")


def test_the_state_holds_what_pythons_own_answer_is_made_by():
    state = read_engine_lists_state.lists_frame_state()
    assert state == json.loads(json.dumps(state)) and list(state) == ["trash", "held"]
    assert (state["trash"]["folder"], state["trash"]["note"]) == (list_trash.TRASH_SUBPATH, list_trash.METADATA_SUFFIX)
    assert state["held"]["too_large"] == held.LARGE_BLOCK and state["held"]["choices"] == list(held.CHOICES)
    source = Path(held_operation.__file__).read_text()
    assert state["held"]["nothing"] in source


def test_a_list_without_its_state_is_a_bad_frame(shelf):
    shelf.page("Tools/a.md")
    shelf.same(TRASH)
    for args in (TRASH, HELD):
        for change in (lambda state: {"browse": state["browse"]},
                       lambda state: {**state, "lists": {**state["lists"], "more": 1}}):
            torn = shelf.engine(args, change=change)
            assert (torn.status, torn.reason) == ("error", "bad_frame")

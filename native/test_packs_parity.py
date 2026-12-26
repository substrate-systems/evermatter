"""Ask which domain packs a vault has through Python and through the built read engine, and compare the replies.

Python is the oracle: the engine gives the same reply byte for byte, or it refuses by a name and Python answers. Each
test on a vault runs on one with a managed folder and on one without.

``PYTHONPATH=tests pytest -p conftest native/test_packs_parity.py``
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import string
import subprocess
import threading
import time
import unicodedata
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from anyio.from_thread import start_blocking_portal
from domain_pack_support import edited, files_of, zipped
from fastmcp import Client
from test_hunt_Q1 import mounted
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import engine_read, save, store_vault

from evermatter import init, kbdir, read_engine_client
from evermatter import server as server_module
from evermatter.cli_ops import OpError
from evermatter.domain_packs import HOLD_REVIEW_CATEGORY, held, mapped, operations, record, source
from evermatter.domain_packs import format as pack_format
from evermatter.domain_packs.errors import PackError
from evermatter.governance import egress
from evermatter.governance.principal import (
    RequestPrincipal,
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.read_engine_packs_state import packs_frame_state

pytestmark = pytest.mark.timeout(400)

def document(pack: str, version: str = "1.0.0", state: str = record.INSTALLED, **more) -> dict:
    """A pack as a record holds it, with an empty plan."""
    return {"id": pack, "version": version, "state": state, "plan_id": "p" * 64, "plan": {"parts": []}, "capabilities": [],
            "source": record.source_rel(pack, version), "parts": {}, **more}


def part(name: str, kind: str = "collection", disposition: str = record.CREATED, **more) -> dict:
    return {"id": name, "kind": kind, "disposition": disposition, "target": f"Records/{name}/_collection.md", **more}


def digest_of(files: dict[str, bytes]) -> str:
    """The digest of a pack, also of one that is not valid (`format._digest`)."""
    listed = "".join(f"{name}\0{hashlib.sha256(files[name]).hexdigest()}\n" for name in sorted(files))
    return hashlib.sha256(listed.encode()).hexdigest()


class Shelf:
    """One vault with packs, and one question put to Python and to the engine."""

    def __init__(self, root: Path, client: Path, monkeypatch) -> None:
        self.root, self.monkeypatch = root, monkeypatch
        self.socket = client
        self.client = read_engine_client.ReadEngineClient(client, **PATIENT)
        self.client.reopen_store(1)
        #: How many replies of each kind the engine gave.
        self.served = {}

    def write(self, pack: str, raw: bytes | dict, *, key: str | None = None) -> Path:
        """The record of `pack`, from its document or from any bytes."""
        path = self.root / record._relative(key or record.record_key(pack))  # noqa: SLF001
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(raw, dict):
            raw = json.dumps({"record_version": 1, "pack": raw}, ensure_ascii=False, sort_keys=True).encode() + b"\n"
        path.write_bytes(raw)
        return path

    def keep(self, files: dict[str, bytes], raw: bytes | None = None, *, pack: str = "reading-list", version: str = "1.0.0",
             **more) -> Path:
        """An installed pack whose kept archive holds `files`, or is `raw`. The record confirms the digest of `files`."""
        plan = {"parts": [], "source_digest": digest_of(files)}
        self.write(pack, document(pack, version, **{"plan": plan, **more}))
        path = self.root / record.source_rel(pack, version)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(source.zip_bytes(files) if raw is None else raw)
        return path

    def checked(self, files: dict[str, bytes], raw: bytes | None = None) -> bool:
        """Whether the engine reads the pack. It must then answer as Python does, and Python must read the pack too."""
        self.keep(files, raw)
        args = {"what": "check", "pack": "reading-list"}
        served = self.engine(args)
        if served.status != "served":
            assert (served.status, served.reason) == ("not_served", "page_unported"), served
            return False
        assert json.dumps(served.reply, ensure_ascii=False) == json.dumps(self.python(args), ensure_ascii=False)
        self.served["check"] = self.served.get("check", 0) + 1
        return True

    def readable(self, files: dict[str, bytes], raw: bytes | None = None) -> bool:
        """Whether Python reads the pack."""
        self.keep(files, raw)
        try:
            self.python({"what": "check", "pack": "reading-list"})
        except PackError:
            return False
        return True

    def python(self, args: dict) -> dict:
        args = dict(args)
        with library_scope():
            what = args.pop("what")
            if what == "list":
                return operations.run(self.root, "list", **args)
            if what == "check":
                entry = record.read(self.root, args["pack"]).installed()
                pack = source.read_kept_version(self.root, entry, args.get("version") or entry.version)
                parts = [{"id": part.id, "kind": part.kind, "file": part.file, "path": part.path, "registry": part.registry,
                          "depends_on": list(part.depends_on)} for part in pack.parts]
                return {"id": pack.id, "version": pack.version, "digest": pack.digest, "parts": parts}
            found, status, after = held.review_page(self.root, **args)
            return {"findings": [finding.as_dict() for finding in found], "status": status, "next": after}

    def engine(self, args: dict, packs=dict, vault=dict, **frame) -> read_engine_client.EngineReply:
        def state(sent: dict) -> dict:
            read = sent["read"] | {"vault": vault(sent["read"]["vault"])}
            return {"read": read, "packs": packs(packs_frame_state())}

        with library_scope():
            return engine_read(self.client, self.root, args, op="packs", **({"state": state} | frame))

    def same(self, what: str, **args) -> dict:
        """Python's reply, which the engine must serve byte for byte."""
        args = {"what": what, **args}
        oracle, served = self.python(args), self.engine(args)
        assert (served.status, served.reason, served.intents) == ("served", None, []), (args, oracle)
        assert json.dumps(served.reply, ensure_ascii=False) == json.dumps(oracle, ensure_ascii=False), args
        self.door(served)
        self.served[what] = self.served.get(what, 0) + 1
        return oracle

    def door(self, served: read_engine_client.EngineReply) -> None:
        """The reply names each file of packs that it rests on, which only the owner may read."""
        paths = [item["path"] for item in served.records]
        for path in paths:
            if record.is_pack_state_path(path):
                assert egress._pack_state_permitted(self.root, path, owner_principal(surface="mcp"))  # noqa: SLF001
                assert not egress._pack_state_permitted(  # noqa: SLF001
                    self.root, path, RequestPrincipal(audience_id="external", surface="mcp"))
        text = json.dumps(served.reply)
        for finding in served.reply.get("findings", []):
            assert finding["path"] in paths or finding["path"] == "None"
        assert ("Restore" not in text) or any(path in text for path in paths)

    def refused(self, reason: str, what: str, args: dict | None = None, **frame) -> None:
        served = self.engine({"what": what, **(args or {})}, **frame)
        status = "error" if reason == "bad_frame" else "not_served"
        assert (served.status, served.reason, served.reply) == (status, reason, None), (what, args)

    def walk(self, what: str, **args) -> list[dict]:
        """Every page of a question, each compared, by where the page before ended."""
        ahead, name = {"list": ("next_cursor", "cursor"), "held": ("next", "continuation")}[what]
        pages = [self.same(what, **args)]
        while pages[-1][ahead] is not None:
            pages.append(self.same(what, **{**args, name: pages[-1][ahead]}))
        return pages


@pytest.fixture(params=[kbdir.Layout.NESTED, kbdir.Layout.ROOT], ids=["nested", "root"])
def shelf(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", request.param)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        # Only a running service writes to the store, so one runs beside the test.
        with start_blocking_portal() as portal:
            with portal.wrap_async_context_manager(Client(server_module.build_server(require_auth=False))):
                shelf = Shelf(root, engine[1], monkeypatch)
                # The service opens the store to the engine with its first write.
                save(root, kbdir.managed_join("Notes/Plane.md"), "---\ntype: note\ntitle: Plane\n---\n\nA jack plane.\n")
                until = time.monotonic() + 60
                while shelf.engine({"what": "list"}).reason == "store_closed":
                    assert time.monotonic() < until, "the store never opened"
                    time.sleep(0.05)
                yield shelf


def test_a_list_has_each_pack_in_the_order_of_its_hash_page_by_page(shelf):
    empty = shelf.same("list")
    assert (empty["packs"], empty["next_cursor"]) == ([], None)
    shelf.write("tool-shelf", document("tool-shelf"))
    assert [pack["id"] for pack in shelf.same("list")["packs"]] == ["tool-shelf"]
    names = {f"plant-bed-{number:02}" for number in range(1, 16)} | {"tool-shelf"}
    for name in names:
        shelf.write(name, document(name))
    (whole,) = shelf.walk("list")
    assert [pack["id"] for pack in whole["packs"]] == sorted(names, key=record.record_key) != sorted(names)
    # One more, whose hash is the last, only makes a next page.
    last = next(name for name in (f"book-{number}" for number in range(999))
                if record.record_key(name) > max(map(record.record_key, names)))
    shelf.write(last, document(last))
    first, second = shelf.walk("list")
    assert len(first["packs"]) == 16 and first["next_cursor"] == record.record_key(last)
    assert [pack["id"] for pack in second["packs"]] == [last]
    # A cursor need not be the hash of a record.
    for cursor in ("0" * 64, "f" * 64, record.record_key("plant-bed-07")[:40] + "0" * 24):
        shelf.walk("list", cursor=cursor)
    # A page whose records cannot be read has no packs, and another one follows.
    for name in names:
        shelf.write(name, b"{")
    first, second = shelf.walk("list")
    assert first["packs"] == [] and len(first["warnings"]) == 16 and first["next_cursor"]
    assert first["outcome"].startswith("Some pack records could not be read. Call")
    assert second["warnings"] == []
    shelf.write(last, b"{")
    assert shelf.walk("list")[1]["outcome"] == "Some installed packs could not be read."
    assert shelf.served["list"] == 13


def confirmed(pack: str, state: str, *, action: str = "create", **more) -> dict:
    """A pack whose plan the owner confirmed, as an install that is under way leaves it."""
    plan = {"strategy": "install", "source_digest": "a" * 64, "observed_digest": "b" * 64, "resolutions": {"hammers": {"map": "x"}},
            "parts": [{"id": "hammers", "kind": "collection", "action": action, "target": None, "page": "Tools/Hämmer 🔨\x7f.md",
                       "adds": ["weight"], "ratio": 1.5e-7, "count": 12345678901234567890}]}
    return document(pack, state=state, plan=plan, plan_id=record.plan_fingerprint(plan), creation_ids={"hammers": "one"}, **more)


def test_each_state_of_a_pack_and_each_broken_record_reads_as_python_reads_it(shelf):
    for state in record.STATES:
        shelf.write(state, confirmed(state, state))
    shelf.write("waiting", confirmed("waiting", record.INSTALLED, switch_pending="install"))
    shelf.write("odd-switch", document("odd-switch", switch_pending=[0]))
    shelf.write("no-switch", document("no-switch", switch_pending=""))
    shelf.write("half-in", document("half-in", state=record.DISABLED, dropped="install"))
    shelf.write("half-up", document("half-up", version="2.0.0-õ", dropped="upgrade", switch_pending="disable"))
    listed = {pack["id"]: pack for pack in shelf.same("list")["packs"]}
    assert len(listed) == 9 and {pack["state"] for pack in listed.values()} == set(record.STATES)
    assert listed["waiting"]["switch_pending"] is listed["odd-switch"]["switch_pending"] is True
    assert "switch_pending" not in listed["no-switch"] and listed["half-in"]["incomplete"] == "install"

    good = json.dumps({"record_version": 1, "pack": document("broken")}).encode()
    changed = confirmed("broken", record.INSTALLED)
    changed["plan"]["strategy"] = "other"
    broken = {
        "cut short": good[:-9],
        "empty": b"",
        "no json": b"tools: [hammer]",
        "cut in a character": '{"pack": "õ'.encode()[:-1],
        "a list": b"[]",
        "another form": good.replace(b'"record_version": 1', b'"record_version": 2'),
        "no form": good.replace(b'"record_version"', b'"version"'),
        "no pack": b'{"record_version": 1}',
        "another plan": json.dumps({"record_version": 1, "pack": changed}).encode(),
        "unknown state": good.replace(b'"installed"', b'"resting"'),
    }
    for name, raw in broken.items():
        shelf.write("broken", raw)
        listing = shelf.same("list")
        assert len(listing["warnings"]) == 1 and len(listing["packs"]) == 9, name
    # The hash of the id is the name of the file.
    shelf.write("broken", good.replace(b'"id": "broken"', b'"id": "another"'))
    assert len(shelf.same("list")["warnings"]) == 1
    readable = {
        "no line end": good,
        "other line ends": good.replace(b", ", b",\r\n") + b"\r\n",
        "a float form": good.replace(b'"record_version": 1', b'"record_version": 1.0'),
        "a true form": good.replace(b'"record_version": 1', b'"record_version": true'),
        "a key twice": good.replace(b'"record_version": 1', b'"record_version": 7, "record_version": 1'),
    }
    for name, raw in readable.items():
        shelf.write("broken", raw)
        assert len(shelf.same("list")["packs"]) == 10, name
    unsure = {
        "a mark": b"\xef\xbb\xbf" + good,
        "wide": good.decode().encode("utf-16"),
        "no number": good.replace(b'"parts": []', b'"parts": [], "more": NaN'),
        "half a character": good.replace(b'"parts": []', b'"parts": [], "more": "\\ud800"'),
    }
    for name, raw in unsure.items():
        assert raw != good, name
        shelf.write("broken", raw)
        shelf.refused("page_unported", "list")


def test_only_the_names_of_records_are_read(shelf):
    path = shelf.write("tool-shelf", document("tool-shelf"))
    top = shelf.root / record.directory()
    for name in ("notes.txt", "A1", "abc", "é1", "a"):
        (top / name).mkdir()
    for name in ("README.md", path.name.upper(), path.name + "\n", path.name[1:], "x" + path.name[1:], f"{path.stem}.JSON"):
        (path.parent / name).write_bytes(b"{")
    (path.parent.parent / "note.md").write_text("A note beside the folders.")
    os.mkdir(os.fsencode(top) + b"/\xff1")
    assert [pack["id"] for pack in shelf.same("list")["packs"]] == ["tool-shelf"]
    shelf.same("held")
    # The folder of the records in another letter case or in another form is another folder.
    other = top.with_name("Installed")
    top.rename(other)
    assert shelf.same("list")["packs"] == []
    other.rename(top)
    # A file in the place of a folder: a list is an error in Python, and the review says that it does not know.
    free = next(name for name in (f"{number:02x}" for number in range(256)) if not (top / name).exists())
    (top / free).write_bytes(b"")
    shelf.refused("page_unported", "list")
    assert shelf.same("held") == {"findings": [], "status": "unknown", "next": None}
    # Python opens no folder after the first seventeen names, so a wrong one there changes nothing.
    (top / free).unlink()
    for number in range(40):
        shelf.write(f"plant-{number}", document(f"plant-{number}"))
    last = max(entry.name for entry in top.iterdir() if len(entry.name) == 2 and entry.name.isascii())
    (top / last).rename(top / "kept")
    (top / last).write_bytes(b"")
    first = shelf.same("list")
    assert len(first["packs"]) == 16
    shelf.refused("page_unported", "list", {"cursor": last + "f" * 62})


HOLDS = {
    "edited": part("edited", held={"reason": "edited_by_you", "proposed": {"z": 1, "a": {"y": [1.5e-7, None], "b": "õ"}}}),
    "deleted": part("deleted", "skill", held={"reason": "deleted_by_you"}, target="Skills/deleted/SKILL.md", base_version="0.9.0"),
    "mapped-skill": part("mapped-skill", "skill", record.MAPPED, held={"reason": "mapped_part_changed", "note": "It differs."}),
    "mapped-books": part("mapped-books", disposition=record.MAPPED, held={"reason": "mapped_part_changed"}, base_version="1.0.0"),
    "blocking": part("blocking", disposition=record.MAPPED, held={
        "reason": mapped.BLOCKING, "differences": [{"key": "pages:missing"}], "blocking": ["pages:missing", "title:required"]}),
    "blocking-unnamed": part("blocking-unnamed", disposition=record.MAPPED, held={"reason": mapped.BLOCKING, "differences": [1]}),
    "unverified": part("unverified", disposition=record.MAPPED, held={"reason": mapped.BLOCKING, "differences": []}),
    "refused": part("refused", held={"reason": "revise_refused", "note": ["a", 2]}, base_version=""),
    "new": part("new", held={"reason": "needs_new_collection"}, base_hash="x"),
    "held": part("held", held={"reason": "collection_held", "blocking": None}),
    "no-reason": part("no-reason", held={}, target=None),
    "empty-reason": part("empty-reason", "skill", held={"reason": "", "note": ""}, target=None),
    "own": part("own", "skill", record.MAPPED, held={"reason": "own_words\u2028\x01"}),
    "in-plan": part("in-plan", held={"reason": "edited_by_you"}),
    "skipped": part("skipped", disposition=record.SKIPPED, target=None),
}


def test_each_kind_of_hold_is_shown_as_python_shows_it(shelf):
    assert shelf.same("held") == {"findings": [], "status": None, "next": None}
    shelf.write("reading-list", document("reading-list", parts={"books": part("books"), "loose": part("loose", held=None)}))
    assert shelf.same("held")["findings"] == []
    planned = [{"id": "in-plan", "kind": "collection", "action": "hold", "target": None, "page": "Records/Garden plan.md"},
               {"id": "edited", "kind": "collection", "action": "hold", "target": None, "page": ""}]
    shelf.write("garden", document("garden", parts=HOLDS, plan={"parts": planned}))
    whole = shelf.same("held")
    findings = {finding["meta"]["part"]: finding for finding in whole["findings"]}
    assert list(findings) == sorted(set(HOLDS) - {"skipped"}) and whole["status"] is None
    assert findings["in-plan"]["path"] == "Records/Garden plan.md" and findings["no-reason"]["path"] == "None"
    assert list(findings["edited"]["meta"]["proposed"]) == ["a", "z"], "the writer sorts the keys of a record"
    assert {finding["category"] for finding in findings.values()} == {HOLD_REVIEW_CATEGORY}
    # A record that a hand wrote keeps its own order, in the reply but not in the hash.
    raw = json.dumps({"record_version": 1, "pack": document("garden", parts=HOLDS)}).encode()
    shelf.write("garden", raw)
    again = {finding["meta"]["part"]: finding for finding in shelf.same("held")["findings"]}
    assert list(again["edited"]["meta"]["proposed"]) == ["z", "a"]
    assert again["edited"]["meta"]["signal_version"] == findings["edited"]["meta"]["signal_version"]
    # The word of an answer inside an id changes with the answer, as in Python.
    odd = part("take_pack", "skill", record.MAPPED, held={"reason": "mapped_part_changed"})
    shelf.write("reading-list", document("reading-list", parts={"take_pack": odd}))
    assert '{"keep_mine"' in json.dumps(shelf.same("held")).replace("\\", "")
    shelf.write("reading-list", document("reading-list"))
    # One at a time, and by twos, across packs.
    shelf.write("tool-shelf", document("tool-shelf", parts={"saws": part("saws", held={"reason": "edited_by_you"})}))
    for limit in (1, 2, 15, 16):
        pages = shelf.walk("held", limit=limit)
        assert sum(len(page["findings"]) for page in pages) == len(HOLDS), limit
        assert all(page["status"] == "partial" for page in pages[1:])
    # A page that ended before a pack or a part that is gone since then goes on with what comes after it.
    after = shelf.same("held", limit=1)["next"]
    (shelf.root / record._relative(after.partition("/")[0])).unlink()  # noqa: SLF001
    assert shelf.same("held", continuation=after)["status"] == "partial"
    shelf.same("held", continuation="0" * 64)
    shelf.same("held", continuation=f"{'0' * 64}/books")


def test_a_review_that_cannot_read_all_says_so_and_keeps_what_it_found(shelf):
    hold = {"reason": "edited_by_you"}
    good = {"axes": part("axes", held=hold), "saws": part("saws", held=hold)}
    shelf.write("tool-shelf", document("tool-shelf", parts=good))
    assert len(shelf.same("held")["findings"]) == 2
    for name, more, shown in [
        ("no mapping", {"parts": []}, 0),
        ("a part that is a list", {"parts": {**good, "chisels": []}}, 1),
        ("a hold that is a word", {"parts": {**good, "chisels": part("chisels", held="yes")}}, 1),
        ("a part without a kind", {"parts": {**good, "chisels": {"id": "chisels", "disposition": "created", "held": hold}}}, 1),
        ("paths that are no text", {"parts": {**good, "chisels": part("chisels", held=hold, base_skill_paths={"a": 1})}}, 1),
        ("a collection without a page", {"parts": {**good, "chisels": part("chisels", held=hold, base_collections={"a": {"id": "x"}})}}, 1),
        ("a field that no record has", {"parts": good, "colour": "red"}, 0),
    ]:
        shelf.write("tool-shelf", document("tool-shelf", **more))
        answer = shelf.same("held")
        assert (len(answer["findings"]), answer["status"]) == (shown, "unknown"), name
    # A field that no part has, and a broken part that no hold leads to, are no errors.
    shelf.write("tool-shelf", document("tool-shelf", parts={**good, "chisels": {"kind": 1}, "x": part("x", held=hold, colour="red")}))
    assert shelf.same("held")["status"] is None
    shelf.write("plants", b"{")
    assert shelf.same("held")["status"] == "unknown"
    # A full page after a record that cannot be read does not know either.
    for number in range(40):
        name = f"book-{number}"
        shelf.write(name, document(name, parts={"shelf": part("shelf", held=hold)}))
    assert {page["status"] for page in shelf.walk("held", limit=3)} <= {"partial", "unknown"}
    assert shelf.same("held")["next"] is not None
    # What Python turns into text by its own rules is left to it.
    for change in ({"id": 5}, {"base_version": 1.5}, {"target": ["a"]}, {"kind": None}, {"held": {"reason": 4}},
                   {"held": {"proposed": 2**70}}, {"held": {"reason": mapped.BLOCKING, "differences": [1], "blocking": [1]}}):
        shelf.write("tool-shelf", document("tool-shelf", parts={"axes": part("axes") | {"held": hold} | change}))
        shelf.refused("page_unported", "held", {"continuation": record.record_key("tool-shelf")})


@pytest.mark.parametrize("what", ["list", "held", "check"])
def test_what_the_engine_does_not_decide_is_left_to_python(shelf, what):
    parts = {"books": part("books", held={"reason": "edited_by_you"})}
    archive = shelf.keep(files_of(), parts=parts)
    path = shelf.root / record.record_rel("reading-list")
    args = {"pack": "reading-list"} if what == "check" else {}
    shelf.same(what, **args)
    shelf.refused("not_owner", what, args, principal=lambda sent: sent | {"is_owner": False})
    shelf.refused("connector_boundary", what, args, principal=lambda sent: sent | {"unrestricted": False})
    shelf.refused("governance", what, args, vault=lambda sent: sent | {"policy_empty": False})
    shelf.refused("file_mode", what, args, vault=lambda sent: sent | {"store_mode": False})
    shelf.refused("held_fs", what, args, vault=lambda sent: sent | {"held_fs": False})
    shelf.refused("vault_layout", what, args, vault=lambda sent: sent | {"custody": True})
    shelf.refused("bad_frame", what, args, packs=lambda sent: sent | {"more": 1})
    shelf.refused("bad_frame", what, args, state=lambda sent: sent)
    shelf.refused("deadline", what, args, budget_ms=lambda _: 0)
    shelf.refused("args_unported", what, args | {"more": 1})
    shelf.refused("args_unported", "preview")
    shelf.refused("args_unported", "context", {"ref": "evermatter://review/pack/reading-list/books"})
    if what != "check":
        name = {"list": "cursor", "held": "continuation"}[what]
        for bad in ("", "x", "F" * 64, "0" * 63, "0" * 64 + "\n", "0" * 64 + "/A"):
            with pytest.raises((PackError, ValueError, OpError)):
                shelf.python({"what": what, name: bad})
            shelf.refused("args_unported", what, {name: bad})
    # Another caller gets no hold from Python either, and none of the three from the engine.
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        assert held.review_page(shelf.root) == ([], None, None)
        served = engine_read(shelf.client, shelf.root, {"what": what, **args}, op="packs",
                             state=lambda sent: sent | {"packs": packs_frame_state()})
        assert (served.status, served.reason) == ("not_served", "not_owner")

    tombstones = shelf.root / kbdir.managed_join("_Governance/tombstones")
    tombstones.mkdir(parents=True)
    shelf.refused("governance", what, args)
    tombstones.rmdir()

    for target in (path, archive) if what == "check" else (path,):
        # A file with two names, a link, a link on the way, and a pipe.
        twin = target.with_name("twin")
        twin.hardlink_to(target)
        shelf.refused("page_unported", what, args)
        twin.unlink()
        shelf.same(what, **args)
        target.rename(twin)
        target.symlink_to(twin)
        shelf.refused("page_unported", what, args)
        target.unlink()
        os.mkfifo(target)
        shelf.refused("page_unported", what, args)
        target.unlink()
        twin.rename(target)
        folder = target.parent
        folder.rename(folder.with_name("kept"))
        folder.symlink_to(folder.with_name("kept"))
        shelf.refused("page_unported", what, args)
        folder.unlink()
        folder.with_name("kept").rename(folder)
    assert shelf.same(what, **args)


def test_a_mount_is_left_to_python(shelf, request):
    archive = shelf.keep(files_of())
    shelf.same("check", pack="reading-list")
    if not mounted(request):
        return
    for folder, whats in ((shelf.root / record.directory(), ("list", "held", "check")), (archive.parent, ("check",))):
        subprocess.run(["mount", "--bind", folder, folder], check=True)
        try:
            for what in whats:
                shelf.refused("page_unported", what, {"pack": "reading-list"} if what == "check" else {})
        finally:
            subprocess.run(["umount", folder], check=True)


def test_a_call_ends_at_its_time_and_at_a_policy_that_comes_while_it_runs(shelf, engine):  # noqa: F811
    hold = {"reason": "edited_by_you"}
    for number in range(16):
        name = f"book-{number}"
        shelf.write(name, document(name, parts={f"part-{at:03}": part(f"part-{at:03}", held=hold) for at in range(150)}))
    looks = engine[1].with_name("looks")
    for what, some in (("list", 20), ("held", 200)):
        shelf.same(what)
        looks.write_text(str(some))
        shelf.refused("deadline", what)
        looks.unlink()
    # Each call looks for a policy when it begins and again when it is done. Only one that came in between counts.
    policy = shelf.root / kbdir.managed_join("_Governance/policy.yaml")
    policy.parent.mkdir(exist_ok=True)
    landed, took = 0, 0.0
    for _ in range(3):
        started = time.monotonic()
        assert shelf.engine({"what": "held"}).status == "served"
        took = max(took, time.monotonic() - started)
    for attempt in range(40):
        timer = threading.Timer(took * (attempt % 10) / 10, policy.write_text, ["x: 1\n"])
        timer.start()
        served = shelf.engine({"what": "held"})
        timer.join()
        policy.unlink()
        if served.status != "served":
            assert served.reason == "governance"
            landed += 1
    assert landed, "no policy landed in a call"


def test_the_state_holds_what_pythons_own_answer_is_made_by(shelf):
    state = packs_frame_state()
    assert record.record_rel("tool-shelf").startswith(f"{state['records']}/")
    assert held.reference({"pack": "a", "part": "b"}) == f"{state['reference']}a/b"
    assert state["category"] == held.CATEGORY
    shelf.write("a", document("a") | {field: {} for field in state["record_fields"] if field in ("completed", "taking")})
    assert shelf.same("list")["packs"]
    assert unicodedata.is_normalized("NFC", state["records"])


def with_front(name: str, line: str) -> dict[str, bytes]:
    """The first pack with one more line in the header of a file."""
    return edited(files_of(), name, "---\n", f"---\n{line}\n")


BOOKS, SESSIONS, READING, RELATIONS = (
    "collections/books.md", "collections/sessions.md", "skills/reading/SKILL.md", "vocabulary/relations.yaml")
DECLARED = "  - {id: relations, kind: vocabulary, registry: relations, file: vocabulary/relations.yaml}"
SKILL = b"---\nname: other\ndescription: Another skill.\n---\n"


def also(files: dict[str, bytes], part: str, **more: bytes) -> dict[str, bytes]:
    """`files` with one more declared part and its files, named without the slashes."""
    named = {name.replace("__", "/"): content for name, content in more.items()}
    return {**edited(files, "pack.yaml", DECLARED, f"{DECLARED}\n  - {{{part}}}"), **named}


def ended(text: str) -> dict[str, bytes]:
    """The first pack with more text at the end of its skill."""
    files = files_of()
    return {**files, READING: files[READING] + text.encode()}


def test_each_kept_version_of_a_pack_is_checked_as_python_reads_it(shelf):
    first, second = files_of("v1"), files_of("v2")
    shelf.refused("name_unresolved", "check", {"pack": "reading-list"})
    shelf.keep(first)
    shown = shelf.same("check", pack="reading-list")
    assert shown["digest"] == digest_of(first) == pack_format.parse(first).digest
    assert [(part["id"], part["depends_on"]) for part in shown["parts"]][:2] == [
        ("books", ["sessions", "opinions"]), ("sessions", ["books", "reading"])]
    assert shelf.same("check", pack="reading-list", version="1.0.0") == shown
    # An upgrade keeps the archive of the version before it.
    version = pack_format.parse(second).version
    shelf.keep(second, version=version, earlier_sources={"1.0.0": digest_of(first)})
    assert shelf.same("check", pack="reading-list")["version"] == version
    assert shelf.same("check", pack="reading-list", version="1.0.0") == shown
    # An archive that nothing confirms, another one than the confirmed, one that is gone, and one at another place.
    args = {"pack": "reading-list"}
    shelf.refused("page_unported", "check", args | {"version": "3.0.0"})
    for more, raw in (({"plan": {"parts": []}}, None), ({}, source.zip_bytes(second)), ({}, b""),
                      ({"parts": {"books": []}}, None), ({"colour": "red"}, None)):
        shelf.keep(first, raw, **more)
        with pytest.raises(PackError):
            shelf.python({"what": "check", **args})
        shelf.refused("page_unported", "check", args)
    shelf.keep(first, source=record.source_rel("another", "1.0.0"))
    shelf.refused("page_unported", "check", args)
    shelf.keep(first).unlink()
    shelf.refused("page_unported", "check", args)
    shelf.write("reading-list", b"{")
    shelf.refused("page_unported", "check", args)
    assert shelf.served["check"] == 4


#: Packs that Python reads and the engine must read too.
READ = {
    "no line end": {**files_of(), READING: files_of()[READING].rstrip(b"\n")},
    "only a header": {**files_of(), READING: SKILL},
    "a header without a line end": {**files_of(), READING: SKILL.rstrip(b"\n")},
    "an empty readme": {**files_of(), "README.md": b""},
    "no readme": {name: content for name, content in files_of().items() if name != "README.md"},
    "a long title": edited(files_of(), "pack.yaml", "title: Reading list", f"title: {'x' * 80}"),
    "an odd version": edited(files_of(), "pack.yaml", "version: 1.0.0", "version: 0.2.3-01beta.0+build.001"),
    "a link outside the pack": edited(files_of(), READING, "[[@books]]", "[[Notes/Elsewhere#Part|there]]"),
    "a link in code": ended("\n`[[@gone]]`\n\n```\n[[Records/Reading/Books]]\n```\n"),
    "a link that is no symbol": ended("\n[[@Gone]] [[@ books]] [[]] [[a\n"),
    "symbols in a header": with_front(BOOKS, "note: 'See [[@reading|how]] and [[@sessions]].'"),
    "no capabilities": {**files_of(), "pack.yaml": files_of()["pack.yaml"].partition(b"capabilities:")[0]},
    "a second skill": also(files_of(), "id: other, kind: skill, file: skills/other/SKILL.md, path: Skills/Other", skills__other__SKILL__md=b"")
    | {"skills/other/SKILL.md": SKILL},
    "a status": with_front(READING, "status: active"),
    "no status": with_front(READING, "status: null"),
    "typed values": with_front(BOOKS, "typed: [yes, 1_000, 0o7, 2026-01-02, 1.5e+3, ~, 'yes']\nclock: 1:30"),
}
READ["a second skill"].pop("skills/other/SKILL/md")

#: Packs with one broken rule each, which Python refuses.
BROKEN = {
    "no pack.yaml": {name: content for name, content in files_of().items() if name != "pack.yaml"},
    "an unknown key": edited(files_of(), "pack.yaml", "title: Reading list", "title: Reading list\nrequires: [x]"),
    "no version": edited(files_of(), "pack.yaml", "version: 1.0.0\n", ""),
    "another format": edited(files_of(), "pack.yaml", "pack_format: 1", "pack_format: 2"),
    "a true format": edited(files_of(), "pack.yaml", "pack_format: 1", "pack_format: true"),
    "a number as version": edited(files_of(), "pack.yaml", "version: 1.0.0", "version: 1.0"),
    "a zero in front": edited(files_of(), "pack.yaml", "version: 1.0.0", "version: 1.0.0-01"),
    "an id with a space": edited(files_of(), "pack.yaml", "id: reading-list", "id: Reading list"),
    "an id with spaces around": edited(files_of(), "pack.yaml", "id: reading-list", "id: ' reading-list '"),
    "a title of two lines": edited(files_of(), "pack.yaml", "title: Reading list", 'title: "Reading\\nlist"'),
    "a long title": edited(files_of(), "pack.yaml", "title: Reading list", f"title: {'x' * 81}"),
    "an empty title": edited(files_of(), "pack.yaml", "title: Reading list", "title: ' '"),
    "a pack.yaml that is a list": {**files_of(), "pack.yaml": b"- a\n"},
    "an empty pack.yaml": {**files_of(), "pack.yaml": b""},
    "a pack.yaml that is not utf-8": {**files_of(), "pack.yaml": files_of()["pack.yaml"] + b"# \xff\n"},
    "an unknown kind": edited(files_of(), "pack.yaml", "kind: skill", "kind: script"),
    "an unknown part key": edited(files_of(), "pack.yaml", "kind: skill", "kind: skill, colour: red"),
    "no part file": {name: content for name, content in files_of().items() if name != BOOKS},
    "a part file that is pack.yaml": edited(files_of(), "pack.yaml", f"file: {BOOKS}", "file: pack.yaml"),
    "a path for a vocabulary": edited(files_of(), "pack.yaml", "registry: relations", "registry: relations, path: Records/R"),
    "a registry for a skill": edited(files_of(), "pack.yaml", "kind: skill", "kind: skill, registry: relations"),
    "an unknown registry": edited(files_of(), "pack.yaml", "registry: relations", "registry: colours"),
    "two parts of one id": edited(files_of(), "pack.yaml", "id: sessions, kind", "id: books, kind"),
    "two parts of one file": also(files_of(), f"id: other, kind: collection, file: {BOOKS}, path: Records/Other"),
    "two parts of one place": also(files_of(), "id: other, kind: skill, file: o/SKILL.md, path: Skills/READING-LIST", o__SKILL=b"")
    | {"o/SKILL.md": SKILL},
    "a loose file": {**files_of(), "notes/extra.md": b"loose"},
    "a loose skill": {**files_of(), "extra/SKILL.md": SKILL},
    "a readme with a zero": {**files_of(), "README.md": b"a\0b"},
    "a readme that is not utf-8": {**files_of(), "README.md": b"\xff"},
    "a nested archive": {**files_of(), "README.md": zipped({"a": b"b"})},
    "a skill file of another name": edited(files_of(), "pack.yaml", READING, "skills/reading/skill.md")
    | {"skills/reading/skill.md": files_of()[READING]},
    "no header": {**files_of(), BOOKS: b"Books.\n"},
    "an empty part": {**files_of(), BOOKS: b""},
    "a header that never ends": {**files_of(), BOOKS: b"---\ntype: collection\n"},
    "a storage": with_front(BOOKS, "storage: {strategy: sqlite}"),
    "a row": with_front(BOOKS, "record_id: abc"),
    "a system key": with_front(READING, "updated: 2026-01-02"),
    "a schema that is a text": {**files_of(), BOOKS: b"---\ntype: collection\nitem_schema: none\n---\n"},
    "no skill name": edited(files_of(), READING, "name: reading\n", ""),
    "a skill name that is a number": edited(files_of(), READING, "name: reading\n", "name: 12\n"),
    "a blank description": {**files_of(), READING: b"---\nname: a\ndescription: '  '\n---\n"},
    "a status that is a list": with_front(READING, "status: [a]"),
    "a vocabulary that removes": {**files_of(), RELATIONS: b"remove: {vault.reading_note: x}\n"},
    "a vocabulary that adds nothing": {**files_of(), RELATIONS: b"upsert: {}\n"},
    "an entry that is a text": {**files_of(), RELATIONS: b"upsert: {vault.reading_note: x}\n"},
    "a key in two parts": also(files_of(), "id: second, kind: vocabulary, registry: relations, file: second.yaml")
    | {"second.yaml": files_of()[RELATIONS]},
    "a symbol of no part": edited(files_of(), SESSIONS, "'@books'", "'@shelf'"),
    "a symbol of another kind": edited(files_of(), SESSIONS, "collection: '@books'", "collection: '@reading'"),
    "no symbol": edited(files_of(), SESSIONS, "collection: '@books'", "collection: 'books'"),
    "a reference that is a number": edited(files_of(), SESSIONS, "collection: '@books'", "collection: 4"),
    "a method that is a link": edited(files_of(), SESSIONS, "method: '@reading'", "method: '[[Skills/reading-list/SKILL]]'"),
    "a link to no part": edited(files_of(), READING, "[[@books]]", "[[@shelf]]"),
    "a link to a vocabulary": edited(files_of(), READING, "[[@books]]", "[[@relations]]"),
    "a link to a place": edited(files_of(), READING, "[[@books]]", "[[Records/Reading/Books/_collection]]"),
    "a link to a folded place": edited(files_of(), READING, "[[@books]]", "[[/records/READING/books/#Part|b]]"),
    "a capability of a collection": edited(files_of(), "pack.yaml", "used_by: [reading]", "used_by: [books]"),
    "a capability that may be": edited(files_of(), "pack.yaml", "optional: ", "optional: maybe # "),
    "a capability without a key": edited(files_of(), "pack.yaml", "used_by: [reading]", ""),
    "an anchor": with_front(BOOKS, "root: &x [a, b]\nalso: *x"),
    "an anchor in a text": with_front(BOOKS, "note: 'z: &x [1]'"),
    "a tag": with_front(BOOKS, "reviewers: !!set {hammer}"),
    "a merge key": with_front(BOOKS, "root: {<<: {a: 1}}"),
    "a key twice": with_front(BOOKS, "root: {a: 1, a: 2}"),
    "a key that is a number": with_front(BOOKS, "1: one"),
    "a key that reads as a flag": with_front(BOOKS, "'on': one"),
    "a key with a space": with_front(BOOKS, "a b: one"),
    "no number": with_front(BOOKS, "score: .nan"),
    "a tab in a value": with_front(BOOKS, 'note: "a\\tb"'),
    "a hidden mark": ended("\nRead it.\u202e\n"),
    "a hidden mark in a value": with_front(BOOKS, 'note: "a\\u200bb"'),
    "a long run of code marks": ended("\n" + "`" * 33 + "\n"),
    "many links on a line": ended("\n" + "[[a]] " * 11 + "\n"),
    "a list below an entry without a colon": with_front(BOOKS, "loose\n- a"),
}


@pytest.mark.parametrize("group", range(2))
def test_a_pack_with_one_broken_rule_is_left_to_python(shelf, group):
    for name, files in list(READ.items())[group::2]:
        assert shelf.readable(files), name
        assert shelf.checked(files), name
    assert shelf.checked(files_of()), "the pack that each case changes"
    for name, files in list(BROKEN.items())[group::2]:
        assert not shelf.readable(files), name
        assert not shelf.checked(files), name
    # Shapes that Python reads and that the engine leaves to it.
    for name, files in {
        "other line ends": {**files_of(), READING: files_of()[READING].replace(b"\n", b"\r\n")},
        "a mark in front": {**files_of(), "README.md": b"\xef\xbb\xbfBooks"},
        "a list item below an empty line": with_front(BOOKS, "notes:\n- a\n\n- b"),
        "a link to a managed place": edited(files_of(), READING, "[[@books]]", "[[Knowledge Base/Records/Reading/Books.md]]"),
        "a text over two lines": with_front(BOOKS, "note: a\n  b"),
    }.items():
        assert shelf.checked(files) in {shelf.readable(files), False}, name


def test_each_bound_of_a_pack_holds_at_the_bound_and_not_above(shelf):
    first = files_of()

    def parts(count: int) -> dict[str, bytes]:
        more = {f"c/{number}.md": b"---\ntype: collection\nitem_schema: {}\n---\n" for number in range(count - 5)}
        declared = "\n".join(f"  - {{id: c-{number}, kind: collection, file: c/{number}.md, path: Records/C{number}}}"
                             for number in range(count - 5))
        return {**edited(first, "pack.yaml", DECLARED, f"{DECLARED}\n{declared}"), **more}

    def skills(count: int) -> dict[str, bytes]:
        more = {f"s/{number}/SKILL.md": SKILL for number in range(count - 1)}
        declared = "\n".join(f"  - {{id: s-{number}, kind: skill, file: s/{number}/SKILL.md, path: Skills/S{number}}}"
                             for number in range(count - 1))
        return {**edited(first, "pack.yaml", DECLARED, f"{DECLARED}\n{declared}"), **more}

    def header(size: int) -> dict[str, bytes]:
        front = "name: õ\ndescription: b\nnote: "
        # The closing line end is no part of the header.
        return {**first, READING: f"---\n{front}{'a' * (size - len(front.encode()))}\n---\n".encode()}

    def whole(size: int) -> dict[str, bytes]:
        kept = {name: content for name, content in first.items() if name not in (BOOKS, SESSIONS, "collections/opinions.md", READING)}
        left, files = size - sum(map(len, kept.values())), dict(kept)
        for name in (BOOKS, SESSIONS, "collections/opinions.md", READING):
            files[name] = first[name] + b"\n" * 2 + b"a" * min(pack_format.MAX_PART_BYTES - len(first[name]) - 2, left - len(first[name]) - 2)
            left -= len(files[name])
        assert sum(map(len, files.values())) == size
        return files

    def keys(count: int) -> dict[str, bytes]:
        return {**first, RELATIONS: ("upsert:\n" + "".join(f"  vault.k{number}: {{}}\n" for number in range(count))).encode()}

    def words(size: int) -> dict[str, bytes]:
        head = b"upsert:\n  vault.tool: {}\n# "
        return {**first, RELATIONS: head + b"a" * (size - len(head) - 1) + b"\n"}

    def fields(count: int) -> dict[str, bytes]:
        listed = "".join(f"    f{number}: {{type: string}}\n" for number in range(count))
        return {**first, SESSIONS: f"---\ntype: collection\nitem_schema:\n  fields:\n{listed}---\n".encode()}

    def links(count: int) -> dict[str, bytes]:
        used = sum(max(part.text.count("[["), 0) for part in pack_format.parse(first).parts if part.file != READING)
        return {**first, READING: SKILL + b"[[@books]]\n" * (count - used)}

    def one(size: int) -> dict[str, bytes]:
        return {**first, "README.md": b"a" * size}

    limit = pack_format.parse(first)
    assert limit
    from evermatter import vocabulary

    cap = vocabulary.registry_specs()["relations"].cap
    for name, make, bound in [
        ("parts", parts, pack_format.MAX_PARTS), ("skills", skills, pack_format.MAX_SKILL_PARTS),
        ("the header of a skill", header, pack_format.MAX_SKILL_FRONTMATTER_BYTES), ("a file", one, pack_format.MAX_PART_BYTES),
        ("all files", whole, pack_format.MAX_TOTAL_BYTES), ("keys", keys, cap),
        ("the text of a vocabulary", words, pack_format.MAX_VOCABULARY_TEXT_BYTES), ("fields", fields, 128), ("links", links, 200),
    ]:
        assert shelf.readable(make(bound)) and shelf.checked(make(bound)), name
        assert not shelf.readable(make(bound + 1)) and not shelf.checked(make(bound + 1)), name


def test_a_place_that_python_protects_is_left_to_it(shelf):
    names = [*string.punctuation, "õ", "é", "e\u0301", "ﬁ", "：", "\u200b", "字", "🔨", "\xa0"]
    places = [f"Records/A{mark}b" for mark in names] + [f"A{mark}b/Books" for mark in names] + [
        "../Escape", "/abs/Place", "Sources/Books", "sources/Books", "Evidence/Books", "_Packs/Books", "a//b", "_Schema/Books",
        "Records/_trash/Books", "Records/.git/Books", "Records/node_modules/Books", "Records/Books.", "Records/Books ", "Records/ Books",
        "Records", "Records/", "Faces/Books", "Source-Import-Intents/a", "Writer-Leases/a", "Knowledge Base/Books",
        "Records/Sources/Books", "CON/Books", "Records/NUL", "Records/Reading/Tools",
    ]
    read = 0
    for place in places:
        files = edited(files_of(), "pack.yaml", "path: Records/Reading/Books", f"path: {json.dumps(place, ensure_ascii=False)}")
        read += shelf.checked(files)
    assert read >= 20
    assert shelf.checked(edited(files_of(), "pack.yaml", "path: Records/Reading/Books", "path: Records/Reading/Tools"))


def packed(members: list[tuple[str | zipfile.ZipInfo, bytes]], method: int = zipfile.ZIP_STORED, comment: bytes = b"") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        for name, content in members:
            archive.writestr(name, content)
        archive.comment = comment
    return buffer.getvalue()


def archives() -> Iterator[tuple[str, bytes, bool]]:
    """Archives of the first pack, and whether the engine must read each one."""
    files = files_of()
    members = list(files.items())
    yield "stored", packed(members), True
    yield "deflated", packed(members, zipfile.ZIP_DEFLATED), True
    yield "with folders", packed([("skills/", b""), *members, ("collections/", b"")]), True
    buffer = io.BytesIO()

    class Stream(io.RawIOBase):
        """A file that cannot seek, so that each size follows its data."""

        def writable(self) -> bool:
            return True

        def write(self, data) -> int:
            return buffer.write(data)

    with zipfile.ZipFile(Stream(), "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members:
            archive.writestr(name, content)
    yield "sizes behind the data", buffer.getvalue(), True
    yield "another method", packed(members, zipfile.ZIP_BZIP2), False
    yield "a comment", packed(members, comment=b"tools"), False
    good = packed(members)
    yield "bytes behind the end", good + b"\n", False
    yield "bytes in front", b"#!\n" + good, False
    yield "cut short", good[:-1], False
    yield "no archive", b"tools", False
    yield "a member twice", packed([*members, members[0]]), False
    yield "a member that climbs", packed([*members, ("../a.md", b"x")]), False
    yield "a member from the root", packed([*members, ("/README.md", b"x")]), False
    yield "a member with a backslash", good.replace(b"collections/books.md", b"collections\\books.md"), False
    link = zipfile.ZipInfo("README.md")
    link.external_attr = 0o120777 << 16
    yield "a link", packed([*[item for item in members if item[0] != "README.md"], (link, files["README.md"])]), False
    at = good.index(files["README.md"])
    yield "a wrong checksum", good[:at] + bytes([good[at] ^ 1]) + good[at + 1:], False
    # The directory is the truth: a member that says another size, name or method in its own header.
    central = good.index(b"PK\x01\x02")
    for name, place in (("size", 24), ("packed size", 20), ("checksum", 16), ("place", 42), ("name", 46), ("method", 10), ("flags", 8)):
        yield f"another {name}", good[:central + place] + bytes([good[central + place] ^ 1]) + good[central + place + 1:], False
    count = len(good) - 12
    yield "another count", good[:count] + bytes([good[count] ^ 1]) + good[count + 1:], False


def test_an_archive_is_read_as_python_reads_it_or_left_to_it(shelf):
    files, first = files_of(), None
    seen = 0
    for name, raw, read in archives():
        assert shelf.checked(files, raw) is read, name
        if read:
            assert shelf.readable(files, raw), name
            first = first or raw
        seen += read
    assert seen == 4
    # As many entries as an archive may hold, with folders among them, and one more.
    for count, read in ((pack_format.MAX_ENTRIES, True), (pack_format.MAX_ENTRIES + 1, False)):
        raw = packed([*files.items(), *((f"f{number}/", b"") for number in range(count - len(files)))])
        assert (shelf.checked(files, raw), shelf.readable(files, raw)) == (read, read), count
    # As many bytes, by a comment on a member.
    for size, read in ((pack_format.MAX_ZIP_BYTES, True), (pack_format.MAX_ZIP_BYTES + 1, False)):
        left, members = size - len(packed(list(files.items()))), []
        for name, content in files.items():
            info = zipfile.ZipInfo(name)
            members.append((info, content))
        folders = 0
        while left:
            info = zipfile.ZipInfo(f"f{folders:03}/")
            room = left - 2 * len(info.filename) - 76
            # The last folder takes what is left, and leaves no rest that is smaller than an entry.
            info.comment = b"c" * (room if room <= 60_000 else 50_000)
            members.append((info, b""))
            left -= len(info.comment) + 2 * len(info.filename) + 76
            folders += 1
        raw = packed(members)
        assert len(raw) == size
        assert (shelf.checked(files, raw), shelf.readable(files, raw)) == (read, read), size


#: What a changed pack is made of: marks of YAML, of links and of a header, and values that YAML types.
PIECES = ["\n", " ", "  ", ":", ": ", "- ", "\n- ", "#", " #", "'", '"', "[", "]", "{", "}", ",", "&", "*", "!", "|", ">", "%", "@", "`",
          "---\n", "...\n", "\t", "\r\n", "[[", "]]", "[[@books]]", "[[@shelf]]", "yes", "null", "~", "0x1F", "1:30", "2026-01-02", ".5",
          "1e3", "_", "õ", "\u2028", "\x85", "\xa0", "\\", "\\n", "?", "? ", "<<: ", "\n\n", "a: ", "\na: 1", "|-\n  x\n"]


@pytest.mark.parametrize("seed", range(2))
def test_a_changed_pack_is_read_as_python_reads_it_or_left_to_it(shelf, seed):
    chance = random.Random(seed)
    names = ["pack.yaml", BOOKS, SESSIONS, READING, RELATIONS]
    read = 0
    for _ in range(350):
        files = files_of(chance.choice(["v1", "v2"]))
        for _ in range(chance.choice([1, 1, 2])):
            name = chance.choice(names)
            text = files[name].decode()
            at = chance.randrange(len(text) + 1)
            cut = chance.choice([0, 0, 1, 1, 5, 40])
            files[name] = (text[:at] + chance.choice([*PIECES, "", ""]) + text[at + cut:]).encode()
        # `checked` compares each pack that the engine reads.
        read += shelf.checked(files)
    assert 40 < read < 350

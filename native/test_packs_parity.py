"""Ask which domain packs a vault has through Python and through the built read engine, and compare the replies.

Python is the oracle: the engine gives the same reply byte for byte, or it refuses by a name and Python answers. Each
test on a vault runs on one with a managed folder and on one without.

``PYTHONPATH=tests pytest -p conftest native/test_packs_parity.py``
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

import pytest
from anyio.from_thread import start_blocking_portal
from fastmcp import Client
from test_hunt_Q1 import mounted
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import engine_read, save, store_vault

from evermatter import init, kbdir, read_engine_client
from evermatter import server as server_module
from evermatter.domain_packs import HOLD_REVIEW_CATEGORY, held, mapped, operations, record
from evermatter.domain_packs.errors import PackError
from evermatter.governance import egress
from evermatter.governance.principal import RequestPrincipal, library_scope, owner_principal
from evermatter.read_engine_packs_state import packs_frame_state

pytestmark = pytest.mark.timeout(400)

ACTION = {"list": "list", "held": "held"}


def document(pack: str, version: str = "1.0.0", state: str = record.INSTALLED, **more) -> dict:
    """A pack as a record holds it, with an empty plan."""
    return {"id": pack, "version": version, "state": state, "plan_id": "p" * 64, "plan": {"parts": []}, "capabilities": [],
            "source": record.source_rel(pack, version), "parts": {}, **more}


def part(name: str, kind: str = "collection", disposition: str = record.CREATED, **more) -> dict:
    return {"id": name, "kind": kind, "disposition": disposition, "target": f"Records/{name}/_collection.md", **more}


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

    def python(self, args: dict) -> dict:
        args = dict(args)
        with library_scope():
            what = args.pop("what")
            if what == "list":
                return operations.run(self.root, "list", **args)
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


@pytest.mark.parametrize("what", ["list", "held"])
def test_what_the_engine_does_not_decide_is_left_to_python(shelf, what):
    path = shelf.write("tool-shelf", document("tool-shelf", parts={"axes": part("axes", held={"reason": "edited_by_you"})}))
    shelf.same(what)
    shelf.refused("not_owner", what, principal=lambda sent: sent | {"is_owner": False})
    shelf.refused("connector_boundary", what, principal=lambda sent: sent | {"unrestricted": False})
    shelf.refused("governance", what, vault=lambda sent: sent | {"policy_empty": False})
    shelf.refused("file_mode", what, vault=lambda sent: sent | {"store_mode": False})
    shelf.refused("held_fs", what, vault=lambda sent: sent | {"held_fs": False})
    shelf.refused("vault_layout", what, vault=lambda sent: sent | {"custody": True})
    shelf.refused("bad_frame", what, packs=lambda sent: sent | {"more": 1})
    shelf.refused("bad_frame", what, state=lambda sent: sent)
    shelf.refused("deadline", what, budget_ms=lambda _: 0)
    shelf.refused("args_unported", "preview")
    shelf.refused("args_unported", "context", {"ref": "evermatter://review/pack/tool-shelf/axes"})
    name = {"list": "cursor", "held": "continuation"}[what]
    for bad in ("", "x", "F" * 64, "0" * 63, "0" * 64 + "\n", "0" * 64 + "/A"):
        with pytest.raises((PackError, ValueError)) if what == "held" else pytest.raises(Exception, match="cursor"):
            shelf.python({"what": what, name: bad})
        shelf.refused("args_unported", what, {name: bad})
    # Another caller gets no list and no hold from Python either.
    from evermatter.governance.principal import request_scope

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        assert held.review_page(shelf.root) == ([], None, None)
        served = engine_read(shelf.client, shelf.root, {"what": what}, op="packs",
                             state=lambda sent: sent | {"packs": packs_frame_state()})
        assert (served.status, served.reason) in {("not_served", "not_owner"), ("not_served", "connector_boundary")}

    tombstones = shelf.root / kbdir.managed_join("_Governance/tombstones")
    tombstones.mkdir(parents=True)
    shelf.refused("governance", what)
    tombstones.rmdir()

    # A file with two names, a link, and a link on the way.
    twin = path.with_name("twin")
    twin.hardlink_to(path)
    shelf.refused("page_unported", what)
    twin.unlink()
    shelf.same(what)
    path.rename(twin)
    path.symlink_to(twin)
    shelf.refused("page_unported", what)
    path.unlink()
    twin.rename(path)
    folder = path.parent
    folder.rename(folder.with_name("kept"))
    folder.symlink_to(folder.with_name("kept"))
    shelf.refused("page_unported", what)
    folder.unlink()
    folder.with_name("kept").rename(folder)
    os.mkfifo(folder / f"{'0' * 60}.json")
    shelf.refused("page_unported", what)
    (folder / f"{'0' * 60}.json").unlink()
    assert shelf.same(what)


def test_a_mount_is_left_to_python(shelf, request):
    path = shelf.write("tool-shelf", document("tool-shelf"))
    shelf.same("list")
    if not mounted(request):
        return
    subprocess.run(["mount", "--bind", path.parent, path.parent], check=True)
    try:
        shelf.refused("page_unported", "list")
        shelf.refused("page_unported", "held")
    finally:
        subprocess.run(["umount", path.parent], check=True)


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

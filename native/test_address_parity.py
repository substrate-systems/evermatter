"""Ask which Sources hold one web address through Python and through the built read engine, and compare the replies.

Python is the oracle: the engine gives the same reply byte for byte, or it refuses by a name and Python answers. Each
test runs on a vault with a managed folder and on one without.

``PYTHONPATH=tests pytest -p conftest native/test_address_parity.py``
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import time
import uuid
from contextlib import closing
from types import SimpleNamespace

import pytest
from anyio.from_thread import start_blocking_portal
from fastmcp import Client
from test_hunt_Q1 import mounted
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import engine_read, same_reply, save, store_vault

from evermatter import add as add_module
from evermatter import (
    commands,
    document_forms,
    duplicates,
    init,
    kbdir,
    read_engine_client,
    schema,
    vault,
)
from evermatter import server as server_module
from evermatter.collection_store import connection
from evermatter.read_engine_address_state import address_frame_state
from evermatter.vault_store import derivation, held, importer
from evermatter.vault_store import media as store_media
from evermatter.vocabulary import registry

pytestmark = pytest.mark.timeout(400)

TIDE = "https://harbour.example/Tide-table?b=2&a=1"
PIER = "https://harbour.example/pier-works"


def page(address: str | None = None, *, body: str = "## Capture\n\nThe tide is low.", identity: str | None = "", **fields: str) -> str:
    """A Source page as the capture writes it. The keys of `fields` come after the title, in their own order."""
    if identity == "":
        identity = str(uuid.uuid4())
    keys = {"type": "source", "evermatter_id": identity, "title": "Harbour notes", "captured": "2026-01-02",
            "source_type": "session", "url": address} | fields
    header = "".join(f"{key}: {value}\n" for key, value in keys.items() if value is not None)
    return f"---\n{header}---\n\n# Harbour notes\n\n{body}\n"


class Shelf:
    """One vault, asked through both."""

    def __init__(self, root, socket_path, monkeypatch) -> None:
        self.root, self.monkeypatch = root, monkeypatch
        self.client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
        self.client.reopen_store(1)
        self.sources = kbdir.managed_join("Sources/Harbour Session")

    def put(self, name: str, text: str, folder: str | None = None) -> str:
        path = f"{folder or self.sources}/{name}.md"
        save(self.root, path, text)
        return path

    def sql(self, statement: str, *values) -> list:
        with closing(sqlite3.connect(connection.store_path(self.root), timeout=30)) as store:
            rows = store.execute(statement, values).fetchall()
            store.commit()
            return rows

    def settle(self) -> None:
        """Wait for the rows and the files of the pages that were just saved. A file that lands moves its page's time."""
        waiting = ("SELECT (SELECT count(*) FROM store_derivation_queue), (SELECT count(*) FROM store_projection_queue)")
        until = time.monotonic() + 120
        while (left := self.sql(waiting)[0]) != (0, 0):
            assert time.monotonic() < until, left
            time.sleep(0.05)

    def ask(self, url: str, sha256: str | None = None, **frame) -> tuple[dict | None, read_engine_client.EngineReply]:
        args = {"url": url} if sha256 is None else {"url": url, "sha256": sha256}
        try:
            oracle = commands.op_inspect_source_url(self.root, url, sha256)
        except ValueError:
            oracle = None
        changed = frame.pop("address", dict)

        def state(sent: dict) -> dict:
            return frame.get("state", dict)(sent) | {"address": changed(address_frame_state(self.root))}

        return oracle, engine_read(self.client, self.root, args, op="address", **(frame | {"state": state}))

    def same(self, url: str, state: str, count: int | None = None, sha256: str | None = None) -> dict:
        oracle, served = self.ask(url, sha256)
        assert oracle is not None and oracle["state"] == state, (url, oracle)
        assert count is None or oracle["count"] == count, (url, oracle)
        same_reply(oracle, served, url)
        # Byte for byte, with the keys of each part in Python's order.
        assert json.dumps(served.reply, ensure_ascii=False) == json.dumps(oracle, ensure_ascii=False), url
        named = [record["path"] for record in served.records]
        shown = [source["path"] for source in oracle["sources"]]
        assert named[: len(shown)] == shown and served.intents == [], "the door checks each page that the reply rests on"
        assert len(named) >= oracle["count"]
        return oracle

    def refused(self, reason: str, url: str, sha256: str | None = None, **frame) -> dict | None:
        oracle, served = self.ask(url, sha256, **frame)
        status = "error" if reason == "bad_frame" else "not_served"
        assert (served.status, served.reason, served.reply) == (status, reason, None), (url, oracle)
        return oracle

    def corrected(self, old: str, address: str, **options) -> str:
        """A person replaces the Source at `old`. The path of the page that speaks now."""
        text = self.stored(old)
        return self.written(
            title="Harbour notes, corrected", content="The tide is high.", url=address,
            correction={"supersedes": old, "expected_hash": vault.content_hash(text), "reason": "The first text was wrong"},
            **options,
        )

    def written(self, **options) -> str:
        shapes = schema.load_source_schema(self.root)
        return store_media.on_store_thread(
            self.root, lambda: add_module.add(self.root, shapes, source_type="session", **options)
        ).path

    def stored(self, path: str) -> str:
        return self.sql("SELECT body FROM store_pages WHERE path = ?", path)[0][0].decode()

    def removed(self, path: str) -> None:
        """A person deletes the file of a page, which no command does to a Source, and then confirms it."""
        (self.root / path).unlink()
        importer.Importer(self.root).import_paths([path])
        (item,) = held.list_held(self.root)
        store_media.on_store_thread(self.root, lambda: held.resolve_held(
            self.root, path, held.KEEP_MINE, why="The page is not wanted", seen=item.item_version,
        ))
        assert not self.sql("SELECT 1 FROM store_pages WHERE path = ?", path)


@pytest.fixture(params=[kbdir.Layout.NESTED, kbdir.Layout.ROOT], ids=["nested", "root"])
def shelf(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", request.param)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        # Only a running service writes to the store, so one runs beside the test.
        with start_blocking_portal() as portal:
            with portal.wrap_async_context_manager(Client(server_module.build_server(require_auth=False))):
                shelf = Shelf(root, engine[1], monkeypatch)
                # The service opens the store to the engine with its first write.
                shelf.put("first one", page("https://harbour.example/first"))
                shelf.settle()
                yield shelf


def forms() -> dict[str, bool]:
    """Every spelling of a document form in the shipped pack, with whether it holds a work's text."""
    spelled = [name for entry in registry.pack_entries(document_forms.PACK) for name in (entry.key, *entry.aliases)]
    return {name: document_forms.holds_work_text(name) for name in spelled}


def test_the_sources_of_an_address_are_the_ones_that_python_lists(shelf):
    shelf.same(TIDE, "none", 0)
    # Six captures of one address, in names whose order is not the order of their times.
    titles = ("Tõusutabel – jõgi", "Πίνακας παλίρροιας", "潮汐表", "'Tide: table'", "1984", "2026-02-03")
    for at, (name, title) in enumerate(zip(("willow", "aspen", "rowan", "birch", "maple", "cedar"), titles, strict=True)):
        shelf.put(f"{name} tide", page(TIDE, title=title, captured=f"2026-01-0{at + 1}T10:0{at}:00Z"))
        shelf.settle()
        if at == 0:
            assert shelf.same(TIDE, "found", 1)["sources"][0]["title"] == titles[0]
    listed = shelf.same(TIDE, "found", 6)
    assert [source["title"] for source in listed["sources"]] == ["2026-02-03", "1984", "Tide: table", titles[2], titles[1]]
    assert listed["sources"][0]["captured"] == "2026-01-06 10:05:00+00:00"
    # The same address in other words, and addresses that only look like it.
    for spelling in ("HTTPS://Harbour.EXAMPLE:443/Tide-table?b=2&a=1#low", f"  {TIDE} ", f"{TIDE}#"):
        shelf.same(spelling, "found", 6)
    for other in ("http://harbour.example/Tide-table?b=2&a=1", "https://harbour.example/tide-table?b=2&a=1",
                  "https://harbour.example/Tide-table?a=1&b=2", "https://harbour.example:8443/Tide-table?b=2&a=1"):
        shelf.same(other, "none", 0)


def test_each_kind_of_page_counts_as_python_counts_it(shelf):
    notes, evidence = kbdir.managed_join("Notes/Insights"), kbdir.managed_join("Evidence/harbour/works")
    shelf.put("pier note", page(PIER), folder=notes)
    shelf.put("pier evidence", page(PIER), folder=evidence)
    shelf.settle()
    shelf.same(PIER, "none", 0)

    kept = f"{shelf.sources}/pier plan.bin"
    digest = "ab" * 32
    counted = {
        "link only": page("https://harbour.example/link?"),
        "with its file": page("https://harbour.example/file", evidence_file=kept, binary_sha256=digest),
        "imported": page("https://harbour.example/imported", original_sha256="0" * 64,
                         body="## Capture\n\n````\nA fence is ``` here.\n````"),
        "odd header": page("https://harbour.example/odd", title="yes", captured="2026-01-02 10:00:00.5+02:00"),
        "no title": page("https://harbour.example/untitled", title=None, captured="~"),
        "zero": page("https://harbour.example/zero", title="0", captured="[]", document_form="[full-text]"),
        "a user": page("https://Reader@harbour.example:8443/user?q=%C3%B5#top"),
    }
    counted |= {f"form {at}": page(f"https://harbour.example/forms/{at}", document_form=form) for at, form in enumerate(forms())}
    counted["form in capitals"] = page("https://harbour.example/forms/capital", document_form="' Full-Text '")
    counted["form of the vault"] = page("https://harbour.example/forms/own", document_form="harbour-leaflet")
    silent = {
        "twice": page("https://harbour.example/twice", tags="[]\nurl: https://harbour.example/twice"),
        "retired": page("https://harbour.example/retired", status="Superseded"),
        "recap": page("https://harbour.example/recap", episode="ep-1"),
        "no capture": page("https://harbour.example/bare", body="The tide is low."),
        "half a file": page("https://harbour.example/half", evidence_file=kept),
        "bad digest": page("https://harbour.example/bad", evidence_file=kept, binary_sha256="AB" * 32),
        "no fence": page("https://harbour.example/unfenced", original_sha256="0" * 64),
        "no address": page("harbour.example/none"),
        "no identity": page("https://harbour.example/nameless", identity=None),
    }
    for name, text in (counted | silent).items():
        shelf.put(name, text)
    shelf.settle()
    whole = {
        name: shelf.same(vault.parse_frontmatter(text)[0]["url"], "found", 1)["sources"][0] for name, text in counted.items()
    }
    assert whole["with its file"]["keeps_original"] and not whole["link only"]["holds_content"]
    assert whole["odd header"]["title"] == "True" and whole["odd header"]["captured"] == "2026-01-02 10:00:00.500000+02:00"
    told = {form: whole[f"form {at}"]["holds_content"] for at, form in enumerate(forms())}
    assert told == forms() and len(set(told.values())) == 2 and whole["form in capitals"]["holds_content"]
    for name in ("retired", "recap", "bare", "half", "bad", "unfenced", "nameless", "twice"):
        shelf.same(f"https://harbour.example/{name}", "none", 0)


def test_an_address_is_compared_as_python_compares_it_or_not_at_all(shelf):
    odd = [
        "https://harbour.example", "https://harbour.example?", "https://harbour.example#", "https://harbour.example/?#",
        "https://harbour.example?tide=low", "https://harbour.example/a?b?", "https://harbour.example/a??", "https://a@b@harbour.example/",
        "https://@harbour.example/", "https://harbour.example:/a", "https://harbour.example:0443/a", "https://harbour.example:0/a",
        "http://harbour.example:443/a", "ftp://harbour.example:80/a", "x-harbour+1.a://harbour.example/a", "https://harbour.example/ä õ",
        "https://harbour.example/%C3%A4", "https://harbour.example/a#b?c", "https://harbour.example/a;b=1", "https://harbour.example//a//b",
        "https://harbour.example\\a", "https://harbour%41.example/A", "https://HARBOUR.example./", "\u3000https://harbour.example/a\u2003",
        "https://" + "harbour/" * 255, "https://harbour.example/a b", "https://user:Pass@harbour.example:443/",
        "https://oldyoutube.com/watch?v=harbourtide",
    ]
    broken = [
        "", " ", "harbour", "harbour.example/a", "//harbour.example/a", "https:/harbour.example", "https:harbour", "https://",
        "https:///a", "https://:80/a", "https://harbour.example:x/", "https://harbour.example:70000/", "1https://harbour.example/",
        "https://harbour.example:-1/", "https://harbour.example:٨/", "mailto:pier@harbour.example", "https://user@/a", "https://[harbour/",
    ]
    # Python can compare these, and the engine leaves them to it.
    left = [
        "https://[::1]/a", "https://sadam.näide/a", "https://harbour.example/a\tb", "ht\ntps://harbour.example/a",
        "https://harbour.example/" + "a" * 2048,
        # Python looks for the item that such a link names.
        "https://www.youtube.com/watch?v=harbourtide", "https://youtu.be/harbourtide?t=4", "https://x.com/harbour",
    ]
    for url in odd:
        shelf.same(url, "none", 0)
    for url in broken:
        assert duplicates.canonical_url(url) is None and shelf.refused("args_unported", url) is None, url
    for url in left:
        assert shelf.refused("args_unported", url)["state"] == "none", url


def test_a_replaced_source_is_silent_also_when_its_successor_is_gone(shelf):
    """A person replaces a Source to take words back. A lookup that still names it stops the save that they repeat."""
    old = shelf.written(title="Harbour notes, first", content="The tide is low.", url=TIDE)
    shelf.settle()
    assert shelf.same(TIDE, "found", 1)["sources"][0]["path"] == old
    new = shelf.corrected(old, TIDE)
    shelf.settle()
    assert shelf.same(TIDE, "found", 1)["sources"][0]["path"] == new
    shelf.removed(new)
    shelf.settle()
    assert old in [path for path, in shelf.sql("SELECT path FROM pages WHERE source_url = ?", TIDE)], "only the receipt hides it"
    shelf.same(TIDE, "none", 0)


def test_the_owner_sees_a_protected_source_of_an_address(shelf):
    name = "__exomem_raw_v1__pier-login"
    secret = shelf.put(name, page(PIER, evidence_file=f"{shelf.sources}/{name}.bin", binary_sha256="cd" * 32))
    shelf.settle()
    source = shelf.same(PIER, "found", 1)["sources"][0]
    assert (source["path"], source["raw_protected"], source["keeps_original"]) == (secret, True, True)


def keep(
    shelf, name: str, data: bytes, address: str | None = None, *, beside: str = ".bin.md", folder: str | None = None, **fields: str,
) -> str:
    """A Source that keeps a file with these bytes, or a page of another ``folder``. The path of its page."""
    original = f"{folder or shelf.sources}/{name}.bin"
    (shelf.root / original).parent.mkdir(parents=True, exist_ok=True)
    (shelf.root / original).write_bytes(data)
    held = {"evidence_file": original, "binary_sha256": sha(data), "binary_size": str(len(data))} | fields
    return shelf.put(f"{name}{beside}".removesuffix(".md"), page(address, **held), folder)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_the_earliest_source_that_keeps_a_file_is_named_and_no_other_holder_of_its_bytes(shelf):
    plan, text, secret, moved, bare = b"pier plan", "The pier is closed.", b"pier login", b"moved plan", b"lens plan"
    shelf.put("text holder", page(PIER, body=f"## Capture\n\n{text}"))
    # Python looks for an original only in the folder of its page.
    keep(shelf, "moved plan", moved, evidence_file=kbdir.managed_join("Sources/moved plan.bin"))
    # The oldest holder of the plan is no Source.
    proof = keep(shelf, "pier proof", plan, folder=kbdir.managed_join("Evidence/harbour/plans"))
    shelf.settle()
    first = keep(shelf, "willow plan", plan, PIER)
    shelf.settle()
    keep(shelf, "aspen plan", plan, TIDE)
    keep(shelf, "__exomem_raw_v1__pier-login", secret, PIER)
    # An older page has another name than its original's, and one states no size of it.
    named = keep(shelf, "lens plan", bare, beside=".md", binary_size=None)
    keep(shelf, "retired plan", b"retired plan", status="superseded")
    keep(shelf, "nameless plan", b"nameless plan", evermatter_id=None)
    shelf.settle()

    said = shelf.same(PIER, "found", 3, sha(plan))
    assert list(said)[-1] == "same_bytes" and said["same_bytes"]["path"] == first
    # The file belongs to a Source of another address too, and the reply names it all the same.
    assert shelf.same("https://harbour.example/none", "none", 0, sha(plan))["same_bytes"]["path"] == first
    assert shelf.same(TIDE, "found", 1, sha(bare))["same_bytes"]["path"] == named
    for holder, data in {"no page": b"no page", "a text": text.encode(), "a protected page": secret, "another folder": moved,
                         "a retired page": b"retired plan", "a page without an identity": b"nameless plan"}.items():
        assert shelf.same(PIER, "found", 3, sha(data))["same_bytes"] == {"state": "none"}, holder
    for path, data in ((proof, plan), (first, plan), (named, bare)):
        assert shelf.sql("SELECT count(*) FROM pages WHERE path = ? AND payload_hash = ?", path, sha(data)) == [(1,)]
    assert shelf.sql("SELECT count(*) FROM pages WHERE payload_hash IN (?, ?)", sha(text.encode()), sha(secret)) == [(2,)]
    # A row that names a page of other bytes gives none of them.
    shelf.sql("UPDATE pages SET payload_hash = ? WHERE path = ?", sha(b"no page"), named)
    assert shelf.same(PIER, "found", 3, sha(b"no page"))["same_bytes"] == {"state": "none"}


def test_the_file_of_a_replaced_source_is_not_offered_again(shelf, tmp_path):
    data = b"the first plan"
    (tmp_path / "plan.bin").write_bytes(data)
    old = shelf.written(
        title="Pier plan, first", content="The plan of the pier.", url=TIDE,
        artifact=add_module.SourceArtifact(staged_path=tmp_path / "plan.bin", filename="plan.bin"),
    )
    shelf.settle()
    assert shelf.same(TIDE, "found", 1, sha(data))["same_bytes"]["path"] == old
    new = shelf.corrected(old, PIER)
    shelf.settle()
    assert shelf.same(TIDE, "none", 0, sha(data))["same_bytes"] == {"state": "none"}
    shelf.removed(new)
    shelf.settle()
    assert old in [path for path, in shelf.sql("SELECT path FROM pages WHERE payload_hash = ?", sha(data))]
    assert shelf.same(TIDE, "none", 0, sha(data))["same_bytes"] == {"state": "none"}


def test_the_engine_names_no_file_that_it_cannot_prove(shelf):
    names = ("lost plan", "linked plan", "twin plan", "note plan", "paired plan", "good plan")
    data = {name: name.encode() for name in names}
    for name in names:
        beside = ".md" if name == "paired plan" else ".bin.md"
        extra = {"evidence_file": f"{shelf.sources}/a note.md"} if name == "note plan" else {}
        keep(shelf, name, data[name], beside=beside, **extra)
    # This page lies beside the original of another one, and states other bytes of it.
    keep(shelf, "paired plan", data["paired plan"], binary_sha256=sha(b"other bytes"))
    shelf.settle()
    place = {name: shelf.root / shelf.sources / f"{name}.bin" for name in names}
    place["lost plan"].unlink()
    place["linked plan"].rename(place["linked plan"].with_name("elsewhere.bin"))
    place["linked plan"].symlink_to("elsewhere.bin")
    place["twin plan"].with_name("twin.bin").hardlink_to(place["twin plan"])
    for name in names[:-1]:
        assert shelf.refused("page_unported", TIDE, sha(data[name]))["same_bytes"] == {"state": "none"}, name
    # Without the hash the same pages stop nothing.
    shelf.same(TIDE, "none", 0)
    good = sha(data["good plan"])
    assert shelf.same(TIDE, "none", 0, good)["same_bytes"]["state"] == "found"
    shelf.refused("page_unported", TIDE, good, address=lambda sent: sent | {"store_binding": False})
    for wrong in ("", good.upper(), good[:-1], good + "0", "g" * 64):
        assert shelf.refused("args_unported", TIDE, wrong) is None, wrong


def test_a_file_on_another_mount_is_left_to_python(shelf, request):
    """Evermatter opens no file across a mount. One of the same file system shares its device number."""
    if not mounted(request):
        return
    keep(shelf, "pier plan", b"pier plan", PIER)
    shelf.settle()
    assert shelf.same(PIER, "found", 1, sha(b"pier plan"))["same_bytes"]["state"] == "found"
    folder = shelf.root / shelf.sources
    subprocess.run(["mount", "--bind", folder, folder], check=True)
    try:
        shelf.refused("page_unported", PIER, sha(b"pier plan"))
    finally:
        subprocess.run(["umount", "-l", folder], check=True)


def test_a_row_only_proposes_a_page(shelf):
    """A row that says more than its page must not make a Source out of it."""
    right = shelf.put("right one", page(TIDE))
    moved = shelf.put("moved one", page(PIER))
    nameless = shelf.put("nameless one", page("https://harbour.example/lost", identity=None))
    shelf.settle()
    for path in (moved, nameless):
        shelf.sql("UPDATE pages SET source_url = ? WHERE path = ?", TIDE, path)
    assert shelf.same(TIDE, "found", 1)["sources"][0]["path"] == right
    shelf.same(PIER, "none", 0)


def test_the_engine_refuses_what_it_cannot_say(shelf):
    unread = {
        "a number": page("https://harbour.example/number", title="1.50"),
        "a list": page("https://harbour.example/list", title="[low, high]"),
        "an anchor": page("https://harbour.example/anchor", tags="&all [low]\nmore: *all"),
        "a broken address": page('"https://harbour.example/bro\\tken"'),
        "carriage returns": page(
            "https://harbour.example/returns", evidence_file=f"{shelf.sources}/a.bin", binary_sha256="ab" * 32,
        ).replace("\n", "\r\n"),
        "a member": page("https://harbour.example/member", container_member="{container: a}"),
    }
    for name, text in unread.items():
        shelf.put(name, text)
    shelf.put("right one", page(TIDE))
    shelf.settle()
    for name in ("number", "list", "anchor", "broken", "returns"):
        assert shelf.refused("page_unported", f"https://harbour.example/{name}")["state"] == "found", name
    shelf.refused("page_unported", "https://harbour.example/member")

    # Python's own reply over each of these is right too; the engine must not give one that it cannot prove.
    shelf.same(TIDE, "found", 1)
    shelf.refused("not_owner", TIDE, principal=lambda sent: sent | {"is_owner": False})
    shelf.refused("connector_boundary", TIDE, principal=lambda sent: sent | {"unrestricted": False})

    def vault_with(**changed):
        return lambda sent: sent | {"read": sent["read"] | {"vault": sent["read"]["vault"] | changed}}

    shelf.refused("governance", TIDE, state=vault_with(policy_empty=False))
    shelf.refused("file_mode", TIDE, state=vault_with(store_mode=False))
    shelf.refused("held_fs", TIDE, state=vault_with(held_fs=False))
    shelf.refused("vault_layout", TIDE, state=vault_with(custody=True))
    shelf.refused("rows_outdated", TIDE, address=lambda sent: sent | {"indexed": False})
    shelf.refused("rows_outdated", TIDE, address=lambda sent: sent | {"catalogue_schema": "0"})
    shelf.refused("bad_frame", TIDE, address=lambda sent: sent | {"more": 1})
    shelf.refused("bad_frame", TIDE, address=lambda sent: sent | {"discussion": "{"})
    shelf.refused("deadline", TIDE, budget_ms=lambda _: 0)

    tombstones = shelf.root / kbdir.managed_join("_Governance/tombstones")
    tombstones.mkdir(parents=True)
    shelf.refused("governance", TIDE)
    tombstones.rmdir()

    # A page that was saved but whose rows still wait: Python does not find it yet, and "none" would be wrong soon.
    with shelf.monkeypatch.context() as parked:
        parked.setattr(derivation, "drain", lambda *_a, **_k: SimpleNamespace(left=0))
        shelf.put("waiting one", page(TIDE))
        assert shelf.sql("SELECT count(*) FROM store_derivation_queue")[0][0]
        shelf.refused("derivation_behind", TIDE)
        # One that failed waits for a later try, which may never succeed. It keeps no other page from an answer.
        shelf.sql("UPDATE store_derivation_queue SET failed_code = 'derivation_failed'")
        shelf.same("https://harbour.example/first", "found", 1)


def test_the_settings_of_the_owner_come_as_python_gives_them(shelf):
    shelf.monkeypatch.setenv("EVERMATTER_LINK_DISCUSSION_MAX_COMMENTS", "12")
    shelf.monkeypatch.setenv("EVERMATTER_LINK_DISCUSSION_SCOPE", "Sadama jõgi")
    shelf.monkeypatch.setenv("EVERMATTER_UPLOAD_SESSION_MAX_BYTES", "4096")
    said = shelf.same(TIDE, "none", 0)
    assert said["discussion"] == {"max_comments": 12, "scope": "Sadama jõgi", "category": "discussions"}
    assert said["max_upload_bytes"] == 4096

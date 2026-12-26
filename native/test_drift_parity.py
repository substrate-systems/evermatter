"""List the pages whose name does not follow their title through Python and through the engine, and compare the replies.

Python's ``name_drift.listing`` is the oracle. Each shape below gives the same reply from both, or the engine refuses it
by the name that the test states. Both layouts of a vault run.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_drift_parity.py``
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import unicodedata
from contextlib import closing
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import SURFACE, owner_frame, same_reply, stored, vault_root  # noqa: F401
from test_search_parity import serving

from evermatter import (
    capabilities,
    deferred_index,
    init,
    kbdir,
    name_drift,
    read_engine_client,
    read_engine_drift_state,
    read_engine_search_state,
    relocate,
    vault,
)
from evermatter.collection_store import connection
from evermatter.governance import lifecycle, policy
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(400)

COMPOSED, DECOMPOSED = "Caf\u00e9 press", unicodedata.normalize("NFD", "Caf\u00e9 press")


@pytest.fixture(params=["nested", "root"])
def root(request, monkeypatch) -> Path:
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout(request.param))
    return request.getfixturevalue("vault_root")


def notes(root: Path) -> str:
    """The folder of the compiled notes."""
    return "Knowledge Base/Notes" if (root / "Knowledge Base").exists() else ""


def base(root: Path) -> str:
    return kbdir.managed_join("")


def page(title: str | None, kind: str = "insight", body: str = "\nOak and brass.\n", more: str = "") -> str:
    named = "" if title is None else f"title: {json.dumps(title, ensure_ascii=False)}\n"
    return f"---\ntype: {kind}\n{named}{more}---\n{body}"


#: The page that a refused shape leaves behind: no rename names it.
QUIET = "---\ntype: chart\n---\n\nNothing.\n"


def waiting(root: Path) -> bool:
    """Whether a page waits for its rows, its file or its place in a search."""
    asked = {
        connection.store_path(root):
            "SELECT EXISTS(SELECT 1 FROM store_derivation_queue) OR EXISTS(SELECT 1 FROM store_projection_queue)",
        deferred_index.store_path(root): "SELECT EXISTS(SELECT 1 FROM pending_recall_rows WHERE state != 'retired')",
    }
    for file, question in asked.items():
        if not file.exists():
            continue  # nothing has waited for a search yet
        with closing(sqlite3.connect(f"file:{file}?mode=ro", uri=True)) as store:
            if store.execute(question).fetchone()[0]:
                return True
    return False


async def put(root: Path, pages: dict[str, str]) -> None:
    """Store the exact bytes of these pages, and wait for their rows and files."""
    writes = [vault.PlannedWrite(path=root / rel, content=text) for rel, text in pages.items()]
    await asyncio.to_thread(
        store_media.on_store_thread, root, lambda: vault.batch_atomic_write(writes, vault_root=root))
    async with asyncio.timeout(120):
        while await asyncio.to_thread(waiting, root):
            await asyncio.sleep(0.05)


def python(root: Path, **args) -> dict:
    with capabilities.active_surface(SURFACE):
        return name_drift.listing(root, **args)


def frame_of(root: Path) -> dict:
    frame = owner_frame(root)
    with capabilities.active_surface(SURFACE):
        frame["state"]["search"] = read_engine_search_state.search_frame_state(root)
        frame["state"]["drift"] = read_engine_drift_state.drift_frame_state(root)
    return frame


class Asker:
    """Both sides, and what the engine did with each shape."""

    def __init__(self, root: Path, engine) -> None:  # noqa: F811
        self.root, self.process, self.socket = root, engine[0], engine[1]
        self.client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
        self.client.reopen_store(1)
        self.served: list[str] = []

    async def reply(self, **args) -> read_engine_client.EngineReply:
        frame = await asyncio.to_thread(frame_of, self.root)
        return await asyncio.to_thread(lambda: self.client.request("drift", args, **frame))

    async def same(self, shape: str, **args) -> dict:
        """Both replies are one, and each page that the reply names or counts has its record."""
        oracle = await asyncio.to_thread(lambda: python(self.root, **args))
        served = await self.reply(**args)
        same_reply(oracle, served, shape)
        assert json.dumps(served.reply) == json.dumps(oracle), (shape, "the keys of each row come in Python's order")
        counted = oracle["total_drifted"] + oracle["no_usable_title"] + oracle["refused"]
        paths = [record["path"] for record in served.records]
        assert len(paths) == len(set(paths)) == counted, shape
        self.served.append(shape)
        return oracle

    async def every_page(self, shape: str, limit: int) -> list[dict]:
        """The rows of the whole list, by its cursor down to the last page."""
        rows, cursor = [], None
        while True:
            reply = await self.same(f"{shape}, after {cursor}", limit=limit, cursor=cursor)
            rows += reply["pages"]
            cursor = reply.get("next_cursor")
            if cursor is None:
                return rows

    async def refused(self, shape: str, reason: str, **args) -> None:
        reply = await self.reply(**args)
        assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), shape


def run(scenario) -> None:
    async def within() -> None:
        async with serving():
            await scenario()
    asyncio.run(within())


def names(rows: list[dict]) -> dict[str, str]:
    return {row["current_name"]: row.get("planned_name", row["state"]) for row in rows}


def shapes(root: Path) -> dict[str, str]:
    """One vault with each shape of a page. Its order of paths is not the order of the shapes."""
    tools, books, top = (f"{base(root)}{'Notes/' if notes(root) else ''}{name}" for name in ("Tools", "Books", ""))
    top = top.rstrip("/")
    top = f"{top}/" if top else ""
    return {
        # Two pages whose titles give one name; the first path is the one that was saved last.
        f"{tools}/z-chisel.md": page("Bench chisel"),
        f"{tools}/a-chisel.md": page("Bench chisel"),
        # A page that holds a number, while the plain name is free and while it is taken.
        f"{tools}/Mallet-2.md": page("Mallet"),
        f"{tools}/Mitre saw (2).md": page("Mitre saw"),
        f"{tools}/Gimlet.md": page("Gimlet"),
        f"{tools}/Gimlet-2.md": page("Gimlet"),
        f"{tools}/Gimlet (2).md": page("Gimlet"),
        # A title, and a file name, that a page of another folder holds.
        f"{tools}/atlas-one.md": page("Tide atlas"),
        f"{books}/old-atlas.md": page("Tide atlas", "research-note"),
        f"{tools}/spare.md": page("Almanac"),
        f"{books}/Almanac.md": page("Harbour almanac"),
        f"{books}/drawer.md": page("Spokeshave"),
        f"{tools}/Spokeshave.md": page("Spokeshave"),
        # The same name twice in two folders, which one layout allows.
        f"{books}/rasp-1.md": page("Rasp: coarse"),
        f"{tools}/rasp-2.md": page("Rasp | coarse"),
        # A name that a page outside every scan holds.
        f"{base(root)}_archive/Bradawl.md": page("Bradawl"),
        f"{tools}/bradawl-old.md": page("Bradawl"),
        # Dates in front.
        f"{tools}/2026-07-planer.md": page("Planer log", "production-log"),
        f"{tools}/2026-07-08-lathe.md": page("Lathe log", "production-log"),
        f"{tools}/2026-13-drill.md": page("Drill log", "production-log"),
        f"{tools}/2026-07-Router log.md": page("Router log", "production-log"),
        f"{tools}/2026-07-insight.md": page("Undated insight"),
        # Pages that no rename names.
        f"{base(root)}Sources/Articles/2026-08-01-almanac.md": page("A captured almanac", "source"),
        f"{base(root)}Sources/Articles/in-the-wrong-folder.md": page("Misfiled (kept) é"),
        f"{tools}/index.md": page("List of tools"),
        f"{tools}/untyped.md": page("Nothing of a type", "no-such-type"),
        f"{tools}/spelled.md": page("Typed in capitals", " Insight "),
        f"{base(root)}Entities/Places/north-quay.md": page(None, "entity", "\n# North quay\n", "entity_type: place\n"),
        # Titles that a file name cannot hold as they stand.
        f"{tools}/slash.md": page("Dado / rabbet: which?"),
        f"{tools}/dots.md": page("To be continued..."),
        f"{tools}/leading.md": page("...and so on"),
        f"{tools}/link.md": page("The [[wrong]] #mark ^here"),
        f"{tools}/wave.md": page("🌊 Tide table"),
        f"{tools}/wide.md": page("Ｆｕｌｌ：ｗｉｄｔｈ ﬁle"),
        f"{tools}/tabbed.md": page(None, body="\n#  Tabbed\ttitle  \n# Second\n"),
        f"{tools}/quoted.md": page("It's \"odd\" \\ fine"),
        f"{tools}/{DECOMPOSED}.md": page(COMPOSED),
        f"{books}/cafe.md": page(f"{DECOMPOSED} two"),
        f"{tools}/long.md": page("Sharpening é stone " * 20),
        f"{tools}/2026-07-long.md": page("Énorme" * 60, "production-log"),
        f"{books}/long.md": page("鉋" * 90),
        f"{books}/long-too.md": page("鉋" * 90 + "と"),
        f"{tools}/crane rota.md": page("Crane Rota"),
        f"{tools}/UPPER.MD": page("Lower ending"),
        f"{tools}/twice.md.md": page("Two endings"),
        # No usable title.
        f"{tools}/nothing.md": page(None),
        f"{tools}/marks.md": page("???"),
        f"{tools}/device.md": page("NUL"),
        f"{tools}/blank.md": page("  ", body="\n# \n"),
        # Odd ends of a file.
        f"{tools}/only-a-header.md": "---\ntype: insight\ntitle: Only a header\n---",
        f"{tools}/no-line-end.md": page(None, body="\n# No line end"),
        f"{tools}/empty.md": "",
        f"{tools}/returns.md": page("Written elsewhere").replace("\n", "\r\n"),
        f"{tools}/no-fence.md": "---\ntype: insight\ntitle: Never closed\n",
        # A header that the engine cannot read, on a page that has certainly no such type.
        f"{tools}/odd.md": "---\ntype: chart\nlabel: &a brass\nother: *a\n---\n\n# Odd\n",
        f"{tools}/with-id.md": page("With an id", more="exomem_id: 00000000-0000-4000-8000-000000000007\n"),
        **({} if notes(root) else {"at-the-top.md": page("At the top"), "Right there.md": page("Right there"),
                                  "Left out.md": page("Right there")}),
    }


def test_the_engine_lists_the_pages_as_python_does(root, engine):  # noqa: F811
    asker = Asker(root, engine)
    tools = f"{base(root)}{'Notes/' if notes(root) else ''}Tools"

    async def scenario() -> None:
        empty = await asker.same("nothing drifts")
        assert empty["outcome"] == "Every page's file name follows its title." and "rename_next_batch" not in empty
        await put(root, {f"{tools}/plane.md": page("Jack plane")})
        one = await asker.same("one page")
        assert one["outcome"].startswith("1 page has ") and names(one["pages"]) == {"plane.md": "Jack plane.md"}
        assert "relocate" in one["rename_next_batch"]
        await put(root, {f"{tools}/plane.md": page("Jack plane", "source"), f"{tools}/marks.md": page("???")})
        untitled = await asker.same("only a page without a usable title")
        assert "rename_next_batch" not in untitled and untitled["outcome"].startswith("0 pages")

        await put(root, shapes(root))
        whole = await asker.same("every shape", limit=200)
        found = names(whole["pages"])
        numbered = "-2" if notes(root) else " (2)"
        assert found["a-chisel.md"] == f"Bench chisel{numbered}.md"
        assert found["nothing.md"] == found["device.md"] == "no_usable_title"
        assert found["2026-07-planer.md"] == "2026-07-Planer log.md" and found["2026-13-drill.md"] == "Drill log.md"
        assert not {"crane rota.md", "index.md", "2026-08-01-almanac.md", "Bradawl.md", "odd.md"} & set(found)
        assert any(row["ref"].startswith("evermatter://source/") for row in whole["pages"])
        assert any(row["ref"].startswith("evermatter://memory/") for row in whole["pages"])
        for limit in (1, 7, 200):
            assert await asker.every_page(f"limit {limit}", limit) == whole["pages"]
        assert len((await asker.same("no limit"))["pages"]) <= name_drift.DEFAULT_PAGE_SIZE
        for limit in (0, -3, 5000):
            await asker.same(f"clamped {limit}", limit=limit)
        for cursor in ("", f"{tools}/no-such-page.md", f"{tools}/é", "zzzz", "\U0001f30a"):
            await asker.same(f"after {cursor!r}, which is no page", cursor=cursor, limit=3)
        assert len(asker.served) > 60

    run(scenario)


def test_a_remembered_refusal_holds_until_a_page_changes(root, engine):  # noqa: F811
    asker = Asker(root, engine)
    tools = f"{base(root)}{'Notes/' if notes(root) else ''}Tools"
    first, second, linking = f"{tools}/a-saw.md", f"{tools}/b-saw.md", f"{tools}/Rack.md"

    def digest(rel: str) -> str:
        return hashlib.sha256(stored(root, rel).encode()).hexdigest()

    def remember(entries: dict[str, dict], reader: str | None = None) -> None:
        file = name_drift._refusals_path(root)  # noqa: SLF001
        file.parent.mkdir(parents=True, exist_ok=True)
        readers = {reader or relocate.reader_key(root): entries}
        file.write_text(json.dumps({"version": 1, "readers": readers}), encoding="utf-8")

    async def scenario() -> None:
        # The names differ from the titles, so that the first page's name is what the second one waits for.
        pages = {first: page("Saw: fine"), second: page("Saw | fine"), linking: page("Rack", body="\n[[a-saw]]\n")}
        await put(root, pages)
        entry = {"code": "SEMANTIC_MINIMUM", "hash": digest(first), "referrers": {linking: digest(linking)}}
        plain = names((await asker.same("nothing remembered"))["pages"])
        remember({first: entry})
        held = await asker.same("a refusal that holds")
        assert (held["refused"], held["refused_codes"]) == (1, {"SEMANTIC_MINIMUM": 1})
        # The held page gives its name back to the later one.
        assert names(held["pages"]) == {"a-saw.md": "refused", "b-saw.md": plain["a-saw.md"]} != plain
        other = {**entry, "code": "ANOTHER", "hash": digest(second), "referrers": {}}
        remember({first: entry, second: other})
        both = await asker.same("all refused")
        assert "rename_next_batch" not in both and list(both["refused_codes"]) == ["ANOTHER", "SEMANTIC_MINIMUM"]
        lifted = {
            "another reader's": ({first: entry}, "somebody"),
            "other bytes": ({first: {**entry, "hash": "0" * 64}}, None),
            "a linking page that is gone": ({first: {**entry, "referrers": {f"{tools}/Gone.md": "0" * 64}}}, None),
            "a linking page outside the scan": (
                {first: {**entry, "referrers": {f"{base(root)}_trash/Gone.md": "0" * 64}}}, None),
            "no referrers": ({first: {"code": "X", "hash": digest(first)}}, None),
            "no hash": ({first: {"code": "X", "referrers": {}}}, None),
        }
        for shape, (entries, reader) in lifted.items():
            remember(entries, reader)
            assert (await asker.same(shape))["refused"] == 0, shape
        remember({first: {**entry, "code": 7}})
        await asker.refused("a code that is no text", "page_unported")
        remember({first: entry})
        await put(root, {linking: page("Rack", body="\n[[a-saw]] once more\n")})
        assert (await asker.same("a linking page that changed"))["refused"] == 0
        remember({first: {**entry, "referrers": {linking: digest(linking)}}})
        assert (await asker.same("the refusal again"))["refused"] == 1
        await put(root, {first: page("Saw: fine", body="\nChanged.\n")})
        assert (await asker.same("the page changed"))["refused"] == 0

    run(scenario)


def test_the_engine_gives_back_what_python_decides(root, engine):  # noqa: F811
    asker = Asker(root, engine)
    tools = f"{base(root)}{'Notes/' if notes(root) else ''}Tools"

    async def scenario() -> None:
        await put(root, {f"{tools}/plane.md": page("Jack plane"), f"{tools}/Rule.md": page("Rule")})
        await asker.same("before")
        odd = f"{tools}/odd.md"
        stored_shapes = {
            "a title that is a date": (page(None, more="title: 2026-07-08\n"), "page_unported"),
            "a title that is a number": (page(None, more="title: 12\n"), "page_unported"),
            "an anchor": (page("Saw", more="other: &a x\n"), "page_unported"),
            "an alias": (page("Saw", more="a: &a x\nb: *a\n"), "page_unported"),
            "a key twice": (page("Saw", more="title: Plane\n"), "page_unported"),
            "an entry without a colon": (page("Saw", more="tags\n"), "page_unported"),
            "a letter that nobody sees": (page("Hand\u200bsaw"), "name_unresolved"),
        }
        for shape, (text, reason) in stored_shapes.items():
            await put(root, {odd: text})
            await asker.refused(shape, reason)
        await put(root, {odd: page("Saw", more="tags:\n\n- brass\n- oak\n")})
        await asker.same("a list item below an empty line")
        await put(root, {odd: QUIET})
        await asker.same("a page that no rename names")

        # Files that the store does not own.
        kept = root / tools / ".kept"
        kept.mkdir(parents=True)
        (kept / "a.md").write_text("---\ntype: chart\ntitle: Loose\n---\n", encoding="utf-8")
        await asker.same("a loose page of another type")
        (kept / "a.md").write_text(page("Loose"), encoding="utf-8")
        await asker.refused("a loose page that a rename names", "page_unported")
        (kept / "a.md").write_text("---\ntype: chart\ntitle: Jack Plane\n---\n", encoding="utf-8")
        await asker.refused("a loose page with the title", "name_unresolved")
        (kept / "a.md").unlink()

        # A link, a second name of a file, and a mounted folder on the way to a file.
        aside = root.parent / "aside"
        aside.mkdir()
        (aside / "b.md").write_text("# Aside\n", encoding="utf-8")
        for shape, make in {
            "a linked file": lambda at: at.symlink_to(aside / "b.md"),
            "a file with a second name": lambda at: at.hardlink_to(aside / "b.md"),
        }.items():
            make(kept / "b.md")
            await asker.refused(shape, "vault_layout")
            (kept / "b.md").unlink()
        (kept / "folder").symlink_to(aside, target_is_directory=True)
        await asker.refused("a linked folder", "vault_layout")
        (kept / "folder").unlink()
        await asker.same("nothing on the way")

        # Who asks, and how.
        frame = await asyncio.to_thread(frame_of, root)
        others = {
            "a second caller": ({"principal": {**frame["principal"], "is_owner": False}}, "not_owner"),
            "a caller with a ceiling": ({"principal": {**frame["principal"], "unrestricted": False}}, "connector_boundary"),
        }
        for shape, (change, reason) in others.items():
            reply = await asyncio.to_thread(lambda c=change: asker.client.request("drift", {}, **{**frame, **c}))
            assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), shape
        files = {**frame["state"]["read"], "vault": {**frame["state"]["read"]["vault"], "store_mode": False}}
        reply = await asyncio.to_thread(
            lambda: asker.client.request("drift", {}, **{**frame, "state": {**frame["state"], "read": files}}))
        assert reply.reason == "file_mode"
        await asker.refused("an unknown argument", "args_unported", project="x")

        # The time ends before the last page is read, and Python would say that the count is unknown.
        looks = asker.socket.with_name("looks")
        looks.write_text("12", encoding="utf-8")
        await asker.refused("no time", "deadline")
        looks.unlink()
        await asker.same("time again")

    run(scenario)


def test_the_style_of_the_vault_names_its_pages(root, engine, monkeypatch):  # noqa: F811
    asker = Asker(root, engine)
    tools = f"{base(root)}{'Notes/' if notes(root) else ''}Tools"
    variable = re.search(r"EVERMATTER_\w*FILENAME_STYLE\w*", Path(vault.__file__).read_text(encoding="utf-8")).group()

    async def scenario() -> None:
        pages = {f"{tools}/Hand plane.md": page("Hand plane"), f"{tools}/x.md": page("Hand Plane!"),
                 f"{tools}/hand-saw-2.md": page("Hand saw"), f"{tools}/2026-07-y.md": page("It's a café & more", "production-log"),
                 f"{tools}/z.md": page("🌊"), f"{tools}/Rule.md": page("Rule")}
        if not notes(root):
            pages |= {"p.md": page("Hand plane"), "q.md": page("Hand plane")}
        await put(root, pages)
        await asker.same("titles")
        monkeypatch.setenv(variable, "slug")
        found = names((await asker.same("slugs"))["pages"])
        assert found["Hand plane.md"] == "hand-plane.md" and found["2026-07-y.md"].startswith("2026-07-it-s-a-cafe")
        await put(root, {f"{tools}/z.md": page("鉋")})
        await asker.refused("a letter whose slug the engine does not know", "name_unresolved")
        # Python answers such a vault with the text of its own error on each page.
        monkeypatch.setenv(variable, "kebab")
        assert (await asyncio.to_thread(python, root))["pages"][0]["reason"]
        await asker.refused("a style that nobody has", "page_unported")

    run(scenario)


def test_a_policy_that_comes_while_the_call_runs_stops_the_reply(root, engine):  # noqa: F811
    asker = Asker(root, engine)
    tools = f"{base(root)}{'Notes/' if notes(root) else ''}Tools"

    async def scenario() -> None:
        await put(root, {f"{tools}/plane.md": page("Jack plane")})
        await asker.same("before")
        # Reading this file takes the engine a while, and it holds the file open meanwhile.
        slow = root / tools / ".kept" / "slow.md"
        slow.parent.mkdir()
        with slow.open("wb") as file:
            file.truncate(48 << 20)
        descriptors, came = Path(f"/proc/{asker.process.pid}/fd"), threading.Event()
        tombstones = policy.governance_root(root) / lifecycle.TOMBSTONE_DIR

        def interfere() -> None:
            until = time.monotonic() + 60
            while time.monotonic() < until:
                for descriptor in descriptors.iterdir():
                    try:
                        is_open = os.readlink(descriptor) == str(slow)
                    except OSError:
                        continue
                    if is_open:
                        tombstones.mkdir(parents=True)
                        came.set()
                        return

        frame = await asyncio.to_thread(frame_of, root)
        thread = threading.Thread(target=interfere)
        thread.start()
        reply = await asyncio.to_thread(lambda: asker.client.request("drift", {}, **frame))
        await asyncio.to_thread(thread.join)
        assert came.is_set(), "the engine never opened the file"
        assert (reply.status, reply.reason, reply.reply) == ("not_served", "governance", None)
        tombstones.rmdir()
        slow.unlink()
        await asker.same("after")

    run(scenario)


def test_a_mounted_folder_on_the_way_refuses(root, engine):  # noqa: F811
    asker = Asker(root, engine)
    tools = f"{base(root)}{'Notes/' if notes(root) else ''}Tools"

    async def scenario() -> None:
        await put(root, {f"{tools}/plane.md": page("Jack plane")})
        folder = root / tools / ".mounted"
        folder.mkdir()
        mounted = subprocess.run(["mount", "-t", "tmpfs", "tmpfs", str(folder)], capture_output=True, check=False)
        if mounted.returncode != 0:
            folder.rmdir()
            pytest.skip("this machine cannot mount a folder")
        try:
            await asker.same("an empty mounted folder")
            (folder / "a.md").write_text("# Mounted\n", encoding="utf-8")
            await asker.refused("a file in a mounted folder", "vault_layout")
        finally:
            subprocess.run(["umount", str(folder)], check=True)

    run(scenario)

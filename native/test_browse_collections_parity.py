"""Browse a vault whose store holds collections, through Python and through the built read engine.

Python is the oracle: it counts and names a collection's file only while the file's bytes are the store's render of
now, and leaves any other out in silence. The engine gives the same JSON text, or it refuses by a named reason. Each
test names what the engine must serve and each refusal that it expects. Every vault is built in both layouts.

Run it as ``native/test_read_page_parity.py`` says.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing

import pytest
import test_browse_parity
import yaml
from test_browse_parity import NOTE, Shelf, names, shelf  # noqa: F401
from test_hunt_Q1 import mounted
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import call, import_files, published, written
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401

from evermatter import records, vault
from evermatter.collection_store import capability, connection

pytestmark = pytest.mark.timeout(400)

HEAD = """---
type: collection
exomem_id: 00000000-0000-4000-8000-0000000000{number:02}
title: {title}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: {strategy}
  source: {source}
  format_version: 1
"""

#: A row in a file of its own.
TOOLS = HEAD + """item_schema:
  natural_key: [tool]
  fields:
    weight: {{type: number}}
    tool: {{type: string, required: true}}
    note: {{type: string}}
    bought: {{type: date}}
    count: {{type: integer}}
    lent: {{type: boolean}}
    marks: {{type: array, items: {{type: string}}}}
    maker:
      type: object
      properties:
        town: {{type: string}}
        name: {{type: string}}
    parts:
      type: array
      items:
        type: object
        properties:
          name: {{type: string, required: true}}
          size: {{type: string}}
---
"""

#: Rows that are the entries of one file, in either order.
WALKS = HEAD + """  section: {{level: 2, title: Entries}}
  item_heading:
    level: 3
    fields: [{{name: day, type: date, format: '%Y-%m-%d'}}, {{name: place, type: string}}]
    separator: ' \u00b7 '
    note: {{field: remark, open: ' (', close: ')'}}
  child_rows: {{prefix: '- ', delimiter: '|', fields: [plant, height], container_field: seen}}
  insertion: {order}
item_schema:
  natural_key: [day, place]
  fields:
    place: {{type: string, required: true}}
    day: {{type: date, required: true}}
    remark: {{type: string}}
    seen:
      type: array
      items:
        type: object
        properties:
          plant: {{type: string, required: true}}
          height: {{type: string, required: true}}
---
"""

VIEWS = """views:
  heavy: {{query: {{filters: [{{column: weight, op: gte, value: 1.5}}], columns: [weight, tool], limit: 5}}, sort: [weight, desc]}}
  all: {{query: {{}}}}
"""

HAMMER = {"weight": 1.5, "tool": "Hammer", "note": "tidy \u00f5", "bought": "1998-05-04", "count": 3, "lent": True,
          "marks": ["north", "a: b", "7"], "maker": {"town": "yes", "name": "Ines \u00b7 Co"},
          "parts": [{"size": "12", "name": "head"}, {"name": "it's"}]}

SEEN = [{"day": f"2026-01-{day:02}", "place": place, **({"remark": f"wind {day}"} if day % 2 else {}),
         "seen": [{"plant": "Sedge", "height": "06"}] * (day % 3)} for day in (5, 2, 9) for place in ("pond", "\u00d5u")]

#: Texts that a YAML writer quotes, escapes or leaves bare, each by a rule of its own.
TEXTS = ["yes", "No", "~", "null", "1_000", "0x1F", "0o17", "010", "1e3", "1.0e+3", ".5", "+1", "12:30", "2026-01-02", "- x", "-x",
         "a #b", "a#b", "a: b", "a:b", "'q'", "say \"so\"", "it's", "?x", "? x", "%p", "@x", "`x", "!t", "&a", "*b", "|", ">", "=", "<<",
         "\u00e9t\u00e9", "\u65e5\u672c", "a\\b", "...x", "--", "a,b", "[a]", "{b}", "y", "off", ".inf", "\u00a0x", "x\u2019s", "# x",
         "x:", "1,5", "\U0001f6a2 x", "word " * 30 + "end"]


def manifest(shape: str, number: int, title: str, **more) -> str:
    strategy, source = ("markdown-log", "Log.md") if shape is WALKS else ("markdown-items", "Items")
    return shape.format(**{"number": number, "title": title, "strategy": strategy, "source": source, "order": "newest-first", **more})


@pytest.fixture
def stock(shelf, monkeypatch):  # noqa: F811
    """Make collections whose rows have files, as a vault holds them after its import into the store."""
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})
    records_folder = f"{shelf.base}Records"

    def make(collections: dict[str, tuple[str, list[dict]]]) -> str:
        with monkeypatch.context() as patch:
            # The store keeps the files of a collection that it took in, but it creates no such collection.
            patch.setattr(records, "require_store_storage", lambda _manifest: None)
            for folder, (text, rows) in collections.items():
                shelf.collection(f"{records_folder}/{folder}/_collection.md", text, rows)
        asyncio.run(written(shelf.root))
        import_files(shelf.root)
        asyncio.run(published(shelf.root))
        settle(shelf)
        return records_folder

    async def append(client, path: str, _text: str, rows: list[dict]) -> None:
        for row in rows:
            await call(client, "record_memory", {"action": "append", "collection": path, "item": row, "why": "One more"})

    def add(path: str, row: dict) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(test_browse_parity, "collection", append)
            shelf.collection(path, "", [row])

    shelf.append = add
    return make


def settle(shelf) -> None:  # noqa: F811
    """Wait until every file of a collection is published. An imported file keeps its first bytes until then."""
    def stamped(path: str) -> bool:
        file = shelf.root / path
        return file.exists() and b"exomem" in file.read_bytes().replace(b"exomem_id", b"").replace(b"exomem-record-id", b"")

    for _attempt in range(600):
        with closing(sqlite3.connect(f"file:{connection.store_path(shelf.root)}?mode=ro", uri=True)) as store:
            rows = store.execute("SELECT path,kind,state FROM projection_state").fetchall()
        # A history page has no stamp.
        if all(state == "current" and (kind == "history" or stamped(path)) for path, kind, state in rows):
            return
        time.sleep(0.1)
    raise AssertionError("the collections were never published")


def files(reply: dict) -> int:
    return reply["totals"]["files"]


def test_a_collections_files_are_counted_and_listed(shelf, stock):  # noqa: F811
    shelf.page("Shapes/page.md")
    folder = stock({
        "Tools": (manifest(TOOLS, 11, "Tools"), [HAMMER, {"tool": "Saw"}, {"tool": "Adze", "marks": [], "count": -4}]),
        "One": (manifest(TOOLS, 12, "One tool"), [{"tool": "Rake", "note": "kept"}]),
        "None": (manifest(TOOLS, 13, "No tools"), []),
        "Walks": (manifest(WALKS, 14, "Walks"), SEEN),
        "Paths": (manifest(WALKS, 15, "Paths", order="oldest-first"), SEEN[:1]),
        "Quiet": (manifest(WALKS, 16, "Quiet"), []),
    })
    # Files beside the collections, and folders that no file fills.
    shelf.file(f"{folder}/Tools/reading list.md", NOTE)
    shelf.file(f"{folder}/Tools/broken.md", b"---\ntype: note\n---\n\xff")
    shelf.file(f"{folder}/Tools/plan.pdf", b"%PDF")
    shelf.folder(f"{folder}/Tools/Drawings/Old")
    shelf.folder(f"{folder}/None/Items")
    before = shelf.same({"path": folder})
    assert files(before) >= 4 + 2 + 1 + 2 + 2 + 1 + 3
    for path in ("", shelf.base.rstrip("/"), folder, f"{folder}/Tools", f"{folder}/Tools/Items", f"{folder}/Walks"):
        for limits in ({}, {"max_depth": 0, "samples": 0}, {"max_depth": 1, "samples": 1}, {"max_depth": 50, "samples": 50}):
            shelf.same({"path": path, **limits})
        for recursive in (False, True):
            listed = shelf.pages({"path": path, "recursive": recursive, "limit": 4})
            assert names(*listed) == names(*shelf.pages({"path": path, "recursive": recursive}))
    assert {"_collection.md", "Log.md"} == set(names(shelf.same({"path": f"{folder}/Walks", "mode": "list"})))
    assert len(names(shelf.same({"path": f"{folder}/Tools/Items", "mode": "list"}))) == 3
    # The door gets a record of each file that decides a part of the reply, also of one that is only counted.
    told = {record["path"] for record in shelf.engine({"path": folder}).records}
    collection_files = {str(file.relative_to(shelf.root)) for file in (shelf.root / folder).rglob("*.md")
                        if file.name not in ("reading list.md", "broken.md")}
    assert collection_files <= told

    # A frame that names a collection as one that the store may not speak for yet, or that lacks one.
    def unproven(state: dict) -> dict:
        owned = [{**entry, "admitted": False} for entry in state["release"]["owned"]]
        return {**state, "release": {**state["release"], "owned": owned}}

    def forgotten(state: dict) -> dict:
        return {**state, "release": {**state["release"], "owned": state["release"]["owned"][1:]}}

    for change in (unproven, forgotten):
        shelf.refused({"path": folder}, "collection_pending", change=change)


def test_a_file_that_is_not_the_render_hands_the_call_back(shelf, stock):  # noqa: F811
    folder = stock({
        "Tools": (manifest(TOOLS, 11, "Tools"), [HAMMER, {"tool": "Saw"}]),
        "Walks": (manifest(WALKS, 14, "Walks"), SEEN[:2]),
    })
    items = f"{folder}/Tools/Items"
    whole = files(shelf.same({"path": folder}))
    hammer = next(file for file in (shelf.root / items).iterdir() if b"Hammer" in file.read_bytes())
    cases = {"item": (hammer, items), "manifest": (shelf.root / folder / "Tools/_collection.md", f"{folder}/Tools"),
             "log": (shelf.root / folder / "Walks/Log.md", f"{folder}/Walks")}
    for kind, (file, inside) in cases.items():
        text = file.read_bytes()
        for changed in (text + b"\n", text.replace(b"\n", b"\r\n"), text.replace(b"  v: 1", b"  v: 2").replace(b" v=1", b" v=2"), b""):
            if changed == text:
                continue
            file.write_bytes(changed)
            # Python says nothing of the file that it leaves out.
            assert files(shelf.python({"path": folder})) < whole, kind
            for path in ("", folder, inside):
                shelf.refused({"path": path}, "collection_shape")
            shelf.refused({"path": inside, "mode": "list"}, "collection_shape")
        file.write_bytes(text)
        assert files(shelf.same({"path": folder})) == whole

    text = hammer.read_bytes()
    # A copy, a page of a person's own and a file that is no page are none of the collection's.
    for name, data in (("Hammer copy.md", text), ("my own.md", NOTE), ("scan.bin", b"x"), ("bytes.md", b"\xff"), ("empty.md", b"")):
        extra = shelf.root / items / name
        shelf.file(f"{items}/{name}", data)
        assert name not in names(shelf.python({"path": items, "mode": "list"}))
        shelf.refused({"path": items, "mode": "list"}, "collection_shape")
        shelf.refused({"path": folder}, "collection_shape")
        extra.unlink()
    # Another case and another spelling of a name.
    for name in ("_COLLECTION.md", "_\uff43ollection.md"):
        extra = shelf.root / folder / "Tools" / name
        extra.write_bytes(text)
        served = shelf.engine({"path": f"{folder}/Tools", "mode": "list"})
        assert (served.status, served.reason) in {("not_served", "collection_shape"), ("not_served", "name_unresolved")}, name
        extra.unlink()
    shelf.file(f"{folder}/Tools/Held/one.md", NOTE)
    shelf.refused({"path": f"{folder}/Tools"}, "collection_shape")
    (shelf.root / folder / "Tools/Held/one.md").unlink()
    (shelf.root / folder / "Tools/Held").rmdir()

    renamed = hammer.with_name("Sledge.md")
    hammer.rename(renamed)
    shelf.refused({"path": items}, "collection_shape")
    renamed.unlink()
    # A file that is gone is a file less for both.
    assert files(shelf.same({"path": folder})) == whole - 1
    outside = shelf.file(f"{shelf.loose}/kept.md", text)
    for link in (os.symlink, os.link):
        link(shelf.root / outside, hammer)
        shelf.same({"path": f"{shelf.base}Records/Walks"})
        oracle, served = shelf.python({"path": items}), shelf.engine({"path": items})
        assert served.status == "not_served" or json.dumps(served.reply) == json.dumps(oracle)
        hammer.unlink()
    hammer.write_bytes(text)
    assert files(shelf.same({"path": folder})) == whole


def test_a_text_is_written_as_pythons_yaml_writes_it(shelf, stock):  # noqa: F811
    """Each text stands as a member, in a list and inside an object, where Python writes it by three rules."""
    def listed(text: str) -> bool:
        """Whether Python can write the text in a list on one line. It refuses such a row at the save."""
        try:
            return yaml.safe_load(f"[{vault.yaml_scalar(text)}, x]") == [text, "x"]
        except yaml.YAMLError:
            return False

    rows = [{"tool": f"T{number:02}", "note": text, "maker": {"name": text}, "parts": [{"name": text}],
             **({"marks": [text, "x"]} if listed(text) else {})} for number, text in enumerate(TEXTS)]
    assert sum("marks" in row for row in rows) > 30
    items = stock({"Tools": (manifest(TOOLS, 11, "Tools"), rows)}) + "/Tools/Items"
    every = {file: file.read_bytes() for file in (shelf.root / items).iterdir()}
    assert len(every) == len(TEXTS)
    left = {}
    for file in every:
        file.unlink()
    for file, data in every.items():
        file.write_bytes(data)
        assert files(shelf.python({"path": items})) == 1
        served = shelf.engine({"path": items, "mode": "list"})
        if served.status != "served":
            left[data.split(b"tool: ")[1][:3].decode()] = served.reason
        file.unlink()
    for file, data in every.items():
        if data.split(b"tool: ")[1][:3].decode() not in left:
            file.write_bytes(data)
    assert files(shelf.same({"path": items})) == len(TEXTS) - len(left)
    # PyYAML folds a long line, the start of a document is no plain text, and a letter past the first plane is not ported.
    refused = {TEXTS[int(name[1:])]: reason for name, reason in left.items()}
    # The listing reads the header for its type, and leaves this shape of a text to Python.
    assert refused.pop("?x") == "page_unported"
    assert refused == dict.fromkeys(["...x", "\U0001f6a2 x", TEXTS[-1]], "collection_shape")


def test_a_collection_of_the_store_shows_its_pages_and_its_history(shelf, stock):  # noqa: F811
    folder = stock({"Tools": (manifest(TOOLS, 11, "Tools"), [HAMMER])})
    shelf.same({})
    text = manifest(TOOLS, 21, "Works", strategy="sqlite").replace("item_schema:\n", VIEWS.format() + "item_schema:\n")
    for number, count in (("Works", 3), ("Bare", 0)):
        shelf.collection(f"{folder}/{number}/_collection.md", text if count else manifest(TOOLS, 22, "Bare", strategy="sqlite"),
                         [HAMMER, {"tool": "Saw", "weight": 2}, {"tool": "Adze"}][:count])
    asyncio.run(published(shelf.root))
    settle(shelf)
    pages = names(shelf.same({"path": f"{folder}/Works/Items", "mode": "list"}))
    assert pages == ["_summary.md", "_view-all.md", "_view-heavy.md"]
    assert files(shelf.same({"path": f"{folder}/Works/Items"})) == 3
    assert files(shelf.same({"path": f"{folder}/Bare/Items"})) == 1
    # Both prove the page of the history from the whole chain of events (`test_browse_history_parity`).
    for args in ({}, {"path": folder}, {"path": f"{folder}/Works"}):
        shelf.same(args)
    assert "_history.md" in names(shelf.same({"path": f"{folder}/Works", "mode": "list"}))
    shelf.same({"path": f"{folder}/Tools"})
    page = shelf.root / folder / "Works/Items/_view-heavy.md"
    data = page.read_bytes()
    page.write_bytes(data.replace(b"1.5", b"1.6"))
    shelf.refused({"path": f"{folder}/Works/Items"}, "collection_shape")
    page.write_bytes(data)
    shelf.same({"path": f"{folder}/Works/Items"})


def test_a_presentation_is_left_to_python(shelf, stock):  # noqa: F811
    text = manifest(TOOLS, 11, "Tools").replace(
        "item_schema:\n", "item_presentation:\n  version: 1\n  title: tool\n  summary: [weight]\nitem_schema:\n")
    folder = stock({"Tools": (text, [HAMMER]), "Walks": (manifest(WALKS, 14, "Walks"), SEEN[:1])})
    shelf.same({"path": f"{folder}/Walks"})
    shelf.refused({"path": f"{folder}/Tools/Items"}, "collection_shape")
    shelf.refused({}, "collection_shape")


def test_what_changes_while_the_call_runs_is_no_part_of_an_answer(shelf, stock, engine):  # noqa: F811
    rows = [{"tool": f"Tool {number}", "note": "oiled"} for number in range(25)]
    folder = stock({"Tools": (manifest(TOOLS, 11, "Tools"), rows)})
    oracle = shelf.same({"path": folder})

    # The time ends between two files.
    looks = engine[1].with_name("looks")
    reasons = set()
    for count in (1, 5, 20, 45):
        looks.write_text(str(count))
        reasons.add(shelf.engine({"path": folder}).reason)
    looks.unlink()
    assert "deadline" in reasons and reasons <= {"deadline", None}

    # A row whose page still waits, as the store says it in the moment after a save.
    path = connection.store_path(shelf.root)
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as store:
        before = store.execute("SELECT count(*) FROM items").fetchone()[0]

    def save_a_row(state: dict) -> dict:
        shelf.append(f"{folder}/Tools/_collection.md", {"tool": "Late saw"})
        return state

    served = shelf.engine({"path": folder}, change=save_a_row)
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as store:
        assert store.execute("SELECT count(*) FROM items").fetchone()[0] == before + 1
    assert (served.status, served.reason) == ("not_served", "collection_shape")
    settle(shelf)
    items = f"{folder}/Tools/Items"
    assert files(shelf.same({"path": items})) == files(oracle)

    # A policy that comes after the frame was made.
    def restrict(state: dict) -> dict:
        shelf.file(f"{shelf.base}_Governance/scopes/tools.yaml",
                   'governance_version: 1\nid: tools\nname: Tools\npaths: ["Records/**"]\n')
        return state

    shelf.refused({"path": items}, "governance", change=restrict)


def test_a_mounted_folder_is_left_to_python(shelf, stock, request):  # noqa: F811
    shelf.served += 1
    if not mounted(request):
        return
    folder = stock({"Tools": (manifest(TOOLS, 11, "Tools"), [HAMMER])})
    items = shelf.root / folder / "Tools/Items"
    shelf.same({"path": f"{folder}/Tools"})
    subprocess.run(["mount", "--bind", items, items], check=True)
    try:
        served = shelf.engine({"path": f"{folder}/Tools"})
        assert served.status == "not_served", served.reply
    finally:
        subprocess.run(["umount", "-l", items], check=True)

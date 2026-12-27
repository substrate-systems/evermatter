"""Compare the engine's audit of indexes, stored originals and receipts with Python's.

Python is the oracle: ``commands.op_audit`` on the same vault. A reply must be the same text, with the keys in Python's
order at every depth. Every case that the engine leaves to Python names the reason, and each test counts what the engine
served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    save,
    store_vault,
)
from test_recall_parity import indexed  # noqa: E402
from test_review_parity import LAYOUTS, Side, held_at, page  # noqa: E402
from test_search_parity import serving  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    audit,
    claims,
    commands,
    context_catalogue,
    deferred_index,
    domain_packs,
    find,
    index_paths,
    init,
    memory_refs,
    original_fixity,
    read_engine_audit_contradictions_state,
    read_engine_audit_dates_state,
    read_engine_audit_fields_state,
    read_engine_audit_indexes_state,
    read_engine_audit_links_state,
    read_engine_audit_outcomes_state,
    read_engine_audit_pages_state,
    read_engine_audit_recurring_state,
    read_engine_audit_state,
    read_engine_client,
    vault_skills,
)
from evermatter import sidecar_repair as repair  # noqa: E402
from evermatter.collection_store import connection, served_import  # noqa: E402
from evermatter.domain_packs import held, record  # noqa: E402
from evermatter.governance import policy, receipts  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# `native/` has no conftest. The other modules here get the shared fixtures from `-p conftest`, which pytest refuses
# in one run with a file of `tests/`. Held by the module, they isolate its tests in both.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)


class Audited(Side):
    """One vault with the engine open on it, and the two answers to an audit."""

    mode = "audit"

    def python(self, args: dict) -> str:
        return json.dumps(commands.op_audit(self.root, **args), ensure_ascii=False)

    def frame(self, categories: object = None) -> dict:
        """The frame of a call, with the parts of the groups that its categories name, or with every part."""
        frame = owner_frame(self.root)
        named = categories if isinstance(categories, list) else None
        state = frame["state"]["audit"] = read_engine_audit_state.audit_frame_state(self.root, named)
        # The derived files that the state names are granted with the store's own.
        folder = Path(frame["store"]["root"])
        for name in read_engine_audit_state.granted_files(state):
            if (folder / name).is_file():
                frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
        return frame

    def ask(self, args: dict, **frame) -> read_engine_client.EngineReply:
        request = self.frame(args.get("categories"))
        for name, change in frame.items():
            request[name] = change(request[name])
        return self.engine.request("audit", args, **request)

    def sql(self, statement: str, *values, file: Path | None = None) -> list:
        with closing(sqlite3.connect(file or connection.store_path(self.root), timeout=30)) as store:
            rows = store.execute(statement, values).fetchall()
            store.commit()
            return rows

    def copied(self, path: str, to: str) -> None:
        """A stored page under a name that no door writes beside another one."""
        columns = [name for _, name, *_ in self.sql("PRAGMA table_info(store_pages)") if name != "path"]
        self.sql(f"INSERT INTO store_pages(path, {', '.join(columns)}) SELECT ?, {', '.join(columns)} FROM store_pages WHERE path = ?", to, path)

    async def found(self, *categories: str) -> list[dict]:
        """The findings of these categories, which the engine gives in both details as Python does."""
        full = await self.same({"categories": list(categories), "detail": "full"})
        await self.same({"categories": list(categories)})
        return full["findings"]

    async def left(self, reason: str, *categories: str) -> None:
        """The engine leaves these categories to Python, by this name."""
        for _attempt in range(50):
            # The gate of the store closes for moments while the service hands it on.
            if (await asyncio.to_thread(self.ask, {"categories": list(categories)})).reason in (reason, None) or reason == "store_closed":
                break
            await asyncio.sleep(0.1)
        served = await asyncio.to_thread(self.ask, {"categories": list(categories)})
        # A store that cannot be read is an error of the engine, not a shape that Python answers.
        status = "error" if reason == "store_error" else "not_served"
        assert (served.status, served.reason) == (status, reason), (categories, served)
        self.told[reason] += 1


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Audited(root, engine_client, LAYOUTS[request.param])


# --- The layer -------------------------------------------------------------------------------


def test_the_state_names_the_held_part_as_the_engine_does():
    source = (REPOSITORY / "native/read-engine/src/audit/indexes.rs").read_text(encoding="utf-8")
    assert f'pub const HELD: &str = "{domain_packs.HOLD_REVIEW_CATEGORY}";' in source


def test_each_category_has_one_stage_in_the_order_of_python_and_the_state_of_its_group():
    layer = (REPOSITORY / "native/read-engine/src/audit/mod.rs").read_text(encoding="utf-8")
    stages = layer.split("const STAGES", 1)[1].split("];\n", 1)[0].replace("indexes::HELD", f'"{domain_packs.HOLD_REVIEW_CATEGORY}"')
    [swept] = read_engine_audit_contradictions_state.CATEGORIES
    served = re.findall(r'"(\w+)"', stages.replace("contradictions::CATEGORY", f'"{swept}"'))
    groups = (
        read_engine_audit_dates_state, read_engine_audit_indexes_state, read_engine_audit_contradictions_state,
        read_engine_audit_links_state, read_engine_audit_fields_state, read_engine_audit_outcomes_state,
        read_engine_audit_pages_state, read_engine_audit_recurring_state,
    )
    reviewed = read_engine_audit_state.REVIEWED
    assert sorted(served) == sorted([*(category for group in groups for category in group.CATEGORIES), *reviewed])
    assert read_engine_audit_state.served_categories() == set(served) >= set(audit.ALL_CATEGORIES)
    named = {"uncompiled_episode": "review_state_module.EPISODE_BACKLOG"}
    named |= dict.fromkeys(audit.DUPLICATE_CATEGORIES, "duplicate_categories")
    named |= dict.fromkeys(reviewed - {"stale_review"}, "backlog_families")
    named |= dict.fromkeys(("broken_wikilink", "forward_reference"), "link_categories")
    named |= dict.fromkeys(("artifact_role_promotion", "transient_state_review"), "role_families")
    order = re.findall(r"with stage\((.+?)\) as run", inspect.getsource(audit.audit))
    # A stage names its category as a text or by a constant of the module.
    named |= {getattr(audit, name): name for name in order if isinstance(getattr(audit, name, None), str)}
    at = [order.index(named.get(category, f"'{category}'")) for category in served]
    assert at == sorted(at)


def test_the_checks_of_two_groups_answer_one_call(side):
    async def scenario():
        async with serving():
            await side.write({"index.md": "- Sources: 5\n", "Notes/Shelf.md": page("Shelf", "Text.")})
            # A call of one group brings the part of that group alone.
            for category, group in (("index_drift", "indexes"), ("bridge_review", "dates")):
                assert set(side.frame([category])["state"]["audit"]) == {"common", group}
                await side.found(category)
            asked = ["bridge_review", "index_drift", "unfinished_experiments"]
            assert set(side.frame(asked)["state"]["audit"]) == {"common", "dates", "indexes"}
            assert [finding["category"] for finding in await side.found(*asked)] == ["index_drift"]
            for group in ("dates", "indexes"):
                def without(state, group=group):
                    return {**state, "audit": {name: part for name, part in state["audit"].items() if name != group}}
                await side.refused({"categories": asked}, "bad_frame", state=without)
            await side.left("index_missing", "original_fixity", *asked)

    asyncio.run(scenario())


def test_a_call_that_the_engine_does_not_know_goes_back(side):
    async def scenario():
        async with serving():
            await side.found("index_drift")
            for args in (
                {}, {"categories": None}, {"categories": []}, {"categories": ["name_drift"]},
                {"categories": ["index_drift", "stale_review"]}, {"categories": ["Index_drift"]}, {"categories": "index_drift"},
                {"categories": ["index_drift"], "detail": "whole"}, {"categories": ["index_drift"], "detail": None},
                {"categories": ["index_drift"], "legacy_sample_limit": 51}, {"categories": ["index_drift"], "legacy_sample_limit": -1},
                {"categories": ["index_drift"], "legacy_sample_limit": True}, {"categories": ["index_drift"], "legacy_sample_limit": 2.0},
                {"categories": ["index_drift"], "limit": 5},
            ):
                await side.refused(args, "args_unported")
            await side.same({"categories": ["index_drift", "index_drift"], "legacy_sample_limit": 0})
            await side.refused({"categories": ["index_drift"]}, "bad_frame", state=lambda state: {"read": state["read"]})

    asyncio.run(scenario())
    assert side.told["served"] == 3


def test_a_policy_that_comes_goes_back(side):
    async def scenario():
        async with serving():
            await side.found("index_drift")
            folder = policy.governance_root(side.root)
            folder.mkdir(parents=True, exist_ok=True)
            asked = side.frame()
            (folder / "rules.yaml").write_text("version: 1\n")
            served = side.engine.request("audit", {"categories": ["index_drift"]}, **asked)
            assert (served.status, served.reason) == ("not_served", "governance")

    asyncio.run(scenario())
    assert side.told["served"] == 2


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_walk_goes_back(side, engine, rule):  # noqa: F811
    """The engine is stopped where it lists a folder of pages, after it let the request in. The rule comes then."""
    async def scenario():
        async with serving():
            await side.found("index_drift")
            shelf = side.root / side.path("Sources/Books")
            shelf.mkdir(parents=True, exist_ok=True)
            # A long listing leaves the time to stop the engine in it. The service looks at each of these files too.
            for at in range(3_000):
                (shelf / f"note {at}.txt").touch()
            rules = access.access_config_path(side.root) if rule == "access" else policy.governance_root(side.root) / "rules" / "shelf.yaml"
            await side.found("index_drift")
            for _ in range(20):
                frame = await asyncio.to_thread(side.frame)
                with held_at(shelf, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "audit", {"categories": ["index_drift"]}, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("excluded:\n  - Sources/\n")
                served = await asking
                if during:
                    break
            assert during and (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told["served"] == 4


# --- The counts of the index page ------------------------------------------------------------

DRIFT = "index_drift"


def test_the_counts_of_the_index_page(side):
    async def scenario():
        async with serving():
            pages = {
                "Sources/Books/Oak.md": page("Oak", "Text.", type="source"), "Sources/Books/deep/Elm.md": page("Elm", "Text.", type="source"),
                "Sources/Books/_kept/Ash.md": page("Ash", "Text.", type="source"), "Sources/Books/index.md": "# Books\n",
                "Sources/_kept/Fir.md": page("Fir", "Text.", type="source"), "Sources/Loose.md": page("Loose", "Text.", type="source"),
                "Entities/People/Saw.md": page("Saw", "Text.", type="entity"), "Entities/Kilns/Kiln.md": page("Kiln", "Text."),
                "Entities/Tools/deep/Plane.md": page("Plane", "Text."), "Entities/Tools/_kept/Rasp.md": page("Rasp", "Text."),
            }
            notes = "Notes/" if side.managed else ""
            pages |= {f"{notes}Insights/Shelf.md": page("Shelf", "Text."), f"{notes}Insights/deep/Bench.md": page("Bench", "Text."),
                      f"{notes}Research/Mill/Stone.md": page("Stone", "Text."), f"{notes}Research/index.md": "# Research\n"}
            await side.write(pages)
            told = 0
            for text in (
                "", "no row", "- Sources: 3\n- Notes: 3\n- Entities: 2\n",
                "- Sources: 99 (books: 7)\n- Notes (research): 5\n- Notes (Insight): 1\n- Entities (person): 4\n- Notes ( RESEARCH ): 007\n",
                "- Sources (books): 2\n- Notes (it's): 0\n- Entities (kilns): 0\n- Entities (tool): 1\n- Notes ('a' \"b\"): 1\n",
                "- Sources: 12a\n- Notes: 5_\n- Entities: 4.\n * Sources: 1\n- sources: 4\n-  Notes: 1\n- Notes  :  2\n",
                "- Sources: 1\r\n- Notes: 8\r\n- Entities: 1\r\n", "- Sources: 1— pages\n- Notes: 2 – more\n- Entities: 3\u00a0x",
                "- Sources (a\n- Notes: 3\n): 3x\n- Entities (é É): 2\n", "- Notes: 1\n- Notes: 2\n- Sources: 0\n- Notes: 3\n",
                "\ufeff- Sources: 9\n- Notes (production-log): 0\n- Notes: 123456789012345678901234567890\n",
            ):
                await side.write({"index.md": text})
                told += len(await side.found(DRIFT))
            assert told >= 15
            for text in ("- Sources: ٣\n", "- Notes: 3é\n", "- Notes (a\x1cb): 3\n", "- Notes: " + "9" * 4301):
                await side.write({"index.md": text})
                await side.left("page_unported", DRIFT)
            side.sql("UPDATE store_pages SET body = CAST(? AS BLOB) WHERE path = ?", b"- Notes: 3\n\xff", side.path("index.md"))
            await side.left("page_unported", DRIFT)

            # What lies beside the store's pages: a name that the store leaves out counts, and a page's own name does not.
            await side.write({"index.md": "- Sources: 0\n- Notes: 0\n- Notes (insight): 0\n- Entities: 0\n- Entities (tool): 0\n- Entities (person): 0\n"})
            before = await side.found(DRIFT)
            managed = side.root / side.managed
            strays = ("Sources/Books/Stray.md", "Sources/Books/.dot.md", "Sources/Books/Oak.sync-conflict-1.md", "Sources/New/.hidden/Pine.md",
                      "Sources/Books/LOUD.MD", "Sources/Books/twice.md.md", "Entities/Tools/.oak.md", "Entities/People/index.md",
                      f"{notes}Insights/.dot/One.md", f"{notes}Insights/.dot/Two.MD", "Sources/.exomem-batch-1/x.md")
            for rel in strays:
                (managed / rel).parent.mkdir(parents=True, exist_ok=True)
                (managed / rel).write_text("text\n")
            (managed / "Sources/Books/.folder.md/deep").mkdir(parents=True)
            (managed / "Sources/Books/.folder.md/deep/.In.md").write_text("text\n")
            (managed / "Sources/Books/Folder.md").mkdir()
            (managed / "Sources/Books/Folder.md/.in.md").write_text("text\n")
            (managed / "Sources/Books/.link.md").symlink_to(managed / "Sources/Books/Oak.md")
            (managed / "Entities/Tools/Empty").mkdir()
            (managed / "Entities/places").mkdir()
            after = await side.found(DRIFT)
            assert before != after
            # Names in another case and another Unicode form are other pages of the store.
            await side.write({"Sources/Books/Empty.md": "", "Sources/Books/Ca\u0301st.md": "no line end", "Sources/Books/Gone.md": "---\ntype: source\n---"})
            for name in ("Sources/Books/C\u00e1st.md", "Sources/Books/OAK.md", "Entities/tools/Awl.md", "Sources/Books/SHOUT.MD", "Sources/Books/Folder.md/On.md"):
                side.copied(side.path("Sources/Books/Oak.md"), side.path(name))
            (managed / "Sources/Books/Gone.md").unlink()
            assert await side.found(DRIFT) != after
            (managed / "index.md").unlink()
            await side.found(DRIFT)

    asyncio.run(scenario())
    assert side.told["served"] >= 30


def test_an_index_page_that_is_not_there_or_cannot_be_counted(side):
    async def scenario():
        async with serving():
            await side.write({"index.md": "- Sources: 5\n"})
            assert len(await side.found(DRIFT)) == 1
            managed = side.root / side.managed
            other = side.root.parent / "elsewhere"
            other.mkdir()
            folder = managed / "Sources"
            kept = managed / "Kept"
            folder.rename(kept)
            await side.found(DRIFT)
            folder.symlink_to(other)
            await side.left("vault_layout", DRIFT)
            folder.unlink()
            kept.rename(folder)
            if os.geteuid():  # root reads every folder
                closed = folder / ".closed"
                closed.mkdir()
                closed.chmod(0)
                await side.left("vault_layout", DRIFT)
                closed.chmod(0o755)
            os.mkdir(os.fsencode(folder) + b"/.\xff")
            await side.left("name_unresolved", DRIFT)

    asyncio.run(scenario())
    assert side.told["served"] == 4


# --- The stored originals --------------------------------------------------------------------

FIXITY = "original_fixity"


def test_the_stored_originals_that_need_the_owner(side, monkeypatch):
    monkeypatch.delenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", raising=False)
    table = original_fixity.table_path(side.root)

    def meta(**values) -> None:
        with closing(original_fixity._connect(side.root)) as store, store:
            original_fixity._set_meta(store, **values)

    def row(path: str, state: str, cause=None, route=(), identity=None, at: int = 1) -> None:
        side.sql("INSERT INTO originals(path, sha256, kind, binding, stored, identity, state, cause, route) VALUES (?,?,?,?,0,?,?,?,?)",
                 path, f"{at:064x}", "file", f"{path}.md", identity, state, cause, json.dumps(route), file=table)

    async def scenario():
        async with serving():
            await side.left("index_missing", FIXITY)
            now = time.time()
            meta(pass_at=now)
            await side.left("index_behind", FIXITY)
            meta(walk_at=now)
            assert await side.found(FIXITY) == []
            row(side.path("Sources/Books/oak.pdf"), "verified")
            row(side.path("Sources/Books/pine.pdf"), "missing", "unknown", [
                {"source": "kept_copy", "path": "/elsewhere/pine.pdf", "refused": "hash_mismatch"},
                {"source": "pool_blob", "path": side.path("Sources/Books/blob/pine.gz")}, {"source": "media_store", "path": side.path("Sources/Books/pine.pdf")},
                {"source": "replica", "version": "7", "object": "x", "note": "\u00e9 \u2028"}])
            row(side.path("Sources/Books/ash.pdf"), "restored", None, [], '{"inode": 1}', 2)
            row(side.path("Sources/Books/\u00c4sche.pdf"), "corrupt_no_copy", "", [], None, 3)
            # A writer that stays open keeps its rows in its own log.
            with closing(sqlite3.connect(table)) as writer:
                writer.execute("PRAGMA wal_autocheckpoint=0")
                with writer:
                    writer.execute("INSERT INTO originals(path, sha256, kind, binding, state, cause) VALUES ('a.bin', 'b', 'blob', ?, 'missing', 'edited')",
                                   (side.path("Sources/Books/a.md"),))
                shown = await side.found(FIXITY)
            assert [item["severity"] for item in shown] == ["info", "error", "error", "error"]
            await side.same({"categories": [FIXITY, DRIFT]})
            meta(walk_error="unreadable")
            await side.found(FIXITY)

            for name, age in (("pass_at", 3 * 3600 + 60), ("walk_at", 2 * 86400 + 60)):
                meta(**{name: now - age})
                await side.left("index_behind", FIXITY)
                meta(**{name: now - age + 600})
                await side.found(FIXITY)
            monkeypatch.setenv("EVERMATTER_ORIGINAL_FIXITY_PASS_SECONDS", "10")
            await side.left("index_behind", FIXITY)
            monkeypatch.delenv("EVERMATTER_ORIGINAL_FIXITY_PASS_SECONDS")
            monkeypatch.setenv("EVERMATTER_ORIGINAL_FIXITY_CYCLE_DAYS", "12.5")
            await side.found(FIXITY)
            monkeypatch.setenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", "1")
            await side.left("index_missing", FIXITY)
            monkeypatch.delenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY")

            for column, value in (("route", "[1"), ("route", "{}"), ("route", '[{"path": "x"}]'), ("identity", "{")):
                [(kept,)] = side.sql(f"SELECT {column} FROM originals WHERE path = 'a.bin'", file=table)
                side.sql(f"UPDATE originals SET {column} = ? WHERE path = 'a.bin'", value, file=table)
                await side.left("page_unported", FIXITY)
                side.sql(f"UPDATE originals SET {column} = ? WHERE path = 'a.bin'", kept, file=table)
            await side.found(FIXITY)
            side.sql("UPDATE meta SET value = '2' WHERE key = 'schema'", file=table)
            await side.left("rows_outdated", FIXITY)
            side.sql("DROP TABLE meta", file=table)
            await side.left("store_error", FIXITY)

    asyncio.run(scenario())
    assert side.told["served"] == 15, side.told


# --- The held parts of a pack ----------------------------------------------------------------

HELD = domain_packs.HOLD_REVIEW_CATEGORY


def pack(side, name: str, held_parts: list[dict], **changes) -> Path:
    """Write the record of one installed pack with these parts."""
    plan = {"parts": [{"id": part["id"], "kind": part["kind"], "action": "present", "target": None, "page": part.pop("page", None)} for part in held_parts]}
    entry = {"version": "1.2.0", "id": name, "state": "installed", "plan_id": "", "plan": plan, "capabilities": [], "source": "x.zip",
             "parts": {part["id"]: part for part in held_parts}, **changes}
    path = side.root / record.record_rel(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"record_version": 1, "pack": entry}, indent=1), encoding="utf-8")
    return path


def test_the_held_parts_of_the_installed_packs(side):
    skill = {"kind": "skill", "target": side.path("Skills/plane/SKILL.md")}
    shelf = {"kind": "collection", "target": "0b3f", "page": side.path("Records/Shelf/_collection.md")}
    parts = [
        {"id": "zinc", "disposition": "created", **skill, "held": {"reason": "edited_by_you", "proposed": {"b": 1, "a": [1.5, None, "\u00e9"]}}},
        {"id": "awl", "disposition": "mapped", **skill, "base_version": "1.0.0", "held": {"reason": "mapped_changed", "note": "a note"}},
        {"id": "books", "disposition": "mapped", **shelf, "base_version": "1.2.0",
         "held": {"reason": held.switch.BLOCKING, "differences": ["field x"], "blocking": ["field x", "key"], "proposed": {}}},
        {"id": "kiln", "disposition": "mapped", **shelf, "held": {"reason": held.switch.BLOCKING, "blocking": []}},
        {"id": "loom", "disposition": "created", **shelf, "held": {"reason": held.compare.DELETED, "differences": []}},
        {"id": "mill", "disposition": "created", **{**shelf, "page": None}, "held": {"reason": held.compare.REVISE_REFUSED, "note": ""}},
        {"id": "nave", "disposition": "skipped", "kind": "vocabulary", "target": "kinds", "held": {}},
        {"id": "oven", "disposition": "created", **shelf, "held": {"reason": held.switch.BLOCKING, "differences": ["d"]}},
        {"id": "pail", "disposition": "created", **skill, "held": None}, {"id": "quern", "disposition": "created", **skill},
    ]

    async def scenario():
        async with serving():
            assert await side.found(HELD) == []
            path = pack(side, "reading-list", [dict(part) for part in parts])
            assert len(await side.found(HELD)) == 8
            pack(side, "tools", [dict(parts[0])], title="Tools \u00e9", creation_ids={}, dropped="install", switch_pending=None)
            (path.parent / "note.txt").write_text("no record")
            assert len(await side.found(HELD)) == 9

            plan = {"strategy": "keep \u00e9\u007f\U0001f6a2", "source_digest": "a", "observed_digest": "b", "resolutions": {"zinc": {"take_pack": True}},
                    "parts": [{"id": "zinc", "kind": "skill", "action": "create", "target": None, "page": None, "adds": ["a"], "before_hash": None}]}
            whole = {"state": "upgrading", "plan": plan, "plan_id": record.plan_fingerprint(plan), "creation_ids": {"zinc": "id"}}
            pack(side, "tools", [dict(parts[0])], **whole)
            assert len(await side.found(HELD)) == 9
            for damage in (
                {**whole, "plan_id": "other"}, {**whole, "creation_ids": {}}, {"plan": []}, {"plan": {"parts": [{"id": "a"}]}}, {"state": "gone"},
                {"id": "another"}, {"more": 1}, {"capabilities": [1]}, {"completed": {"a": 1}}, {"dropped": "x"}, {"taking": {"id": "a"}},
                {"parts": {"a": []}}, {"parts": {"a": {"id": "a", "held": {}}}}, {"parts": {"a": {**parts[0], "held": [1]}}}, {"earlier_sources": None},
                {"parts": {"a": {**parts[0], "base_skill_paths": {"a": 1}}}}, {"parts": {"a": {**parts[0], "base_collections": {"a": {}}}}},
                {"version": 1}, {"switch_pending": "install"},
            ):
                pack(side, "tools", [dict(parts[0])], **damage)
                answer = json.loads(await asyncio.to_thread(side.python, {"categories": [HELD]}))
                assert answer["meta"]["coverage"][HELD] == "unknown", damage
                await side.left("page_unported", HELD)
            for text in ("", "[]", "{", '{"record_version": 2}', "\ufeff{}"):
                path.write_text(text)
                await side.left("page_unported", HELD)
            other = side.root / record.record_rel("tools")
            for written in (path, other):
                written.unlink()
            assert await side.found(HELD) == []
            path.symlink_to(side.root / "nowhere")
            await side.left("page_unported", HELD)
            path.unlink()
            for number in range(record.PAGE_SIZE + 1):
                pack(side, f"pack-{number}", [dict(parts[0])])
            report = await side.same({"categories": [HELD]})
            assert report["meta"]["coverage"] == {HELD: "partial"} and len(report["findings"]) == record.PAGE_SIZE

    asyncio.run(scenario())
    assert side.told["served"] == 11, side.told


# --- What the store of the collections holds -------------------------------------------------

CORRECTIONS, GAPS = "collection_view_corrections", "collection_import_gaps"
REGISTER = """---
type: collection
exomem_id: 5b8f2a34-4c1d-4e6f-8a90-0c1b2d3e4f5a
title: Tool shelf
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [tool]
  fields:
    tool: {type: string, required: true}
---
"""


def test_the_edits_of_a_view_that_are_held(side):
    async def scenario():
        async with serving() as client:
            assert await side.found(CORRECTIONS) == []
            shelf = side.path("Records/Tool shelf/_collection.md")
            await call(client, "record_memory", {"action": "create", "manifest_path": shelf, "manifest_text": REGISTER, "why": "Start"})
            await call(client, "record_memory", {"action": "append", "collection": shelf, "item": {"tool": "plane"}, "why": "Add"})
            assert await side.found(CORRECTIONS) == []
            [(cid, metadata)] = side.sql("SELECT collection_id, governance_json FROM items")
            view = side.path("Records/Tool shelf/Items/Plane.md")
            hold = ("INSERT INTO held_candidates(held_id,collection_id,kind,code,candidate_json,view_path,governance_json,governance_hash) "
                    "VALUES (?,?,?,?,?,?,?,'')")
            side.sql(hold, "held-b", cid, "view-correction", "VIEW_CONFLICT", '{"action":"view-edit","item_key":null}', view, metadata)
            side.sql(hold, "held-a", cid, "view-correction", "VIEW_FOREIGN", '{"item_key":"none"}', side.path("Records/Tool shelf/Items/Saw.md"), metadata)
            side.sql(hold, "held-c", cid, "write-refusal", "REFUSED", "{}", view, metadata)
            assert [item["meta"]["held_id"] for item in await side.found(CORRECTIONS)] == ["held-a", "held-b"]

            for damaged in (None, "{", "{}", '{"classes":[],"projects":["Loud"],"tags":[]}', '{"classes":[],"projects":["other"],"tags":[]}',
                            '{"classes":[],"projects":[],"tags":["b","a"]}'):
                side.sql("UPDATE held_candidates SET governance_json=? WHERE held_id='held-c'", damaged)
                await side.left("page_unported", CORRECTIONS)
            side.sql("UPDATE held_candidates SET governance_json=? WHERE held_id='held-c'", metadata)
            await side.found(CORRECTIONS)
            rules = side.sql("SELECT name, sql FROM sqlite_schema WHERE type='trigger' AND tbl_name='collection_manifests'")
            with closing(sqlite3.connect(connection.store_path(side.root), timeout=30)) as store, store:
                # The rows only grow, so a damaged one needs the rule out of the way.
                for name, _ in rules:
                    store.execute(f'DROP TRIGGER "{name}"')
                store.execute("UPDATE collection_manifests SET manifest_hash='0'")
                for _, text in rules:
                    store.execute(text)
            # The store does not know the vault as its own any more, which the state says for Python too.
            assert side.frame()["state"]["audit"]["indexes"]["queues"]["admitted"] is None
            await side.left("store_closed", CORRECTIONS)

    asyncio.run(scenario())
    assert side.told["served"] == 8, side.told


def test_the_files_that_an_import_did_not_take(side):
    def put(key: str, value) -> None:
        text = value if isinstance(value, str) else json.dumps(value)
        side.sql("INSERT OR REPLACE INTO store_meta(key,value) VALUES (?,?)", key, text)

    async def scenario():
        async with serving():
            assert await side.found(GAPS) == []
            gap, acknowledged = served_import.GAP, served_import.GAP_ACK
            put(f"{gap}:shelf:10", {"paths": [side.path("Records/Shelf/Held/b.md"), side.path("Records/Shelf/Held/a.md")], "kind": "held"})
            put(f"{gap}:shelf:9", {"paths": [side.path("Records/Shelf/Held/c.md")], "n": 77, "acknowledged": None})
            put(f"{gap}:bench:1", {"paths": [side.path("Records/Bench/Held/d.md")]})
            put(f"{gap}:bench:2", {"paths": [side.path("Records/Bench/Held/e.md")]})
            put(f"{acknowledged}:bench:2", {"at": "2026-01-01T00:00:00Z"})
            put(f"{gap}s:bench:3", "no gap")
            shown = await side.found(GAPS)
            assert [item["meta"] for item in shown] == [{"collection_id": "bench", "gap": 1}, {"collection_id": "shelf", "gap": 9}, {"collection_id": "shelf", "gap": 10}]
            for key, value in ((f"{gap}:shelf:11", "{"), (f"{gap}:shelf:x", {"paths": ["a"]}), (f"{gap}:shelf:12", {"paths": []}), (f"{gap}:shelf:13", {}),
                               (f"{gap}:shelf:014", {"paths": ["a"]}), (f"{acknowledged}:shelf:9", "null")):
                put(key, value)
                await side.left("page_unported", GAPS)
                side.sql("DELETE FROM store_meta WHERE key=?", key)
            await side.found(GAPS)

    asyncio.run(scenario())
    assert side.told["served"] == 6, side.told


# --- The receipts ----------------------------------------------------------------------------

RECEIPTS = "governance_receipts"
ID = "a1b2c3d4-0000-4000-8000-0123456789ab"


def told_codes(findings: list[dict]) -> list[str]:
    return [item["detail"].split(":")[0] if item["severity"] == "error" else "foreign" for item in findings]


def linked(records: list[dict], **own) -> list[dict]:
    """The records with their numbers, their links and their hashes made new, as an honest writer makes them."""
    before, chain = receipts.GENESIS_HASH, []
    for number, entry in enumerate(records, 1):
        made = {**entry, "seq": number, "prev": before, **own}
        made["hash"] = before = receipts._record_hash(made)
        chain.append(made)
    return chain


def lines(records: list[dict]) -> bytes:
    return b"".join(json.dumps(record, ensure_ascii=False).encode() + b"\n" for record in records)


@pytest.fixture
def chain(side):
    """A chain of three months on this machine, with one operation that ended. Returns its folder."""
    append = lambda month, second, **event: receipts.append_event(side.root, timestamp=f"2001-{month}-02T03:04:{second:02d}Z", **event)  # noqa: E731
    for second in range(3):
        append("01", second, event_type="disclosure", payload={"outcomes": [{"ref": "Notes/one", "size": second}]})
    append("02", 0, event_type="credential_block", payload={"count": 1, "purpose": "reading"})
    append("02", 1, event_type="token_mint", payload={"token_id_digest": "a" * 64, "bounds_fingerprint": "b" * 64, "causation_id": "c" * 32})
    event = receipts.critical_event_id("an operation")
    intent = {"operation": "relayout", "prior": "1" * 64, "target": "2" * 64, "affected_ids": ["one"], "prepared": "3" * 64}
    append("03", 0, event_type="critical", phase="intent", event_id=event, payload=intent, critical=True)
    append("03", 1, event_type="critical", phase="committed", event_id=f"{event}:committed", payload={"causation_id": event, "outcome": "done"}, critical=True)
    return next(receipts._events_root(side.root).glob("*/2001-01.jsonl")).parent


def test_a_whole_chain_and_each_kind_of_damage(side, chain):
    first, second, third = (chain / f"2001-0{month}.jsonl" for month in (1, 2, 3))
    sidecar = index_paths.governance_sidecar_path(side.root)

    async def scenario():
        async with serving():
            assert await side.found(RECEIPTS) == []

            async def damaged(path: Path, data: bytes | None, *codes: str) -> None:
                whole = path.read_bytes()
                if data is None:
                    path.unlink()
                else:
                    path.write_bytes(data)
                assert told_codes(await side.found(RECEIPTS)) == list(codes)
                path.write_bytes(whole)

            # The last line lost its end, was lost whole, or was cut in the middle.
            end = third.read_bytes()
            await damaged(third, end[:-1], "truncated_evidence", "locator_divergence")
            await damaged(third, end.splitlines(keepends=True)[0], "durable_anchor_divergence", "locator_divergence", "truncated_tail", "unresolved_intent")
            await damaged(third, b"", "durable_anchor_divergence", "locator_divergence", "truncated_tail")
            third.write_bytes(end[:-40])
            assert "invalid_json" in side.python({"categories": [RECEIPTS]})
            await side.left("page_unported", RECEIPTS)
            third.write_bytes(end)
            # A file of the middle is gone.
            whole = second.read_bytes()
            second.unlink()
            assert {"broken_month_link", "sequence_break", "broken_link"} <= set(told_codes(await side.found(RECEIPTS)))
            second.write_bytes(whole)
            # One changed byte.
            await damaged(first, first.read_bytes().replace(b'"size":1', b'"size":7'), "hash_mismatch")
            await damaged(second, whole.replace(b"reading", b"writing"), "hash_mismatch")
            await damaged(third, end.replace(b'"done"', b'"gone"'), "hash_mismatch", "locator_divergence")
            await damaged(first, b"[]\n" + first.read_bytes(), "invalid_record")
            await damaged(first, first.read_bytes() + b" " * 70000 + b"\n", "record_too_large")
            await damaged(first, first.read_bytes().replace(b"\n", b"\r\n"))
            # Names that are no month, a copy that a sync tool made, and a folder that is no instance.
            odd = chain / "2001-13.jsonl"
            odd.write_bytes(b"")
            (chain / "2001-01.0000000000000000000.jsonl").write_bytes(b"")
            (chain / "notes.txt").write_bytes(b"")
            assert told_codes(await side.found(RECEIPTS)) == ["invalid_month_filename"] * 2
            for path in (odd, chain / "2001-01.0000000000000000000.jsonl"):
                path.unlink()
            copy = chain / "2001-01.Sync-Conflict-1.jsonl"
            copy.write_bytes(b"")
            (chain.parent / "elsewhere").mkdir()
            assert told_codes(await side.found(RECEIPTS)) == ["evidence_conflict", "invalid_instance_id"]
            (chain / "2001-02 (conflicted copy).jsonl").write_bytes(b"")
            await side.left("page_unported", RECEIPTS)
            (chain / "2001-02 (conflicted copy).jsonl").unlink()
            copy.unlink()
            (chain.parent / "elsewhere").rmdir()

            # A link and a second name of a file.
            os.link(first, side.root / "second")
            await side.left("page_unported", RECEIPTS)
            (side.root / "second").unlink()
            (chain / "more").symlink_to(side.root)
            await side.left("vault_layout", RECEIPTS)
            (chain / "more").unlink()
            assert await side.found(RECEIPTS) == []

            # What this machine remembers, in a sidecar that a writer holds open.
            with closing(sqlite3.connect(sidecar, timeout=30)) as store:
                store.execute("PRAGMA wal_autocheckpoint=0")
                [kept] = store.execute("SELECT durable_seq,durable_hash,observed_seq,observed_hash,path,byte_offset FROM receipts_head").fetchall()
                other = str(kept[4])
                for change, codes in (
                    ({"observed_seq": 5}, ["anchor_lag"]), ({"observed_seq": 9}, ["truncated_tail"]), ({"path": ""}, ["locator_absent"]),
                    ({"path": other.replace("03", "02")}, ["locator_divergence"]), ({"path": "2001-03.jsonl"}, ["locator_divergence"]),
                    ({"byte_offset": 1}, ["locator_divergence"]), ({"durable_hash": "0" * 64}, ["durable_anchor_divergence", "locator_divergence"]),
                    ({"durable_seq": 0, "durable_hash": "0" * 64, "path": "", "byte_offset": 0}, []),
                    ({"durable_seq": 0}, ["durable_anchor_divergence", "locator_divergence"]),
                    ({"durable_seq": 99}, ["durable_anchor_divergence", "locator_divergence"]),
                ):
                    with store:
                        store.execute(f"UPDATE receipts_head SET {', '.join(f'{name}=?' for name in change)}", list(change.values()))
                    assert told_codes(await side.found(RECEIPTS)) == codes, change
                    with store:
                        store.execute("UPDATE receipts_head SET durable_seq=?,durable_hash=?,observed_seq=?,observed_hash=?,path=?,byte_offset=?", kept)
                with store:
                    store.execute("UPDATE receipts_head SET path=?", ("./" + other,))
                await side.left("page_unported", RECEIPTS)
                with store:
                    store.execute("UPDATE receipts_head SET path=?", (other,))
                    [(mine,)] = store.execute("SELECT instance_id FROM receipt_instance").fetchall()
                    store.execute("UPDATE receipt_instance SET instance_id='no id'")
                assert told_codes(await side.found(RECEIPTS)) == ["invalid_instance_id"]
                with store:
                    store.execute("UPDATE receipt_instance SET instance_id=?", ("d" * 32,))
                assert told_codes(await side.found(RECEIPTS)) == ["sidecar_read_error"]
                with store:
                    store.execute("INSERT INTO receipts_head(instance_id,durable_seq,durable_hash,observed_seq,observed_hash,path,byte_offset) VALUES (?,2,?,2,?,'x/y',0)",
                                  ("d" * 32, "e" * 64, "e" * 64))
                assert told_codes(await side.found(RECEIPTS)) == ["durable_anchor_divergence", "locator_divergence", "truncated_tail"]
                with store:
                    store.execute("DELETE FROM receipt_instance")
                assert await side.found(RECEIPTS) == []
                with store:
                    store.execute("DROP TABLE receipt_instance")
                await side.left("store_error", RECEIPTS)

    asyncio.run(scenario())
    assert side.told["served"] == 56, side.told


def test_the_chain_of_another_machine_and_a_lost_sidecar(side, chain, monkeypatch):
    async def scenario():
        async with serving():
            # Another instance came with the vault. It is whole, and nothing here remembers it.
            other = chain.parent / ("0" * 31 + "f")
            other.mkdir()
            records = [json.loads(line) for name in ("2001-01", "2001-02", "2001-03") for line in (chain / f"{name}.jsonl").read_bytes().splitlines()]
            moved = linked(records, instance_id=other.name)
            (other / "2001-01.jsonl").write_bytes(lines(moved[:3]))
            (other / "2001-02.jsonl").write_bytes(lines(moved[3:4]))
            (other / f"2001-02.{5:019d}.jsonl").write_bytes(lines(moved[4:5]))
            (other / "2001-03.jsonl").write_bytes(lines(moved[5:]))
            assert told_codes(await side.found(RECEIPTS)) == ["foreign"]
            (other / f"2001-02.{5:019d}.jsonl").rename(other / f"2001-02.{6:019d}.jsonl")
            assert told_codes(await side.found(RECEIPTS)) == ["invalid_part_start", "foreign"]
            (other / f"2001-02.{6:019d}.jsonl").rename(other / f"2001-02.{5:019d}.jsonl")

            await side.write({"Sources/Books/Oak.md": page("Oak", "an oak")})
            sidecar = index_paths.governance_sidecar_path(side.root)
            real = side.frame

            def without(categories: object = None) -> dict:
                frame = real(categories)
                frame["store"]["files"].pop(sidecar.name, None)
                return frame

            monkeypatch.setattr(side, "frame", without)
            await side.left("index_missing", RECEIPTS)
            monkeypatch.setattr(side, "frame", real)
            await side.found(RECEIPTS)
            for name in (sidecar.name, f"{sidecar.name}-wal", f"{sidecar.name}-shm"):
                (sidecar.parent / name).unlink(missing_ok=True)
            assert told_codes(await side.found(RECEIPTS)) == ["foreign", "foreign"]
            assert not sidecar.exists()

    asyncio.run(scenario())
    assert side.told["served"] == 8, side.told


#: Changes of one receipt: what Python says of its envelope, for each rule of a receipt.
def variants() -> list[tuple[str, str, dict]]:
    digest, cause = "a" * 64, "b" * 32
    unit = f"{memory_refs.REF_PREFIX}{ID}#^x".replace("^", "")
    outcome = lambda **fields: {"outcomes": [fields]}  # noqa: E731
    state = {"manifest_digest": digest, "affected_refs": ["sha256:" + digest], "content_hashes": [digest], "exact_state_digest": digest, "causation_id": cause}
    intent = {"operation": "relayout", "prior": digest, "target": digest}
    told = [
        ("disclosure", "recorded", outcome(**{name: value}))
        for name, value in [
            ("ref", unit), ("ref", unit + "-"), ("ref", f"{memory_refs.REF_PREFIX}{ID}#unit-{digest}"), ("ref", f"{memory_refs.REF_PREFIX}{ID.upper()}"),
            ("ref", f"{memory_refs.REF_PREFIX}{ID}#"), ("ref", "a b"), ("ref", "x" * 256), ("ref", "x" * 257), ("ref", "-x"), ("ref", 1), ("ref", "\u00e9"),
            ("size", 2**31 - 1), ("size", 2**31), ("size", -1), ("size", True), ("size", 1.0), ("size", 10**30), ("level", 6), ("level", 7),
            ("decision", "released"), ("decision", "kept"), ("decision", []), ("representation", "page_body"), ("representation", ""),
            ("confirmation", "none"), ("confirmation", None), ("scope_ids", ["a"] * 128), ("scope_ids", ["a"] * 129), ("scope_ids", "a"),
            ("scope_label_digests", [digest]), ("scope_label_digests", [cause]), ("content_hash", digest), ("content_hash", digest.upper()),
            ("policy_fingerprint", cause), ("command", "read"), ("command", ""), ("release_grant_id", "x"), ("more", 1),
        ]
    ]
    told += [("disclosure", "recorded", payload) for payload in ({}, {"outcomes": {}}, {"outcomes": [1]}, {"outcomes": [{}] * 128}, {"outcomes": [{}] * 129},
                                                                {"outcomes": [], "more": 1}, {"outcomes": [], "_note": "kept"})]
    told += [(kind, "recorded", {**state, **change}) for kind in ("deletion", "recovery") for change in (
        {}, {"affected_refs": []}, {"affected_refs": [f"{memory_refs.REF_PREFIX}{ID}"]}, {"affected_refs": ["sha256:" + "c" * 64]}, {"content_hashes": [digest] * 2},
        {"content_hashes": digest}, {"causation_id": "x"}, {"manifest_digest": cause}, {"affected_refs": [None]})]
    told += [("deletion", "recorded", {"manifest_digest": digest})]
    told += [("credential_block", "recorded", change) for change in ({}, {"count": 1}, {"count": -1}, {"count": 1, "redaction_count": "1"}, {"count": 1, "command": "a b"})]
    token = {"token_id_digest": digest, "bounds_fingerprint": digest, "causation_id": cause}
    told += [("token_redeem", "recorded", change) for change in (token, {**token, "causation_id": digest}, {**token, "bounds_fingerprint": 1}, {"causation_id": cause})]
    told += [("critical", "intent", {**intent, **change}) for change in (
        {}, {"prior": 1}, {"prepared": "x"}, {"affected_ids": [1]}, {"parent_causation_id": cause, "intent_id": "one"}, {"parent_causation_id": "z"}, {"intent_id": " "})]
    told += [("critical", "committed", change) for change in ({"causation_id": digest}, {"causation_id": "x"}, {}, {"causation_id": digest, "outcome": ""})]
    told += [("critical", "aborted", {"causation_id": digest, "outcome": "none"}), ("critical", "recorded", {}), ("disclosure", "intent", {}), ("other", "recorded", {})]
    return told


def test_every_rule_of_a_receipt(side):
    """One foreign chain holds each variant between two whole receipts."""
    assert {kind for kind, _ in receipts._EVENT_PAYLOAD_FIELDS} == {
        "disclosure", "credential_block", "token_mint", "token_redeem", "deletion", "recovery", "critical"}
    folder = receipts._events_root(side.root) / ("0" * 32)
    folder.mkdir(parents=True)
    month = folder / "2001-01.jsonl"
    base = {"schema": receipts.SCHEMA, "event_id": "e" * 32, "event_type": "disclosure", "phase": "recorded", "timestamp": "2001-01-02T03:04:05Z",
            "instance_id": folder.name, "durable": True}

    def one(kind: str, phase: str, payload: dict) -> dict:
        known = "e" * 32 if kind != "critical" else "e" * 64 if phase == "intent" else "e" * 64 + ":" + phase
        return {**base, "event_type": kind, "phase": phase, "event_id": known, **payload}

    made = [one(*variant) for variant in variants()]
    shapes = [{"event_id": "E" * 32}, {"event_id": None}, {"schema": "receipt/v2"}, {"instance_id": "x"}, {"durable": 1}, {"timestamp": None}, {"event_type": 1},
              {"phase": ["recorded"]}, {"outcomes": [], "more": [1.5, 1e30, -0.0, "\u2028\u007f\t\"\\"]}, {"timestamp": "2001-02-02T03:04:05Z", "outcomes": []}]
    made += [{**base, "outcomes": [], **change} for change in shapes]
    made += [{name: value for name, value in {**base, "outcomes": []}.items() if name != "durable"}]
    after = [{"seq": 0}, {"seq": "1"}, {"seq": True}, {"prev": "zz"}, {"prev": "ab"}, {"hash": "a"}, {"hash": "AB" * 32}, {"hash": 1}, {"seq": 77}, {"prev": "f" * 64}]

    async def scenario():
        async with serving():
            chain = linked(made)
            month.write_bytes(lines(chain))
            shown = await side.found(RECEIPTS)
            assert len(shown) > 40 and {"invalid_envelope", "timestamp_month_mismatch", "competing_terminals"} <= set(told_codes(shown)), told_codes(shown)
            assert sum(item["detail"].endswith("invalid event schema") for item in shown) > 30
            good = {**base, "outcomes": []}
            month.write_bytes(lines([{**record, **change} for record, change in zip(linked([good] * len(after)), after, strict=True)]))
            assert {"sequence_break", "broken_link", "hash_mismatch", "invalid_envelope"} <= set(told_codes(await side.found(RECEIPTS)))
            for change in ({"timestamp": "2001-01-02T03:04:05+00:00"}, {"timestamp": "2001-01-02"}, {"timestamp": "2001-01-32T03:04:05Z"}, {"_path": "x"}, {"_offset": 1}):
                month.write_bytes(lines(linked([{**good, **change}])))
                await side.left("page_unported", RECEIPTS)
            for change in ({"prev": "ab " * 21 + "a"}, {"seq": 10**30}):
                month.write_bytes(lines([{**linked([good])[0], **change}]))
                await side.left("page_unported", RECEIPTS)
            [line] = lines(linked([good])).splitlines()
            for text in (b"\xef\xbb\xbf" + line, line.decode().encode("utf-16"), b"\xff", b"", b"{", line[:-1] + b',"n":NaN}', line[:-1] + b',"n":"\\ud800"}'):
                month.write_bytes(text + b"\n")
                await side.left("page_unported", RECEIPTS)
            month.write_bytes(line[:-1] + b',"seq":1}\n')
            assert told_codes(await side.found(RECEIPTS)) == ["foreign"]

    asyncio.run(scenario())
    assert side.told["served"] == 6, side.told


# --- The vectors and the graph ---------------------------------------------------------------

VECTORS, GRAPH = "embedding_drift", "graph_drift"


async def settled(side) -> None:
    """The derived rows and the files of the saved pages are there."""
    for _attempt in range(600):
        if side.sql("SELECT (SELECT count(*) FROM store_derivation_queue) + (SELECT count(*) FROM store_projection_queue)") == [(0,)]:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the service did not settle")


async def shelves(side) -> list[str]:
    """Pages of each shape, in folders that the walk meets in the order of the disk."""
    texts = {
        "Sources/Books/Oak.md": page("Oak", "an oak\\n\\ntwo"), "Sources/Books/Elm.md": "", "Sources/Books/Yew.md": "---\ntype: source\ntitle: Yew\n---",
        "Sources/Books/Ash.md": "no line end", "Sources/Books/Caf\u00e9.md": page("Caf\u00e9", "x"), "Sources/Books/Twice.md.md": page("Twice", "x"),
        "Sources/Books/Blank.md": "---\ntype: source\n---\n \n\t\u2003\n", "Notes/Insights/Plane.md": page("Plane", "x"), "Entities/Tools/Awl.md": page("Awl", "x"),
        "Sources/Books/Long.md": "word " * 3000, "Zinc/Deep/Down/Kiln.md": page("Kiln", "x"),
    }
    await side.write(texts)
    await settled(side)
    return [side.path(name) for name in texts]


def test_the_pages_that_the_vectors_miss(side, monkeypatch):
    sidecar = index_paths.sidecar_path(side.root)

    def row(path: str, time: float | None) -> None:
        side.sql("INSERT INTO chunks VALUES (?, ?)", path, time, file=sidecar)

    async def scenario():
        async with serving():
            paths = await shelves(side)
            assert not sidecar.exists() and await side.found(VECTORS) == []
            side.sql("CREATE TABLE chunks (file_path TEXT, file_mtime REAL)", file=sidecar)
            missing = [item["path"] for item in await side.found(VECTORS)]
            assert set(paths) <= set(missing) and not [path for path in missing if path.endswith(("index.md", "log.md"))]
            for number, path in enumerate(paths):
                os.utime(side.root / path, ns=(0, 1_700_000_000_500_000_000 + number * 1_000_000_000))
            await asyncio.sleep(0.2)
            row(paths[0], None)
            row(paths[1], 0)
            row(paths[2], 1_700_000_000.5)
            row(paths[2], 1_700_000_001.5)
            row(paths[3], 1_700_000_002.4999)
            row(paths[4], 1_700_000_003.5)
            row(paths[5], 1_700_000_003.0)
            for gone in ("Sources/Books/Gone.md", "Sources/Books/oak.md", "Sources/Books/Cafe\u0301.md"):
                row(side.path(gone), 5)
            for strange in ("", "/etc/x.md", "../x.md", "C:" "/x.md", "a\\b.md", "x.txt"):
                row(strange, 5)
            shown = await side.found(VECTORS)
            details = [item["detail"] for item in shown]
            assert sum("no longer on disk" in text for text in details) == 3 and sum("newer than sidecar" in text for text in details) == 4, details
            assert details.index("file has no sidecar row — never embedded (out-of-band create).") == 7

            # A file that the store does not hold, a stored page without its file, and one that is no text.
            (side.root / side.path("Sources/Books/Stray.md")).write_text("stray")
            os.unlink(side.root / paths[6])
            side.sql("UPDATE store_pages SET body = CAST(? AS BLOB) WHERE path = ?", b"\xff\xfe", paths[7])
            find._CACHE.clear()  # Python keeps the page that it read while no save moves the store
            os.link(side.root / paths[8], side.root / "second.md")
            shown = {item["path"] for item in await side.found(VECTORS)}
            assert not shown & {side.path("Sources/Books/Stray.md"), paths[6], paths[7], paths[8]}
            row(side.path("Sources/Books/Stray.md"), 1)
            await side.found(VECTORS)
            (side.root / side.path("Sources/Books/Loud.MD")).write_text("stray")
            (side.root / side.path("Sources/Books/link.md")).symlink_to(side.root / paths[0])
            await side.found(VECTORS)

            # A writer that stays open.
            with closing(sqlite3.connect(sidecar)) as writer:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute("PRAGMA wal_autocheckpoint=0")
                with writer:
                    writer.execute("INSERT INTO chunks VALUES (?, 1)", (paths[9],))
                assert paths[9] in [item["path"] for item in (await side.found(VECTORS)) if "newer" in item["detail"]]

            row(side.path("Sources/Books/link.md"), 1)
            await side.left("vault_layout", VECTORS)
            side.sql("DELETE FROM chunks WHERE file_path LIKE '%link.md'", file=sidecar)
            row(side.path("Sources//Books/Oak.md"), 1)
            await side.left("name_unresolved", VECTORS)
            side.sql("DELETE FROM chunks WHERE file_path LIKE '%//%'", file=sidecar)
            monkeypatch.setenv("EVERMATTER_INDEX_SCOPE", "vault")
            await side.left("not_ported", VECTORS)
            monkeypatch.delenv("EVERMATTER_INDEX_SCOPE")
            side.sql("DROP TABLE chunks", file=sidecar)
            await side.left("store_error", VECTORS)
            real = side.frame

            def without(categories: object = None) -> dict:
                frame = real(categories)
                frame["store"]["files"].pop(sidecar.name, None)
                return frame

            monkeypatch.setattr(side, "frame", without)
            await side.left("index_missing", VECTORS)

    asyncio.run(scenario())
    assert side.told["served"] == 14, side.told


def test_the_pages_that_the_graph_misses(side, monkeypatch):
    async def scenario():
        async with serving():
            paths = await shelves(side)
            assert await side.found(GRAPH) == []
            text = side.sql("SELECT type, sql FROM sqlite_schema WHERE name = 'graph_nodes'")
            assert text, "the store has the graph"
            with closing(sqlite3.connect(connection.store_path(side.root), timeout=30)) as store, store:
                store.execute("UPDATE graph_nodes SET source_hash = 'old' WHERE node_key = ?", (f"file:{paths[0]}",))
                store.execute("DELETE FROM graph_nodes WHERE node_key = ?", (f"file:{paths[1]}",))
                store.execute("UPDATE store_pages SET body = CAST(? AS BLOB) WHERE path = ?", (b"\xff", paths[2]))
            shown = {item["path"]: item["meta"] for item in await side.found(GRAPH)}
            assert {path: meta["reason"] for path, meta in shown.items()} == {
                paths[0]: "stale graph row", paths[1]: "missing graph row", paths[2]: "graph row for missing file"}
            side.copied(paths[3], side.path("_archive/Old.md"))
            side.copied(paths[3], side.path("Sources/Books/ash.md"))
            assert len(await side.found(GRAPH)) == 4
            # The walk of the disk adds the files that the store does not own.
            (side.root / side.path("Sources/Books/Stray.md")).write_text("stray")
            assert len(await side.found(GRAPH)) == 4
            await side.same({"categories": [GRAPH, DRIFT, RECEIPTS]})
            monkeypatch.setenv("EVERMATTER_DISABLE_GRAPH_INDEX", "1")
            assert await side.found(GRAPH) == []
            monkeypatch.delenv("EVERMATTER_DISABLE_GRAPH_INDEX")
            shelf = side.root / side.path("Records/Shelf")
            shelf.mkdir(parents=True)
            (shelf / "note.md").write_text("beside")
            assert len(await side.found(GRAPH)) == 4
            (shelf / "_collection.md").write_text(REGISTER)
            await side.left("page_unported", GRAPH)

    asyncio.run(scenario())
    assert side.told["served"] == 13, side.told


# --- The sidecars and the logs ---------------------------------------------------------------

COPIES, PAIRS = "duplicated_sidecar", "relevance_pairs_pending"


def sidecars() -> list[str]:
    """Bodies of a media sidecar: whole ones, and ones that hold copies of themselves."""
    top = "# Evidence: Plan\nPreserved under `Evidence/plan.pdf`.\n\n"
    text = "## Extracted text\n\nThe shelf holds twelve planes.\n"
    long = "## Extracted text\n\n" + "A longer reading of the shelf. \u00e9\n\n## Sheet two\n" * 60
    kept, note = repair.PRESERVED_HEADING, "A note about the shelf."
    owned = f"{repair.PRESERVED_NOTES_SENTINEL}\n{kept}"
    return [
        top + text, f"{top}{text}\n{kept}\n\n{note}\n", f"{top}{text}\n{kept}\n\n{top}{text}\n{kept}\n\n{top}{text}",
        f"{top}## Extracted text\n\n{kept}\n\n{top}{long}", f"{top}{text}\n{kept}\n{top}{long}\n{kept}\n{note}", f"{top}{kept}\n\n{note}",
        f"{top}{kept}{kept}", kept, f"{top}{text}\n{owned}\n\n{note}\n", f"{top}{text}\n{kept}\n\nmore\n\n{owned}\n\n{note}\n{long}",
        f"{note}\n{text}\n{kept}\n{note}\n{kept}\n{note}\n\nThe shelf holds twelve planes.",
        f"{top}{text}\n{kept}\n\nThe shelf holds twelve planes.\n\u2003The shelf holds twelve planes.\n", f"{top}{long * 40}\n{kept}\n{top}{long * 40}",
        f"\n\n{top}{text}\n{kept}\n\n{note}\n", f"# Evidence: a\n# Evidence: b  \nPreserved under `x\ny`. \t\n{text}\n{kept}\n# Evidence: c\n\u00a0",
    ]


def test_the_sidecars_that_hold_copies_of_themselves(side):
    headers = ["", "---\ntype: evidence\n---\n", "---\ntype: evidence\n---\n\n", "---\n---\n", "\ufeff---\ntype: evidence\n---\n\n\n", "---\nbad: [\n---\n", "---\nopen\n"]
    files = {f"Evidence/Shelf/n{at}-{of}.pdf.md": header + body for of, header in enumerate(headers) for at, body in enumerate(sidecars())}
    damaged = sidecars()[2]
    other = {name: damaged for name in ("Evidence/Shelf/plain.md", "Evidence/Shelf/a.pdf.txt.md", "Evidence/Caf\u00e9/\u00e9.JPG.md", "Notes/Insights/a.pdf.md", "Evidence/note")}

    async def scenario():
        async with serving():
            assert await side.found(COPIES) == []
            await side.write({"Sources/Books/Oak.md": page("Oak", "an oak")})
            await settled(side)
            for number, (name, body) in enumerate({**files, **other}.items()):
                target = side.path(name)
                side.copied(side.path("Sources/Books/Oak.md"), target)
                side.sql("UPDATE store_pages SET body = CAST(? AS BLOB), sha256 = ? WHERE path = ?", body.encode(), f"{number:064x}", target)
            shown = await side.found(COPIES)
            details = [item["detail"] for item in shown]
            for words in ("source re-extraction required", "survives ONLY in a nested copy", "differing extractions", " duplicate chars"):
                assert any(words in text for text in details), words
            assert any(",0" in text or ",1" in text or "," in text.split(";")[1] for text in details if "duplicate" in text)
            assert side.path("Evidence/Caf\u00e9/\u00e9.JPG.md") in {item["path"] for item in shown} and len(shown) > 50
            assert not {side.path("Evidence/Shelf/plain.md"), side.path("Notes/Insights/a.pdf.md")} & {item["path"] for item in shown}

            first = side.path("Evidence/Shelf/n2-0.pdf.md")
            side.sql("UPDATE store_pages SET body = CAST(? AS BLOB) WHERE path = ?", b"\xff" + damaged.encode(), first)
            assert len(await side.found(COPIES)) == len(shown) - 1
            (side.root / side.path("Evidence/Shelf")).mkdir(parents=True, exist_ok=True)
            (side.root / side.path("Evidence/Shelf/stray.pdf.md")).write_text(damaged)
            assert len(await side.found(COPIES)) == len(shown) - 1
            side.sql("UPDATE store_pages SET body = CAST(? AS BLOB) WHERE path = ?", damaged.replace("\n", "\r\n").encode(), first)
            await side.left("page_unported", COPIES)
            side.sql("UPDATE store_pages SET body = x'' WHERE path = ?", first)
            assert len(await side.found(COPIES)) == len(shown) - 1
            hidden = side.root / side.path("Evidence/.box")
            hidden.mkdir()
            (hidden / "a.pdf.md").write_text(damaged)
            await side.left("page_unported", COPIES)

    asyncio.run(scenario())
    assert side.told["served"] == 10, side.told


def test_the_questions_that_the_golden_set_lacks(side, tmp_path, monkeypatch):
    logs, golden = tmp_path / "usage", tmp_path / "golden.yaml"
    monkeypatch.setattr(audit, "_RELEVANCE_LOGS_DIR", logs)
    monkeypatch.setattr(audit, "_RELEVANCE_GOLDEN", golden)
    monkeypatch.setenv("EVERMATTER_DISABLE_RELEVANCE_CHECK", "1")
    oak = side.path("Sources/Books/Oak.md")

    def ask(text, at="2026-01-02T03:04:05", paths=(oak,), **more) -> dict:
        return {"ts": at, "query": text, "top_k": [{"path": path} for path in paths], **more}

    def cite(at="2026-01-02T04:04:05", paths=(oak,), tool="note", **more) -> dict:
        return {"ts": at, "tool": tool, "cited_sources": list(paths), **more}

    def put(name: str, *entries) -> None:
        text = "\n".join(entry if isinstance(entry, str) else json.dumps(entry, ensure_ascii=False) for entry in entries)
        (logs / name).write_text(text + "\n", encoding="utf-8")

    async def scenario():
        async with serving():
            assert await side.found(PAIRS) == []
            monkeypatch.delenv("EVERMATTER_DISABLE_RELEVANCE_CHECK")
            assert await side.found(PAIRS) == []
            logs.mkdir()
            put("queries.jsonl", ask("which oak"))
            assert await side.found(PAIRS) == []
            put("writes.jsonl", cite())
            [shown] = await side.found(PAIRS)
            assert shown["meta"] == {"new_queries": 1, "pairs_in_window": 1}

            # Each rule of the join, with its neighbours.
            put("queries.jsonl.1", ask("Which Oak "), ask("", paths=["sources/books/OAK"]), ask(None), "", "  ")
            put("queries.jsonl", ask("which oak"), ask("late", "2026-01-02T04:04:06"), ask("same", "2026-01-02T04:04:05"), ask("edge", "2026-01-02T02:04:05"),
                ask("past", "2026-01-02T02:04:04.999999"), ask("other", paths=["x"]), ask("none", ""), ask("none", 5), ask("empty", paths=[None, ""]),
                {"query": "bare"}, ask("\u00c9lan", paths=[oak.upper()]), ask("slashes", paths=[" " + oak.replace("/", "\\") + " "]), ask("known"), {"ts": "2026-01-02T03:04:05", "query": "x", "top_k": None})
            put("writes.jsonl", cite(), cite(tool="edit"), cite(tool="replace", at="2026-01-02 04:04:05.5"), cite(paths=[]), cite(paths=["", None]), cite(at=None), cite(at=""), {"tool": "note"})
            golden.write_text("- query: ' KNOWN '\n- other: 1\n- text\n")
            # The managed root is taken off a path in its own letter case alone.
            lacking = 5 if side.path("x") != "x" else 6
            [shown] = await side.found(PAIRS)
            assert shown["meta"]["new_queries"] == lacking and shown["meta"]["pairs_in_window"] > 9, shown
            golden.write_text("[")
            assert (await side.found(PAIRS))[0]["meta"]["new_queries"] == lacking + 1

            # Times with a zone agree with each other.
            (logs / "queries.jsonl.1").unlink()
            put("queries.jsonl", ask("a", "2026-01-02T03:04:05+02:00"), ask("b", "2026-01-02T03:04:05Z"))
            put("writes.jsonl", cite("2026-01-02T03:04:05.000001+01:00"))
            assert (await side.found(PAIRS))[0]["meta"]["new_queries"] == 1
            put("writes.jsonl", cite("2026-01-01T03:04:05Z"))
            assert await side.found(PAIRS) == []

            # What Python alone settles.
            whole = ask("a", "2026-01-02T03:04:05")
            for query, write in (
                (ask("a", "2026-01-02T03:04:05Z"), cite()), (ask("a", "2026-01-02"), cite()), (ask("a", "20260102T030405"), cite()), (whole, cite("yesterday")),
                ("{", cite()), ("[]", cite()), (ask(5), cite()), (whole, cite(paths=[5])), ({**whole, "top_k": ["x"]}, cite()), ({**whole, "top_k": "x"}, cite()), (whole, cite(cited_sources="x")),
                (json.dumps({**whole, "more": "a\u2028b"}, ensure_ascii=False), cite()),
            ):
                put("queries.jsonl", query)
                put("writes.jsonl", write)
                await side.left("page_unported", PAIRS)
            put("queries.jsonl", whole)
            put("writes.jsonl", cite())
            golden.write_text("5\n")
            await side.left("page_unported", PAIRS)
            golden.unlink()
            (logs / "writes.jsonl").write_bytes(b"\xff\n")
            await side.left("page_unported", PAIRS)

    asyncio.run(scenario())
    assert side.told["served"] == 16, side.told


# --- The pages with the same bytes -----------------------------------------------------------

CONTENT, ADDRESS = "duplicate_content", "duplicate_source_url"


def test_the_pages_that_hold_the_same_bytes(side, monkeypatch):
    drawers, proofs = side.path("Sources/Shelf"), side.path("Evidence/harbour/plans")

    def text(title: str, body: str = "## Capture\n\nThe tide is low.", captured="2026-01-02", **fields) -> str:
        keys = {"type": "source", "evermatter_id": str(uuid.uuid4()), "title": title, "captured": captured, "source_type": "session"} | fields
        return "---\n" + "".join(f"{key}: {value}\n" for key, value in keys.items() if value is not None) + f"---\n\n# {title}\n\n{body}\n"

    def kept(folder: str, name: str, data: bytes, **fields) -> str:
        """A page that keeps a file with these bytes."""
        original = f"{folder}/{name}.bin"
        (side.root / original).parent.mkdir(parents=True, exist_ok=True)
        (side.root / original).write_bytes(data)
        return text(name, evidence_file=original, binary_sha256=hashlib.sha256(data).hexdigest(), **fields)

    tide, pier = "https://harbour.example/tide", "https://harbour.example/pier"

    async def put(**pages: tuple[str, str]) -> None:
        for name, (folder, body) in pages.items():
            await asyncio.to_thread(save, side.root, f"{folder}/{name}.md", body)
        await settled(side)

    async def both() -> list[dict]:
        await side.same({"categories": [CONTENT]})
        await side.same({"categories": [ADDRESS, DRIFT]})
        return await side.found(CONTENT, ADDRESS)

    async def scenario():
        async with serving():
            await put(first=(drawers, text("First", "## Capture\n\nOne of a kind.")))
            assert await both() == []

            # One file in both lanes, and one address with two texts.
            await put(plan=(drawers, kept(drawers, "plan", b"pier plan", imported_from="box/plan.bin", also_imported_from="\n- {imported_from: b, collection_path: c}\n- d")),
                proof=(proofs, kept(proofs, "proof", b"pier plan", captured="2026-01-01")),
                low=(drawers, text("Low", url=tide, captured=None)), high=(drawers, text("High", "## Capture\n\nThe tide's high.", url="HTTPS://harbour.example:443/tide#x")),
                same=(drawers, text("Pier", "## Capture\n\nThe pier.", url=pier)))
            await put(**{"it's \u00e9lan": (drawers, text("Third", "## Capture\n\nThe third.", url=tide, captured="2026-01-03"))})
            shown = await both()
            assert [item["category"] for item in shown] == [CONTENT, ADDRESS], shown
            assert shown[0]["meta"]["lane"] == "spanning" and shown[0]["meta"]["bytes_freed"] == 9 and len(shown[1]["paths"]) == 3
            assert shown[0]["path"] == f"{proofs}/proof.md" and [set(member) & {"mappings", "families"} for member in shown[0]["meta"]["members"]] == [{"families"}, {"mappings"}]

            # Damage of an original, and one that is gone.
            plan = side.root / f"{drawers}/plan.bin"
            plan.write_bytes(b"pier plaN")
            await side.left("not_ported", CONTENT)
            assert len(await side.found(ADDRESS)) == 1
            plan.unlink()
            await side.left("page_unported", CONTENT)
            plan.write_bytes(b"pier plan")
            (side.root / "second.bin").hardlink_to(plan)
            await side.left("page_unported", CONTENT)
            (side.root / "second.bin").unlink()
            assert len(await both()) == 2

            # A page that waits for its rows.
            side.sql("UPDATE pages SET payload_hash = 'x' WHERE path = ?", f"{drawers}/first.md")
            side.sql("UPDATE pages SET payload_hash = 'x' WHERE path = ?", f"{drawers}/same.md")
            await side.left("not_ported", CONTENT)
            side.sql("UPDATE pages SET payload_hash = NULL WHERE payload_hash = 'x'")

            # A group that a fold could join is Python's.
            await put(twin=(drawers, text("Twin", "## Capture\n\nThe pier.")), other=(drawers, text("Other", "## Capture\n\nThe pier.", url=pier)))
            await side.left("not_ported", CONTENT)
            assert len(await side.found(ADDRESS)) == 1
            real = read_engine_audit_indexes_state._duplicates
            monkeypatch.setattr(read_engine_audit_indexes_state, "_duplicates", lambda root: real(root) | {"address": real(root)["address"] | {"indexed": False}})
            await side.left("rows_outdated", ADDRESS)

    asyncio.run(scenario())
    assert side.told["served"] == 16, side.told


# --- The skills ------------------------------------------------------------------------------

SKILLS = "skill_findings"


def test_what_the_owner_can_change_about_the_skills(side, monkeypatch):
    def kit(name: str, body: str = "Sand it.\n", description: str = "Use it to sand a plank.", **fields) -> str:
        return f"---\nname: {name}\ndescription: {description}\n" + "".join(f"{key}: {value}\n" for key, value in fields.items()) + f"---\n\n{body}"

    def at(name: str) -> str:
        return side.path(f"Skills/{name}/SKILL.md")

    async def put(pages: dict[str, str]) -> None:
        for path, body in pages.items():
            await asyncio.to_thread(save, side.root, path, body)
        await settled(side)
        await asyncio.to_thread(indexed, side.root)

    def beside(name: str, data: bytes) -> None:
        path = side.root / side.path(f"Skills/{name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    async def kinds() -> list[str]:
        return [item["meta"]["class"] for item in await side.found(SKILLS)]

    async def scenario():
        async with serving():
            await put({at("plane"): kit("plane"), at("saw"): kit("saw", description="'It''s for a cut: x'", tags="[a, b]"), side.path("Sources/Kit/SKILL.md"): kit("Captured Name")})
            assert await kinds() == []

            # Each kind that the engine tells, in Python's order.
            await put({
                at("bare"): "---\nname: bare\n---\n\nA draft.\n", at("empty"): "", at("twin a"): kit("twin"), at("twin b"): kit("twin"),
                at("odd"): kit("It's Élan"), at("spaced"): kit("' spaced '"), at("long"): kit("long", description="An oak. " * 200),
                at("deep"): kit("deep", "A line.\u2028Two.\n" * 300), at("off"): kit("chisel", status=vault_skills.status_labels()[1]), at("old"): kit("old", status=vault_skills.status_labels()[1]),
                at("link"): kit("link", f"See [[{side.path('Skills/off/SKILL')}|the old one]], [[Skills/plane/SKILL.md#Steps]] and [[Some Oak]].\n"),
                at("big"): kit("big", "word " * 21_000), at("filed"): kit("filed"), side.path("Skills/filed/references/table.md"): "A table.\n",
            })
            for name, data in {"notes.txt": b"x" * 100_001, "b.bin": b"\xff\x00", "a.PNG": b"\xff", "dist/a.txt": b"a", "Cargo.lock": b"\xff", "more/c.txt": b"y" * 350_000, ".hidden": b"\xff"}.items():
                beside(f"filed/{name}", data)
            shown = await side.found(SKILLS)
            assert [item["meta"]["class"] for item in shown] == [
                "missing_fields", "missing_fields", "duplicate_name", "long_description", "long_core", "client_limit", "client_limit", "client_limit",
                "client_limit", "invalid_name", "invalid_name", "broken_link"], [(item["meta"]["class"], item["path"], item["detail"][:60]) for item in shown]
            told = json.loads(side.python({"categories": [SKILLS]}))["metadata"]
            assert told["switched_off_skills"]["count"] == 2 and told["coverage"][SKILLS] == "complete"
            served = await asyncio.to_thread(side.ask, {"categories": [SKILLS]})
            assert {at("off"), at("old"), at("twin a"), at("twin b")} <= {entry["path"] for entry in served.records}

            # A folder with too many files.
            for number in range(512):
                beside(f"plane/{number}.txt", b"a")
            assert "large_folder" in await kinds()

            # What Python alone settles.
            for name, body, reason in (
                ("held", kit("held", description="A pass" + "word for it."), "page_unported"), ("held", kit("held", description='"A \\x41 plank"'), "page_unported"),
                ("held", kit("held", description="aB3" * 12), "page_unported"), ("held", kit("held", weight="1.5"), "page_unported"),
                ("held", kit("held", "See [[Skills/none/SKILL]].\n"), "name_unresolved"), ("held", kit("held", "See `x` and [[Skills/off/SKILL]].\n"), "page_unported"),
                ("held/inner", kit("inner"), "page_unported"),
            ):
                await put({at(name): body})
                await side.left(reason, SKILLS)
            await put({at("held"): kit("held"), at("held/inner"): kit("inner", status=vault_skills.status_labels()[1])})
            await side.left("page_unported", SKILLS)

            # The catalogue is behind, of another kind, damaged and gone.
            catalogue = context_catalogue.sidecar_path(side.root)
            side.sql("INSERT INTO pending(path, reason) VALUES ('x', 'x')", file=catalogue)
            await side.left("entries_behind", SKILLS)
            side.sql("DELETE FROM pending", file=catalogue)
            [(built,)] = side.sql("SELECT value FROM catalogue_meta WHERE key = 'built'", file=catalogue)
            side.sql("UPDATE catalogue_meta SET value = 'x' WHERE key = 'built'", file=catalogue)
            await side.left("index_missing", SKILLS)
            side.sql("UPDATE catalogue_meta SET value = ? WHERE key = 'built'", built, file=catalogue)
            real = side.frame

            def without(categories: object = None) -> dict:
                frame = real(categories)
                frame["store"]["files"].pop(catalogue.name, None)
                return frame

            monkeypatch.setattr(side, "frame", without)
            await side.left("index_missing", SKILLS)

    asyncio.run(scenario())
    assert side.told["served"] == 6, side.told


def test_a_long_list_of_skill_findings_is_cut(side):
    async def scenario():
        async with serving():
            for number in range(103):
                name = f"Kit {number}" if number < 52 else f"kit-{number}"
                await asyncio.to_thread(save, side.root, side.path(f"Skills/k{number}/SKILL.md"), f"---\nname: {name}\ndescription: A kit.\n---\n")
            await settled(side)
            await asyncio.to_thread(indexed, side.root)
            shown = await side.found(SKILLS)
            assert shown[-1]["detail"] == "2 more invalid_name findings are not listed." and len(shown) == 51
            for number in range(52):
                await asyncio.to_thread(save, side.root, side.path(f"Skills/k{number}/SKILL.md"), f"---\nname: kit-{number}\ndescription: A kit.\n---\n")
            await settled(side)
            await asyncio.to_thread(indexed, side.root)
            [shown] = await side.found(SKILLS)
            assert shown["meta"] == {"class": "client_limit", "limit": "skills_per_server"}

    asyncio.run(scenario())
    assert side.told["served"] == 4, side.told


# --- The derived rows of pages that recall does not take -------------------------------------

ISOLATION = "semantic_recall_isolation"


def test_the_derived_rows_that_name_no_page_of_recall(side, monkeypatch):
    vectors, clip = index_paths.sidecar_path(side.root), index_paths.clip_sidecar_path(side.root)

    async def scenario():
        async with serving():
            paths = await shelves(side)
            assert await side.found(ISOLATION) == []
            oak = paths[0]
            shelf = side.root / side.path("Records/Shelf")
            shelf.mkdir(parents=True)
            (shelf / "note.md").write_text("beside")
            suppressed, gone = side.path("Records/Shelf/note.md"), side.path("Sources/Books/Gone.md")
            away = side.path("Records/Shelf/away.md")
            side.sql("CREATE TABLE chunks (file_path)", file=vectors)
            side.sql("CREATE TABLE semantic_unit_vectors (parent_path)", file=vectors)
            side.sql("CREATE TABLE images (file_path)", file=clip)
            side.sql("CREATE TABLE claims (file_path)", file=claims.sidecar_path(side.root))
            deferred = deferred_index.store_path(side.root)
            deferred_index._connect(side.root, create=True).close()
            mark = side.frame()["state"]["read"]["store"]["visibility_generation_key"]
            side.sql("INSERT OR REPLACE INTO maintenance_state(key, value) VALUES (?, '1')", mark, file=deferred)
            assert await side.found(ISOLATION) == []
            for path in (oak, suppressed, gone, away, "../x.md", "C:" "/x.md", "a\\b.md", "/x.md", "x.txt", side.path("Sources/Books/oak.md"), suppressed):
                side.sql("INSERT INTO chunks VALUES (?)", path, file=vectors)
                side.sql("INSERT INTO semantic_unit_vectors VALUES (?)", path, file=vectors)
                side.sql("INSERT INTO images VALUES (?)", path.removesuffix(".md"), file=clip)
                side.sql("INSERT INTO claims VALUES (?)", path, file=claims.sidecar_path(side.root))
            side.sql("INSERT INTO semantic_upserts(rel_path, created_at, updated_at) VALUES (?, 1, 1)", gone, file=deferred)
            side.sql("UPDATE graph_nodes SET path = ? WHERE node_key = ?", gone, f"file:{oak}")
            shown = await side.found(ISOLATION)
            assert [item["meta"].get("state") for item in shown] == sorted((item["meta"].get("state") for item in shown), key=[None, "corrupt", "missing"].index)
            assert {item["meta"]["component"] for item in shown} == {"vector", "vector_units", "clip", "claims", "graph", "deferred_semantic"} and len(shown) > 30

            # Rows of an edge and of a link.
            [edge] = side.sql("SELECT edge_key FROM graph_edges LIMIT 1") or [None]
            assert edge, "a page of the shelf has an edge"
            side.sql("UPDATE graph_edges SET source_path = ?, src_key = ?, dst_page_key = ? WHERE edge_key = ?", gone, f"file:{suppressed}", f"file:{away}", *edge)
            assert {"graph_edges"} <= {item["meta"]["component"] for item in await side.found(ISOLATION)}

            # A table that is longer than the census.
            with monkeypatch.context() as patch:
                patch.setattr(audit, "_SEMANTIC_ISOLATION_CENSUS_LIMIT", 5)
                real = audit.semantic_recall_isolation_census
                patch.setattr(audit, "semantic_recall_isolation_census", lambda root: real(root, limit=5))
                shown = await side.found(ISOLATION)
                assert {"vector", "clip", "lexical"} <= {item["meta"]["component"] for item in shown if item["meta"].get("state") == "truncated"}

            # A file beside the store that a row names: recall can take it or not, by rules of its own.
            beside = side.root / side.path("Sources/Books/Beside.md")
            beside.write_text("beside")
            side.sql("INSERT INTO chunks VALUES (?)", side.path("Sources/Books/Beside.md"), file=vectors)
            await side.left("page_unported", ISOLATION)

    asyncio.run(scenario())
    assert side.told["served"] == 10, side.told


def test_a_census_that_only_python_can_finish(side, monkeypatch):
    clip = index_paths.clip_sidecar_path(side.root)

    async def scenario():
        async with serving():
            await shelves(side)
            await side.write({"Notes/Insights/Link.md": page("Link", f"See [[{side.path('Sources/Books/Oak')}]] and [[Oak]].")})
            await settled(side)
            assert await side.found(ISOLATION) == []
            [(row, key)] = side.sql("SELECT rowid, lookup_key FROM graph_dependencies LIMIT 1")
            side.sql("UPDATE graph_dependencies SET lookup_key = 'other' WHERE rowid = ?", row)
            await side.left("page_unported", ISOLATION)
            side.sql("UPDATE graph_dependencies SET lookup_key = ? WHERE rowid = ?", key, row)
            side.sql("CREATE TABLE images (file_path)", file=clip)
            side.sql("INSERT INTO images VALUES (x'00ff')", file=clip)
            await side.left("page_unported", ISOLATION)
            side.sql("DROP TABLE images", file=clip)
            await side.left("store_error", ISOLATION)
            side.sql("CREATE TABLE images (file_path)", file=clip)
            assert await side.found(ISOLATION) == []
            clip.rename(clip.with_name("pictures.sqlite"))
            clip.symlink_to(clip.with_name("pictures.sqlite"))
            await side.left("store_error", ISOLATION)
            assert "could not be proven" in side.python({"categories": [ISOLATION], "detail": "full"})
            clip.unlink()
            clip.with_name("pictures.sqlite").rename(clip)
            real = side.frame

            def without(categories: object = None) -> dict:
                frame = real(categories)
                frame["store"]["files"].pop(clip.name, None)
                return frame

            monkeypatch.setattr(side, "frame", without)
            await side.left("index_missing", ISOLATION)

    asyncio.run(scenario())
    assert side.told["served"] == 4, side.told

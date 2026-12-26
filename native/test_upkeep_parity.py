"""Compare the engine's upkeep list with Python's (``review_memory`` in the mode ``upkeep``).

Python is the oracle: ``commands.op_review_memory`` on the same vault. The sidecar is filled by real passes of the
worker, and a test writes a row by hand only for a shape that no pass makes. Every case that the engine leaves to Python
names the reason, and each test counts what the engine served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
import dreamer_fixture as fx  # noqa: E402
import test_review_parity as reviews  # noqa: E402
from test_collection_row_references import collection_text  # noqa: E402
from test_page_citations import publish  # noqa: E402
from test_query_records_parity import import_files, published, written  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_recall_day_parity import _call  # noqa: E402
from test_search_parity import serving  # noqa: E402

from benchmarks.read_conformance import drawn_upkeep_duplicates  # noqa: E402
from evermatter import (  # noqa: E402
    capabilities,
    commands,
    dreamer,
    dreamer_families,
    dreamer_store,
    duplicate_facts,
    freshness,
    init,
    read_engine_client,
    read_engine_upkeep_state,
    records,
    review_state,
    semantic_contract,
    source_corrections,
    upkeep,
)
from evermatter.collection_store import reference_index  # noqa: E402
from evermatter.governance import policy  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

ASKED = {"mode": "upkeep"}
CUSTOM = "Notes/Profiles/games.md"


class Side(reviews.Side):
    """One vault whose sidecar the worker has filled."""

    def python(self, args: dict) -> str:
        # The memo holds a view by its generation, which a row written by hand does not change.
        dreamer_store.clear_reader_memo()
        return super().python(args)

    def frame(self) -> dict:
        frame = super().frame()
        state = frame["state"]["upkeep"] = read_engine_upkeep_state.upkeep_frame_state(self.root)
        name = state["sidecar"]["file"]
        folder = Path(frame["store"]["root"])
        if (folder / name).exists():
            frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
        return frame

    @property
    def sidecar(self) -> Path:
        return dreamer_store.sidecar_path(self.root)

    async def worked(self, now: float | None = None) -> None:
        """Run the worker until nothing is left to do, over the files that a watcher would tell it of."""
        await asyncio.to_thread(self.watched)
        for _ in range(20):
            # The pages that a pass queues for itself come before the pages that changed.
            results = await asyncio.to_thread(fx.run_to_quiet, self.root, now=now)
            if not any(result.processed for result in results):
                return
        raise AssertionError(results)

    def watched(self) -> None:
        for scope, top in (("vault", self.root), ("kb", self.root / self.managed)):
            freshness.seed(self.root, scope, [(str(path), freshness.stat_signature(path)) for path in sorted(top.rglob("*.md"))
                                              if not any(part.startswith(".") for part in path.relative_to(self.root).parts)])

    def sql(self, statement: str, *values) -> list:
        with closing(sqlite3.connect(self.sidecar)) as conn, conn:
            return conn.execute(statement, values).fetchall()


@pytest.fixture(params=list(reviews.LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    engine_client = read_engine_client.ReadEngineClient(engine[1], **reviews.PATIENT)
    engine_client.reopen_store(1)
    dreamer.reset_for_tests()
    dreamer_store.clear_reader_memo()
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, reviews.LAYOUTS[request.param])
    dreamer.reset_for_tests()
    dreamer_store.clear_reader_memo()


def below(path: str) -> str:
    return path.removeprefix(fx.KB + "/")


def shelf() -> dict[str, str]:
    """A vault on which each family finds something, but for the duplicates, which need a collection of records."""
    pages = {
        **{below(path): fx.source(title) for path, title in (
            (fx.SOURCE_ONE, "Field report one"), (fx.SOURCE_TWO, "Field report two"), (fx.SOURCE_THREE, "Field report three"))},
        below(fx.ENTITY): fx.entity(),
        below(fx.CAVITATION): fx.insight(
            "Pump cavitation", sources=["field-report-one"], updated="2026-05-01",
            links="It shows on the [[Notes/Entities/orbit-pump]] above 40 litres."),
        below(fx.SEAL_WEAR): fx.insight(
            "Pump seal wear", sources=["field-report-two"], updated="2026-05-02",
            links="Wear on the [[Notes/Entities/orbit-pump]] doubles after a dry start."),
        below(fx.INLET): fx.insight("Pump inlet pressure", sources=["field-report-one"], updated="2026-05-03"),
        below(fx.REFERRER_ONE): fx.note("Pump restart", links=f"Restart the [[{fx.VARIANT}]] after a trip."),
        below(fx.REFERRER_TWO): fx.note("Pump drain", links=f"Drain the [[{fx.VARIANT}]] after a trip."),
        below(fx.TAG_ONE): fx.note("Pump care log", tags=(fx.TAG_MAJORITY,)),
        below(fx.TAG_TWO): fx.note("Pump care schedule", tags=(fx.TAG_MAJORITY,)),
        below(fx.TAG_MINOR): fx.note("Pump care checklist", tags=(fx.TAG_MINORITY,)),
        below(fx.CATEGORY_NOTE): fx.note("Pump bench results", category=fx.CATEGORY_LABEL),
        CUSTOM: "---\ntitle: Workshop\ntype: profile\nstatus: active\ncreated: 2026-01-01\nupdated: 2026-06-01\n---\n\n"
                "# Workshop\n\n[[Bench habits]]\n\n## Observations\n\n- [rule] Keep the bench clear. ^clear\n",
        "Notes/Insights/Bench habits.md": fx.note("Bench habits", updated="2026-07-01").replace(
            "- [finding]", "- [preference] Prefer short sessions. ^brief\n- [finding]"),
    }
    for number, day in enumerate(("11", "12")):
        path, text = fx.entity_recap(f"0f8fad5b-d9cb-469f-a165-70867728950{number}", day)
        pages[below(path)] = text
    return pages


async def filled(side: Side) -> None:
    await side.write({"_Schema/semantic-language-registry.yaml": fx.registry()})
    await side.write(shelf())
    await side.worked()


def rows_of(side: Side) -> dict[str, dict]:
    """The open rows of the sidecar by family. Of two link rows the first one stands."""
    names = ("id", "family", "kind", "subject_path", "subject_ref", "ref", "fingerprint", "evidence_json", "route_json",
             "measures_json", "reason_code", "settled_at", "refreshed_at", "proposal_key")
    found: dict[str, dict] = {}
    for row in side.sql(f"SELECT {', '.join(names)} FROM candidates WHERE state = 'open' ORDER BY id"):
        held = dict(zip(names, row, strict=True))
        found.setdefault(held["family"], held)
    return found


async def decided(side: Side, **asked) -> None:
    """A decision of the owner, as the triage tool records it."""
    def act() -> None:
        commands.op_triage_memory(side.root, **asked)
    await asyncio.to_thread(store_media.on_store_thread, side.root, act)


def compact(value) -> str:
    """JSON as the worker writes it."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def changed(side: Side, cid: str, **columns) -> None:
    side.sql(f"UPDATE candidates SET {', '.join(f'{name} = ?' for name in columns)} WHERE id = ?", *columns.values(), cid)


# --- Whole vaults ---------------------------------------------------------------------------

def test_every_family_is_listed_as_python_lists_it(side, monkeypatch):
    async def scenario():
        async with serving():
            await filled(side)
            whole = await side.same(ASKED)
            assert set(whole["families"]) == set(upkeep.FAMILY_ORDER) - {dreamer_families.DUPLICATE_FAMILY}
            assert {item["kind"] for item in whole["items"]} == set(upkeep.LABELS) - {dreamer_families.DUPLICATE_KIND}
            # The kinds come in the order of the families, which is not the order of their names, nor of the counts.
            assert list(whole["families"]) != sorted(whole["families"])
            families = [None, [], *([name] for name in whole["families"]), ["upkeep_link", "upkeep_alias"],
                        [dreamer_families.DUPLICATE_FAMILY], ["no-such-family"], ["no-such-family", "upkeep_fold"]]
            for state in (None, "", "open", "all", "snoozed", "dismissed"):
                for chosen in families:
                    await side.same({**ASKED, "state": state, "categories": chosen})
            for limit in (None, -3, 0, 1, 3, len(whole["items"]) - 1, len(whole["items"]), upkeep.DEFAULT_REVIEW_LIMIT, upkeep.MAX_REVIEW_LIMIT, upkeep.MAX_REVIEW_LIMIT + 1, 10**15):
                reply = await side.same({**ASKED, "limit": limit})
                assert reply["families"] == whole["families"], "a limit cuts no count"
                assert reply["truncated"] == (len(reply["items"]) < len(whole["items"])), limit
            assert (await side.same({**ASKED, "limit": 0}))["truncated"] is True
            # Where the tools are grouped, a link keeps the call that the worker stored.
            for shape, tools in (("grouped", ("connect_memory", "triage_memory")), ("public", ("decide_review_item",) * 2)):
                with monkeypatch.context() as patch:
                    patch.setattr(capabilities, "current_tool_shape", lambda shape=shape: shape)
                    link = next(item for item in (await side.same(ASKED))["items"] if item["family"] == "upkeep_link")
                assert (link["route"]["tool"], link["dispose"]["tool"]) == tools, shape

    asyncio.run(scenario())
    assert side.told["served"] == 1 + 6 * 13 + 11 + 1 + 2, side.told


def test_more_items_than_the_bound_are_cut_in_their_order(side):
    """Also the case of many rows of one family whose times are equal, or out of the order of their ids."""
    async def scenario():
        async with serving():
            await filled(side)
            row = rows_of(side)["upkeep_hydration"]
            columns = [name for _, name, *_ in side.sql("PRAGMA table_info(candidates)")]
            for at in range(55):
                values = ", ".join({"id": f"'{at * 37 % 55:024d}'", "settled_at": ("NULL", "0", "7.5", "3")[at % 4],
                                    "refreshed_at": str(at % 5)}.get(name, name) for name in columns)
                side.sql(f"INSERT INTO candidates SELECT {values} FROM candidates WHERE id = ?", row["id"])
            for limit in (None, 1, 49, 50, 60):
                reply = await side.same({**ASKED, "categories": ["upkeep_hydration"], "limit": limit})
                assert reply["truncated"] is True and reply["families"] == {"upkeep_hydration": 56}

    asyncio.run(scenario())
    assert side.told["served"] == 5


def test_the_decisions_of_the_owner_are_read_as_python_reads_them(side):
    async def scenario():
        async with serving():
            await filled(side)
            items = {item["family"]: item for item in (await side.same(ASKED))["items"]}
            today = time.strftime("%Y-%m-%d")
            for family, asked in {
                "upkeep_link": {"action": "dismiss", "why": "false_positive: apart"},
                "upkeep_fold": {"action": "snooze", "until": "2999-01-01"},
                "upkeep_alias": {"action": "snooze", "until": today},
                "upkeep_convention": {"action": "dismiss", "why": "not_useful: fine"},
                "upkeep_profile": {"action": "dismiss", "why": "not_useful: fine"},
            }.items():
                ref = items[family]["context_route"]["args"]["ref"]
                await decided(side, ref=ref, expected_fingerprint=None, **asked)
            shown = {}
            for state in ("open", "all", "snoozed", "dismissed"):
                reply = await side.same({**ASKED, "state": state})
                shown[state] = Counter(item["family"] for item in reply["items"])
                assert "upkeep_fold" not in reply["families"], "the counts are of the open items"
            assert set(shown["snoozed"]) == {"upkeep_fold", "upkeep_alias"}, shown
            assert set(shown["dismissed"]) == {"upkeep_link", "upkeep_convention", "upkeep_profile"}, shown

            # The file, changed by hand where no tool writes such a record.
            path = review_state.state_path(side.root)
            held = json.loads(path.read_text(encoding="utf-8"))
            for change in ({"action": "competing"}, {"action": "reopen"}, {"action": "accepted"}, {}, "text",
                           {"action": "snooze", "until": "2001-01-01"}, {"action": "snooze", "until": "20010101"}):
                key = next(key for key, record in held["records"].items() if record.get("action") == "dismiss")
                path.write_text(json.dumps({**held, "records": {**held["records"], key: change}}), encoding="utf-8")
                for state in ("open", "all", "dismissed"):
                    await side.same({**ASKED, "state": state})

    asyncio.run(scenario())
    assert side.told["served"] == 1 + 4 + 7 * 3


def test_a_family_that_is_quiet_or_off_is_shown_as_python_shows_it(side):
    async def scenario():
        async with serving():
            await filled(side)
            for family in ("upkeep_hydration", "upkeep_alias", "upkeep_link"):
                ref = review_state.family_ref(family)
                await decided(side, ref=ref, action="quiet", why="too_frequent: noisy")
                reply = await side.same(ASKED)
                assert {item["disposition"].get("family") for item in reply["items"] if item["family"] == family} == {"quiet"}
                await decided(side, ref=ref, action="off", why="too_frequent: noisy")
                for state in ("open", "all"):
                    reply = await side.same({**ASKED, "state": state})
                    assert family not in reply["families"] and all(item["family"] != family for item in reply["items"])
                await decided(side, ref=ref, action="normal")
                assert family in (await side.same(ASKED))["families"]
            path = review_state.state_path(side.root)
            held = json.loads(path.read_text(encoding="utf-8"))
            for said in ({"disposition": " OFF "}, {"disposition": "loud"}, {"disposition": None}, {}, "off", None):
                path.write_text(json.dumps({**held, "dispositions": {"upkeep_fold": said, "upkeep_link": {"disposition": "quiet"}}}))
                await side.same(ASKED)
            for odd in ([], None, "off"):
                path.write_text(json.dumps({**held, "dispositions": odd}))
                await side.same(ASKED)

    asyncio.run(scenario())
    assert side.told["served"] == 3 * 4 + 9


def test_an_item_that_was_delivered_before_says_how_often(side):
    async def scenario():
        async with serving():
            await filled(side)
            for row in rows_of(side).values():
                served = next(item for item in (await side.same(ASKED))["items"]
                              if item["context_route"]["args"]["ref"].endswith(row["id"]))
                for at, fingerprint in enumerate((served["fingerprint"], served["fingerprint"], "0" * 24)):
                    side.sql("INSERT INTO deliveries VALUES (?, ?, ?, ?)", row["id"], fingerprint, f"caller-{at}", 5.5 + at)
            reply = await side.same(ASKED)
            assert {item["family"] for item in reply["items"] if item["disposition"]["delivered_before"] == 2} == set(reply["families"])

    asyncio.run(scenario())
    assert side.told["served"] == 8


# --- The sidecar ----------------------------------------------------------------------------

def test_the_health_and_the_findings_keep_the_order_that_python_gives_them(side):
    async def scenario():
        async with serving():
            await filled(side)
            health = json.loads(side.sql("SELECT value FROM meta WHERE key = 'health'")[0][0])
            marks = {"upkeep_link": 1, "zinc": True, "ash": 0, "upkeep_alias": False, "two words": True, "": True, "oak\n": "x",
                     "birch": None, "x" * 65: True, "elm": []}
            for flags in (marks, [], "text", None):
                side.sql("UPDATE meta SET value = ? WHERE key = 'health'", compact({**health, "evidence_complete": flags}))
                reply = await side.same(ASKED)
                assert list(reply["evidence_complete"]) == (
                    ["upkeep_link", "zinc", "ash", "upkeep_alias", "oak\n", "birch", "elm"] if flags is marks else [])
                await side.same({**ASKED, "categories": ["zinc", "upkeep_alias"]})
            pages = [side.path(below(path)) for path in (fx.ENTITY, fx.INLET)]
            for category, paths in (("oak_split", pages), ("birch_split", pages[:1]), ("oak_split", pages[1:]), ("ash_split", [])):
                side.sql("INSERT INTO integrity VALUES (?, ?, 1.0, '')", category, compact(paths))
            reply = await side.same({**ASKED, "categories": ["upkeep_fold"]})
            assert reply["integrity"] == {"ash_split": 1, "birch_split": 1, "oak_split": 2}
            for paths in ('["../beside.md"]', "[7]"):
                side.sql("UPDATE integrity SET path_set = ? WHERE category = 'ash_split'", paths)
                await side.refused(ASKED, {"[7]": "page_unported"}.get(paths, "name_unresolved"))

    asyncio.run(scenario())
    assert side.told["served"] == 9


def test_a_writer_that_holds_the_log_open_hides_no_row(side):
    """The rows of a pass can stand in the write-ahead log alone, while the worker's connection holds it open."""
    async def scenario():
        async with serving():
            await filled(side)
            before = await side.same(ASKED)
            with closing(sqlite3.connect(side.sidecar)) as writer:
                assert writer.execute("PRAGMA journal_mode").fetchone() == ("wal",)
                row = rows_of(side)["upkeep_fold"]
                writer.execute("UPDATE candidates SET state = 'resolved' WHERE id = ?", (row["id"],))
                writer.commit()
                assert Path(f"{side.sidecar}-wal").stat().st_size > 0
                assert "upkeep_fold" in before["families"] and "upkeep_fold" not in (await side.same(ASKED))["families"]
                # What the writer has not committed is not there yet.
                writer.execute("DELETE FROM candidates")
                await side.same(ASKED)
                writer.rollback()

    asyncio.run(scenario())
    assert side.told["served"] == 3


def test_a_sidecar_that_python_does_not_list_goes_to_python(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Saw.md": fx.note("Saw")})
            await side.refused(ASKED, "index_missing")
            assert not side.sidecar.exists(), "a reader makes no sidecar"
            await filled(side)
            await side.same(ASKED)
            health = side.sql("SELECT value FROM meta WHERE key = 'health'")[0][0]
            for said, reason in (("{}", "index_missing"), ("{", "index_missing"), ('{"last_tick_at":true}', "index_missing"),
                                 (compact({**json.loads(health), "last_tick_at": None}), "index_missing")):
                side.sql("UPDATE meta SET value = ? WHERE key = 'health'", said)
                assert json.loads(side.python(ASKED))["status"] == "unavailable"
                await side.refused(ASKED, reason)
            side.sql("UPDATE meta SET value = ? WHERE key = 'health'", health)
            for version in ("3", "5", ""):
                side.sql("UPDATE meta SET value = ? WHERE key = 'schema'", version)
                assert json.loads(side.python(ASKED))["status"] == "unavailable"
                await side.refused(ASKED, "rows_outdated")
            side.sql("UPDATE meta SET value = '4' WHERE key = 'schema'")
            await side.same(ASKED)

            # A lock that shuts readers out. The engine waits no longer for it than Python does.
            plain = side.sidecar.with_name("plain.sqlite")
            with closing(sqlite3.connect(side.sidecar)) as source:
                source.execute("VACUUM INTO ?", (str(plain),))
            for ending in ("-wal", "-shm"):
                if (log := Path(f"{side.sidecar}{ending}")).exists():
                    log.rename(f"{plain}.old{ending}")
            os.replace(plain, side.sidecar)
            with closing(sqlite3.connect(side.sidecar)) as holder:
                assert holder.execute("PRAGMA journal_mode").fetchone() == ("delete",)
                holder.execute("BEGIN EXCLUSIVE")
                assert json.loads(side.python(ASKED))["status"] == "unavailable"
                started = time.monotonic()
                await side.refused(ASKED, "index_missing")
                assert time.monotonic() - started < 5
                holder.rollback()
            await side.same(ASKED)

            kept = side.sidecar.with_name("kept.sqlite")
            shutil.copy(side.sidecar, kept)
            side.sidecar.write_bytes(b"no database at all " * 400)
            await side.refused(ASKED, "index_missing")
            os.replace(kept, side.sidecar)
            await side.same(ASKED)

    asyncio.run(scenario())
    assert side.told["served"] == 4 and side.told["index_missing"] == 7 and side.told["rows_outdated"] == 3


def test_a_review_state_that_python_refuses_or_moves_goes_to_python(side):
    async def scenario():
        async with serving():
            await filled(side)
            path = review_state.state_path(side.root)
            await decided(side, ref=review_state.family_ref("upkeep_fold"), action="quiet", why="too_frequent: noisy")
            await side.same(ASKED)
            text = path.read_text(encoding="utf-8")
            held = json.loads(text)
            for odd in ("", "{", "[]", json.dumps({**held, "version": 3}), json.dumps({**held, "version": 5}),
                        json.dumps({**held, "records": []}), json.dumps({**held, "vocabulary": {}}),
                        json.dumps({**held, "vocabulary": {**held["vocabulary"], "recoveries": []}})):
                path.write_text(odd, encoding="utf-8")
                await side.refused(ASKED, "not_ported")
            path.write_text(text, encoding="utf-8")
            await side.same(ASKED)
            # The file under a second name, or behind a link.
            other = path.with_name("other.json")
            os.link(path, other)
            await side.refused(ASKED, "not_ported")
            path.unlink()
            path.symlink_to(other)
            await side.refused(ASKED, "not_ported")
            path.unlink()
            await side.same(ASKED)
            other.rename(path)

            row = next(item for item in (await side.same(ASKED))["items"] if item["family"] == "upkeep_fold")
            key = f"{row['context_route']['args']['ref'].rsplit('/', 1)[1]}:{row['fingerprint']}"
            for until in ("soon", None):
                path.write_text(json.dumps({**held, "records": {key: {"action": "snooze", "until": until}}}))
                await side.refused(ASKED, "not_ported")

    asyncio.run(scenario())
    assert side.told == {"served": 4, "not_ported": 12}


# --- Rows that no pass makes ----------------------------------------------------------------

def test_a_row_with_odd_columns_is_served_as_python_serves_it(side):
    """Each change of one row, and what the engine does with it: None where it answers, or its refusal."""
    async def scenario():
        async with serving():
            await filled(side)
            rows = rows_of(side)
            # A file that lies on the disk alone, which the store does not know.
            (side.root / side.path("Shelf")).mkdir(exist_ok=True)
            (side.root / side.path("Shelf/Loose.md")).write_text(fx.note("Loose"), encoding="utf-8")
            entity, inlet = side.path(below(fx.ENTITY)), side.path(below(fx.INLET))
            entry = lambda **held: {"path": inlet, "ref": "evermatter://vault/x", "title": "Pump", "origin": "a", "role": "unit", **held}  # noqa: E731
            cases = [
                # Broken or empty columns give nothing, not an error.
                *(("upkeep_profile_curation", {column: held}, None) for column in ("evidence_json", "route_json", "measures_json")
                  for held in ("{", "", "null", "[]", "{}", "[1,]")),
                *((family, {"evidence_json": "{"}, None) for family in ("upkeep_hydration", "upkeep_link", "upkeep_fold", "upkeep_profile")),
                ("upkeep_link", {"measures_json": "{"}, None), ("upkeep_link", {"measures_json": '{"method":"no-such-way"}'}, None),
                ("upkeep_link", {"measures_json": '{"method":"unit_relation_lift"}'}, None),
                # A column that is JSON, but not as the worker writes it.
                ("upkeep_profile_curation", {"measures_json": '{"new_units": 1}'}, "page_unported"),
                ("upkeep_profile_curation", {"measures_json": '{"new_units":NaN}'}, "page_unported"),
                ("upkeep_profile_curation", {"measures_json": '{"new_units":1,"new_units":2}'}, "page_unported"),
                ("upkeep_profile_curation", {"measures_json": compact({"new_units": 10**30})}, "page_unported"),
                ("upkeep_profile_curation", {"evidence_json": "7"}, "page_unported"),
                ("upkeep_profile_curation", {"evidence_json": '["x"]'}, "page_unported"),
                ("upkeep_profile_curation", {"route_json": "[1]"}, "page_unported"),
                # Counts.
                *(("upkeep_profile_curation", {"measures_json": compact(held)}, None) for held in (
                    {"new_units": 2, "stale_lines": 1, "at_least": True}, {"new_units": 1, "stale_lines": 3}, {"stale_lines": 1},
                    {"new_units": 2.7}, {"new_units": 1.5, "stale_lines": -1}, {"new_units": None, "stale_lines": True},
                    {"new_units": "", "at_least": 1}, {"at_least": "x"}, {"new_units": 0.4})),
                *(("upkeep_profile_curation", {"measures_json": compact(held)}, "page_unported") for held in (
                    {"new_units": "2"}, {"stale_lines": [1]})),
                # Evidence.
                *(("upkeep_profile_curation", {"evidence_json": compact(held)}, None) for held in (
                    [entry(path=side.path(below(path)), title=title) for path, title in (
                        (fx.INLET, "a"), (fx.CAVITATION, None), (fx.SEAL_WEAR, "É"), (fx.TAG_ONE, "d"), (fx.TAG_TWO, "e"))],
                    [entry(path=""), entry(path=None), {"title": "x"}, entry(spelling="Pump \"two\""), entry(spelling="", ref=None)],
                    [entry(path=side.path(CUSTOM), title="Own", ref="own")], [{"path": inlet}])),
                ("upkeep_profile_curation", {"subject_ref": "", "evidence_json": compact([entry(path=side.path(CUSTOM), ref="own")])}, None),
                ("upkeep_profile_curation", {"subject_ref": "", "evidence_json": "[]"}, None),
                *(("upkeep_profile_curation", {"evidence_json": compact([held])}, "page_unported") for held in (
                    entry(title=7), entry(ref=["x"]), entry(origin=7), entry(path=7), entry(spelling={"a": 1}))),
                ("upkeep_hydration", {"evidence_json": compact([entry(origin="a"), entry(origin="a"), entry(origin="")])}, None),
                ("upkeep_hydration", {"evidence_json": compact([entry(origin="b"), entry(path=entity, origin="a")])}, None),
                ("upkeep_hydration", {"evidence_json": compact([entry(origin=origin) for origin in "abca"])}, None),
                ("upkeep_link", {"evidence_json": compact([entry(role="source")])}, None),
                ("upkeep_link", {"evidence_json": compact([entry(role="target")])}, None),
                # Routes.
                *(("upkeep_link", {"route_json": compact(held)}, None) for held in (
                    {}, {"args": {}}, {"tool": None, "args": None, "choose": []}, {"tool": "t", "args": {"requested_relation": "x \"y\" é"}},
                    {"args": {"b": 1.0, "a": [True, None]}, "choose": {"z": 1, "a": 2}})),
                ("upkeep_link", {"route_json": compact({"args": {"requested_relation": 7}})}, "page_unported"),
                ("upkeep_fold", {"route_json": compact({"args": {"paths": [], "z": {"b": 1, "a": 2.5}}, "tool": "t"})}, None),
                ("upkeep_fold", {"route_json": compact({"args": {"paths": "text"}})}, None),
                ("upkeep_fold", {"route_json": compact({"args": {"paths": [7]}})}, "page_unported"),
                ("upkeep_fold", {"route_json": compact({"args": [1]})}, "page_unported"),
                ("upkeep_fold", {"route_json": compact({"choose": {"ref": "x", "fingerprint": "y"}})}, "page_unported"),
                # Names.
                ("upkeep_fold", {"ref": "exomem://review/relation/x"}, None), ("upkeep_fold", {"ref": "EverMatter://Review/Pack/x"}, None),
                ("upkeep_fold", {"ref": "a plain text"}, None), ("upkeep_fold", {"fingerprint": ""}, None),
                ("upkeep_fold", {"kind": "no.such.kind"}, "not_ported"), ("upkeep_fold", {"family": "no_such_family"}, "not_ported"),
                ("upkeep_fold", {"subject_path": ""}, None), ("upkeep_fold", {"state": "resolved"}, None),
                ("upkeep_fold", {"state": "resolved", "evidence_json": "[NaN]"}, None),
                # A page that is gone, and paths that name no page of the store.
                ("upkeep_fold", {"subject_path": side.path("Shelf/Gone.md")}, None),
                *(("upkeep_fold", {"subject_path": path}, "name_unresolved") for path in (
                    "../beside.md", side.path("Shelf/picture.png"), side.path("Shelf//two.md"), "/" + side.path("Shelf/a.md"))),
                ("upkeep_fold", {"subject_path": side.path("Shelf/Loose.md")}, None),
                # A category row is served as it stands.
                ("upkeep_convention", {"kind": dreamer_families.CATEGORY_KIND, "reason_code": "category_replaced",
                                       "measures_json": compact({"label": "{target}", "target": "oak"})}, None),
                ("upkeep_convention", {"kind": dreamer_families.CATEGORY_KIND, "measures_json": compact({"label": 7})}, "page_unported"),
                ("upkeep_alias", {"kind": "no.such.kind"}, "not_ported"),
            ]
            passed = []
            for family, columns, refusal in cases:
                row = rows[family]
                changed(side, row["id"], **columns)
                if refusal:
                    await side.refused(ASKED, refusal)
                else:
                    await side.same({**ASKED, "limit": 50}, formed=False)
                    passed += [columns] if side.passed else []
                changed(side, row["id"], **{"state": "open"} | {name: row[name] for name in columns if name != "state"})
            assert await side.same(ASKED)
            # The door knows no page that a text in the place of a list names, so it leaves this reply to the worker.
            assert passed == [{"route_json": compact({"args": {"paths": "text"}})}], passed
            return Counter("served" if refusal is None else refusal for *_, refusal in cases)

    expected = asyncio.run(scenario())
    assert side.told == expected + Counter(served=1) and expected["served"] > 60, side.told


# --- Facts that a row and a page share ------------------------------------------------------------

DUPLICATES = {**ASKED, "categories": [dreamer_families.DUPLICATE_FAMILY]}
BENCH, SHED, BOOK, OTHER = (f"{digit * 8}-{digit * 4}-4{digit * 3}-8{digit * 3}-{digit * 12}" for digit in "1234")
TOOLS, PLANTS, BOOKS = (f"eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee{digit}" for digit in "123")
PLACED = "    name: {type: string, required: true}\n    place: {type: string}\n    page: {type: link, relation: cites}\n"


@pytest.fixture
def stand(side, corpus_cache_on):  # noqa: F811
    """The side with the corpus that a running service keeps, in which Python finds a cited page."""
    return side


def slip(title: str, identity: str | None, *lines: str, front: str = "") -> str:
    held = f"exomem_id: {identity}\n" if identity else ""
    body = "".join(f"- [finding] {line}\n" for line in lines)
    return f"---\n{held}title: {title}\n{front}---\n# {title}\n\n## Observations\n\n{body}"


def ref(identity: str) -> str:
    return f"evermatter://memory/{identity}"


def register_path(side: Side, title: str) -> str:
    return side.path(f"Records/{title}/_collection.md")


async def register(side: Side, client, title: str, identity: str, rows=(), fields: str = PLACED, key: str = "name",
                   change=lambda text: text) -> None:
    await call(client, "record_memory", {
        "action": "create", "manifest_path": register_path(side, title), "why": "Start a register",
        "manifest_text": change(collection_text(identity, title, key, fields))})
    await add(side, client, title, *rows)


async def add(side: Side, client, title: str, *rows: dict) -> None:
    for row in rows:
        await call(client, "record_memory", {
            "action": "append", "collection": register_path(side, title), "item": row, "why": "Register a row"})


def tool(name: str, place: str, identity: str = BENCH, **more) -> dict:
    return {"name": name, "place": place, "page": ref(identity), **more}


async def known(side: Side) -> None:
    """Wait for the indexes of the links, and publish what the service would."""
    await published(side.root)
    for _ in range(1200):
        if await asyncio.to_thread(duplicate_facts.indexes_ready, side.root):
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError("the indexes of the links were not built")
    await reviews.settled(side.root, [])
    await asyncio.to_thread(publish, side.root)


async def compared(side: Side, now: float | None = None) -> None:
    """A real pass over the pages and the rows as they stand now."""
    await known(side)
    await side.worked(now)
    await asyncio.to_thread(publish, side.root)


async def whys(side: Side, count: int, asked: dict = DUPLICATES) -> list[str]:
    reply = await side.same(asked)
    assert len(reply["items"]) == count, [item["why"] for item in reply["items"]]
    return [item["why"] for item in reply["items"]]


def quotes(why: str) -> tuple[str, str, str]:
    return (why.split('("', 1)[1].split('")', 1)[0], why.split('holds "', 1)[1].split('" in ', 1)[0],
            why.split('says "', 1)[1].split('"; the proposed', 1)[0])


def owed(side: Side) -> list:
    return side.sql("SELECT key FROM meta WHERE key GLOB 'duplicate_owed:*'")


def by_hand(side: Side, **columns) -> str:
    """A second row of the family, made from the first one. Gives its id."""
    names = [name for _, name, *_ in side.sql("PRAGMA table_info(candidates)")]
    cid = "0" * 20 + f"{side.sql('SELECT count(*) FROM candidates')[0][0]:04d}"
    columns = {"id": cid, **columns}
    side.sql(f"INSERT INTO candidates SELECT {', '.join('?' if name in columns else name for name in names)} "
             "FROM candidates WHERE family = ? AND state = 'open' ORDER BY id LIMIT 1",
             *(columns[name] for name in names if name in columns), dreamer_families.DUPLICATE_FAMILY)
    return cid


def test_an_open_duplicate_is_served_as_python_serves_it(stand):
    """A row and a unit with the same fact, beside rows that share nothing, that cite no page, and that name a heading."""
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write(shelf() | {"Notes/Bench.md": slip(
                "Bench", BENCH, "The Block Plane lies in the upper drawer beside the vice.", "The Rasp is worn.")})
            await register(side, client, "Tools", TOOLS, [
                tool("Block Plane", "upper drawer"), tool("Mallet", "lower drawer"),
                {"name": "Plane", "place": "upper drawer", "page": "No such page"},
                {"name": "Vice", "place": "upper drawer", "page": "[[Bench#Observations]]"}])
            await compared(side)
            [why] = await whys(side, 1)
            assert quotes(why) == ("Block Plane", "upper drawer", "The Block Plane lies in the upper drawer beside the vice.")
            assert "were compared" not in why and f"{ref(BENCH)}#unit-" in why and f"record/{TOOLS}/" in why
            whole = await side.same(ASKED)
            assert len(whole["families"]) > 5 and whole["families"][dreamer_families.DUPLICATE_FAMILY] == 1
            for state in (None, "", "open", "all", "snoozed", "dismissed"):
                for limit in (None, 0, 1, 50):
                    await side.same({**DUPLICATES, "state": state, "limit": limit})
            # A row of its own family that another pass finds, and the same item again.
            await add(side, client, "Tools", tool("Rasp", "is worn"))
            await compared(side)
            assert set(await whys(side, 2)) > {why}
            await decided(side, ref=review_state.family_ref(dreamer_families.DUPLICATE_FAMILY), action="off", why="too_frequent: noisy")
            assert (await side.same(DUPLICATES))["families"] == {}

    asyncio.run(scenario())
    assert side.told == {"served": 2 + 24 + 2}


def test_what_an_item_quotes_is_cut_as_python_cuts_it(stand):
    lead = "The Block Plane is described at length in the ledger of the workshop before anything is said of its place. " * 3
    tail = " Spare irons are kept on the shelf by the east door, and the handles are marked in red.  " * 2
    long = ("the spare irons are kept in the cabinet by the east door, next to the marked handles " * 3).strip()
    wide = "Ｂｌｏｃｋ Ｐｌａｎｅ " + "ｗｏｏｄ ﬁle ß " * 30 + "in the Ⅳth drawer " + "ﬃ oak " * 40
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip(
                "Bench", BENCH, f"{lead}It lies in the upper drawer beside the vice.{tail}", f"The Rasp: {long}", wide,
                "Scraper of the east wall " + "and so on " * 20, "x " * 100 + "Marking gauge in the low box",
                f"The {'Long ' * 50}Rule hangs from a nail.")})
            await register(side, client, "Tools", TOOLS, [
                tool("Block Plane", "upper drawer"), tool("Rasp", long), tool("block plane", "IVth drawer"),
                tool("Scraper", "east wall"), tool("Marking Gauge", "low box"), tool(f"{'Long ' * 50}Rule", "hangs from a nail")])
            await compared(side)
            found = {quotes(why)[1]: quotes(why) for why in await whys(side, 6)}
            _, _, unit = found["upper drawer"]
            assert unit.startswith("…") and unit.endswith("…") and "upper drawer" in unit and len(unit) <= duplicate_facts.QUOTE_CHARS + 2
            held = long[:duplicate_facts.QUOTE_CHARS].rstrip() + "…"
            assert found[held][2].startswith("…")
            assert "Ⅳth" in found["IVth drawer"][2]
            assert not found["east wall"][2].startswith("…") and not found["low box"][2].endswith("…")
            assert found["hangs from a nail"][0].endswith("…")

    asyncio.run(scenario())
    assert side.told == {"served": 1}


@pytest.mark.parametrize("half", [0, 1])
def test_a_value_counts_only_where_python_counts_it(stand, half):
    """Each unit with its row, and whether the row restates it. A vault holds many, so each pair has its own words. The
    worker keeps ten open items of a family, so the cases go into two vaults."""
    parted = unicodedata.normalize("NFD", "Étagère")
    cases = [
        ("The annual audit runs at Ann's office.", "Ann", "annual audit", True),
        ("Planes are kept there: north wall.", "Plane", "north wall", False),
        ("The awl2 lies on the south wall.", "awl", "south wall", False),
        ("The saw_set lies on the _west wall_.", "saw", "west wall", True),
        # Only the label holds the value, or the value touches it.
        ("Our brace and bit is old.", "brace and bit", "brace", False),
        ("Our chisel rack, the rack of oak.", "chisel rack", "rack of oak", True),
        ("Our dowel jig holds dowel jig parts.", "dowel jig", "jig parts", False),
        ("Our drill bit; a bit more: drill.", "drill bit", "drill", True),
        # Other forms and cases of one letter.
        (f"The {parted} stands by the CAFÉ door.", "ÉTAGÈRE", unicodedata.normalize("NFD", "café door"), True),
        ("The Ｆｉｌｅ rests under the ｔａｂｌｅ top.", "file", "table top", True),
        ("Der GROSSE Hobel liegt am Straßenrand.", "große hobel", "STRASSENRAND", True),
        ("The  gimlet\u00a0 sits   near\tthe  stove.", "gimlet", "near the\u2003stove", True),
        # The least length counts the folded letters.
        ("The hammer is in box.", "hammer", "box", False), ("The anvil is in ﬁb.", "anvil", "ﬁb", False),
        ("The tongs are in ﬁbo.", "tongs", "ﬁbo", True), ("The level is in case.", "level", "case", True),
        ("The ruler is on 1234.", "ruler", "1234", True), ("The clamp is away.", "clamp", None, False),
        ("The adze is on a hook: 日本の棚.", "adze", "日本の棚", True), ("The froe is by the ledge.", "froe", " by the ledge ", True),
        ("Two hooks hold the maul: a peg, or a peg rail.", "maul", "a peg rail", True),
    ][half::2]
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, *(unit for unit, *_ in cases))})
            await register(side, client, "Tools", TOOLS, [
                tool(name, place) if place else {"name": name, "page": ref(BENCH)} for _, name, place, _ in cases])
            await compared(side)
            shown = sorted(quotes(why)[0] for why in await whys(side, sum(found for *_, found in cases)))
            assert shown == sorted(name for _, name, _, found in cases if found)

    asyncio.run(scenario())
    assert side.told == {"served": 1}


def test_the_fields_of_a_row_are_read_as_python_reads_them(stand, monkeypatch):
    """Two collections and one with a file for each row, whose title names it; keys of two parts and of none; and fields that
    hold no statement. Two rows have one value."""
    fields = (
        "    name: {type: string, required: true}\n    shelf: {type: integer, required: true}\n    twin: {type: link}\n"
        "    place: {type: string}\n    \"no\u0074e é\": {type: string, description: Remarks}\n"
        "    kind: {type: enum, enum: [upper drawer, lower drawer]}\n    kin: {type: string, references: {collection: " + PLANTS + "}}\n"
        "    parts: {type: array, items: {type: string}}\n    page: {type: link, relation: cites}\n    pages: {type: array, items: {type: link}}\n")
    side = stand

    def titled(text: str) -> str:
        return text.replace("view_mode: summary", "view_mode: items").replace("strategy: sqlite", "strategy: markdown-items").replace(
            "item_schema:\n", "item_presentation:\n  version: 1\n  title: {field: heading, label: Heading}\nitem_schema:\n")

    async def scenario():
        async with serving() as client:
            await side.write({
                "Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", "A Rasp is in the upper drawer. ^rasp",
                                       "Moss grows in the upper drawer.", "The Ledger notes: upper drawer.") +
                "\n## Claim\n\n- id: drawers\n\nThe Moss stays in the upper drawer for good.\n",
                "Notes/Shed.md": slip("Shed", SHED, "The Block Plane is there: upper drawer.")})
            row = tool("Block Plane", "upper drawer", shelf=3, kind="upper drawer", kin="upper drawer", parts=["upper drawer"])
            # An older register with files, which the owner's import takes into the store.
            monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)
            await register(side, client, "Books", BOOKS, [
                {"code": "b1", "heading": "Ledger", "place": "upper drawer", "page": ref(BENCH)},
                {"code": "ledger", "heading": "Atlas", "place": "upper drawer", "page": ref(BENCH)}],
                "    code: {type: string, required: true}\n    heading: {type: string, required: true}\n    place: {type: string}\n"
                "    page: {type: link}\n", "code", titled)
            await written(side.root)
            await asyncio.to_thread(import_files, side.root)
            await register(side, client, "Plants", PLANTS, [
                tool("Moss", "upper drawer"), tool("Rasp", "Upper Drawer"), {"name": "upper drawer", "place": "elsewhere"}])
            await register(side, client, "Tools", TOOLS, [
                row | {"pages": [ref(BENCH), ref(SHED)], "note é": "in the UPPER drawer"},
                tool("Rasp", "upper drawer", shelf=0, twin=ref(SHED)), tool("Block plane", "upper drawer", shelf=4)],
                fields, "name, shelf, twin")
            await compared(side)
            reply = await side.same(DUPLICATES)
            labels = Counter(quotes(item["why"])[0] for item in reply["items"])
            assert set(labels) == {"Block Plane / 3", f"Rasp / 0 / exomem://memory/{SHED}", "Block plane / 4", "Moss", "Rasp", "b1", "ledger"}, labels
            assert Counter(item["subject"]["title"] for item in reply["items"])["Shed"] == 1, "the row cites both pages"
            assert any("#rasp" in item["why"] for item in reply["items"]) and any("#drawers" in item["why"] for item in reply["items"])
            assert "in note é" in json.dumps(reply, ensure_ascii=False)
            for limit in range(0, len(reply["items"]) + 1, 3):
                await side.same({**DUPLICATES, "limit": limit})

            # The door releases each row and each collection by the manifest, also of a row that is not shown.
            served = await asyncio.to_thread(side.ask, {**DUPLICATES, "limit": 0})
            held = {record["path"] for record in served.records}
            assert held == {side.path(path) for path in ("Notes/Bench.md", "Notes/Shed.md")} | {
                register_path(side, title) for title in ("Tools", "Plants", "Books")}
            assert all(record["revision"] for record in served.records)
            assert len({(record["path"], record["unit"]) for record in served.records}) == len(served.records) == 2 + 3 + 7

    asyncio.run(scenario())
    assert side.told["served"] > 3


def test_a_page_with_more_citing_rows_than_the_bound_says_so(stand, monkeypatch):
    side = stand
    pages = {"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", "The Rasp lies in the lower drawer.")}

    async def scenario():
        async with serving() as client:
            await side.write(pages)
            await register(side, client, "Tools", TOOLS, [
                tool("Block Plane", "upper drawer"), *(tool(f"Peg {at}", "nowhere") for at in range(2)), tool("Rasp", "lower drawer")])
            await compared(side)
            for bound, count, partial in ((5, 2, False), (4, 2, False), (3, 1, True), (1, 1, True)):
                with monkeypatch.context() as patch:
                    patch.setattr(duplicate_facts, "ROWS_PER_PAGE", bound)
                    found = await whys(side, count)
                    assert [f"only the first {bound} records that cite this page were compared" in why for why in found] == [partial] * count
            # Python pages through the rows; the engine reads them at once.
            with monkeypatch.context() as patch:
                patch.setattr(duplicate_facts.page_citations, "MAX_LIMIT", 2)
                await whys(side, 2)

    asyncio.run(scenario())
    assert side.told == {"served": 5}


def test_the_real_bound_holds_on_both_of_its_sides(stand):
    side = stand

    async def many(client, first: int, count: int) -> None:
        for at in range(first, first + count, 50):
            guards = (await call(client, "record_memory", {"action": "inspect", "collection": register_path(side, "Tools")}))["lifecycle_guards"]
            await call(client, "record_memory", {
                "action": "bulk_upsert", "collection": register_path(side, "Tools"), "why": "Register them all", "source": side.path("Sources/Pegs.md"),
                "rows": [{"item": tool(f"Peg {row}", "nowhere")} for row in range(at, min(at + 50, first + count))],
                "expected_container_hash": guards["expected_container_hash"]})

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer."),
                              "Sources/Pegs.md": fx.source("Pegs")})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer")])
            await many(client, 0, duplicate_facts.ROWS_PER_PAGE - 1)
            await compared(side)
            [why] = await whys(side, 1)
            assert "were compared" not in why
            await add(side, client, "Tools", tool("Rasp", "upper drawer"))
            await compared(side)
            [why] = await whys(side, 1)
            assert f"only the first {duplicate_facts.ROWS_PER_PAGE} records" in why

    asyncio.run(scenario())
    assert side.told == {"served": 2}


def test_a_link_index_that_is_still_building_leaves_the_list_to_python(stand, monkeypatch):
    """Python leaves each row of the family out then, which reads as if the fact had been put right."""
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", "The Fern stands in the window.")})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer")])
            await compared(side)
            await whys(side, 1)
            with monkeypatch.context() as parked:
                parked.setattr(reference_index, "backfill", lambda *_a, **_k: False)
                await register(side, client, "Plants", PLANTS, [tool("Fern", "in the window")])
                await published(side.root)
                await reviews.settled(side.root, [])
                await asyncio.to_thread(publish, side.root)
                assert json.loads(side.python(DUPLICATES))["items"] == []
                await side.refused(DUPLICATES, "citations")
                await side.same({**ASKED, "categories": ["upkeep_link"]})
                # The worker owes the page a comparison, and the row that it has stays.
                await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", "The Fern stands in the window.", "Edited.")})
                await asyncio.to_thread(publish, side.root)
                await side.worked()
                assert (f"duplicate_owed:{side.path('Notes/Bench.md')}",) in owed(side)
                await side.refused(DUPLICATES, "citations")
            await compared(side)
            await compared(side, time.time() + 4000)
            assert owed(side) == []
            await whys(side, 2)

    asyncio.run(scenario())
    assert side.told == {"served": 3, "citations": 2}


def test_without_a_published_corpus_the_list_stays_with_python(stand):
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer."), "Notes/Shed.md": slip("Shed", SHED, "Empty.")})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer")])
            await compared(side)
            await whys(side, 1)
            semantic_contract.reset_corpus_context_cache()
            freshness.clear()
            assert json.loads(side.python(DUPLICATES))["items"] == []
            await side.refused(DUPLICATES, "citations")
            # Python asks for no page that no row cites.
            changed(side, rows_of(side)[dreamer_families.DUPLICATE_FAMILY]["id"], subject_path=side.path("Notes/Shed.md"))
            await whys(side, 0)

    asyncio.run(scenario())
    assert side.told == {"served": 2, "citations": 1}


@pytest.mark.parametrize("mark", ["another store", "a restored store", "no mark"])
def test_rows_that_the_worker_reads_again_from_the_first_are_served(stand, mark):
    """The store came late, was replaced or was restored, so the worker's mark says nothing of its rows."""
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.")})
            await register(side, client, "Tools", TOOLS)
            await compared(side)
            (instance, _), _ = duplicate_facts.changed_rows(side.root, None)
            held = {"another store": {"instance": "another-store", "txn": 10_000}, "a restored store": {"instance": instance, "txn": 10_000},
                    "no mark": {"instance": "", "txn": 0}}[mark]
            side.sql("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", dreamer_families._DUPLICATE_TXN_META, compact(held))
            await whys(side, 0)
            await add(side, client, "Tools", tool("Block Plane", "upper drawer"))
            await compared(side)
            await whys(side, 1)

    asyncio.run(scenario())
    assert side.told == {"served": 2}


def test_a_duplicate_is_shown_as_its_row_and_its_page_stand_now(stand):
    """What changes after the pass: the row, the unit, the page's title and its name, and at last the page is gone."""
    side = stand
    unit = "The Block Plane lies in the upper drawer."

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, unit), "Notes/Shed.md": slip("Shed", SHED, "Empty.")})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer")])
            await compared(side)

            async def shown(count: int = 1) -> dict:
                reply = await side.same(DUPLICATES)
                assert len(reply["items"]) == count, reply
                return reply["items"][0] if count else {}

            first = await shown()
            item = first["context_route"]["args"]["ref"]
            side.sql("INSERT INTO deliveries VALUES (?, ?, 'caller', 5.5)", item.rsplit("/", 1)[1], first["fingerprint"])
            assert (await shown())["disposition"] == {"state": "open", "delivered_before": 1}
            await decided(side, ref=item, expected_fingerprint=None, action="dismiss", why="false_positive: apart")
            await shown(0)
            for state, count in (("all", 1), ("dismissed", 1), ("snoozed", 0)):
                assert len((await side.same({**DUPLICATES, "state": state}))["items"]) == count

            async def update(**changes) -> None:
                at = register_path(side, "Tools")
                [row] = (await asyncio.to_thread(_call, side.root, "record_memory", action="query", collection=at))["rows"]
                await asyncio.to_thread(_call, side.root, "record_memory", action="update", collection=at, item_id=row["id"], changes=changes, why="Put it right")
                await known(side)

            # The value has other letters, and the fact is another one, about which nobody decided.
            await update(place="The Upper Drawer")
            await shown(1)
            assert (await shown())["fingerprint"] != first["fingerprint"]
            await update(place="UPPER  drawer")
            await shown(0)
            await update(place="lower drawer")
            await shown(0)
            await update(place="lies in the upper drawer")
            await shown()
            for title in ("Work bench", "'Bench: \"é\"'"):
                await side.write({"Notes/Bench.md": slip(title, BENCH, unit)})
                await known(side)
                # The page says the same, and its unit has another address, so this row of the sidecar holds no more.
                await shown(0)
                await compared(side)
                await shown()
            await update(page=ref(SHED))
            await shown(0)
            await update(page=ref(BENCH))
            await shown()
            gone = await client.call_tool(*reviews.public_call("manage_memory_file", {
                "operation": "delete", "path": side.path("Notes/Bench.md"), "confirm": True, "force_orphan": True}))
            assert "error" not in gone.structured_content, gone
            await known(side)
            await shown(0)

    asyncio.run(scenario())
    assert side.told["served"] == 18, side.told


#: What the page of an item is changed to, the engine's refusal, and whether Python lists the item after a pass.
SUBJECTS = {
    "no identity": (slip("Bench", None, "The Block Plane lies in the upper drawer."), None, False),
    "another identity": (slip("Bench", OTHER, "The Block Plane lies in the upper drawer."), None, False),
    "an odd identity": (slip("Bench", "seven", "The Block Plane lies in the upper drawer."), "page_unported", None),
    "an empty page": ("", None, False),
    "only a header": (f"---\nexomem_id: {BENCH}\ntitle: Bench\n---", None, False),
    "no line end": (slip("Bench", BENCH, "The Block Plane lies in the upper drawer.").rstrip("\n"), None, True),
    "Windows ends": (slip("Bench", BENCH, "The Block Plane lies in the upper drawer.").replace("\n", "\r\n"), None, True),
    "no title": (slip("Bench", BENCH, "The Block Plane lies in the upper drawer.").replace("title: Bench\n", ""), None, True),
    "a list item below an empty line": (slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", front="marks:\n\n  - a\n"), None, True),
    "an entry without a colon": (slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", front="loose words\n"), "page_unported", None),
    "an anchor and an alias": (slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", front="a: &x 1\nb: *x\n"), "page_unported", None),
    "no unit": (slip("Bench", BENCH) + "The Block Plane lies in the upper drawer.\n", None, False),
    "two units of one text": (slip("Bench", BENCH, *["The Block Plane lies in the upper drawer."] * 2), None, True),
    "a name that two units have": (slip("Bench", BENCH, "The Block Plane lies in the upper drawer. ^one", "The Block Plane: upper drawer. ^one"), None, False),
}


def test_the_page_of_an_item_is_read_as_python_reads_it(stand):
    side = stand

    async def scenario():
        async with serving() as client:
            original = slip("Bench", BENCH, "The Block Plane lies in the upper drawer.")
            await side.write({"Notes/Bench.md": original})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer")])
            await compared(side)
            for name, (text, refusal, shown) in SUBJECTS.items():
                await side.write({"Notes/Bench.md": text})
                if refusal:
                    await known(side)
                    await side.refused(DUPLICATES, refusal)
                else:
                    await compared(side)
                    reply = await side.same(DUPLICATES)
                    assert bool(reply["items"]) == shown, (name, reply["items"])
                    # The row of the page as it was before stands beside it.
                    by_hand(side) if shown else None
                    await side.same(DUPLICATES)
                await side.write({"Notes/Bench.md": original})
                await compared(side)

    asyncio.run(scenario())
    refused = sum(refusal is not None for _, refusal, _ in SUBJECTS.values())
    assert side.told == {"served": 2 * (len(SUBJECTS) - refused), "page_unported": refused}


def test_rows_of_the_family_that_no_pass_makes(stand):
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer."),
                              "Notes/Shed.md": slip("Shed", SHED, "The Block Plane lies in the upper drawer."), "Notes/\u00c9tui.md": fx.note("\u00c9tui")})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer")])
            await compared(side)
            (side.root / side.path("Notes/Loose.md")).write_text(slip("Loose", OTHER, "x"), encoding="utf-8")
            (side.root / side.path("Notes/Led.md")).symlink_to(side.root / side.path("Notes/Loose.md"))
            row = rows_of(side)[dreamer_families.DUPLICATE_FAMILY]
            for columns, outcome in (
                ({"proposal_key": "0" * 16}, 0), ({"subject_path": ""}, 0), ({"subject_path": side.path("Notes/Gone.md")}, 0),
                ({"subject_path": side.path("Nowhere/Gone.md")}, 0), ({"subject_path": side.path("Notes/Bench.md/Gone.md")}, "name_unresolved"),
                ({"subject_path": side.path("Notes/Shed.md")}, 0), ({"subject_path": side.path("Notes/Loose.md")}, "name_unresolved"),
                ({"subject_path": register_path(side, "Tools")}, "name_unresolved"), ({"subject_path": "../beside.md"}, "name_unresolved"),
                ({"subject_path": side.path("Notes/Led.md")}, "name_unresolved"),
                # What a row holds of these columns is made anew.
                ({"evidence_json": "{", "route_json": "[]", "measures_json": "", "subject_ref": "", "fingerprint": "", "reason_code": ""}, 1),
                ({"kind": dreamer_families.TAG_KIND, "ref": "exomem://review/relation/x"}, 1),
                ({"family": "upkeep_profile_curation"}, 1), ({"state": "resolved"}, 0),
            ):
                changed(side, row["id"], **columns)
                asked = {**ASKED, "categories": [columns.get("family", row["family"])]}
                if isinstance(outcome, str):
                    await side.refused(asked, outcome)
                else:
                    await whys(side, outcome, asked)
                changed(side, row["id"], **{"state": "open"} | {name: row[name] for name in columns if name != "state"})
            # A path in another case or form names no page of the store.
            for path in ("notes/bench.md", "Notes/BENCH.md"):
                changed(side, row["id"], subject_path=side.path(path))
                await whys(side, 0)
            changed(side, row["id"], subject_path=side.path("Notes/E\u0301tui.md"))
            await side.refused(DUPLICATES, "name_unresolved")
            changed(side, row["id"], subject_path=row["subject_path"])
            await whys(side, 1)
            # A page that is no text.
            body = slip("Bytes", OTHER, "The Block Plane lies in the upper drawer.").encode() + b"\xff\n"
            content = reviews.vault.PreparedBinaryContent(io.BytesIO(body), len(body), hashlib.sha256(body).hexdigest())
            await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: reviews.vault.batch_atomic_write([reviews.vault.PlannedWrite(
                side.root / side.path("Notes/Bytes.md"), content, create_only=True, expected_hash=reviews.vault.MISSING_CONTENT_HASH)], vault_root=side.root))
            changed(side, row["id"], subject_path=side.path("Notes/Bytes.md"))
            await side.refused(DUPLICATES, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"name_unresolved": 6, "page_unported": 1, "served": 12}


def test_what_the_engine_cannot_tell_of_a_duplicate_goes_to_python(stand, monkeypatch):
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer."), "Notes/Shed.md": slip("Shed", SHED, "x")})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer")])
            await compared(side)
            await whys(side, 1)
            part = lambda **change: lambda state: {  # noqa: E731
                **state, "upkeep": {**state["upkeep"], "duplicates": {**state["upkeep"]["duplicates"], **change}}}
            without = lambda state: {**state, "upkeep": {name: held for name, held in state["upkeep"].items() if name != "duplicates"}}  # noqa: E731
            await side.refused(DUPLICATES, "not_ported", state=without)
            await side.refused(DUPLICATES, "not_ported", state=part(family="upkeep_link"))
            await side.refused(DUPLICATES, "registry_skew", state=part(units=None))
            await side.refused(DUPLICATES, "bad_frame", state=part(more=1))
            # A registry without the relation has no such item.
            with monkeypatch.context() as patch:
                patch.setattr(duplicate_facts, "proposed_relation", lambda registry=None: None)
                await whys(side, 0)
            # Another caller, and a vault with a rule.
            await side.refused(DUPLICATES, "not_owner", principal=lambda principal: {**principal, "is_owner": False})

            # A page that is saved and whose rows are still to be derived.
            from evermatter.vault_store import derivation

            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: reviews.vault.batch_atomic_write(
                    [reviews.vault.PlannedWrite(path=side.root / side.path("Notes/Bench.md"), content=slip(
                        "Bench", BENCH, "The Block Plane lies in the upper drawer.", "More."))], vault_root=side.root))
                assert json.loads(side.python(DUPLICATES))["items"] == []
                await side.refused(DUPLICATES, "citations")
                await asyncio.to_thread(publish, side.root)
                await side.refused(DUPLICATES, "derivation_behind")
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", "More of it.")})
            await compared(side)
            await whys(side, 1)
            # Two pages with one identity: Python takes neither for the cited one.
            await side.write({"Notes/Shed.md": slip("Shed", BENCH, "x")})
            await known(side)
            await side.refused(DUPLICATES, "page_unported")
            await side.write({"Notes/Shed.md": slip("Shed", SHED, "x")})
            # A letter that the supported Pythons may fold in two ways.
            await add(side, client, "Tools", tool("Rasp", "upper \u13a0 drawer"))
            await known(side)
            await side.refused(DUPLICATES, "name_unresolved")

    asyncio.run(scenario())
    assert side.told["served"] == 3 and side.told["not_ported"] == 2, side.told


def test_a_citing_collection_whose_header_the_engine_does_not_read_goes_to_python(stand, monkeypatch):
    """An odd line break in a comment of the header, which could hide the field that names a row."""
    side = stand

    def titled(text: str) -> str:
        return text.replace("view_mode: summary", "view_mode: items").replace("strategy: sqlite", "strategy: markdown-items").replace(
            "item_schema:\n", "# The rows are long.\u2028item_presentation:\n  version: 1\n  title: name\nitem_schema:\n")

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.")})
            monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer")], change=titled)
            await written(side.root)
            await asyncio.to_thread(import_files, side.root)
            await compared(side)
            assert len(json.loads(side.python(DUPLICATES))["items"]) == 1
            # The label comes from the citations, which read the header first.
            served = await asyncio.to_thread(side.ask, DUPLICATES)
            assert served.status == "not_served" and served.reason in {"citations", "collection_shape"}, served
            side.told["refused"] += 1

    asyncio.run(scenario())
    assert side.told == {"refused": 1}


def test_a_replaced_source_is_no_subject_of_a_duplicate(stand):
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write({"Sources/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", front="type: source\n"),
                              "Notes/Shed.md": slip("Shed", SHED, "The Rasp lies in the lower drawer.")})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer"), tool("Rasp", "lower drawer", SHED)])
            await compared(side)
            await whys(side, 2)
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{BENCH}.json").write_text("{}")
            await whys(side, 1)
            served = await asyncio.to_thread(side.ask, DUPLICATES)
            assert side.path("Sources/Bench.md") not in {record["path"] for record in served.records}

    asyncio.run(scenario())
    assert side.told == {"served": 2}


# --- Replaced Sources and pages that changed --------------------------------------------------

def test_a_replaced_source_is_dropped_wherever_it_stands(side):
    """As the subject, as a piece of evidence, in the paths of a route, in a finding, and among the pages of a name."""
    async def scenario():
        async with serving():
            await filled(side)
            old = side.path("Sources/Old lathe.md")
            await side.write({"Sources/Old lathe.md": fx.source("Old lathe").replace("---\n", f"---\nexomem_id: {reviews.OLD_ID}\n", 1)})
            entity = side.path(below(fx.ENTITY))
            rows, entry = rows_of(side), {"path": old, "ref": "old", "title": "Old lathe", "origin": "c", "role": "unit"}
            for family in ("upkeep_hydration", "upkeep_fold"):
                row = rows[family]
                route = json.loads(row["route_json"])
                route["args"]["paths"].insert(1, old)
                changed(side, row["id"], route_json=compact(route),
                        evidence_json=compact([entry, *json.loads(row["evidence_json"])]))
            changed(side, rows["upkeep_profile_curation"]["id"], subject_path=old)
            side.sql("INSERT INTO integrity VALUES ('split', ?, 1.0, '')", compact([entity, old]))
            key = side.sql("SELECT proposal_key FROM candidates WHERE family = 'upkeep_alias'")[0][0]
            side.sql("INSERT INTO name_keys VALUES (?, ?, 'title', 'orbit pump')", key, old)
            side.sql("INSERT INTO term_uses VALUES (?, ?, 'PUMP-CARE')", fx.TAG_KEY, old)
            before = await side.same(ASKED)
            assert "Old lathe" in json.dumps(before) and "upkeep_alias" not in before["families"]

            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{reviews.OLD_ID}.json").write_text("{}")
            reply = await side.same(ASKED)
            assert "Old lathe" not in json.dumps(reply) and "upkeep_profile_curation" not in reply["families"]
            assert {"upkeep_hydration", "upkeep_alias", "upkeep_convention"} <= set(reply["families"]) and reply["integrity"] == {}
            served = await asyncio.to_thread(side.ask, ASKED)
            assert old not in {record["path"] for record in served.records}

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_the_door_gets_a_record_of_every_page_that_the_reply_rests_on(side):
    async def scenario():
        async with serving():
            await filled(side)
            loose = side.path(below(fx.SOURCE_THREE))
            side.sql("INSERT INTO integrity VALUES ('split', ?, 1.0, '')", compact([loose]))
            await side.same(ASKED)
            wanted = {loose}
            for row in rows_of(side).values():
                wanted |= {row["subject_path"], *(entry["path"] for entry in json.loads(row["evidence_json"]))}
            # No item is shown, and the counts still rest on the pages.
            for limit in (None, 0):
                served = await asyncio.to_thread(side.ask, {**ASKED, "limit": limit})
                held = {record["path"]: record["revision"] for record in served.records}
                assert wanted <= set(held) and len(held) == len(served.records) and all(held.values()), wanted - set(held)

    asyncio.run(scenario())
    assert side.told["served"] == 1


ENTITY_FORMS = {
    "the status is planned": (("status: active", "status: planned"), None, False),
    "the status is blank": (("status: active", "status: ' '"), None, True),
    "the status is none": (("status: active\n", ""), None, True),
    "the status is a number": (("status: active", "status: 7"), None, True),
    "the status is in capitals": (("status: active", "status: ' ACTIVE '"), None, True),
    "the status is unknown": (("status: active", "status: resting"), "registry_skew", None),
    "the type is a source": (("type: entity\n", "type: source\n"), None, False),
    "the type is in capitals": (("type: entity\n", "type: ' ENTITY '\n"), None, True),
    "the type is unknown": (("type: entity\n", "type: gadget\n"), "registry_skew", None),
    "there is no type": (("type: entity\n", ""), None, False),
    "a broad tag": (("status: active", "status: active\ntags: [pump, '#Hub']"), None, False),
    "a broad tag alone": (("status: active", "status: active\ntags: hub"), None, True),
    "an identity": (("title: Orbit", f"exomem_id: {reviews.OLD_ID}\ntitle: Orbit"), None, True),
    "an odd identity": (("title: Orbit", "exomem_id: seven\ntitle: Orbit"), "page_unported", None),
    "a title of its heading": (("title: Orbit Pump\n", ""), None, True),
    "a title with a comment": (("title: Orbit Pump", "title: 'Orbit Pump <!-- x -->'"), "page_unported", None),
    "a number as its title": (("title: Orbit Pump", "title: 7"), "page_unported", None),
    "a list item below an empty line": (("status: active\n", "status: active\nmarks:\n\n  - a\n"), None, True),
    "an entry without a colon": (("status: active\n", "status: active\nloose words\n"), "page_unported", None),
    "an anchor and an alias": (("status: active\n", "status: active\na: &x 1\nb: *x\n"), "page_unported", None),
    "Windows ends": (("\n", "\r\n"), None, True),
}


def test_the_page_that_an_alias_names_is_judged_as_python_judges_it(side):
    """The page changes after the pass, so its rows stand and only its text decides."""
    async def scenario():
        async with serving():
            await filled(side)
            asked = {**ASKED, "categories": ["upkeep_alias"]}
            assert (await side.same(asked))["families"] == {"upkeep_alias": 1}
            for name, ((old, new), refusal, shown) in ENTITY_FORMS.items():
                assert old in fx.entity(), name
                # The first `type` is the page's own; `entity_type` holds the same words.
                text = fx.entity().replace(f"\n{old}", f"\n{new}", 1) if old.startswith(("type", "title", "status")) else fx.entity().replace(old, new)
                await side.write({below(fx.ENTITY): text})
                if refusal:
                    await side.refused(asked, refusal)
                else:
                    reply = await side.same(asked)
                    assert (reply["families"] == {"upkeep_alias": 1}) == shown, (name, reply)
            # An empty page and one that is only a header have no type. A page without a line end is as any other.
            for text, shown in (("", False), ("---\ntype: entity\n---", True), ("---\ntype: entity\ntitle: Orbit Pump\n---\nx", True),
                                ("---\ntype: entity\ntitle: Orbit Pump\n", False), ):
                await side.write({below(fx.ENTITY): text})
                assert (await side.same(asked))["families"] == ({"upkeep_alias": 1} if shown else {}), text

    asyncio.run(scenario())
    refused = sum(refusal is not None for _, refusal, _ in ENTITY_FORMS.values())
    assert side.told["served"] == 1 + len(ENTITY_FORMS) - refused + 4


def test_the_other_pages_of_a_name_are_shown_as_python_shows_them(side):
    async def scenario():
        async with serving() as client:
            await filled(side)
            asked = {**ASKED, "categories": ["upkeep_alias", "upkeep_convention"]}
            path = below(fx.REFERRER_ONE)
            for text in (f"---\ntitle: Café \"x\"\nexomem_id: {reviews.OLD_ID}\n---\n", "", "# A heading\nx", "# \n", "---\ntitle: ' '\n---\nplain"):
                await side.write({path: text, below(fx.TAG_ONE): text.replace(reviews.OLD_ID, reviews.OLD_ID.replace("0f", "1f"))})
                await side.same(asked)
            await side.write({path: "a <!-- b -->\n"})
            await side.refused(asked, "page_unported")
            # A page that is saved and whose rows are still to be derived is read from the store.
            await side.write({path: fx.note("Pump restart")})
            await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: reviews.vault.batch_atomic_write(
                [reviews.vault.PlannedWrite(path=side.root / side.path(path), content=fx.note("Pump pause"))], vault_root=side.root))
            assert "Pump pause" in json.dumps(await side.same(asked))
            # A page that is gone keeps its reference, without a title.
            gone = await client.call_tool(*reviews.public_call("manage_memory_file", {
                "operation": "delete", "path": side.path(path), "confirm": True, "force_orphan": True}))
            assert "error" not in gone.structured_content, gone
            await reviews.settled(side.root, [])
            reply = await side.same(asked)
            entry = next(entry for item in reply["items"] for entry in item["evidence"] if "pump-restart" in entry["ref"])
            assert entry["title"] is None

    asyncio.run(scenario())
    assert side.told["served"] == 7


# --- Names and tags --------------------------------------------------------------------------

def test_the_spellings_of_a_name_are_weighed_as_python_weighs_them(side):
    """The rows of one key, changed by hand to each shape that the view tells apart."""
    async def scenario():
        async with serving():
            await filled(side)
            asked = {**ASKED, "categories": ["upkeep_alias"]}
            entity = side.path(below(fx.ENTITY))
            key = side.sql("SELECT proposal_key FROM candidates WHERE family = 'upkeep_alias'")[0][0]
            others = [side.path(f"Shelf/Slip {at:02d}.md") for at in range(40)]
            names = {entity: [("title", "orbit pump"), ("stem", "orbit-pump")]}
            title = lambda raw: (raw, raw.casefold())  # noqa: E731
            learned = {entity: [*names[entity], ("learned", "orbit pumps")]}
            cases = {
                "one page and one spelling": (names, {others[0]: [title("Orbit Pumps")]}, 1),
                "a spelling that resolves": (names, {others[0]: [title("Orbit Pump")]}, 0),
                "the most used spelling": (names, {others[0]: [title("orbit pumps"), title("Orbit Pumps")], others[1]: [title("orbit pumps")]}, 1),
                "equal uses, the first by its text": (names, {others[0]: [title("orbit  pumps")], others[1]: [title("Orbit-pumps")]}, 1),
                "a learned name": (learned, {others[0]: [title("Orbit Pumps")], others[1]: [title("ORBIT PUMPS")]}, 1),
                "its own link": (names, {entity: [title("Orbit Pumps")]}, 0),
                "no link": (names, {}, 0),
                "accents in both forms": (names, {others[0]: [title("Örbit Pumps")], others[1]: [title(unicodedata.normalize("NFD", "Örbit Pumps"))]}, 1),
                "more than the item keeps": (names, {path: [title("Orbit Pumps")] for path in others[:9]}, 1),
                "as many pages as a key can have": (names, {path: [title("Orbit Pumps")] for path in others[:31]}, 1),
                "one page more": (names, {path: [title("Orbit Pumps")] for path in others[:32]}, 0),
                "far more": (names, {path: [title("Orbit Pumps")] for path in others}, 0),
                "two pages with the name": ({**names, others[5]: [("alias", "orbit pump")]}, {others[0]: [title("Orbit Pumps")]}, 0),
            }
            for name, (held, links, count) in cases.items():
                side.sql("DELETE FROM name_keys WHERE fold_key = ?", key)
                side.sql("DELETE FROM name_refs WHERE fold_key = ?", key)
                for path, rows in held.items():
                    for row in rows:
                        side.sql("INSERT INTO name_keys VALUES (?, ?, ?, ?)", key, path, *row)
                for path, rows in links.items():
                    for row in rows:
                        side.sql("INSERT INTO name_refs VALUES (?, ?, ?, ?)", key, path, *row)
                reply = await side.same(asked)
                assert reply["families"].get("upkeep_alias", 0) == count, name
            # A page that the worker has not processed is no subject.
            side.sql("DELETE FROM name_refs WHERE fold_key = ? AND path <> ?", key, others[0])
            side.sql("DELETE FROM seen WHERE path = ?", entity)
            assert (await side.same(asked))["families"] == {}
            return len(cases) + 1

    assert asyncio.run(scenario()) == side.told["served"]


def test_the_spellings_of_a_tag_are_weighed_as_python_weighs_them(side):
    async def scenario():
        async with serving():
            await filled(side)
            asked = {**ASKED, "categories": ["upkeep_convention"]}
            side.sql("DELETE FROM candidates WHERE kind = ?", dreamer_families.CATEGORY_KIND)
            pages = [side.path(f"Shelf/Slip {at:02d}.md") for at in range(40)]
            await side.write({"Shelf/Slip 00.md": "x", "Shelf/Slip 01.md": fx.note("Slip")})
            many = lambda count: {path: ["Pump Care"] if at == 3 else ["pump-care"] for at, path in enumerate(pages[:count])}  # noqa: E731
            cases = {
                "one against two": ({pages[0]: ["b"], pages[1]: ["b"], pages[2]: ["A"]}, 1),
                "one against one": ({pages[0]: ["b"], pages[1]: ["A"]}, 0),
                "one spelling": ({pages[0]: ["b"], pages[1]: ["b"]}, 0),
                "two on one page": ({pages[0]: ["b", "A"], pages[1]: ["b"]}, 1),
                "three spellings": ({pages[0]: ["b"], pages[1]: ["b", "c"], pages[2]: ["A"], pages[3]: ["é"], pages[4]: ["e\u0301"]}, 1),
                "all on one page": ({pages[0]: ["b", "A"]}, 0),
                "more than the item keeps": (many(12), 1),
                "as many pages as a key can have": (many(32), 1),
                "one page more": (many(33), 0),
                "none": ({}, 0),
            }
            for name, (held, count) in cases.items():
                side.sql("DELETE FROM term_uses WHERE fold_key = ?", fx.TAG_KEY)
                for path, raws in held.items():
                    for raw in raws:
                        side.sql("INSERT INTO term_uses VALUES (?, ?, ?)", fx.TAG_KEY, path, raw)
                assert (await side.same(asked))["families"].get("upkeep_convention", 0) == count, name
            return len(cases)

    assert asyncio.run(scenario()) == side.told["served"]


def test_a_name_that_two_pages_carry_is_found_by_a_real_pass(side):
    async def scenario():
        async with serving():
            pages = {**shelf(), "Shelf/Second/Orbit pump.md": fx.note("Orbit Pump"), "Shelf/Asks.md": fx.note("Asks", links="See [[Orbit Pump]].")}
            await side.write(pages)
            await side.worked()
            assert side.sql("SELECT count(*) FROM integrity WHERE fold_key <> ''") == [(1,)]
            reply = await side.same(ASKED)
            assert reply["integrity"] == {"broken_wikilink": 1} and "upkeep_alias" not in reply["families"]

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_shared_name_resolves_as_python_resolves_it(side):
    """Each step by which a bare link finds its page: the path, the name of the file, the title, and Obsidian's rule."""
    async def scenario():
        async with serving():
            await side.write({"Shelf/One.md": fx.note("One")})
            await side.worked()
            one, two, three = (side.path(path) for path in ("Shelf/Rope.md", "Shelf/Deep/rope.md", "Rope.md"))
            twins = {one: "rope", two: "rope"}
            composed, parted = "Se\u00edl", unicodedata.normalize("NFD", "Se\u00edl")
            cases = [
                (twins, ["Rope"], None), (twins, ["rope"], None), (twins, ["ROPE"], "broken_wikilink"),
                (twins, ["Ropes"], "forward_reference"), (twins, ["Rope", "Ropes"], "forward_reference"),
                (twins, ["ROPE", "A rope"], "broken_wikilink"), (twins, [], None),
                ({one: None, two: None}, ["ROPE"], "forward_reference"), ({one: None, two: "cord"}, ["ROPE"], "forward_reference"),
                ({one: None, side.path("Shelf/Cord.md"): "cord"}, ["ROPE", "cord", "CORD"], None),
                ({three: "rope", one: "rope"}, ["Rope"], None),
                ({side.path("Shelf/A.md"): composed.casefold(), side.path("Shelf/B.md"): "x"}, [parted, composed.upper()], None),
                ({side.path(f"Shelf/{composed}.md"): None, side.path("Shelf/B.md"): "x"}, [composed, parted, parted.upper()], None),
                ({side.path("Shelf/A/Rope.md"): "x", side.path("Shelf/B/Rope.md"): "y"}, ["Rope"], "broken_wikilink"),
                ({one: "rope"}, ["ROPE"], None),
                ({side.path(f"Shelf/{at}.md"): "rope" for at in range(32)}, ["rope"], None),
            ]
            for titles, raws, category in cases:
                for table in ("name_keys", "name_refs", "integrity"):
                    side.sql(f"DELETE FROM {table}")
                side.sql("INSERT INTO integrity VALUES ('wikilink', '[]', 1.0, 'rope')")
                for path, title in titles.items():
                    side.sql("INSERT INTO name_keys VALUES ('rope', ?, 'stem', 'rope')", path)
                    if title is not None:
                        side.sql("INSERT INTO name_keys VALUES ('rope', ?, 'title', ?)", path, title)
                for raw in raws:
                    side.sql("INSERT INTO name_refs VALUES ('rope', ?, ?, ?)", side.path("Shelf/One.md"), raw, raw.casefold())
                reply = await side.same(ASKED)
                assert reply["integrity"] == ({category: 1} if category else {}), (titles, raws)
            for raw in ("[Rope", "it does not resolve"):
                side.sql("DELETE FROM name_refs")
                side.sql("DELETE FROM name_keys")
                for path in (one, two):
                    side.sql("INSERT INTO name_keys VALUES ('rope', ?, 'title', 'rope')", path)
                side.sql("INSERT INTO name_refs VALUES ('rope', ?, ?, 'x')", side.path("Shelf/One.md"), raw)
                await side.refused(ASKED, "name_unresolved")
            return len(cases)

    assert asyncio.run(scenario()) == side.told["served"]


# --- What goes to Python ----------------------------------------------------------------------

def test_the_calls_that_the_engine_leaves_to_python(side):
    async def scenario():
        async with serving():
            await filled(side)
            await side.same({**ASKED, "query": None, "path": None})
            with pytest.raises(ValueError, match="INVALID_REVIEW_STATE"):
                side.python({**ASKED, "state": "closed"})
            for args in ({"state": "closed"}, {"state": "Open"}, {"state": 7}, {"categories": "upkeep_link"}, {"categories": [7]},
                         {"limit": 2.5}, {"limit": "3"}, {"path": "x"}, {"ref": "x"}, {"detail": "full"}, {"unknown": True}):
                await side.refused({**ASKED, **args}, "args_unported")
            who = lambda **change: lambda principal: {**principal, **change}  # noqa: E731
            await side.refused(ASKED, "not_owner", principal=who(is_owner=False))
            await side.refused(ASKED, "connector_boundary", principal=who(unrestricted=False))
            held = lambda part, **change: lambda state: {  # noqa: E731
                **state, "read": {**state["read"], part: {**state["read"][part], **change}}}
            await side.refused(ASKED, "governance", state=held("vault", policy_empty=False))
            await side.refused(ASKED, "file_mode", state=held("vault", store_mode=False))
            await side.refused(ASKED, "held_fs", state=held("vault", held_fs=False))
            await side.refused(ASKED, "vault_layout", state=held("vault", layout="unmanaged"))
            await side.refused(ASKED, "bad_frame", state=lambda state: {"read": state["read"]})
            await side.refused(ASKED, "bad_frame", state=lambda state: {**state, "upkeep": {**state["upkeep"], "more": 1}})
            await side.refused(ASKED, "deadline", budget_ms=lambda _budget: 1)

    asyncio.run(scenario())
    assert side.told["served"] == 1 and side.told["args_unported"] == 11


def test_a_review_state_on_another_mount_stays_with_python(side, engine, runtime_dir, tmp_path):  # noqa: F811
    """A second engine runs where the file is a real bind mount, which the test's own processes do not see."""
    enter = ["unshare", "-Urm"]
    try:
        able = subprocess.run([*enter, "true"], capture_output=True, timeout=30, check=False).returncode == 0
    except FileNotFoundError:
        able = False
    if not able:
        pytest.skip("this machine lets no test make a mount of its own (`unshare -Urm`)")

    async def scenario():
        async with serving():
            await filled(side)
            await decided(side, ref=review_state.family_ref("upkeep_fold"), action="quiet", why="too_frequent: noisy")
            await side.same(ASKED)
            path = review_state.state_path(side.root)
            elsewhere = tmp_path / "elsewhere.json"
            elsewhere.write_bytes(path.read_bytes())
            address = runtime_dir / "mounted.sock"
            started = [engine[0].args[0], "--socket", address, "--memory-grant-bytes", "1", "--watch-stdin"]
            process = subprocess.Popen(
                [*enter, "sh", "-ec", 'mount --bind "$1" "$2"; shift 2; exec "$@"', "sh", elsewhere, path, *started],
                stdin=subprocess.PIPE)
            try:
                ends = time.monotonic() + 60
                while not address.exists():
                    assert process.poll() is None and time.monotonic() < ends, "the engine did not start"
                    await asyncio.sleep(0.01)
                side.engine = read_engine_client.ReadEngineClient(address, **reviews.PATIENT)
                side.engine.reopen_store(1)
                await side.refused(ASKED, "not_ported")
            finally:
                process.stdin.close()
                process.wait(timeout=60)

    asyncio.run(scenario())
    assert side.told == {"served": 1, "not_ported": 1}


async def ruled_during(side: Side, engine, rule: str, asked: dict) -> None:  # noqa: F811
    """The engine is stopped where it lists the receipts of the corrections, after it let the request in and before it
    reads a row's pages. The rule comes then."""
    receipts = source_corrections.receipt_root(side.root)
    receipts.mkdir(parents=True, exist_ok=True)
    for at in range(20_000):
        (receipts / f"note {at}.txt").touch()
    rules = reviews.access.access_config_path(side.root) if rule == "access" else (
        policy.governance_root(side.root) / "rules" / "shelf.yaml")
    assert (await side.same(asked))["items"]

    async def interrupted() -> read_engine_client.EngineReply | None:
        (receipts / "note 0.txt").rename(receipts / "note.txt")
        (receipts / "note.txt").rename(receipts / "note 0.txt")
        frame = await asyncio.to_thread(side.frame)
        with reviews.held_at(receipts, engine[0]) as reached:
            asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "review", asked, **frame))
            during = await asyncio.to_thread(reached)
            if during:
                rules.parent.mkdir(parents=True, exist_ok=True)
                rules.write_text("excluded:\n  - Notes/\n")
        served = await asking
        return served if during else None

    for _ in range(20):
        if served := await interrupted():
            break
    assert served and (served.status, served.reason) == ("not_served", "governance"), served


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_call_leaves_the_list_to_python(side, engine, rule):  # noqa: F811
    async def scenario():
        async with serving():
            await filled(side)
            await ruled_during(side, engine, rule, ASKED)

    asyncio.run(scenario())
    assert side.told["served"] == 1


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_while_rows_are_compared_leaves_the_list_to_python(stand, engine, rule):  # noqa: F811
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write({"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.")})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer")])
            await compared(side)
            await ruled_during(side, engine, rule, DUPLICATES)

    asyncio.run(scenario())
    assert side.told["served"] == 1


# --- The requests of a comparison ---------------------------------------------------------------

def test_the_drawn_requests_are_answered_as_python_answers_them(stand):
    side = stand

    async def scenario():
        async with serving() as client:
            await side.write(shelf() | {"Notes/Bench.md": slip("Bench", BENCH, "The Block Plane lies in the upper drawer.", "The Rasp lies in the lower drawer.")})
            await register(side, client, "Tools", TOOLS, [tool("Block Plane", "upper drawer"), tool("Rasp", "lower drawer")])
            await compared(side)
            item = (await side.same(DUPLICATES))["items"][0]["context_route"]["args"]["ref"]
            await decided(side, ref=item, expected_fingerprint=None, action="dismiss", why="false_positive: apart")
            store = Path((await asyncio.to_thread(side.frame))["store"]["root"])
            draw = lambda seed: list(drawn_upkeep_duplicates.draw(random.Random(seed), side.root, store))  # noqa: E731
            drawn = draw(3)
            assert drawn == draw(3) and drawn != draw(4)
            assert len({json.dumps(args, sort_keys=True) for args in drawn}) == len(drawn) <= 1000
            assert {args.get("state") for args in drawn} >= set(read_engine_upkeep_state.upkeep_frame_state(side.root)["states"])
            limits = {args["limit"] for args in drawn if args.get("limit") is not None}
            assert {0, 1, upkeep.MAX_REVIEW_LIMIT, upkeep.MAX_REVIEW_LIMIT + 1} <= limits
            assert all(dreamer_families.DUPLICATE_FAMILY in args["categories"] for args in drawn)
            shown = Counter()
            for args in drawn[:60]:
                reply = await side.same(args)
                shown[args.get("state") or "open"] += sum(item["family"] == dreamer_families.DUPLICATE_FAMILY for item in reply["items"])
            assert shown["open"] and shown["all"] and shown["dismissed"] and not shown["snoozed"], shown

    asyncio.run(scenario())
    assert side.told == {"served": 61}

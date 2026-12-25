"""Compare the engine's read of one review item, of its context, and of the review's settings with Python's.

Python is the oracle: ``commands.op_review_memory`` in the modes ``dispositions`` and ``item``, and
``commands.op_review_item_context``, on the same vault. References come from the lists that Python gives for that vault.
Every case that the engine leaves to Python names the reason, and each test counts what the engine served, so a test
that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import fcntl
import importlib
import json
import os
import random
import resource
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests", REPOSITORY / "benchmarks"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
import test_review_parity as reviews  # noqa: E402
import test_upkeep_parity as upkeeps  # noqa: E402
from read_conformance import drawn_reviews as table  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_search_parity import serving, with_readings  # noqa: E402

from benchmarks.read_conformance import drawn_review_item  # noqa: E402
from evermatter import (  # noqa: E402
    access,
    capabilities,
    commands,
    dreamer,
    dreamer_families,
    dreamer_store,
    due_state,
    due_state_queue,
    init,
    read_door_names,
    read_engine_client,
    read_engine_review_item_state,
    review_state,
    source_corrections,
    upkeep,
    vault,
)
from evermatter.collection_store import connection  # noqa: E402
from evermatter.governance import policy, raw_protection  # noqa: E402
from evermatter.vault_store import derivation  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

SETTINGS = read_engine_review_item_state.DISPOSITIONS
CONTEXT = read_engine_review_item_state.CONTEXT
UTC = dt.UTC


class Side(upkeeps.Side):
    """One vault with its stored due entries, and the two answers to each of the reads."""

    def python(self, args: dict) -> str:
        dreamer_store.clear_reader_memo()
        if args.get("mode") == CONTEXT:
            # This operation has no mode. The frame alone names it by one.
            asked = {key: value for key, value in args.items() if key != "mode"}
            return json.dumps(commands.op_review_item_context(self.root, **asked), ensure_ascii=False)
        return json.dumps(commands.op_review_memory(self.root, **args), ensure_ascii=False)

    def ask(self, args: dict, **frame) -> read_engine_client.EngineReply:
        self.asked = args
        self.answered = super().ask(args, **frame)
        return self.answered

    async def same(self, args: dict, refusals: tuple[str, ...] = (), formed: bool = True) -> dict | None:
        """As for the other reviews. The door knows the context by its command, whose arguments name no mode."""
        whole = await super().same(args, refusals, formed)
        if whole is not None and args.get("mode") == CONTEXT:
            self.passed = read_door_names.unrecorded("review_item_context", args, self.answered.reply, self.answered.records)
            assert not (formed and self.passed), (args, self.recorded, whole)
        return whole

    def framed(self, args: dict) -> dict:
        self.asked = args
        return self.frame()

    def frame(self) -> dict:
        frame = owner_frame(self.root)
        parts, files = read_engine_review_item_state.frame_state(self.root, self.asked["mode"], self.asked.get("ref"))
        frame["state"].update(parts)
        folder = Path(frame["store"]["root"])
        for name in files:
            if (folder / name).exists():
                frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
        return frame

    async def due(self) -> dict:
        """Make the stored due entries of the vault as it stands, and wait for their files."""
        await asyncio.to_thread(due_state.reconcile, self.root)
        for _ in range(200):
            if read_engine_review_item_state._stored(self.root)["written"]:
                break
            await asyncio.sleep(0.1)
        return due_state.load(self.root)

    def entries(self, category: str) -> list[dict]:
        """The stored entries of one category, as Python reads them."""
        held = due_state.load(self.root)["categories"].get(category, {})
        return [entry for bucket in held.values() for entry in due_state._unbucket(bucket)]

    def state(self, change) -> None:
        """Change the file of the owner's decisions by hand, for what no tool writes."""
        path = review_state.state_path(self.root)
        held = json.loads(path.read_text(encoding="utf-8")) if path.exists() else review_state.empty_state()
        path.write_text(json.dumps(change(held) or held), encoding="utf-8")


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


def day(ago: int) -> str:
    return (dt.datetime.now(UTC).date() - dt.timedelta(days=ago)).isoformat()


def claim(title: str, *units: tuple[str, int], links: str = "", **front) -> str:
    """A page with one prediction for each unit: its anchor, and how many days ago its date came."""
    written = "".join(f"## Prediction\n\n- id: {name}\n- check_by: {day(ago)}\n\nThe {title} holds until then.\n\n"
                      for name, ago in units)
    return reviews.page(title, f"# {title}\n\n{written}{links}", **{"status": "active", "created": "2026-01-01", **front})


# --- The settings of the review ---------------------------------------------------------------

def shown(family: str | None, at) -> dict:
    return {"first_surfaced_at": at, **({"family": family} if family is not None else {})}


async def told(side: Side) -> dict[str, list[str]]:
    """A vault whose worker proposed something, with some dated claims. Gives the ids of the items by their family."""
    await upkeeps.filled(side)
    await side.write({"Notes/Insights/Willow basket.md": claim("Willow basket", ("rim", 3), ("base", 9)),
                      "Notes/Insights/Ash handle.md": claim("Ash handle", ("grip", 2))})
    held = await side.due()
    ids = {family: sorted(due_state.standing_ids(side.root, held, family)) for family in held["categories"]}
    for cid, family in side.sql("SELECT id, family FROM candidates WHERE state = 'open' ORDER BY id"):
        ids.setdefault(family, []).append(cid)
    assert len(ids["prediction_window"]) == 3
    return ids


def test_the_settings_say_what_each_family_showed_and_what_became_of_it(side):
    async def scenario():
        async with serving():
            ids = await told(side)
            bare = await side.same({"mode": SETTINGS})
            assert bare["dispositions"], "a family that ships with a disposition is listed"
            assert bare["effect"]["families"] == {} and bare["effect"]["dreamer_sidecar"] == "readable"
            claims, links = ids["prediction_window"], ids["upkeep_link"]
            now = dt.datetime.now(UTC)
            first = dt.datetime.combine(now.date() - dt.timedelta(days=6), dt.time(), UTC)
            instant = dt.timedelta(microseconds=1)
            stamp = now.isoformat()

            def fill(held: dict) -> None:
                held["surfaced"] = {
                    # Still there, decided, and gone.
                    f"{claims[0]}:aa": shown("prediction_window", stamp), f"{claims[1]}:aa": shown("prediction_window", stamp),
                    f"{'9' * 24}:aa": shown("prediction_window", stamp),
                    # One item in two versions counts once, from the first time.
                    f"{claims[2]}:aa": shown("prediction_window", stamp),
                    f"{claims[2]}:bb": shown("prediction_window", (first - instant).isoformat()),
                    # On the edge of the week, just before it, and after the time of the read.
                    f"{'1' * 24}:aa": shown("relation_debt", first.isoformat()),
                    f"{'2' * 24}:aa": shown("relation_debt", (first - instant).isoformat()),
                    f"{'3' * 24}:aa": shown("relation_debt", (now + dt.timedelta(hours=1)).isoformat()),
                    f"{'4' * 24}:aa": shown("relation_debt", first.strftime("%Y-%m-%d")),
                    # Times that say nothing, and one that needs its zone.
                    f"{'5' * 24}:aa": shown("relation_debt", "soon"), f"{'6' * 24}:aa": shown("relation_debt", None),
                    f"{'7' * 24}:aa": shown("relation_debt", first.strftime("%Y-%m-%dT%H:%M:%S") + "+01:00"),
                    # Without a family, with and without another row that names one.
                    f"{claims[0]}:cc": shown(None, stamp), f"{'8' * 24}:cc": shown(None, stamp), "no-colon": shown("", stamp),
                    # A family of the worker, one whose stored set is empty, and one that no code knows.
                    f"{links[0]}:aa": shown("upkeep_link", stamp), f"{'a' * 24}:aa": shown(due_state.EPISODE_BACKLOG, stamp),
                    f"{'b' * 24}:aa": shown("wicker_backlog", stamp), "odd": "text",
                }

                def record(item: str, action: str, **more) -> dict:
                    return {"item_id": item, "fingerprint": "aa", "action": action, "updated_at": stamp, "origin": "manual", **more}

                held["records"] = {
                    f"{claims[1]}:aa": record(claims[1], "dismiss", family="prediction_window"),
                    f"{claims[1]}:bb": record(claims[1], "dismiss", family="prediction_window"),
                    "c:1": record("c", "snooze", family="stale_review", until=day(-3)),
                    "d:1": record("d", "dismiss", family="stale_review", updated_at=first.isoformat()),
                    "e:1": record("e", "dismiss", family="stale_review", updated_at=(first - instant).isoformat()),
                    "f:1": record("f", "dismiss", family="stale_review", updated_at="soon"),
                    "g:1": record("g", "dismiss", family="stale_review", origin="automatic"),
                    "h:1": {key: value for key, value in record("h", "dismiss", family="stale_review").items() if key != "origin"},
                    # A record that two families share has none, and one without an item.
                    "i:1": record("i", "dismiss"), "i:2": record("i", "dismiss", family="relation_debt"),
                    "j:1": record("j", "dismiss"), "k:1": record("k", "snooze"), "l:1": record("", "dismiss", family="ash_backlog"),
                    "m:1": record("m", "competing", family="stale_review"), "odd": "text",
                }

            side.state(fill)
            whole = await side.same({"mode": SETTINGS})
            families, loose = whole["effect"]["families"], whole["effect"]["unattributed"]
            assert list(families) == sorted(families) and "wicker_backlog" in families
            assert families["prediction_window"] == {
                "surfaced": 3, "dismissed": 1, "snoozed": 0, "cleared": 1, "acted": "unknown", "open": 1}
            assert families["relation_debt"]["surfaced"] == 2 and families["relation_debt"]["open"] == "unknown"
            assert families[due_state.EPISODE_BACKLOG]["cleared"] == 1, "its empty set is known"
            assert (families["upkeep_link"]["surfaced"], families["upkeep_link"]["open"]) == (1, 1)
            assert (families["stale_review"]["dismissed"], families["stale_review"]["snoozed"]) == (2, 1)
            assert loose == {"surfaced": 2, "dismissed": 1, "snoozed": 1}
            for days in (1, 2, 6, 7, 8, 30, 89, 90, None):
                reply = await side.same({"mode": SETTINGS, "window_days": days})
                assert reply["effect"]["window"]["days"] == (days or review_state.EFFECT_WINDOW_DAYS)
            for days in (0, 91, -1, True, "7", 1.5):
                await side.refused({"mode": SETTINGS, "window_days": days}, "args_unported")

            # What the worker delivered, by its first time. A proposal that is settled still tells its family.
            for at, (family, ago) in enumerate((("upkeep_fold", 0), ("upkeep_fold", 40), ("upkeep_hydration", 0.5), ("upkeep_alias", 3))):
                side.sql("INSERT INTO deliveries VALUES (?, ?, ?, ?)", ids[family][0], f"{at:024d}", f"caller-{at}",
                         now.timestamp() - ago * 86400)
            side.sql("UPDATE candidates SET state = 'resolved' WHERE family = 'upkeep_alias'")
            side.sql("INSERT INTO deliveries VALUES (?, ?, ?, ?)", "0" * 24, "f" * 24, "caller", now.timestamp())
            for days in (1, 7, 60):
                reply = await side.same({"mode": SETTINGS, "window_days": days})
                assert "upkeep_fold" not in reply["effect"]["families"] or days == 60
                assert reply["effect"]["families"]["upkeep_hydration"]["open"] == 1 or days == 1
            assert reply["effect"]["families"]["upkeep_alias"]["cleared"] == 1

    asyncio.run(scenario())
    assert side.told["served"] == 2 + 9 + 3, side.told


def test_the_settings_list_the_families_in_the_order_of_their_names(side):
    async def scenario():
        async with serving():
            await told(side)
            for family, action in (("upkeep_link", "off"), ("prediction_window", "quiet"), ("near-duplicate", "quiet"), ("stale_review", "off")):
                await upkeeps.decided(side, ref=review_state.family_ref(family), action=action, why=f"too_frequent: {family} \u00e9")
            await upkeeps.decided(side, ref=review_state.family_ref("stale_review"), action="normal")
            listed = await side.same({"mode": SETTINGS})
            names = [row["family"] for row in listed["dispositions"]]
            assert names == sorted(names) and {"upkeep_link", "prediction_window", "near-duplicate"} <= set(names)
            shipped = next(iter(review_state.DEFAULT_DISPOSITIONS))
            assert shipped in names and "stale_review" not in names
            # What no tool writes: a family that no code knows, other values, and a row of another form.
            for said in ({"disposition": " quiet"}, {"disposition": "Off"}, {"disposition": "normal", "quiet_offered_at": "x"}, {},
                         {"disposition": "off", "why": 7, "reason": None, "origin": True}, "off", None):
                side.state(lambda held, said=said: held["dispositions"].update(
                    {"wicker_backlog": {"disposition": "off"}, "stale_review": said, shipped: said}))
                await side.same({"mode": SETTINGS})
            # Dismissals before a family was reset, after it, at that moment, and at no moment.
            records = {f"{at}:1": {"item_id": item, "action": "dismiss", "family": "prediction_window", "updated_at": f"2026-03-0{at}T00:00:00Z"}
                       for at, item in ((1, "a"), (2, "b"), (3, "c"), (4, "c"), (5, ""))}
            for reset in (None, "2026-03-02T00:00:00Z", "2026-03-09T00:00:00Z"):
                side.state(lambda held, reset=reset: held.update(records=records, adaptation_resets={"prediction_window": reset}))
                rows = {row["family"]: row for row in (await side.same({"mode": SETTINGS}))["dispositions"]}
                assert rows["prediction_window"]["manual_dismissals"] == {None: 3, "2026-03-02T00:00:00Z": 1}.get(reset, 0)
            side.state(lambda held: held["dispositions"].update(stale_review={"disposition": "off", "why": ["wood", "tin"]}))
            await side.refused({"mode": SETTINGS}, "page_unported")
            path = review_state.state_path(side.root)
            path.write_text("{", encoding="utf-8")
            await side.refused({"mode": SETTINGS}, "page_unported")
            path.unlink()
            assert (await side.same({"mode": SETTINGS}))["effect"]["unattributed"]["surfaced"] == 0

    asyncio.run(scenario())
    assert side.told["served"] == 1 + 7 + 3 + 1, side.told


def test_settings_that_rest_on_a_file_that_is_not_whole_stay_with_python(side):
    async def scenario():
        async with serving():
            await told(side)
            asked = {"mode": SETTINGS}
            await side.same(asked)
            held = (await asyncio.to_thread(side.ask, asked)).records
            assert held == [], "a reply that counts no open item names no page"

            main, second, covered = (Path(read_engine_review_item_state._stored(side.root)[name]) for name in ("main", "side", "covered"))
            assert main.exists() and covered.exists()
            for path, broken in ((main, "{"), (main, '{"version": 1, "categories": {}}'), (main, None), (second, '{"version": 9}'), (covered, "{}"), (covered, None),
                                 (covered, json.dumps({**json.loads(covered.read_text()), "lost": True})),
                                 (covered, json.dumps({**json.loads(covered.read_text()), "txn": 0, "audit": 0}))):
                whole = path.read_bytes() if path.exists() else None
                if whole is None or (path == second and b"side_files" not in main.read_bytes()):
                    continue
                path.unlink() if broken is None else path.write_text(broken)
                await side.refused(asked, "due_state_behind")
                path.write_bytes(whole)
                await side.same(asked)

            # A write that the entries do not cover yet.
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(due_state_queue, "SAVE_INTERVAL_SECONDS", 3600)
                stamp = covered.read_bytes()
                await side.write({"Notes/Insights/Elm bowl.md": claim("Elm bowl", ("rim", 1))})
                await side.due()
                covered.write_bytes(stamp)
                await side.refused(asked, "due_state_behind")

            sidecar = side.sidecar
            kept = sidecar.with_name("kept.sqlite")
            sidecar.rename(kept)
            assert json.loads(await asyncio.to_thread(side.python, asked))["effect"]["dreamer_sidecar"] == "missing"
            await side.refused(asked, "index_missing")
            sidecar.write_bytes(b"no database at all")
            assert json.loads(await asyncio.to_thread(side.python, asked))["effect"]["dreamer_sidecar"] == "unreadable"
            assert (await asyncio.to_thread(side.ask, asked)).status != "served"
            for extra in ("-wal", "-shm"):
                sidecar.with_name(sidecar.name + extra).unlink(missing_ok=True)
            sidecar.write_bytes(kept.read_bytes())

    asyncio.run(scenario())
    assert side.told["served"] >= 6, side.told
    assert side.told["due_state_behind"] >= 7, side.told


async def overruled(side: Side, engine, asked: dict, held: Path, rule: str, stir=lambda: None):  # noqa: F811
    """The reply to a request during which a rule of this kind came: the engine stood still while it had `held` open."""
    rules = access.access_config_path(side.root) if rule == "access" else (
        policy.governance_root(side.root) / "rules" / "shelf.yaml")
    for _ in range(30):
        stir()
        frame = await asyncio.to_thread(side.framed, asked)
        with reviews.held_at(held, engine[0]) as reached:
            asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "review", asked, **frame))
            during = await asyncio.to_thread(reached)
            if during:
                made = [folder for folder in rules.parents if not folder.exists()]
                rules.parent.mkdir(parents=True, exist_ok=True)
                rules.write_text("excluded:\n  - Notes/\n")
        served = await asking
        if during:
            rules.unlink()
            for folder in made:
                shutil.rmtree(folder)
            return served
    raise AssertionError("the engine never stood still in time")


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_call_leaves_the_settings_to_python(side, engine, rule, monkeypatch):  # noqa: F811
    libc = reviews.ctypes.CDLL(None, use_errno=True)
    init_watch = libc.inotify_init1

    def high_watch(flags):
        watch = init_watch(flags)
        assert watch >= 0, os.strerror(reviews.ctypes.get_errno())
        soft_limit, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft_limit != resource.RLIM_INFINITY and soft_limit <= 1024:
            return watch
        try:
            return fcntl.fcntl(watch, fcntl.F_DUPFD_CLOEXEC, 1024)
        finally:
            os.close(watch)

    async def scenario():
        async with serving():
            await told(side)
            # A long file leaves the time to stop the engine in it.
            side.state(lambda held: held["records"].update({f"{at:024d}:a": {"item_id": f"{at:024d}", "action": "later", "why": "x" * 200}
                                                            for at in range(60_000)}))
            await side.same({"mode": SETTINGS})
            # The watch can sit beyond select()'s range even when few files are open.
            with monkeypatch.context() as held:
                held.setattr(libc, "inotify_init1", high_watch)
                held.setattr(reviews, "ctypes", SimpleNamespace(
                    CDLL=lambda *_args, **_kwargs: libc, get_errno=reviews.ctypes.get_errno,
                ))
                served = await overruled(side, engine, {"mode": SETTINGS}, review_state.state_path(side.root), rule)
            assert (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_the_settings_that_the_engine_leaves_to_python(side):
    async def scenario():
        async with serving():
            await told(side)
            asked = {"mode": SETTINGS}
            await side.same({**asked, "path": None, "ref": None})
            for more in ({"ref": "x"}, {"limit": 3}, {"path": "x"}, {"state": "all"}, {"unknown": 1}):
                await side.refused({**asked, **more}, "args_unported")
            who = lambda **change: lambda principal: {**principal, **change}  # noqa: E731
            await side.refused(asked, "not_owner", principal=who(is_owner=False))
            await side.refused(asked, "connector_boundary", principal=who(unrestricted=False))
            await side.refused(asked, "bad_frame", state=lambda state: {"read": state["read"]})
            vault = lambda **change: lambda state: {  # noqa: E731
                **state, "read": {**state["read"], "vault": {**state["read"]["vault"], **change}}}
            await side.refused(asked, "governance", state=vault(policy_empty=False))
            await side.refused(asked, "deadline", budget_ms=lambda _budget: 1)
            # Entries of observations rest on records that Python looks at again.
            stored = Path(read_engine_review_item_state._stored(side.root)["main"])
            held = json.loads(stored.read_text(encoding="utf-8"))
            component = {"collection": "Shelf", "kind": "x"}
            held["categories"]["unreflected_observations"] = {"Notes/Elm.md": {"open": [
                {"ref": f"exomem://review/{'e' * 24}", "fingerprint": "f", "component": component}], "pending": []}}
            stored.write_text(json.dumps(held), encoding="utf-8")
            at = dt.datetime.now(UTC).isoformat()
            side.state(lambda held: held.update(surfaced={f"{'e' * 24}:a": shown("unreflected_observations", at)}))
            await side.refused(asked, "not_ported")

    asyncio.run(scenario())
    assert side.told["served"] == 1 and side.told["args_unported"] == 5


# --- One proposal of the worker ----------------------------------------------------------------

ONE = read_engine_review_item_state.ITEM


def reference(row: dict) -> str:
    return upkeep.upkeep_ref(row["id"])


def test_a_proposal_that_its_release_settles_is_the_one_that_python_gives(side, monkeypatch):
    async def scenario():
        async with serving():
            await upkeeps.filled(side)
            rows = upkeeps.rows_of(side)
            settled = {family: rows[family] for family in ("upkeep_alias", "upkeep_convention")}
            assert settled["upkeep_convention"]["kind"] == dreamer_families.TAG_KIND
            for family, row in settled.items():
                asked = {"mode": ONE, "ref": reference(row)}
                item = (await side.same(asked))["item"]
                assert (item["family"], item["disposition"]) == (family, {"state": "open", "delivered_before": 0})
                # The list counts the deliveries, and one item does not.
                side.sql("INSERT INTO deliveries VALUES (?, ?, 'caller', 5.5)", row["id"], item["fingerprint"])
                await side.same(asked)
                await upkeeps.decided(side, ref=asked["ref"], action="dismiss", why="not_useful: fine")
                assert (await side.same(asked))["item"]["disposition"]["state"] == "dismissed"
                await upkeeps.decided(side, ref=asked["ref"], action="snooze", until="2999-01-01")
                assert (await side.same(asked))["item"]["disposition"]["state"] == "snoozed"
                # The decision was for another version of the item.
                side.state(lambda held, cid=row["id"]: held.update(
                    records={f"{cid}:{'0' * 24}": {"item_id": cid, "action": "dismiss"}}))
                assert (await side.same(asked))["item"]["disposition"]["state"] == "open"
                for action in ("quiet", "off", "normal"):
                    await upkeeps.decided(side, ref=review_state.family_ref(family), action=action, why="too_frequent: noisy")
                    told = (await side.same(asked))["item"]["disposition"]
                    assert told.get("family") == (None if action == "normal" else action), "an item that is named is still shown"
                with monkeypatch.context() as patch:
                    patch.setattr(capabilities, "current_tool_shape", lambda: "public")
                    await side.same(asked)
            cid = settled["upkeep_alias"]["id"]
            for spelled in (f"exomem://review/upkeep/{cid}", f" EVERMATTER://Review/UPKEEP/{cid.upper()}\n"):
                assert (await side.same({"mode": ONE, "ref": spelled}))["upkeep_ref"] == spelled
            records = (await asyncio.to_thread(side.ask, {"mode": ONE, "ref": reference(settled["upkeep_alias"])})).records
            assert {upkeeps.fx.REFERRER_ONE, upkeeps.fx.REFERRER_TWO} <= {f"{upkeeps.fx.KB}/{upkeeps.below(row['path']).removeprefix(side.managed)}" for row in records}

            for family, row in rows.items():
                if family not in settled:
                    await side.refused({"mode": ONE, "ref": reference(row)}, "not_ported")

    asyncio.run(scenario())
    assert side.told["served"] == 2 * 9 + 2, side.told
    assert side.told["not_ported"] >= 4, side.told


def test_a_proposal_that_no_longer_stands_goes_to_python(side):
    async def scenario():
        async with serving():
            await upkeeps.filled(side)
            rows = upkeeps.rows_of(side)
            alias, tag = rows["upkeep_alias"], rows["upkeep_convention"]
            gone = {"mode": ONE, "ref": upkeep.upkeep_ref("0" * 24)}
            for ref in (gone["ref"], reference(alias)):
                if ref != gone["ref"]:
                    side.sql("UPDATE candidates SET state = 'resolved' WHERE id = ?", alias["id"])
                with pytest.raises(ValueError, match="REVIEW_ITEM_NOT_FOUND"):
                    await asyncio.to_thread(side.python, {"mode": ONE, "ref": ref})
                await side.refused({"mode": ONE, "ref": ref}, "name_unresolved")
            # The other spelling left the vault: the row still stands, and what it says no longer holds.
            await side.write({upkeeps.below(upkeeps.fx.TAG_MINOR): upkeeps.fx.note("Pump care checklist", tags=(upkeeps.fx.TAG_MAJORITY,))})
            side.sql("DELETE FROM term_uses WHERE raw = ?", upkeeps.fx.TAG_MINORITY)
            with pytest.raises(ValueError, match="REVIEW_ITEM_NOT_FOUND"):
                await asyncio.to_thread(side.python, {"mode": ONE, "ref": reference(tag)})
            await side.refused({"mode": ONE, "ref": reference(tag)}, "name_unresolved")
            for odd in ("upkeep/x", "upkeep/", f"upkeep/{'g' * 24}"):
                await side.refused({"mode": ONE, "ref": f"evermatter://review/{odd}"}, "not_ported")

    asyncio.run(scenario())


# --- One finding on a page ----------------------------------------------------------------------

DUE = ("prediction_window", "question_aging", "supersession_integrity")


def question(title: str, ago: int = 90, end: str = "\n", **front) -> str:
    return reviews.page(title, f"# {title}\n\n## Open question\n\nDoes the {title} hold?{end}",
                        **{"status": "active", "created": day(ago), **front})


def aged() -> dict[str, str]:
    """Pages on which each of the three checks finds something, some of an odd form."""
    pointed = {"status": "superseded", "superseded_by": '"[[Notes/Insights/No such page]]"', "updated": "2026-02-01"}
    return {
        "Notes/Insights/Willow basket.md": claim("Willow basket", ("rim", 3), ("base", 9)),
        "Notes/Insights/Ash handle.md": claim("Ash handle", ("grip", 2)),
        "Notes/Insights/Caf\u00e9 chair.md": claim("Caf\u00e9 chair", ("seat", 5)),
        "Notes/Insights/Cafe\u0301 stool.md": claim("Caf\u00e9 stool", ("leg", 4)),
        "Notes/Insights/Elm bowl.md": question("Elm bowl"),
        "Notes/Insights/Oak tray.md": question("Oak tray", 200, end=""),
        "Notes/Insights/Pine box.md": reviews.page("Pine box", "# Pine box\n\nIt has a lid.\n", **pointed),
        "Notes/Insights/Fir rack.md": reviews.page("Fir rack", "", **{
            **pointed, "supersedes": '\n  - "[[Willow basket]]"\n  - "[[Lost rack|the old one]]"'}),
        "Notes/Insights/Bare.md": "", "Notes/Insights/Header.md": "---\ntitle: Header\ntype: insight\n---\n",
    }


async def found(side: Side) -> dict[str, list[dict]]:
    await side.write(aged())
    await side.due()
    entries = {category: side.entries(category) for category in DUE}
    assert [len(entries[category]) for category in DUE] == [5, 2, 3], entries
    return entries


def test_a_finding_is_the_one_that_python_finds_on_its_page(side):
    async def scenario():
        async with serving():
            entries = await found(side)
            for category, rows in entries.items():
                for row in rows:
                    if "\u0301" in row["path"]:
                        # A name that is not in its composed form is one that no read of the engine takes.
                        await side.refused({"mode": ONE, "ref": row["ref"]}, "name_unresolved")
                        continue
                    item = await side.same({"mode": ONE, "ref": row["ref"]})
                    assert (item["categories"], item["fingerprint"], item["state"]) == ([category], row["fingerprint"], "open")
                    assert "first_surfaced_at" not in item
                records = (await asyncio.to_thread(side.ask, {"mode": ONE, "ref": rows[0]["ref"]})).records
                assert [record["path"] for record in records] == [rows[0]["path"]]
                asked = {"mode": ONE, "ref": rows[0]["ref"]}
                await upkeeps.decided(side, ref=rows[0]["ref"], action="dismiss", why="not_useful: fine")
                item = await side.same(asked)
                assert (item["state"], item["reasons"][0]["decision"]) == ("dismissed", "dismiss")
                await upkeeps.decided(side, ref=rows[0]["ref"], action="snooze", until="2999-01-01")
                assert (await side.same(asked))["state"] == "snoozed"
                side.state(lambda held, item=item: held.update(records={
                    f"{item['item_id']}:{'0' * 24}": {"item_id": item["item_id"], "action": "dismiss"}}))
                assert (await side.same(asked))["state"] == "open", "the decision was for another version"
                side.state(lambda held, item=item: held.update(records={f"{item['item_id']}:{item['fingerprint']}": {
                    "item_id": item["item_id"], "action": "snooze", "until": "2001-01-01", "why": "caf\u00e9"}}))
                assert (await side.same(asked))["state_detail"]["action"] == "snooze"
                for action in ("quiet", "off", "normal"):
                    await upkeeps.decided(side, ref=review_state.family_ref(category), action=action, why="too_frequent: noisy")
                    assert (await side.same(asked)).get("disposition") == (None if action == "normal" else action)
            plain = entries[DUE[0]][0]["ref"].rsplit("/", 1)[-1]
            for spelled in (f"evermatter://review/{plain}", f"\tExomem://REVIEW/{plain.upper()} "):
                await side.same({"mode": ONE, "ref": spelled})

    asyncio.run(scenario())
    assert side.told["served"] == 9 + 3 * 7 + 2, side.told


def test_a_page_that_changed_is_checked_again(side):
    monkeypatch = pytest.MonkeyPatch()

    async def scenario():
        async with serving():
            entries = await found(side)
            ref = {row["path"].removeprefix(side.managed): row["ref"] for rows in entries.values() for row in rows}
            stale = {name: path.read_bytes() for name in ("main", "side") if (path := Path(
                read_engine_review_item_state._stored(side.root)[name])).exists()}

            async def changed(name: str, text: str) -> str:
                """Save the page, and put the entries back that stood before it. Another process then reads the files, for
                the service still holds the entries that it made."""
                monkeypatch.undo()
                await side.write({name: text})
                await side.due()
                for part, held in stale.items():
                    Path(read_engine_review_item_state._stored(side.root)[part]).write_bytes(held)
                monkeypatch.setattr(due_state_queue, "_held", lambda _root: None)
                monkeypatch.setattr(due_state_queue, "payload", lambda _root: due_state_queue.NOT_HELD)
                return ref[name]

            pine = "Notes/Insights/Pine box.md"
            before = (await side.same({"mode": ONE, "ref": ref[pine]}))["fingerprint"]
            same = await changed(pine, aged()[pine] + "It has a hinge too.\n")
            assert (await side.same({"mode": ONE, "ref": same}))["fingerprint"] != before, "the item as its page stands now"
            ash = "Notes/Insights/Ash handle.md"
            for text in (claim("Ash handle", ("grip", 2)).replace("- check_by", "- verdict: held\n- check_by"),
                         claim("Ash handle", ("grip", 2)).replace("holds until", "breaks before"), "# Ash handle\n"):
                asked = {"mode": ONE, "ref": await changed(ash, text)}
                with pytest.raises(ValueError, match="REVIEW_ITEM_NOT_FOUND"):
                    await asyncio.to_thread(side.python, asked)
                await side.refused(asked, "due_state_behind")

    try:
        asyncio.run(scenario())
    finally:
        monkeypatch.undo()
    assert side.told["served"] == 2


def test_a_finding_that_the_engine_does_not_check_goes_to_python(side):
    async def scenario():
        async with serving():
            entries = await found(side)
            row = entries[DUE[0]][0]
            asked = {"mode": ONE, "ref": row["ref"]}
            await side.same({**asked, "path": None})
            await side.refused({"mode": ONE}, "args_unported")
            await side.refused({"mode": ONE, "ref": ""}, "args_unported")
            for more in ({"family": "x"}, {"window_days": 7}, {"continuation": "x"}, {"path": "x"}, {"limit": 1}):
                await side.refused({**asked, **more}, "args_unported")
            for other in (f"review/vocabulary/{'a' * 24}", "review/recent_promotions/x", f"vault/{side.managed}Elm.md", "review/x"):
                await side.refused({"mode": ONE, "ref": f"evermatter://{other}"}, "not_ported")
            await side.refused({"mode": ONE, "ref": f"evermatter://review/{'0' * 24}"}, "due_state_behind")
            await side.refused({"mode": ONE, "ref": f"evermatter://rev\u0131ew/{'0' * 24}"}, "name_unresolved")

            # Entries that name another page, or a category that this engine does not check.
            main = Path(read_engine_review_item_state._stored(side.root)["main"])
            held = json.loads(main.read_text(encoding="utf-8"))
            beside = side.root / side.path("Notes/Insights/Beside.txt")
            beside.write_text("no page", encoding="utf-8")
            for category, path, reason in ((DUE[0], "Notes/Insights/No page.md", "name_unresolved"), (DUE[0], "../beside.md", "name_unresolved"),
                                           (DUE[0], "Notes/Insights/Beside.txt", "name_unresolved"),
                                           ("note_cohesion", None, "not_ported"), ("unfinished_experiments", None, "not_ported")):
                path = row["path"] if path is None else side.path(path)
                entry = {**row, "path": path}
                main.write_text(json.dumps({**held, "categories": {category: {path: {"open": [entry], "pending": []}}}}), encoding="utf-8")
                await side.refused(asked, reason)

    asyncio.run(scenario())
    assert side.told["served"] == 1


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_call_leaves_an_item_to_python(side, engine, rule):  # noqa: F811
    async def scenario():
        async with serving():
            entries = await found(side)
            await upkeeps.filled(side)
            await side.due()
            side.state(lambda held: held["records"].update({f"{at:024d}:a": {"item_id": f"{at:024d}", "action": "later", "why": "x" * 200}
                                                            for at in range(60_000)}))
            for ref in (entries[DUE[0]][0]["ref"], reference(upkeeps.rows_of(side)["upkeep_alias"])):
                await side.same({"mode": ONE, "ref": ref})
                served = await overruled(side, engine, {"mode": ONE, "ref": ref}, review_state.state_path(side.root), rule)
                assert (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told["served"] == 2


# --- What an item rests on ----------------------------------------------------------------------

TRAY = "Notes/Insights/Oak tray.md"
LIMITS = {"max_body_chars": 12_000, "max_related_pages": 50, "max_graph_nodes": 200, "max_graph_edges": 400,
          "max_history": 100, "max_evolution_versions": 100}
OLD_ID = reviews.OLD_ID


def scene() -> dict[str, str]:
    """A page with an open question, and every kind of page that its context names."""
    near = {f"Shelf/Near {at}.md": reviews.page(f"Near {at}", f"# Near {at}\n\nThe {'grain ' * (at * 20)}ends.\n\nSee [[Notes/Insights/Oak tray]].\n",
                                                status="active") for at in range(1, 5)}
    links = "\n".join(f"- {relation} [[{target}]]" for relation, target in (
        ("supports", "Shelf/Near 1"), ("contradicts", "Shelf/Near 2"), ("depends_on", "Shelf/Near 3#Near 3"),
        ("supports", "Shelf/Not written-yet"), ("is_stained_with", "Shelf/Near 4"), ("relates_to", "Shelf/Near 4#No such part")))
    body = (f"# Oak tray\n\n## Open question\n\nDoes the oak tray hold?\n\n## Finding\n\n- id: warp\n\nIt warps by [[Shelf/Near 1]].\n\n"
            f"## Observations\n\n- [finding] The rim is e\u0301bony #rim\n\n## Relations\n\n{links}\n\nSee [[Shelf/Near 2|the second]].\n")
    front = {"status": "active", "created": day(200), "sources": ["[[Sources/Notes/Lathe manual]]", "https://example.org/oak", "[[Lost leaf]]"],
             "evidence": "[[Shelf/Near 3|third]]", "evidence_file": ["Evidence/Shelf/tray.png", "Sources/Notes/tray scan.pdf"],
             "tags": ["wood", "tray"], "zeal": "not shown", "supersedes": ["[[Shelf/Oak tray 1]]"]}
    first = reviews.page("Oak tray 1", "# Oak tray 1\n\n- It is one hand wide\n", status="superseded",
                         superseded_by=["[[Notes/Insights/Oak tray]]"], updated="2026-01-04")
    log = "# Log\n\n" + "".join(f"## [2026-05-0{at}] edit | {name}\n\nentry {at}\n\n" for at, name in enumerate(
        ("Notes/Insights/Oak tray", "Shelf/Near 1", "Notes/Insights/Oak tray", "Notes/Insights/Oak tray"), 1))
    return {**near, TRAY: reviews.page("Oak tray", body, **front), "Shelf/Oak tray 1.md": first, "log.md": log,
            "Sources/Notes/Lathe manual.md": reviews.page("Lathe manual", "# Lathe manual\n\nTurn it.\n", type="source")}


async def item_on(side: Side, below: str = TRAY, category: str = "question_aging") -> str:
    """The reference of the stored item on a page."""
    await side.due()
    ref, = (row["ref"] for row in side.entries(category) if row["path"] == side.path(below))
    return ref


async def set_up(side: Side, pages: dict[str, str]) -> dict:
    await side.write(pages)
    return {"mode": CONTEXT, "ref": await item_on(side)}


def test_the_context_of_a_finding_is_the_one_that_python_gives(side):
    async def scenario():
        async with serving():
            asked = await set_up(side, scene())
            whole = await side.same(asked)
            assert "id" not in whole["item"] and whole["target"]["body_chars"] > 100 and "zeal" not in whole["target"]["frontmatter"]
            assert whole["availability"] == dict.fromkeys(whole["availability"], True)
            assert {"supports", "contradicts", "depends_on"} <= {edge["relation_type"] for edge in whole["graph"]["edges"]}
            assert {"file", "unresolved"} <= {node["kind"] for node in whole["graph"]["nodes"]}
            assert whole["related"]["total"] >= 4 and whole["history"]["total"] == 3
            assert [row["exists"] for row in whole["provenance"]["sources"]] == [True, False, False, False]
            assert len(whole["evolution"]["timelines"][0]["versions"]) == 2 and whole["truncation"] == []
            served = await asyncio.to_thread(side.ask, asked)
            recorded = {row["path"] for row in served.records}
            assert {side.path(name) for name in scene()} <= recorded, "each page that the reply shows or counts has a record"

    asyncio.run(scenario())
    assert side.told["served"] == 1


@pytest.mark.parametrize("name", LIMITS)
def test_each_limit_of_a_context_cuts_where_python_cuts(side, name):
    async def scenario():
        async with serving():
            asked = await set_up(side, scene())
            cut = 0
            for limit in (0, 1, 2, 3, 5, 12, 13, 40, LIMITS[name] - 1, LIMITS[name], LIMITS[name] + 1, 10**9):
                cut += bool((await side.same({**asked, name: limit}))["truncation"])
            assert cut >= (0 if name == "max_graph_nodes" else 1), "one of the limits cuts"
            for odd, reason in ((-1, "args_unported"), (None, "args_unported"), ("3", "args_unported"), (2.5, "args_unported"), (True, "args_unported")):
                await side.refused({**asked, name: odd}, reason)

    asyncio.run(scenario())
    assert side.told["served"] == 12


def silence(side: Side, page_id: str) -> None:
    """Record that another page replaced this Source. The name of the receipt alone decides that."""
    receipts = source_corrections.receipt_root(side.root)
    receipts.mkdir(parents=True, exist_ok=True)
    (receipts / f"{page_id}.json").write_text("{}")


def tray(front: str = "", body: str = "", heading: str = "# Oak tray") -> str:
    """The page with the open question, with these lines in its header and this text below the question."""
    return (f"---\ntitle: Oak tray\ntype: insight\nstatus: active\ncreated: {day(200)}\n{front}---\n\n{heading}\n\n## Open question\n\n"
            f"Does the oak tray hold?\n{body}")


#: Headers whose values the reply shows, or reads the provenance from, and what the engine says of each: None where it
#: gives Python's reply.
HEADERS = {
    "dates": ("updated: 2026-02-03\ndate: 2026-02-03T04:05:06Z\nas_of: 2026-02-03 04:05:06\n", None),
    "a zone": ("updated: 2026-02-03T04:05:06+01:00\n", None),
    "a fraction": ("updated: 2026-02-03T04:05:06.250Z\n", None),
    "numbers": ("tags: [1, 2.5, true, null, 1e3]\nconfidence: 0.10\n", None),
    "a list below an empty line": ("tags:\n\n  - wood\n\n  - tray\n", None),
    "an anchor": ("tags: &wood [oak, elm]\naliases: *wood\n", "yaml"),
    "nested values": ("sources:\n  - [\"[[Lathe manual]]\", {of: \"[[Near 1]]\"}]\n  - {a: 1, b: [2]}\n", None),
    "scalars": ("sources: 7\nevidence: true\nevidence_file: 2026-02-03\n", "page_unported"),
    "a number and a truth": ("sources: 7\nevidence: [true, false]\n", None),
    "a fraction as a source": ("sources: 7.5\n", "page_unported"),
    "spaces and copies": ("sources: [\" [[Near 1]] \", \"[[Near 1]]\", \"\", \"  \", \"Shelf/Near 1.md\", \"Shelf\\\\Near 1.md\"]\n", None),
    "links": ("sources: [\"[[Near 1#Near 1|first]]\", \"[[Lost leaf|x]]\", \"[[Shelf/]]\", \"[[Near 2.md]]\"]\n", None),
    "a part of the page itself": ("sources: [\"[[#Part]]\"]\n", "page_unported"),
    "a value beyond its link": ("sources: [\"[[Near 1]] and [[Near 2]]\"]\n", "page_unported"),
    "addresses": ("evidence: [\"https://example.org/a b?c=d#e\", \"example.org/oak\", \"/Shelf/Near 1\"]\n", None),
    "a way up": ("evidence: [\"../beside.md\"]\n", "name_unresolved"),
    "other letters": ("sources: [\"[[NEAR 1]]\", \"shelf/near 1.md\", \"[[caf\u00e9 stool]]\"]\n", None),
    "a decomposed name": ("sources: [\"Shelf/Cafe\u0301.md\"]\n", "name_unresolved"),
    "a page beside an original": ("evidence: [\"{managed}Shelf/bolt.png\"]\n", "page_unported"),
    "an original": ("evidence: [\"{managed}Shelf/nut.png\"]\n", None),
    "a mark of raw protection": (f"tags: ['{raw_protection.PREFIX.upper()}oak']\n", "governance"),
}


def test_each_form_of_a_header_reads_as_python_reads_it(side):
    async def scenario():
        async with serving():
            await side.write({**{name: text for name, text in scene().items() if name != TRAY},
                              "Shelf/Caf\u00e9 stool.md": "Leg.\n", "Shelf/bolt.png.md": reviews.page("Bolt", "A bolt.\n")})
            (side.root / side.path("Shelf/nut.png")).write_bytes(b"\x89PNG\r\n")
            for name, (front, reason) in HEADERS.items():
                print(name)  # What a failure shows of it.
                await side.write({TRAY: tray(front.replace("{managed}", side.managed))})
                asked = {"mode": CONTEXT, "ref": await item_on(side)}
                if reason is None:
                    # No form knows a field that a page's author named, so the worker gives such a header.
                    nested = name == "nested values"
                    whole = await side.same(asked, formed=not nested)
                    assert side.passed == nested, name
                    assert whole["target"]["path"] == side.path(TRAY), name
                elif reason == "yaml":
                    # Such a header is one that the engine may leave to Python.
                    await side.same(asked, ("page_unported", "derivation_behind"))
                else:
                    await side.refused(asked, reason)

    asyncio.run(scenario())
    assert side.told["served"] >= sum(reason is None for _front, reason in HEADERS.values())


#: A page beside the item's own, by its text.
BESIDE = {
    "Shelf/Empty.md": "", "Shelf/Header.md": "---\ntitle: Only a header\ntype: insight\n---\n", "Shelf/No end.md": "No line end",
    "Shelf/Long.md": "# Long\n\n" + "A\u00a0wide\u3000e\u0301 grain " * 40, "Shelf/Accents.md": "e\u0301" * 400,
    "Shelf/Odd header.md": "---\ntitle: Odd\n\n  - a\ntype: 3\n---\n\nBody.\n",
    "Shelf/Loose line.md": "---\ntags:\n  - wood\nloose line\n---\n\nBody.\n",
    "Shelf/Typed.md": "---\ntype: ''\nstatus: [active]\n---\nBody.\n",
    "Shelf/Lost close.md": "---\ntitle: Lost\n\nBody.\n",
}


def test_the_pages_beside_an_item_are_shown_as_python_shows_them(side):
    async def scenario():
        async with serving():
            await side.write(BESIDE)
            shown_pages = 0
            for name in BESIDE:
                await side.write({TRAY: tray(body=f"\nSee [[{name.removesuffix('.md')}]].\n")})
                whole = await side.same({"mode": CONTEXT, "ref": await item_on(side)}, ("page_unported", "derivation_behind"))
                shown_pages += whole is not None and [row["path"] for row in whole["related"]["items"]] == [side.path(name)]
            assert shown_pages >= 5
            # Without a neighbour, without a log entry, and without a header field that names a page.
            await side.write({TRAY: tray()})
            whole = await side.same({"mode": CONTEXT, "ref": await item_on(side)})
            assert (whole["related"]["available"], whole["provenance"]["available"], whole["history"]["total"]) == (False, False, 0)
            assert whole["availability"]["related"] is False and len(whole["graph"]["nodes"]) >= 1

    asyncio.run(scenario())
    assert side.told["served"] >= 6


def test_a_replaced_source_leaves_the_context(side):
    async def scenario():
        async with serving():
            pages = scene()
            old = "Sources/Notes/Old lathe.md"
            text = pages[TRAY].replace("- supports [[Shelf/Near 1]]", f"- cites [[{old.removesuffix('.md')}]]\n- supports [[Shelf/Near 1]]")
            asked = await set_up(side, {
                **pages, old: reviews.page("Old lathe", "See [[Notes/Insights/Oak tray]].", type="source", exomem_id=OLD_ID),
                TRAY: text.replace("[[Lost leaf]]", "[[Old lathe]]")})
            before = await side.same(asked)
            silence(side, OLD_ID)
            after = await side.same(asked)
            rows = lambda whole: {row["path"] for row in whole["related"]["items"]}  # noqa: E731
            assert side.path(old) in rows(before) and side.path(old) not in rows(after)
            assert side.path(old) not in {node["path"] for node in after["graph"]["nodes"]}
            for limit in range(4):
                for name in ("max_related_pages", "max_graph_nodes", "max_graph_edges"):
                    await side.same({**asked, name: limit})

    asyncio.run(scenario())
    assert side.told["served"] == 14


def test_a_neighbour_that_the_disk_and_the_store_disagree_on_goes_to_python(side):
    async def scenario():
        async with serving():
            asked = await set_up(side, {**scene()})
            await side.same(asked)
            near = side.root / side.path("Shelf/Near 1.md")
            held = near.read_bytes()
            aside = side.root / side.path("Shelf/aside.txt")
            near.rename(aside)
            await side.refused(asked, "projection_behind")
            near.symlink_to(aside)
            await side.refused(asked, "vault_layout")
            near.unlink()
            near.hardlink_to(aside)
            await side.refused(asked, "vault_layout")
            aside.unlink()
            assert near.read_bytes() == held
            await side.same(asked)

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_page_that_waits_for_its_rows_leaves_the_context_to_python(side, monkeypatch):
    async def scenario():
        async with serving():
            asked = await set_up(side, scene())
            await side.same(asked)
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)

                def commit() -> None:
                    vault.batch_atomic_write([vault.PlannedWrite(path=side.root / side.path("Shelf/Near 1.md"), content="Another text.\n")],
                                             vault_root=side.root)

                await asyncio.to_thread(store_media.on_store_thread, side.root, commit)
                served = await asyncio.to_thread(side.ask, asked)
                assert served.status == "not_served", served
                side.told[served.reason] += 1

    asyncio.run(scenario())
    assert side.told["served"] == 1 and sum(side.told.values()) == 2


LOGS = {
    "no entry of the page": "# Log\n\n## [2026-05-01] edit | Shelf/Near 1\n\nx\n",
    "odd entries": "## [2026-05-01] edit | Notes/Insights/Oak tray\n## [2026-05-02] edit | Notes/Insights/Oak tray\n\nfirst\nsecond\n\nthird\n"
                   "## [2026-05-03] move | Notes/Insights/Oak tray.md\n\nnot by its name\n## [2026-5-4] edit | Notes/Insights/Oak tray\n\nodd\n"
                   "##  [2026-05-05]  edit  |  Notes/Insights/Oak tray  \n\nspaced\n## [2026-05-06] edit | notes/insights/oak tray\n\nother letters\n",
    "a header": "---\ntitle: Log\n---\n\n## [2026-05-01] edit | Notes/Insights/Oak tray\n\nx <!-- tool:saw --> [[Shelf/Near 1]]\n",
    "no line end": "## [2026-05-01] edit | Notes/Insights/Oak tray\n\nlast", "windows ends": "## [2026-05-01] edit | Notes/Insights/Oak tray\r\n\r\nx\r\n",
    "empty": "",
}


def test_the_history_comes_from_the_log_as_python_reads_it(side):
    async def scenario():
        async with serving():
            asked = await set_up(side, {name: text for name, text in scene().items() if name != "log.md"})
            await side.same(asked)
            for text in LOGS.values():
                await side.write({"log.md": text})
                await side.due()
                for limit in (0, 1, 10):
                    await side.same({**asked, "max_history": limit})
            # The bound comes first and the filter of withheld pages after it, so a line with such a page goes to Python
            # only where the bound lets it stand.
            await side.write({"log.md": "".join(f"## [2026-05-0{at}] edit | Notes/Insights/Oak tray\n\n{what}\n\n"
                                                for at, what in enumerate(("plain", f"moved from {raw_protection.PREFIX}oak"), 1))})
            await side.due()
            assert (await side.same({**asked, "max_history": 1}))["history"]["total"] == 2
            await side.refused(asked, "governance")

    asyncio.run(scenario())
    assert side.told["served"] == 2 + 3 * len(LOGS)


def test_a_reading_of_a_picture_and_an_origin_stay_with_their_page(side):
    async def scenario():
        async with serving():
            note = tray(body="\n\n".join(["", "The tray has a rim.", ""]))
            read = with_readings(tray("media_type: image\nmedia_file: tray.png\n", "\nThe tray has a rim.\n"), "Carved words on the rim")
            assert "## Readings" in read
            await side.write({TRAY: read})
            whole = await side.same({"mode": CONTEXT, "ref": await item_on(side)}, ("page_unported",))
            if whole is not None:
                assert "## Readings" not in whole["target"]["body"]
            await side.write({TRAY: note.replace("# Oak tray", "<!-- exomem-origin:v2 kept -->\n# Oak tray")})
            asked = {"mode": CONTEXT, "ref": await item_on(side)}
            assert "kept" not in json.dumps(await asyncio.to_thread(side.python, asked))
            await side.refused(asked, "page_unported")
            await side.write({TRAY: note, "Shelf/Near.md": "<!-- exomem-origin:v2 kept -->\nSee [[Notes/Insights/Oak tray]].\n"})
            await side.refused({"mode": CONTEXT, "ref": await item_on(side)}, "page_unported")

    asyncio.run(scenario())
    assert side.told["page_unported"] >= 2


#: Labels of the shipped vocabulary, of the vault's own, and of none.
LABELS = ("supports", "contradicts", "relates_to", "cites", "core.supports", "Depends on", "vault.moors_at", "moors at", "vault.berths", "berths",
          "vault.lists_to", "vault.points_at", "no_such", "links_to", "derived_from", "supersedes")
RELATIONS = """schema_version: 1
extensions:
  vault.moors_at: {parent: located_at, label: moors at, aliases: [moors at], description: A boat at a quay.}
  vault.berths: {parent: contains, label: berths, status: deprecated, replaced_by: vault.moors_at, description: The older word.}
"""


def drawn(chance: random.Random, at: int) -> dict[str, str]:
    """A tray with drawn relations to drawn pages, some of which point back."""
    names = [f"Leaf {number}" for number in range(6)]
    fragments = ("", "", "", "#Grain", "#grain", "#warp", "#Open question", "#No such", "#Grain#Deeper")

    def end() -> str:
        name = chance.choice([*names, "Lost leaf", "Oak tray"])
        return f"[[{name}{chance.choice(fragments)}{chance.choice(('', '|named'))}]]"

    def lines(count: int) -> str:
        shapes = ("- {label} {end}", "- {label} {end}", "- {label}: {end}", "See {end}.", "* {label} {end} and more", "- [finding] It {end} #rim")
        return "\n".join(chance.choice(shapes).format(label=chance.choice(LABELS), end=end()) for _ in range(count))

    def body(count: int) -> str:
        return (f"\n## Relations\n\n{lines(count)}\n\n## Grain\n\n- id: warp\n\n{lines(2)}\n\n## Finding\n\n- id: warp\n\nIt warps.\n\n"
                f"### Deeper\n\n{lines(1)}\n\n## Observations\n\n{lines(3)}\n")

    pages = {f"Shelf/{name}.md": reviews.page(name, f"# {name}\n{body(chance.randrange(5))}", sources=[end()], type=chance.choice(["insight", "source"]))
             for name in names if chance.random() < 0.85}
    return {**pages, TRAY: tray(f"sources: ['{end()}']\nevidence: '{end()}'\n", f"{body(chance.randrange(1, 9))}\n{at}\n")}


@pytest.mark.parametrize("own", [False, True])
def test_drawn_graphs_give_the_same_context(side, own):
    chance = random.Random(20260713 + own)

    async def scenario():
        async with serving():
            if own:
                await side.write({"_Schema/relation-registry.yaml": RELATIONS, "_Schema/traversal-profiles.yaml":
                                  "schema_version: 1\nprofiles: {}\n"})
            kinds: set[str] = set()
            for at in range(14):
                await side.write(drawn(chance, at))
                asked = {"mode": CONTEXT, "ref": await item_on(side)}
                for limits in ({}, {"max_graph_nodes": chance.randrange(1, 8), "max_graph_edges": chance.randrange(0, 9)},
                               {"max_graph_nodes": 200, "max_graph_edges": 400, "max_related_pages": chance.randrange(0, 4)}):
                    whole = await side.same({**asked, **limits}, ("page_unported", "graph_behind"))
                    if whole is not None:
                        kinds |= {edge["relation_type"] for edge in whole["graph"]["edges"]}
                        kinds |= {node["kind"] for node in whole["graph"]["nodes"]}
            assert {"supports", "links_to", "unresolved", "file"} <= kinds, kinds
            assert not own or any(kind.startswith("vault.") for kind in kinds), kinds

    asyncio.run(scenario())
    print(side.told)
    assert side.told["served"] >= 25, side.told


def test_a_graph_that_is_behind_its_pages_leaves_the_context_to_python(side):
    """Python shows such a graph as one that is not there, or with fewer edges. The engine shows no such reply."""
    def store(statement: str, *values) -> None:
        with closing(sqlite3.connect(connection.store_path(side.root))) as conn, conn:
            assert conn.execute(statement, values).rowcount > 0

    async def scenario():
        async with serving():
            asked = await set_up(side, scene())
            await side.same(asked)
            path = side.path(TRAY)
            stamp = "json_set(metadata, '$.parent_generation', ?)"
            store(f"UPDATE graph_nodes SET metadata = {stamp} WHERE path = ? AND kind = 'candidate'", "0" * 64, path)
            await side.refused(asked, "graph_behind")
            # Without nodes the graph is not read at all.
            assert (await side.same({**asked, "max_graph_nodes": 0}))["graph"]["nodes"] == []
            store("DELETE FROM graph_nodes WHERE path = ?", path)
            await side.refused(asked, "graph_behind")

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_profile_of_the_vault_does_not_bound_the_context(side):
    async def scenario():
        async with serving():
            asked = await set_up(side, scene())
            whole = await side.same(asked)
            for name in ("all", "bench"):
                await side.write({"_Schema/traversal-profiles.yaml":
                                  f"schema_version: 1\nprofiles:\n  {name}:\n    extends: all\n    max_nodes: 2\n    max_edges: 3\n"})
                assert (await side.same(asked))["graph"] == whole["graph"]

    asyncio.run(scenario())
    assert side.told["served"] == 3


def test_the_context_of_a_finding_that_the_engine_leaves_to_python(side):
    async def scenario():
        async with serving():
            asked = await set_up(side, scene())
            whole = await side.same({**asked, "expected_fingerprint": None, "continuation": None})
            fingerprint = whole["item"]["fingerprint"]
            await side.same({**asked, "expected_fingerprint": fingerprint})
            await side.same({**asked, "expected_fingerprint": ""}, ("args_unported",))
            changed = {**asked, "expected_fingerprint": "0" * 24}
            with pytest.raises(ValueError, match="REVIEW_ITEM_CHANGED"):
                await asyncio.to_thread(side.python, changed)
            await side.refused(changed, "due_state_behind")
            await side.refused({**asked, "continuation": "x"}, "args_unported")
            await side.refused({**asked, "path": "x"}, "args_unported")
            await side.refused({"mode": CONTEXT}, "args_unported")
            for other in (f"review/vocabulary/{'a' * 24}", "review/recent_promotions/x", "review/x", f"vault/{side.managed}Elm.md"):
                await side.refused({"mode": CONTEXT, "ref": f"evermatter://{other}"}, "not_ported")
            who = lambda **change: lambda principal: {**principal, **change}  # noqa: E731
            await side.refused(asked, "not_owner", principal=who(is_owner=False))
            await side.refused(asked, "connector_boundary", principal=who(unrestricted=False))
            await side.refused(asked, "bad_frame", state=lambda state: {name: part for name, part in state.items() if name != "review_context"})
            await side.refused(asked, "deadline", budget_ms=lambda _budget: 1)

    asyncio.run(scenario())
    assert side.told["served"] >= 2 and side.told["not_ported"] == 4


def test_the_context_of_a_proposal_is_the_one_that_python_gives(side):
    async def scenario():
        async with serving():
            await upkeeps.filled(side)
            rows = upkeeps.rows_of(side)
            for family in ("upkeep_alias", "upkeep_convention"):
                asked = {"mode": CONTEXT, "ref": reference(rows[family])}
                whole = await side.same(asked)
                assert (whole["mode"], whole["item"]["disposition"]["state"]) == ("upkeep", "open")
                for limit in (0, 1, 12, 13, 14, 60, 3999, 4000, 4001, 12_000, 10**9):
                    await side.same({**asked, "max_body_chars": limit})
                for limit in (0, 1, 2, 7, 8, 9, 50):
                    await side.same({**asked, "max_related_pages": limit})
                assert len((await side.same({**asked, "max_related_pages": 1}))["evidence"]) <= 1
                for fingerprint in ("", None, whole["fingerprint"]):
                    await side.same({**asked, "expected_fingerprint": fingerprint})
                await side.refused({**asked, "expected_fingerprint": "0" * 24}, "name_unresolved")
                for name in ("max_graph_nodes", "max_graph_edges", "max_history", "max_evolution_versions"):
                    await side.refused({**asked, name: 1}, "args_unported")
                await side.refused({**asked, "max_body_chars": -1}, "args_unported")
                # An item that the owner put away opens as one that is open.
                await upkeeps.decided(side, ref=asked["ref"], action="dismiss", why="not_useful: fine")
                assert (await side.same(asked))["item"]["disposition"]["state"] == "open"
            served = await asyncio.to_thread(side.ask, {"mode": CONTEXT, "ref": reference(rows["upkeep_alias"])})
            shown_paths = {served.reply["subject"]["path"], *(row["path"] for row in served.reply["evidence"])}
            assert shown_paths <= {row["path"] for row in served.records}
            for family, row in rows.items():
                if family not in ("upkeep_alias", "upkeep_convention"):
                    await side.refused({"mode": CONTEXT, "ref": reference(row)}, "not_ported")
            await side.refused({"mode": CONTEXT, "ref": upkeep.upkeep_ref("0" * 24)}, "name_unresolved")
            # The text of its page grew, with a letter and its accent on the edge of the cut.
            subject = rows["upkeep_alias"]["subject_path"].removeprefix(side.managed)
            text = (side.root / side.path(subject)).read_text(encoding="utf-8")
            await side.write({subject: text + "\n" + "e\u0301" * 3000})
            asked = {"mode": CONTEXT, "ref": reference(rows["upkeep_alias"])}
            for limit in (3998, 3999, 4000):
                whole = await side.same({**asked, "max_body_chars": limit}, ("name_unresolved",))
                assert whole is None or whole["subject"]["truncated"]

    asyncio.run(scenario())
    assert side.told["served"] >= 2 * 24, side.told


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_call_leaves_the_context_to_python(side, engine, rule):  # noqa: F811
    async def scenario():
        async with serving():
            await upkeeps.filled(side)
            asked = await set_up(side, scene())
            proposal = {"mode": CONTEXT, "ref": reference(upkeeps.rows_of(side)["upkeep_alias"])}
            side.state(lambda held: held["records"].update({f"{at:024d}:a": {"item_id": f"{at:024d}", "action": "later", "why": "x" * 200}
                                                            for at in range(60_000)}))
            await side.same(asked)
            await side.same(proposal)
            served = await overruled(side, engine, asked, review_state.state_path(side.root), rule)
            assert (served.status, served.reason) == ("not_served", "governance"), served
            served = await overruled(side, engine, proposal, side.sidecar, rule)
            assert (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told["served"] == 2


# --- The drawn calls -------------------------------------------------------------------------


async def through_the_table(side: Side, asked: list[dict]) -> None:
    """The entry of the table gives each request what this file proves it with. It has the parts of every kind of item."""
    kind = table.KINDS["review_item"]
    assert (kind.draw.__name__, kind.operation, kind.function) == ("draw", "review", "op_review_memory")
    parts = {part: getattr(importlib.import_module(module), function)(side.root) for part, (module, function) in kind.state.items()}
    same = 0
    for args in asked:
        frame = await asyncio.to_thread(side.framed, args)
        own = await asyncio.to_thread(side.engine.request, kind.operation, args, **frame)
        frame["state"] |= parts
        file = side.sidecar
        frame["store"]["files"][file.name] = read_engine_client.file_identity(file)
        given = await asyncio.to_thread(side.engine.request, kind.operation, args, **frame)
        assert (given.status, given.reason, given.reply) == (own.status, own.reason, own.reply), args
        same += own.status == "served"
    assert same >= 6


@pytest.mark.parametrize("operation", ["draw", "draw_context"])
def test_the_drawn_calls_name_the_items_of_the_vault_and_are_answered(side, operation):
    def drawn(seed: int) -> list[dict]:
        return list(getattr(drawn_review_item, operation)(random.Random(seed), side.root, connection.store_path(side.root)))

    async def scenario():
        async with serving():
            assert all(call["mode"] == SETTINGS for call in drawn(7))
            await upkeeps.filled(side)
            await side.write(scene() | {name: text for name, text in aged().items() if name != TRAY})
            await side.due()
            before = {path: path.read_bytes() for path in due_state.state_path(side.root).parent.glob("*.json")}
            many = drawn(7)
            assert many == drawn(7) != drawn(8)
            assert len({json.dumps(args) for args in many}) == len(many) >= 1000
            assert before == {path: path.read_bytes() for path in before}
            text = json.dumps(many)
            assert "Tray" not in text and side.root.name not in text
            if operation == "draw_context":
                many = [{"mode": CONTEXT, **args} for args in many]
                assert {name for args in many for name in args} == {"mode", "ref", *LIMITS}
            else:
                assert {args["mode"] for args in many} == {SETTINGS, ONE}
                await through_the_table(side, many[:60])
            for args in many[:60]:
                first, second = [await asyncio.to_thread(side.python, args) for _ in range(2)]
                assert first == second
                await side.same(args, ("not_ported", "page_unported", "name_unresolved"))

    asyncio.run(scenario())
    assert side.told["served"] >= 12, side.told

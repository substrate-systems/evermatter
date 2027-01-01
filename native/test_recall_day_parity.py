"""The agenda, Records and notices of a recall: Python's own answers, which the engine's port has to give."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import random
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_agenda import (
    CID,
    VISITS,
    VISITS_PATH,
    dated_plan,
    followed,
    key,
    visits,
)
from test_collection_store_writer import manifest_path
from test_read_page_parity import call
from test_recall_parity import (
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    vault_root,  # noqa: F401
)
from test_search_parity import serving

from evermatter import (
    activation_conventions,
    agenda,
    capture_carrier,
    commands,
    due_state,
    due_state_queue,
    find,
    measurement_units,
    page_fields,
    prominence,
    read_engine_client,
    read_engine_recall_day,
    read_engine_recall_steady,
    recall_delivery,
    record_currency,
    records_digest,
    semantic_contract,
    structured_collections,
    time_zone_setting,
    vocabulary_delta,
    working_set_runtime,
    writer_lease,
)
from evermatter.collection_store import capability, connection, date_index, runtime, schema
from evermatter.governance.principal import (
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import importer, read

pytestmark = pytest.mark.timeout(550)

AGENDA_CASES = Path(__file__).parent / "read-engine/src/recall/day/agenda/cases.json"

#: Zones whose clocks change at midnight, by half an hour, by an odd offset or never, and the vault without one.
_ZONES = ("Europe/Berlin", "America/Santiago", "Australia/Lord_Howe", "Asia/Kathmandu", "Africa/Cairo", None)
_PLAN_DATES = ("", "dated: {due: due_on}\n", "dated:\n  starts: window_start\n  ends: window_end\n  due: due_on\n",
               "dated: {starts: begins_at, ends: ends_at}\n", "dated: {due: due_at}\n", "dated: {due: window_end}\n")
_PLAN_OWNERS = (
    "",
    "follow_up: {owner: who}\n",
    "follow_up: {owner: who, vault_owner: [me, \"the \\\"two\\\" of us\"], deferred_until: later, deferral_note: why}\n",
    "follow_up:\n  owner: who\n  vault_owner: [me]\n  vault_owner_default: true\n  deferred_until: later_at\n"
    "  deferral_note: why\n",
    "follow_up: {vault_owner: []}\n",
    "follow_up: {vault_owner_default: true, deferred_until: later}\n",
)
_RECORD_DATES = (
    "dated: {starts: due_on, label: name}\n",
    "dated:\n  starts: begins_at\n  ends: ends_at\n  state: stage\n  closed_states: [shut]\n",
    "dated: {starts: window_start, ends: ends_at, due: due_at}\nfollow_up: {owner: who}\n",
    "follow_up: {owner: who}\n",
    "",
)
_DATES = {"window_start": "date", "window_end": "date", "due_on": "date", "due_at": "datetime",
          "begins_at": "datetime", "ends_at": "datetime", "later": "date", "later_at": "datetime"}
_TITLES = ("Boiler service", "Seed order \u00b7 north field", "Kes \"quick\" \u2603 check", "Harbour works", "",
           "A voucher for two at the \"north\" pool \u2603, valid until the last day of the month")


def _manifest(at: int, header: str, *, planning: bool, window: bool = True) -> str:
    fields: dict[str, Any] = {"title" if planning else "name": {"type": "string"}, "who": {"type": "string"},
                              "why": {"type": "string"}, "status": {"type": "string"},
                              "commitment": {"type": "string"}, "stage": {"type": "enum", "enum": ["new", "shut"]}}
    fields |= {name: {"type": kind} for name, kind in _DATES.items() if window or not name.startswith("window")}
    item_schema = {"natural_key": ["title" if planning else "name"], "fields": fields}
    return (f"---\ntype: collection\nexomem_id: 00000000-0000-4000-8000-{at:012x}\n"
            f"title: {json.dumps(f'{_TITLES[at % 4]} {at // 3}', ensure_ascii=False)}\n"
            f"semantic_profile: {'planning' if planning else 'records'}\n{header}"
            "collection_version: 1\nschema_version: 1\nlifecycle: active\n"
            "storage: {strategy: markdown-items, source: Items, format_version: 1}\n"
            f"item_schema: {json.dumps(item_schema)}\n---\n\nAn invented collection.\n")


def _parsed(root: Path, at: int, text: str) -> structured_collections.CollectionManifest:
    layer = "Planning" if "semantic_profile: planning" in text else "Records"
    path = f"Knowledge Base/{layer}/Invented {at}/{structured_collections.MANIFEST_FILENAME}"
    return structured_collections.parse_manifest_bytes(root, path, text.encode())


def _values(
    pick: random.Random, today: dt.date, known: dict[str, Any], planning: bool, agreed: bool,
) -> dict[str, Any]:
    """One invented row, most of whose dates stand close to a day's edge. An `agreed` one is likely the owner's."""
    values: dict[str, Any] = {}
    sparse = agreed or pick.random() < 0.5
    for name, kind in _DATES.items():
        put_off = agreed and name.startswith("later")
        if pick.random() < (0.5 if put_off else 0.97 if agreed else 0.85 if sparse else 0.4):
            continue
        day = today + dt.timedelta(days=pick.choice((-30, -9, -2, -1, 0, 0, 1, 1, 2, 7, 8, 9, 40)))
        if kind == "date":
            values[name] = day.isoformat()
        else:
            clock = pick.choice(("00:00", "23:59:59.999999", "02:30", "12:00"))
            values[name] = f"{day.isoformat()}T{clock}{pick.choice(('Z', '+02:00', '-03:30', '+11:00', ''))}"
    values["who"] = pick.choice(("me", "me", "me", 'the "two" of us', "Ada", "", None))
    values["why"] = pick.choice(("after the harvest", "", None))
    values["stage"] = pick.choice(("new", "shut", None))
    if planning:
        values["status"] = pick.choice((*known["open"], *known["open"], *known["statuses"], "odd", "", None))
        others = () if agreed else (*known["commitments"], "maybe", None)
        values["commitment"] = pick.choice((*known["agreed"], *known["agreed"], *others))
        if not agreed and pick.random() < 0.3:
            # An item that ends: a day to act by, near an edge of its week, and a last day on it or after it.
            act_by = today + dt.timedelta(days=pick.choice((-9, -8, -7, -1, 0, 1, 7, 8)))
            last = act_by + dt.timedelta(days=pick.choice((0, 0, 1, 7, 16)))
            values = {name: value for name, value in values.items() if name not in _DATES}
            values |= {"window_end": act_by.isoformat(), "due_on": last.isoformat(),
                       "due_at": f"{last.isoformat()}T{pick.choice(('00:00', '12:00', '23:30'))}{pick.choice(('Z', '+02:00'))}",
                       "status": pick.choice(known["open"])}
    return values


def _index(manifests: list[Any], held: dict[int, dict[int, dict[str, Any]]], states: dict[int, Any]) -> sqlite3.Connection:
    """A store that holds the date index of invented rows, written by Python's own index code."""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE collections(collection_id TEXT, manifest_version INTEGER)")
    conn.execute("CREATE TABLE collection_manifests(collection_id TEXT, manifest_version INTEGER, manifest_hash TEXT, "
                 "manifest_text TEXT)")
    schema._add_item_dates(conn)
    schema._add_follow_up_columns(conn)
    for at, rows in held.items():
        manifest, text = manifests[at]
        conn.execute("INSERT INTO collections VALUES(?,1)", (manifest.collection_id,))
        conn.execute("INSERT INTO collection_manifests VALUES(?,1,?,?)", (manifest.collection_id, text, text))
        if states[at] is not None:
            conn.execute("INSERT INTO item_date_state VALUES(?,1000000,1,?)", (manifest.collection_id, states[at][1]))
            date_index.maintain_many(conn, manifest, rows.items())
            conn.execute("UPDATE item_date_state SET ready=? WHERE collection_id=?",
                         (states[at][0], manifest.collection_id))
    return conn


def _python_blocks(monkeypatch, conn, manifests, held, titles, now, zone, root, caps) -> list[tuple[int, str, str]]:
    """Python's own block for each cap, and its counts line. Only the read of the rows' titles is replaced."""
    by_id = {manifest.collection_id: (at, manifest) for at, (manifest, _) in enumerate(manifests)}

    def title(_session, day, collection_id, rows, facts, *, changed=True) -> None:
        at, manifest = by_id[collection_id]
        for row in rows:
            values = held[at][row.row_id]
            row.title, row.id, row.label = titles[row.row_id], f"row{row.row_id}", manifest.title
            row.facts = {name: values.get(name) for name in facts(manifest)}
            row.show_dates(day)

    monkeypatch.setattr(agenda, "_title", title)
    monkeypatch.setattr(agenda.time_zone_setting, "current", lambda _root: zone)
    session = SimpleNamespace(
        connection=conn, charge_visits=lambda _count: None,
        admit_lookup=lambda collection_id, visit_rows: SimpleNamespace(
            manifest=by_id[collection_id][1], uniform=True, plan=SimpleNamespace(owner=True)))
    reading = agenda.read(session, root, agenda.local_day(root, now))
    blocks = [(cap, agenda.block_for(reading, cap)) for cap in caps]
    return [(cap, agenda._compact(block), agenda.counts_line(block)) for cap, block in blocks]


def agenda_cases(monkeypatch, root: Path, seed: int, count: int) -> dict[str, Any]:
    """Invented collections with Python's agenda of them, at days on and beside a change of the clocks."""
    from evermatter import read_engine_client
    from evermatter.collection_store import import_time

    pick = random.Random(seed)
    texts = [_manifest(at, dates + owners, planning=True, window="window" in dates or at % 4 != 1)
             for at, (dates, owners) in enumerate((one, two) for one in _PLAN_DATES for two in _PLAN_OWNERS)]
    plans = len(texts)
    texts += [_manifest(plans + at, header, planning=False) for at, header in enumerate(_RECORD_DATES)]
    texts = [texts[at] for at in sorted(pick.sample(range(plans), 17))] + texts[plans:]
    manifests = [(_parsed(root, at, text), text) for at, text in enumerate(texts)]
    assert all(manifest.dated_refusal is None and manifest.follow_up_refusal is None for manifest, _ in manifests)
    zones = [SimpleNamespace(name=name, why=None if name else "no time zone is set") for name in _ZONES]
    rules = None
    sent: list[Any] = []
    cases = []
    for _ in range(count):
        zone = pick.randrange(len(zones))
        found = zones[zone]
        rule = import_time.zone(found.name) if found.name else dt.UTC
        changes = [at for at, _ in read_engine_client._zone_offsets(rule, dt.date(2030, 12, 31))[1:]]
        around = pick.randrange(1_500_000_000, 1_900_000_000)
        around = pick.choice(changes) if changes and pick.random() < 0.7 else around
        now = dt.datetime.fromtimestamp(around + pick.choice((-700_000, -90_000, -1, 0, 40_000)), dt.UTC)
        monkeypatch.setattr(agenda.time_zone_setting, "current", lambda _root, found=found: found)
        if rules is None:
            rules = json.loads(json.dumps(read_engine_recall_day.agenda_rules(root, dt.datetime(2030, 1, 1, tzinfo=dt.UTC))))
        today = agenda.local_day(root, now).today
        chosen = sorted(pick.sample(range(len(manifests)), pick.choice((1, 1, 2, 3, 5, 12))))
        held: dict[int, dict[int, dict[str, Any]]] = {}
        states: dict[int, Any] = {}
        row_id = pick.randrange(5_000)
        rows = pick.choice((4, 12, 40))
        agreed = pick.random() < 0.5
        for at in chosen:
            manifest = manifests[at][0]
            indexed = date_index.effective(manifest) is not None
            states[at] = pick.choice(((True, "upgrade"),) * 9 + ((False, "declaration"), (False, "other"), None))
            states[at] = states[at] if indexed else None
            held[at] = {}
            for _ in range(pick.randrange(rows)):
                row_id += pick.randint(1, 9)
                held[at][row_id] = _values(
                    pick, today, rules["values"], manifest.semantic_profile == date_index.PLANNING, agreed)
        titles = {row: pick.choice(_TITLES) + (f" {row}" if pick.random() < 0.8 else "")
                  for rows in held.values() for row in rows}
        titles = {row: title if pick.random() < 0.95 else "" for row, title in titles.items()}
        caps = sorted({0, pick.randrange(200, 500), pick.randrange(300, 900), pick.randrange(900, 3_000), 100_000},
                      reverse=True)
        with closing(_index(manifests, held, states)) as conn:
            blocks = _python_blocks(monkeypatch, conn, manifests, held, titles, now, found, root, caps)
            collections = [{"manifest": at, "index": states[at],
                            "rows": list(_stored(conn, manifests[at][0], held[at], titles))} for at in chosen]
        cases.append({"now": int(now.timestamp()), "zone": zone, "collections": collections, "blocks": blocks})
    for found in zones:
        monkeypatch.setattr(agenda.time_zone_setting, "current", lambda _root, found=found: found)
        sent.append(read_engine_recall_day._zone(root, dt.datetime(2030, 1, 1, tzinfo=dt.UTC)))
    return {"rules": rules, "zones": sent, "cases": cases,
            "manifests": [{"id": manifest.collection_id, "text": text} for manifest, text in manifests]}


def _stored(conn, manifest, held: dict[int, dict[str, Any]], titles: dict[int, str]) -> Iterator[list[Any]]:
    fields = agenda._deferral_fields(manifest)
    for row in conn.execute("SELECT row_id,status,starts,starts_kind,finishes,finishes_kind,due,due_kind,commitment,"
                            "follow_owner,deferred,deferred_kind FROM item_dates WHERE collection_id=? ORDER BY row_id",
                            (manifest.collection_id,)):
        words = [held[row[0]].get(name) for name in fields]
        yield [*row, titles[row[0]], words if words and all(words) else None]


def test_the_agenda_cases_are_what_python_answers(monkeypatch, tmp_path) -> None:
    """Catches a change of Python's agenda that the engine's fixture, and so its port, does not have yet."""
    # The last case holds more dated rows than the agenda keeps, with rows to raise far down their part.
    found = agenda_cases(monkeypatch, tmp_path, seed=101, count=16)
    assert json.loads(AGENDA_CASES.read_text("utf-8")) == json.loads(json.dumps(found))


PEOPLE = "Knowledge Base/Entities/People"


def _person(name: str, ident: str | None = None, *, kind: str = "person", status: str = "active") -> str:
    """A page that carries the owner's mark."""
    known = f"evermatter_id: {ident}\n" if ident else ""
    return (f"---\ntype: entity\nentity_type: {kind}\nstatus: {status}\nself: true\n{known}---\n\n# {name}\n\n"
            f"## Summary\n\n{name}.\n")


GARAGE = key(90)
NOTICES = key(91)
LOFT = key(97)
_FOLLOW = "{owner: who, deferred_until: snooze_until, deferral_note: snooze_note, vault_owner: [me]}"
_FIELDS = ("    who: {type: enum, enum: [me, programme]}\n    snooze_until: {type: date}\n"
           "    snooze_note: {type: string}\n")


def _call(root: Path, command: str, **args: Any) -> dict[str, Any]:
    """Run one call as the owner, through the running service's writer."""
    [found] = (one for one in commands.PRODUCT_COMMANDS if one.name == command)
    with request_scope(owner_principal(surface="mcp")), library_scope():
        reply = writer_lease.invoke_command(found, root, **args)
    assert not reply.get("error"), reply
    return reply


def _write(root: Path, command: str, **args: Any) -> None:
    _call(root, command, why="An invented day", **args)


def _known(root: Path) -> None:
    """Give each collection's page its place in the word index, as a running service's watcher does, and wait for the
    index of the rows' links."""
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as conn:
        for _ in range(300):
            unknown = [path for path, in conn.execute(
                "SELECT manifest_path FROM collections WHERE manifest_path NOT IN (SELECT path FROM pages)")]
            unread = conn.execute("SELECT collection_id FROM item_reference_state WHERE ready=0").fetchall()
            if not unknown and not unread:
                return
            importer.Importer(root).import_paths(unknown)
            time.sleep(0.1)
    raise AssertionError((unknown, unread))


def _dated_collections(root: Path) -> None:
    """Two plans and two Records collections, with rows on each side of every day that the agenda asks about, and a plan
    without a row, which the agenda only names."""
    garage = followed(dated_plan(), _FOLLOW, _FIELDS).replace(CID, GARAGE).replace("title: Work\n", "title: Garage\n")
    loft = dated_plan().replace(CID, LOFT).replace("title: Work\n", "title: Loft\n")
    # A Records collection whose rows show under their natural key, since it names no label.
    notices = visits().replace(VISITS, NOTICES).replace("title: Visits", "title: Notices \u2603").replace(
        "dated: {starts: begins, ends: finishes, state: phase, closed_states: [cancelled]}", "dated: {due: finishes}")
    paths = {collection: path.replace(folder, name) for collection, path, folder, name in (
        (CID, manifest_path("planning"), "", ""), (GARAGE, manifest_path("planning"), "/Work/", "/Garage/"),
        (LOFT, manifest_path("planning"), "/Work/", "/Loft/"),
        (VISITS, VISITS_PATH, "", ""), (NOTICES, VISITS_PATH, "/Visits/", "/Notices/"))}
    for collection, text in {CID: dated_plan(), GARAGE: garage, LOFT: loft, VISITS: visits(), NOTICES: notices}.items():
        command = "plan_memory" if collection in (CID, GARAGE, LOFT) else "record_memory"
        text = text.replace("strategy: markdown-items", "strategy: sqlite")
        _write(root, command, action="create", manifest_path=paths[collection], manifest_text=text)
    pick = random.Random(5)
    days = [f"2026-12-{day:02d}" for day in (2, 10, 11, 11, 12, 18, 19, 20)]
    spans = [(start, end) for start in (None, *days) for end in (None, *days) if not (start and end and end < start)]
    committed = {"kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week"}
    for collection in (CID, GARAGE):
        for at, (start, end) in enumerate(pick.sample(spans, 22) + [(None, None)] * 5):
            item = {"title": f"Plan {at} \u00b7 \"part\"", "window_start": start, "window_end": end}
            item |= committed if at % 3 == 0 or at > 21 else {"status": ("candidate", "waiting")[at % 2]}
            item |= {"deadline": pick.choice(days)} if at % 5 == 0 and at < 22 else {}
            if collection == GARAGE:
                item |= {"who": ("me", "programme", "me", None)[at % 4] if at < 22 else "me"}
                item |= {"snooze_until": "2026-12-08", "snooze_note": "after the frost"} if at % 2 == 0 else {}
            _write(root, "plan_memory", action="add", collection=collection,
                   item={name: value for name, value in item.items() if value is not None})
    for at, (start, end) in enumerate(pick.sample([span for span in spans if span[0]], 16)):
        visit = {"title": f"Visit {at}", "begins": f"{start}T{('00:30', '22:15')[at % 2]}:00Z",
                 "phase": ("booked", "cancelled", "asked")[at % 3]} | ({"finishes": end} if end else {})
        for collection in (VISITS, NOTICES):
            _write(root, "record_memory", action="append", collection=collection, item=visit)


def _decided(monkeypatch) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Each reply that the engine gives from here on, with the records that the door decides its release by."""
    module, kept = sys.modules["test_recall_parity"], []
    ask = module.engine_recall

    def asked(*args: Any) -> read_engine_client.EngineReply:
        reply = ask(*args)
        if reply.served:
            kept.append((reply.reply, reply.records))
        return reply

    monkeypatch.setattr(module, "engine_recall", asked)
    return kept


class _Moments(list):
    """The turns of a day that moves on: each has its own instant and zone, and before the last one a plan changes."""

    def __init__(self, monkeypatch, root: Path) -> None:
        self.monkeypatch, self.root = monkeypatch, root
        at = dt.datetime(2026, 12, 11, 10, tzinfo=dt.UTC)
        self.moments = [
            (at, "Europe/Athens", 40_000), (at, "Europe/Athens", 8_000), (at, "Europe/Athens", 1_200),
            (at + dt.timedelta(hours=17), "America/New_York", 40_000), (at + dt.timedelta(days=8), None, 12_000),
            (at, "Europe/Athens", 40_000),
        ]
        super().__init__({"turn": "What is due for the Cargo Sled today?", "max_chars": chars} for *_, chars in self.moments)

    def __iter__(self) -> Iterator[dict[str, Any]]:
        for at, ((now, zone, _), args) in enumerate(zip(self.moments, super().__iter__(), strict=True)):
            self.monkeypatch.setattr(agenda, "_now", lambda now=now: now)
            found = SimpleNamespace(name=zone, why=None if zone else "no time zone is set")
            self.monkeypatch.setattr(time_zone_setting, "current", lambda _root, found=found: found)
            if at == len(self.moments) - 1:
                _write(self.root, "plan_memory", action="add", collection=CID,
                       item={"title": "Sweep the bench", "status": "candidate", "window_start": "2026-12-11"})
            yield args


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_agenda_of_a_store_is_pythons(vault_root, engine, tmp_path, monkeypatch, packets):  # noqa: F811
    """Catches a row that the reading of the store loses, titles or dates wrongly, a room that is not held back, and a
    held count that a later write does not reach."""
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})

    async def filled() -> None:
        async with serving():
            await asyncio.to_thread(_dated_collections, vault_root)

    asyncio.run(filled())
    moments = _Moments(monkeypatch, vault_root)
    owner = {f"{PEOPLE}/Ada Rowan.md": _person("Ada Rowan", key(80))}
    decided = _decided(monkeypatch)
    served = same_parts(vault_root, engine, tmp_path, packets, owner, moments)
    made = [packet["agenda"] for packet in served]
    assert all(block["counts"]["today"] for block in made), "the agenda had nothing to show"
    assert made[-1]["counts"]["today"] == made[0]["counts"]["today"] + 1, "the write did not reach the last recall"
    assert decided and all({CID, GARAGE, LOFT} <= {one["unit"] for one in records} for _, records in decided), (
        "the agenda names a plan whose release the door does not decide")
    assert {packet["owner_page"]["state"] for packet in served} == {"identified"}


TIDES, BERTHS, ROPES, CHECKS = (key(at) for at in (92, 93, 94, 95))
#: A field's name says nothing of its values: `target` holds a plain text, which names no page, and `station` a link.
_ROW_FIELDS = ("    label: {type: string, required: true}\n    station: {type: link}\n    height: {type: number, unit: metre}\n"
               "    crew: {type: integer, unit: kilogram}\n    state: {type: enum, enum: [calm, rough]}\n"
               "    wet: {type: boolean}\n    target: {type: string}\n")
_DAY = "    day: {type: date}\n"
#: What a manifest says of its pages, and with that how the store keeps its rows: in columns, or each as a document.
_TYPED, _JSON = "view_mode: summary\n", ""
#: Each collection's title, natural key, row format, fields and indexes. Only the first can walk an index to its newest row.
_ROW_COLLECTIONS = {
    TIDES: ("Tide Log", "label", _TYPED, _ROW_FIELDS + _DAY,
            "indexes:\n  newest: {keys: [{field: day, direction: desc}]}\n"),
    BERTHS: ("Berth Ledger \u2603", "day, label", _JSON, _ROW_FIELDS + _DAY,
             "indexes:\n  by_day: {keys: [{field: day}, {field: height}]}\n"),
    ROPES: ("Rope Stock", "label", _JSON, _ROW_FIELDS, ""),
    CHECKS: ("Harbour Checks", "station, label", _TYPED, _ROW_FIELDS + _DAY + "    seen: {type: datetime}\n",
             "indexes:\n  seen: {keys: [{field: seen, direction: desc}, {field: label}]}\n"),
}


def _row_collections(root: Path) -> None:
    """Records collections in both row formats, whose rows a recall orders by an index, by a sort or by last change."""
    for collection, (title, natural, layout, fields, indexes) in _ROW_COLLECTIONS.items():
        name = title.split(" \u2603")[0]
        text = (f"---\ntype: collection\nexomem_id: {collection}\ntitle: {json.dumps(title, ensure_ascii=False)}\n"
                "semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\n"
                f"{layout}storage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n{indexes}"
                f"item_schema:\n  natural_key: [{natural}]\n  fields:\n{fields}---\n")
        _write(root, "record_memory", action="create", manifest_path=f"Knowledge Base/Records/{name}/_collection.md",
               manifest_text=text)
        for at in range(9 if collection == TIDES else 7):
            # Two rows share a day, one has none, and some days pass between the write and the recall.
            item = {"label": f"{name[0]}{at} \u00b7 \"{'long ' * (at % 3 * 9)}\"", "station": f"[[Station {at % 2}]]",
                    "height": (0.1 + 0.2, 1e21, -0.0, 12.5, 3, 1e-7, 40)[at % 7], "crew": at * 1000 - 2, "wet": at % 2 == 0,
                    "state": ("calm", "rough")[at % 2], "target": "Line one,\nthen \u2603 " + "a longer remark " * (at * 2)}
            if "day:" in fields and at != 3:
                item["day"] = f"2030-02-{10 + at // 2:02d}"
            if "seen:" in fields:
                item["seen"] = f"2030-02-{17 - at:02d}T23:30:00Z"
            for left_out in ("height", "target", "wet")[: at % 4]:
                item.pop(left_out)
            _write(root, "record_memory", action="append", collection=collection, item=item)


def _indexes_follow(monkeypatch) -> None:
    """Two indexes in the worker's memory can be behind after a commit, until a build in the background ends. Without
    the page names Python's recall leaves the linking line out and does not say so, and without the corpus it calls
    the citations unavailable. The engine reads both from the store."""
    names, corpus = find.borrow_query_resolver, semantic_contract.borrow_link_snapshot

    def follow_names(root, visible=None, *, schedule_rebuild=True):
        held = names(root, visible, schedule_rebuild=schedule_rebuild)
        return held if held is not None or not schedule_rebuild else find.await_query_resolver_build(root, 60)

    def follow_corpus(root, *, declined=None):
        if corpus(root)[0] is None and not runtime.on_store_thread(root):
            semantic_contract.build_corpus_context(root)
        return corpus(root, declined=declined)

    monkeypatch.setattr(find, "borrow_query_resolver", follow_names)
    monkeypatch.setattr(semantic_contract, "borrow_link_snapshot", follow_corpus)


class _Readings(list):
    """Turns that reach Records collections by name and by a link, in much and in little room. Before the later ones a
    row changes, the vault narrows what a recall reads, and a unit leaves the vocabulary."""

    everything = "What do the Tide Log, Berth Ledger, Rope Stock and Harbour Checks say?"

    def __init__(self, monkeypatch, root: Path) -> None:
        self.monkeypatch, self.root = monkeypatch, root
        self.first = [
            *({"turn": turn, "max_chars": 12_000} for turn in (
                self.everything, "Tide Log", "Berth Ledger", "Rope Stock", "Harbour Checks", "What is in the rope log?",
                "What did the Mooring Plan say?", "What is the Breakwater Crew on?")),
            *({"turn": self.everything, "max_chars": chars} for chars in (900, 1_500, 2_500, 4_000, 6_000)),
            {"turn": "Tide Log", "max_chars": 1_800},
        ]
        self.last = [{"turn": turn, "max_chars": 12_000} for turn in (self.everything, "Tide Log", "What is the Breakwater Crew on?")]
        super().__init__([*self.first, *self.last, *self.last, *self.last])

    def _budgets(self, **budgets: int) -> None:
        path = activation_conventions.override_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema_version": 1, "budgets": budgets}), "utf-8")
        # The store holds the file that a recall reads.
        importer.Importer(self.root).import_paths([path.relative_to(self.root).as_posix()])
        activation_conventions.clear_cache()
        assert activation_conventions.load_conventions(self.root).conventions.budget("records_rows") == budgets["records_rows"]

    def __iter__(self) -> Iterator[dict[str, Any]]:
        _known(self.root)
        yield from self.first
        _write(self.root, "record_memory", action="append", collection=TIDES,
               item={"label": "T-new", "station": "[[Station 1]]", "day": "2030-02-20", "height": 7})
        known = measurement_units.units
        self.monkeypatch.setattr(measurement_units, "units", lambda root: {
            name: unit for name, unit in known(root).items() if name != "metre"})
        # The frame keeps a vocabulary's words until its file changes, and this one changed without its file.
        self.monkeypatch.setattr(read_engine_recall_steady, "_basis", lambda _root, _pages: None)
        yield from self.last
        for collections, chars in ((1, 3_000), (2, 1_400)):
            self._budgets(records_rows=2, records_scan_rows=5, records_max_collections=collections, records_max_chars=chars)
            yield from self.last


class _LaterDay(dt.datetime):
    """The clock of a recall that comes weeks after the rows' own dates."""

    @classmethod
    def now(cls, tz=None):
        return dt.datetime(2030, 2, 14, 23, 15, 40, tzinfo=dt.UTC).astimezone(tz)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_rows_of_a_reached_collection_are_pythons(vault_root, engine, tmp_path, monkeypatch, packets):  # noqa: F811
    """Catches a row out of order, a value or unit in another form, a row that changed and is served as it was, a
    collection that a link reaches and the reply leaves out, and a cut that does not say what it left out."""
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)  # a link is read by what the corpus holds
    _indexes_follow(monkeypatch)

    async def filled() -> None:
        async with serving():
            await asyncio.to_thread(_row_collections, vault_root)

    asyncio.run(filled())
    monkeypatch.setattr(records_digest, "dt", SimpleNamespace(datetime=_LaterDay, UTC=dt.UTC))
    monkeypatch.setattr(record_currency, "_now", lambda: _LaterDay.now(dt.UTC))
    zone = SimpleNamespace(name="Asia/Kathmandu", why=None)
    monkeypatch.setattr(time_zone_setting, "current", lambda _root: zone)
    pages = {
        "Knowledge Base/Notes/Insights/Mooring Plan.md": (
            "---\ntype: insight\nstatus: active\n---\n\n# Mooring Plan\n\nSee [[Tide Log]], [[Records/Rope Stock/_collection]], "
            "[[Records/Harbour Checks/_collection|the checks]] and [[Nowhere at all]].\n"),
        "Knowledge Base/Entities/Organizations/Breakwater Crew.md": (
            "---\ntype: entity\nentity_type: organization\nstatus: active\n---\n\n# Breakwater Crew\n\n## Summary\n\n"
            "The crew keeps the [[Berth Ledger]], the [[Rope Stock]] and the [[Tide Log#Items]].\n"),
    }
    with request_scope(owner_principal(surface="mcp")):
        served = same_parts(vault_root, engine, tmp_path, packets, pages, _Readings(monkeypatch, vault_root))
    blocks = [packet.get("records", {}) for packet in served]
    entries = [entry for block in blocks for entry in block.get("entries", [])]
    assert {"ready", "header", "omitted"} <= {entry["state"] for entry in entries}
    assert {"exact_alias", "linked"} <= {entry["reached_by"] for entry in entries}
    assert {packet["owner_page"]["state"] for packet in served} == {"unidentified"}


TAB, SLIPS, SPARES = (key(at) for at in (96, 97, 98))
MARA, IVEL, PELL, QUIN, KEEPING = (key(at) for at in (81, 82, 83, 84, 85))
_LEDGER_FIELDS = "    label: {type: string, required: true}\n    person: {type: link}\n"
#: Each ledger's title, row format, declarations and fields.
_LEDGERS = {
    TAB: ("Tab", _TYPED,
          "claims:\n  terms: [owes, lent, Borrowed-sums]\n"
          f"capture: {{method: \"evermatter://memory/{KEEPING}\"}}\n"
          "subject: {field: person, measure: amount, state: status, order: day, show: [to, due, amount]}\n",
          "    amount: {type: integer, unit: kilogram, description: \"Positive: they owe me. \u2603 "
          + "Negative: I owe them. " * 12 + "\"}\n    status: {type: enum, enum: [settled, provisional]}\n"
          "    day: {type: date}\n    due: {type: date}\n    to: {type: string}\n"),
    SLIPS: ("Paper \"slips\"", _JSON,
            "claims: {tags: [loans], terms: [owe]}\ncapture: {method: \"[[Notes/Insights/Keeping the tab|how]]\"}\n"
            "subject: {field: person, measure: share, state: paid, order: at, recent: 2}\n",
            "    share: {type: number}\n    paid: {type: boolean}\n    at: {type: datetime}\n    changed: {type: string}\n"),
    SPARES: ("Spares", _TYPED,
             "claims:\n  terms: [owe]\nsubject: {field: person, measure: count, recent: 0}\n",
             "    count: {type: number, unit: metre}\n"),
}


def _ledgers(root: Path) -> None:
    for collection, (title, layout, declared, fields) in _LEDGERS.items():
        name = title.split()[0]
        text = (f"---\ntype: collection\nexomem_id: {collection}\ntitle: {json.dumps(title)}\n"
                f"semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\n{declared}"
                f"{layout}storage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n"
                f"item_schema:\n  natural_key: [label]\n  fields:\n{_LEDGER_FIELDS}{fields}---\n")
        _write(root, "record_memory", action="create", manifest_path=f"Knowledge Base/Records/{name}/_collection.md",
               manifest_text=text)


def _cite(root: Path, collection: str, label: str, page: str, **values: Any) -> None:
    _write(root, "record_memory", action="append", collection=collection,
           item={"label": label, "person": f"evermatter://memory/{page}", **values})


class _Owed(list):
    """Turns that name people whom ledgers cite, in much and in little room, and turns that name or claim nothing."""

    turn = "What does Mara owe me?"
    everyone = "What do Mara, Ivel, Pell and Quin owe me?"
    #: A collection leads this one, and its manifest names the page that says how its rows are written.
    method = "Has Quin borrowed the tab?"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.first = [
            {"turn": self.turn, "max_chars": 12_000}, {"turn": self.everyone, "max_chars": 16_000},
            *({"turn": turn, "max_chars": 12_000} for turn in (
                "Did Ivel get the loan?", self.method, "What has Quin borrowed?", "How is Mara these days?",
                "Who owes me what?")),
            *({"turn": turn, "max_chars": chars} for turn in (self.turn, self.everyone)
              for chars in (900, 1_500, 2_000, 3_000, 4_500)),
        ]
        super().__init__([*self.first, self.turn])

    def _rows(self) -> None:
        amounts = ((40, "settled", 1), (25, "provisional", 13), (None, "settled", 9), (15, "settled", None), (-7, None, 13))
        for at, (amount, status, day) in enumerate(amounts):
            dated = {} if day is None else {"day": f"2030-02-{day:02d}", "due": f"2030-02-{day + 1:02d}"}
            _cite(self.root, TAB, f"t{at}", MARA, amount=amount, status=status, to=f"entry {at} \u2603", **dated)
        _cite(self.root, TAB, "i0", IVEL, amount=None, status="provisional")
        _cite(self.root, TAB, "q0", QUIN, amount=1, status="settled", day="2029-12-31")
        # Binary floats read 0.1 + 0.2 - 4.15 with noise, and the earlier text here is the later instant.
        for at, (share, paid, when) in enumerate((
            (0.1, True, "2030-01-01T23:30:00-05:00"), (0.2, True, "2030-01-02T01:00:00+00:00"), (-4.15, True, None),
            (12.35, False, "2030-01-01T00:00:00Z"), (3, None, "2029-01-01T00:00:00Z"), (1e-7, False, None))):
            _cite(self.root, SLIPS, f"s{at}", MARA, share=share, **({} if paid is None else {"paid": paid}),
                  **({"at": when} if when else {}))
        for at, share in enumerate((-0.1, -0.2, 0.3)):
            _cite(self.root, SLIPS, f"i{at}", IVEL, share=share, paid=True)
        _cite(self.root, SPARES, "p0", PELL, count=2.5)
        _cite(self.root, SPARES, "p1", PELL, count=4)

    def _settled(self) -> None:
        _known(self.root)
        semantic_contract.build_corpus_context(self.root)

    def __iter__(self) -> Iterator[dict[str, Any]]:
        self._rows()
        self._settled()
        yield from self.first
        _cite(self.root, TAB, "t9", MARA, amount=1_000, status="settled", day="2030-02-14")
        self._settled()
        yield {"turn": self.turn, "max_chars": 12_000}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_sums_of_a_named_page_are_pythons(vault_root, engine, tmp_path, monkeypatch, packets):  # noqa: F811
    """Catches a sum with the noise of floats, an unknown amount that no longer shows, a newest row picked by its text
    and not by its instant, a person's ledger that is left out without a word, and a sum that a new row does not reach."""
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)  # a page is cited by what the corpus holds

    async def filled() -> None:
        async with serving():
            await asyncio.to_thread(_ledgers, vault_root)

    asyncio.run(filled())
    monkeypatch.setattr(records_digest, "dt", SimpleNamespace(datetime=_LaterDay, UTC=dt.UTC))
    monkeypatch.setattr(record_currency, "_now", lambda: _LaterDay.now(dt.UTC))
    monkeypatch.setattr(time_zone_setting, "current", lambda _root: SimpleNamespace(name="Asia/Kathmandu", why=None))
    names = {"Mara Quillon": MARA, "Ivel Brask": IVEL, "Pell Arden": PELL, "Quin Aldous": QUIN}
    pages = {f"{PEOPLE}/{name}.md": (
        f"---\ntype: entity\nentity_type: person\nevermatter_id: {ident}\nstatus: active\naliases: [{name.split()[0]}]\n"
        f"---\n\n# {name}\n\n## Summary\n\nA friend.\n") for name, ident in names.items()}
    pages["Knowledge Base/Notes/Insights/Keeping the tab.md"] = (
        f"---\ntype: insight\nevermatter_id: {KEEPING}\nstatus: active\n---\n\n# Keeping the [[Tab]] \u2603\n\nOne row each.\n")
    # A vault that gave up the field of the mark leaves open who the owner is.
    monkeypatch.setattr(page_fields, "identity_fields", lambda _root: frozenset())
    pages[f"{PEOPLE}/Rowan.md"] = _person("Rowan")
    module, refused = sys.modules["test_recall_parity"], []
    ask = module.engine_recall

    def asked(*args: Any) -> read_engine_client.EngineReply:
        reply = ask(*args)
        if reply.status == "served" and not refused and reply.reply.get("subject_records", {}).get("entries"):
            # Python gives no number while no corpus says which page an identity names.
            with monkeypatch.context() as patched:
                patched.setattr(semantic_contract, "borrow_link_snapshot", lambda *_args, **_options: (None, "cold"))
                refused.append(ask(*args).reason)
            # A registry or a convention that is saved after the frame was built makes its words old.
            with monkeypatch.context() as patched:
                held = read_engine_recall_steady._schema_pages
                patched.setattr(read_engine_recall_steady, "_schema_pages", lambda root: held(root) + (("gone", 1, ""),))
                refused.append(ask(*args).reason)
        return reply

    monkeypatch.setattr(module, "engine_recall", asked)
    with request_scope(owner_principal(surface="mcp")):
        served = same_parts(vault_root, engine, tmp_path, packets, pages, _Owed(vault_root), carried=[_Owed.method])
    assert {packet["owner_page"]["state"] for packet in served} == {"unknown"}
    assert refused == ["citations", "registry_skew"]
    blocks = [packet.get("subject_records", {}) for packet in served]
    entries = [entry for block in blocks for entry in block.get("entries", [])]
    assert {"ready", "omitted"} <= {entry["state"] for entry in entries}
    assert {collection for entry in entries for collection in _LEDGERS if collection in entry["collection"]["ref"]} \
        == {*_LEDGERS}
    tabs = [[entry for entry in block.get("entries", []) if entry["collection"]["title"] == "Tab"] for block in blocks]
    assert tabs[-1][0]["total"]["sum"] == tabs[0][0]["total"]["sum"] + 1_000
    assert any("newest" not in entry for tab in tabs for entry in tab if entry["state"] == "ready"), "no entry was cut"


class _Conversation(list):
    """The recalls of one conversation, each with the token of the packet before it, whole, stale or left out."""

    turn = "What are the Cargo Sled constraints?"

    def __init__(self, seen: list[dict]) -> None:
        super().__init__([self.turn])
        self.seen = seen

    def __iter__(self) -> Iterator[dict[str, Any]]:
        for chars in (500, 900, 2_000, 40_000):
            yield {"turn": self.turn, "max_chars": chars}
        token = self.seen[-1]["packet"]["continuity"]
        yield {"turn": self.turn, "continuity": token}
        for name in (capture_carrier.PACKET_KEY, capture_carrier.SCOPES_KEY):
            stale = working_set_runtime.with_capture_policy(token, "0" * 24, name)
            yield {"turn": self.turn, "continuity": stale}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_caller_gets_each_carried_block_once(vault_root, engine, tmp_path, monkeypatch, packets):  # noqa: F811
    """Catches a policy that is sent again to its holder or never after a change, a block that takes the map's last
    room, and an owner's page that is named although several pages claim to be it."""
    monkeypatch.setenv(prominence._SURFACE_ENV, "claude-ai")
    pages = {f"{PEOPLE}/Rowan {at}.md": _person(f"Rowan {at}", key(at) if at % 2 else None) for at in range(6)}
    # A firm can be the owner. An old page and a concept cannot.
    pages |= {f"{PEOPLE}/Rowan old.md": _person("Rowan old", status="superseded"),
              "Knowledge Base/Entities/Organizations/Rowan Freight.md": _person("Rowan Freight", kind="organization"),
              "Knowledge Base/Entities/Concepts/Rowan drive.md": _person("Rowan drive", kind="concept")}
    decided = _decided(monkeypatch)
    with request_scope(owner_principal(surface="mcp")):
        small, _, _, first, held, *changed = same_parts(
            vault_root, engine, tmp_path, packets, pages, _Conversation(packets))
    assert first["later_turns"] and first["capture_policy"] and not small.keys() & {"capture_policy", "capture_scopes"}
    assert not held.keys() & {"later_turns", "capture_policy", "capture_scopes"}
    assert [sorted(packet.keys() & {"capture_policy", "capture_scopes"}) for packet in changed] == [
        ["capture_policy"], ["capture_scopes"]]
    assert first["owner_page"]["pages_total"] == 7
    # The record of an owner's page holds its bare title, and a line of the map says more.
    owners = {path for path in pages if Path(path).stem not in {"Rowan old", "Rowan drive"}}
    named = [{one["path"] for one in records if one["fragment"] == Path(one["path"]).stem}
             for reply, records in decided if "pages_total" in reply.get("owner_page", {})]
    assert len(owners) == 7 and named and all(owners <= paths for paths in named), "a page that is only counted is decided too"


class _Told(list):
    """The recalls of conversations that last heard of the vocabulary at different moments, in much and in little room."""

    turn = "What are the Cargo Sled constraints?"

    def __init__(self, root: Path) -> None:
        super().__init__([self.turn])
        self.root = root
        self.told: str | None = None
        #: What Python claims, what the engine leaves to claim, and both of each recall.
        self.claimed: set[tuple[str, str | None]] = set()
        self.compared: list[tuple[set, set]] = []

    def _add(self, **described: str) -> str:
        """Save these relations at once, and give what a conversation is told that heard of them all."""
        seen = _call(self.root, "schema_memory", subject="relations", operation="inspect")
        _write(self.root, "schema_memory", subject="relations", operation="save", expected_hash=seen["content_hash"],
               proposal={"upsert": {f"vault.{name}": {"parent": "relates_to", "description": text}
                                    for name, text in described.items()}})
        # The history that says when an entry came is a file, which the service writes after the save.
        with request_scope(owner_principal(surface="mcp")), library_scope():
            for _ in range(300):
                now = read_engine_recall_day.PARTS["vocabulary_delta"](self.root, {})
                if {f"vault.{name}" for name in described} <= {json.loads(one["entry"])["key"] for one in now["added"]}:
                    return f"{now['digest']}@{now['added'][0]['stamp']}"
                time.sleep(0.1)
        raise AssertionError(now)

    def __iter__(self) -> Iterator[dict[str, Any]]:
        first = self._add(moors="Ties up at the quay.", hauls="Pulls \u2603 " + "a heavy load " * 12)
        last = self._add(**{name: f"\"{name}\"" for name in ("winches", "tows", "stows", "lashes")})
        self.claimed.clear()
        # Never told, told of the first save, told of all, and told of an older state of what nothing was added to since.
        for self.told in (None, first, last, f"{'0' * 24}@{last.partition('@')[2]}", "0" * 24):
            yield {"turn": self.turn, "max_chars": 16_000}
        for self.told in (None, first):
            for chars in range(1_000, 6_000, 400):
                yield {"turn": self.turn, "max_chars": chars}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_conversation_hears_of_new_vocabulary_once(vault_root, engine, tmp_path, monkeypatch, packets):  # noqa: F811
    """Catches an entry that a conversation never hears of or hears of twice, a count of the others that is wrong, and a
    block that takes room that the packet does not have."""
    monkeypatch.setenv(prominence._SURFACE_ENV, "claude-ai")
    turns = _Told(vault_root)
    monkeypatch.setattr(due_state, "conversation_session", lambda session=None, **_: "caller:invented")
    monkeypatch.setattr(due_state, "acknowledged", lambda scope, **_: turns.told)

    def claim(scope: str, value: str, *, previous: str | None, **_: Any) -> bool:
        if scope == vocabulary_delta.SCOPE:
            turns.claimed.add((value, previous))
        return True

    monkeypatch.setattr(due_state, "claim", claim)
    # The connector claims after it fitted the reply. That step runs in Python for both engines, and
    # ``tests/test_read_door_recall.py`` checks it. Here the packet as it was released counts.
    held = recall_delivery.held
    monkeypatch.setattr(recall_delivery, "held", lambda _active=True: held(False))
    module = sys.modules["test_recall_parity"]
    ask = module.engine_recall

    def asked(*args: Any) -> read_engine_client.EngineReply:
        reply = ask(*args)
        if reply.status == "served":
            left = {(one["value"], one["previous"]) for one in reply.intents if one["kind"] == "claim"}
            turns.compared.append((turns.claimed, left))
            turns.claimed = set()
        return reply

    monkeypatch.setattr(module, "engine_recall", asked)
    with request_scope(owner_principal(surface="mcp")), library_scope():
        served = same_parts(vault_root, engine, tmp_path, packets, {}, turns)
    blocks = [packet.get("vocabulary_delta", {}) for packet in served]
    assert [(len(block.get("entries", [])), block.get("more")) for block in blocks[:5]] == [
        (5, 1), (4, None), (0, None), (0, None), (5, 1)]
    assert len({len(block.get("entries", [])) for block in blocks[5:]}) > 3, "no packet was too small for every entry"
    # The helper's last recall is the engine's alone.
    compared = turns.compared[:-1]
    assert [theirs for theirs, _ in compared] == [ours for _, ours in compared]


def _promised(title: str, check: str = "", *, ident: str = "", links: tuple[str, ...] = (), kind: str = "insight") -> str:
    """A page, with a prediction whose day has passed when ``check`` names one."""
    head = "".join(f"{line}\n" for line in (f"type: {kind}", kind == "entity" and "entity_type: person",
                                            ident and f"evermatter_id: {ident}", "status: active") if line)
    prose = " ".join(("A trial of the ropes.", *(f"See [[{link}]]." for link in links)))
    owed = f"\n## Prediction\n\n- id: p1\n- check_by: {check}\n\nThe rope of {title} holds.\n" if check else ""
    return (f"---\n{head}created: 2024-01-01\nupdated: 2024-01-01\n---\n\n# {title}\n\n## Summary\n\n{prose}\n{owed}")


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_what_is_due_on_a_reached_page_is_pythons(vault_root, engine, tmp_path, monkeypatch, packets):  # noqa: F811
    """Catches a due item that is named for a page that the turn did not reach, one of a linked page that hides the one of
    the lead itself, and an answer of the worker that is late, missing or old and reads as if nothing were due."""
    notes = "Knowledge Base/Notes/Insights"
    pages = {
        f"{PEOPLE}/Orrin Vale.md": _promised("Orrin Vale", "2025-06-01", ident=key(301), kind="entity"),
        f"{PEOPLE}/Tessa Wren.md": _promised("Tessa Wren", kind="entity"),
        f"{PEOPLE}/Ulla Marsh.md": _promised("Ulla Marsh", ident=key(302), kind="entity"),
        f"{PEOPLE}/Bram Holt.md": _promised("Bram Holt", kind="entity"),
        # The oldest item of all, on a page that no turn reaches.
        f"{notes}/unrelated-rope.md": _promised("Unrelated rope", "2024-02-01"),
        f"{notes}/pier-rope.md": _promised("Pier rope", "2024-03-01", ident=key(303), links=("Orrin Vale", "Tessa Wren")),
        f"{notes}/mast-rope.md": _promised("Mast rope", "2024-05-01", links=("Tessa Wren", "Ulla Marsh")),
    }
    module, seen, refused = sys.modules["test_recall_parity"], {}, {}
    engine_recall, answers = module.engine_recall, read_engine_recall_day.answers
    reasons: list[str | None] = []
    spoilt = {
        "late": lambda told: time.sleep(0.4) or told,
        "no answer": lambda told: told["nothing"],
        "no whole due state": lambda told: told | {"covers": None},
        "a page behind": lambda told: told | {"covers": told["covers"] | {"audit": 0}},
        "a row behind": lambda told: told | {"covers": told["covers"] | {"txn": told["covers"]["txn"] - 1}},
        "another store": lambda told: told | {"covers": told["covers"] | {"store": "invented:1"}},
    }

    def ask(*args: Any) -> read_engine_client.EngineReply:
        reply = engine_recall(*args)
        reasons.append(reply.reason)
        return reply

    def asked(*args: Any) -> read_engine_client.EngineReply:
        reply = ask(*args)
        due = reply.status == "served" and reply.reply.get("relevant_due_refs")
        if due and not refused:
            for name, spoil in spoilt.items():
                monkeypatch.setattr(read_engine_recall_day, "answers", lambda *caller, spoil=spoil: (
                    lambda *question: spoil(answers(*caller)(*question))))
                refused[name] = ask(*args).reason
            monkeypatch.setattr(read_engine_recall_day, "answers", answers)
            # The same connection serves again: what came too late is no reply to the next request.
            reply = ask(*args)
        if due:
            seen[args[2]["turn"]] = {record["path"] for record in reply.records}
        return reply

    monkeypatch.setattr(module, "engine_recall", asked)
    turns = ("What do I know about Orrin Vale?", "What do I know about Tessa Wren?", "What do I know about Ulla Marsh?",
             "Compare Ulla Marsh with Tessa Wren.", "What do I know about Bram Holt?")
    with request_scope(owner_principal(surface="mcp")):
        served = same_parts(vault_root, engine, tmp_path, packets, pages, turns)
    due = [[(item["due_since"], item["anchor"]) for item in packet.get("relevant_due_refs", [])] for packet in served]
    assert [len(items) for items in due] == [1, 1, 1, 1, 0], due
    # An item's reference says nothing of its page, so its day tells which page it is of.
    assert due[0][0][0] == "2025-06-01" and key(301) in due[0][0][1], "the lead's own item goes first"
    assert due[1][0][0] == "2024-03-01" and "Tessa Wren" in due[1][0][1]
    assert due[2][0][0] == "2024-05-01" and key(302) in due[2][0][1]
    # The door decides the release of a reply by the pages that its records name.
    assert f"{PEOPLE}/Orrin Vale.md" in seen[turns[0]] and f"{notes}/pier-rope.md" in seen[turns[1]]
    assert refused == {"late": "due_rows_late", "no answer": "due_rows_late"} | dict.fromkeys(
        ("no whole due state", "a page behind", "a row behind", "another store"), "due_state_behind")
    asks = read_engine_client.probe(engine[1])["asks"]
    # On a busy machine an answer can be late that nobody spoilt, and then the recall is asked again.
    assert (asks["late"], asks["failed"]) == (reasons.count("due_rows_late") - 1, 1)
    assert asks["answered"] <= asks["asked"] - 2
    assert asks["waited_ms"]["longest"] >= 140


def test_a_save_brings_what_is_due_with_it(vault_root, monkeypatch):  # noqa: F811
    """Catches a kind of save that the due state never covers, so that each recall of a page after it goes to Python, and
    a save that reads as covered while what is due with it still waits."""
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})

    def uncovered() -> Any:
        held = due_state_queue.published(vault_root)
        with read.snapshot(vault_root, join_request=False, holder="test") as view:
            now = due_state_queue._read_points(view.connection)  # noqa: SLF001
            changed = view.pages_changed_since(held[1].audit) if held else None
        return None if changed and not changed[1] and held[1].txn >= now.txn else (held and held[1], now, changed)

    async def scenario() -> None:
        behind = {}
        async with serving() as client:
            async def saved(tool: str, **args: Any) -> None:
                await call(client, tool, args)
                for _ in range(100):
                    if (gap := await asyncio.to_thread(uncovered)) is None:
                        return
                    await asyncio.sleep(0.05)
                behind[tool, args.get("operation")] = gap

            await asyncio.to_thread(due_state.reconcile, vault_root)
            await saved("manage_memory", operation="records.create", arguments={
                "manifest_path": VISITS_PATH, "manifest_text": visits(), "why": "Invented"})
            await saved("add_record", collection=VISITS_PATH, why="Invented", item={
                "title": "Lamp check", "begins": "2030-02-10T00:30:00Z", "phase": "booked"})
            [row] = (await call(client, "query_records", {"collection": VISITS_PATH}))["rows"]
            await saved("edit_record", collection=VISITS_PATH, record=row["id"], changes={"phase": "done"}, why="Invented")
            await saved("create_note", title="An invented quay", type="insight", unlinked_reason="standalone",
                        content="The quay is long.\n\n## Observations\n- [finding] The quay is long #quay")
            await saved("save_source", title="An invented manual", content="The quay is long.",
                        source_kind="manual-documentation")
            held = await asyncio.to_thread(_call, vault_root, "schema_memory", subject="relations", operation="inspect")
            await saved("manage_memory", operation="schema.save", arguments={
                "subject": "relations", "why": "Invented", "expected_hash": held["content_hash"],
                "proposal": {"upsert": {"vault.moors": {"parent": "relates_to", "description": "Ties up."}}}})
            assert behind == {}
            apply, applies = due_state_queue._Projection._apply, threading.Event()  # noqa: SLF001
            monkeypatch.setattr(due_state_queue, "_reply_wait", lambda: 0.1)
            monkeypatch.setattr(due_state_queue._Projection, "_apply",  # noqa: SLF001
                                lambda *args: applies.wait(30) and apply(*args))
            await call(client, "create_note", {
                "title": "Another quay", "type": "insight", "unlinked_reason": "standalone",
                "content": "The quay is short.\n\n## Observations\n- [finding] The quay is short #quay"})
            waiting = await asyncio.to_thread(uncovered)
            applies.set()
            assert waiting and waiting[0].audit < waiting[1].audit, waiting

    asyncio.run(scenario())

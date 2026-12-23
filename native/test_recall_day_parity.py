"""The agenda, Records and notices of a recall: Python's own answers, which the engine's port has to give."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import random
import sqlite3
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
    agenda,
    capture_carrier,
    commands,
    prominence,
    read_engine_client,
    read_engine_recall_day,
    structured_collections,
    time_zone_setting,
    working_set_runtime,
    writer_lease,
)
from evermatter.collection_store import capability, date_index, schema
from evermatter.governance.principal import (
    library_scope,
    owner_principal,
    request_scope,
)

pytestmark = pytest.mark.timeout(550)

AGENDA_CASES = Path(__file__).parent / "read-engine/src/recall/day/agenda/cases.json"

#: Zones whose clocks change at midnight, by half an hour, by an odd offset or never, and the vault without one.
_ZONES = ("Europe/Berlin", "America/Santiago", "Australia/Lord_Howe", "Asia/Kathmandu", "Africa/Cairo", None)
_PLAN_DATES = ("", "dated: {due: due_on}\n", "dated:\n  starts: window_start\n  ends: window_end\n  due: due_on\n",
               "dated: {starts: begins_at, ends: ends_at}\n", "dated: {due: due_at}\n")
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
_TITLES = ("Boiler service", "Seed order \u00b7 north field", "Kes \"quick\" \u2603 check", "Harbour works", "")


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
            row.starts, row.ends, row.due = (day.local(*one) for one in row.dates)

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
    texts += [_manifest(len(texts) + at, header, planning=False) for at, header in enumerate(_RECORD_DATES)]
    texts = [texts[at] for at in sorted(pick.sample(range(30), 14))] + texts[30:]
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
        caps = sorted({0, pick.randrange(300, 900), pick.randrange(900, 3_000), 100_000}, reverse=True)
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
    found = agenda_cases(monkeypatch, tmp_path, seed=101, count=10)
    assert json.loads(AGENDA_CASES.read_text("utf-8")) == json.loads(json.dumps(found))


PEOPLE = "Knowledge Base/Entities/People"


def _person(name: str, ident: str | None = None, *, kind: str = "person", status: str = "active") -> str:
    """A page that carries the owner's mark."""
    known = f"evermatter_id: {ident}\n" if ident else ""
    return (f"---\ntype: entity\nentity_type: {kind}\nstatus: {status}\nself: true\n{known}---\n\n# {name}\n\n"
            f"## Summary\n\n{name}.\n")


GARAGE = key(90)
NOTICES = key(91)
_FOLLOW = "{owner: who, deferred_until: snooze_until, deferral_note: snooze_note, vault_owner: [me]}"
_FIELDS = ("    who: {type: enum, enum: [me, programme]}\n    snooze_until: {type: date}\n"
           "    snooze_note: {type: string}\n")


def _write(root: Path, command: str, **args: Any) -> None:
    """Run one write as the owner, through the running service's writer."""
    [found] = (one for one in commands.PRODUCT_COMMANDS if one.name == command)
    with request_scope(owner_principal(surface="mcp")), library_scope():
        reply = writer_lease.invoke_command(found, root, why="An invented day", **args)
    assert not reply.get("error"), reply


def _dated_collections(root: Path) -> None:
    """Two plans and two Records collections, with rows on each side of every day that the agenda asks about."""
    garage = followed(dated_plan(), _FOLLOW, _FIELDS).replace(CID, GARAGE).replace("title: Work\n", "title: Garage\n")
    # A Records collection whose rows show under their natural key, since it names no label.
    notices = visits().replace(VISITS, NOTICES).replace("title: Visits", "title: Notices \u2603").replace(
        "dated: {starts: begins, ends: finishes, state: phase, closed_states: [cancelled]}", "dated: {due: finishes}")
    paths = {collection: path.replace(folder, name) for collection, path, folder, name in (
        (CID, manifest_path("planning"), "", ""), (GARAGE, manifest_path("planning"), "/Work/", "/Garage/"),
        (VISITS, VISITS_PATH, "", ""), (NOTICES, VISITS_PATH, "/Visits/", "/Notices/"))}
    for collection, text in {CID: dated_plan(), GARAGE: garage, VISITS: visits(), NOTICES: notices}.items():
        command = "plan_memory" if collection in (CID, GARAGE) else "record_memory"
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
    served = same_parts(vault_root, engine, tmp_path, packets, owner, moments)
    made = [packet["agenda"] for packet in served]
    assert all(block["counts"]["today"] for block in made), "the agenda had nothing to show"
    assert made[-1]["counts"]["today"] == made[0]["counts"]["today"] + 1, "the write did not reach the last recall"
    assert {packet["owner_page"]["state"] for packet in served} == {"identified"}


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
    probe = read_engine_client.probe

    def without_map(binary: Path) -> dict[str, Any]:
        """The engine's map refuses a caller's token, so Python's own map and slice stand in for it here."""
        report = probe(binary)
        report["recall"]["missing"] += [name for name in ("map", "turn_slice") if name not in report["recall"]["missing"]]
        return report

    monkeypatch.setattr(read_engine_client, "probe", without_map)
    pages = {f"{PEOPLE}/Rowan {at}.md": _person(f"Rowan {at}", key(at) if at % 2 else None) for at in range(6)}
    # A firm can be the owner. An old page and a concept cannot.
    pages |= {f"{PEOPLE}/Rowan old.md": _person("Rowan old", status="superseded"),
              "Knowledge Base/Entities/Organizations/Rowan Freight.md": _person("Rowan Freight", kind="organization"),
              "Knowledge Base/Entities/Concepts/Rowan drive.md": _person("Rowan drive", kind="concept")}
    with request_scope(owner_principal(surface="mcp")):
        small, _, _, first, held, *changed = same_parts(
            vault_root, engine, tmp_path, packets, pages, _Conversation(packets))
    assert first["later_turns"] and first["capture_policy"] and not small.keys() & {"capture_policy", "capture_scopes"}
    assert not held.keys() & {"later_turns", "capture_policy", "capture_scopes"}
    assert [sorted(packet.keys() & {"capture_policy", "capture_scopes"}) for packet in changed] == [
        ["capture_policy"], ["capture_scopes"]]
    assert first["owner_page"]["pages_total"] == 7

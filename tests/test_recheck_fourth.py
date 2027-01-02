"""Fourth set of independent probes: which of two lists leads when as many rows of both agree. All invented.

`first` puts one collection before the others in the search, as SQLite does when its random id sorts first.
"""

from __future__ import annotations

import json
from contextlib import closing

import pytest
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_recheck_more import kept_narrow, tell
from test_recheck_parts import as_csv, confirmed, named, sheet, target, titles, values  # noqa: F401
from test_records_preview_served import finished, keep_whole, preview, refresh, saved, send

from evermatter.collection_store import connection, import_draft

SUBJECTS = [(json.dumps, "json", 300, "plot_name"), (as_csv, "csv", 270, "tram_stop"), (json.dumps, "json", 560, "star_name")]


def first(monkeypatch, *leaders):
    real = import_draft._counts

    def counts(writer, cids, keys):
        found = real(writer, cids, keys)
        return {cid: found[cid] for cid in sorted(found, key=lambda cid: (cid not in leaders, cid))}

    monkeypatch.setattr(import_draft, "_counts", counts)


def state(root, parts, newer):
    """Cells of `parts` that differ from the newer file, and how often a column is kept."""
    kept, stale = {}, 0
    want = {str(row["id"]): {name: str(value) for name, value in row.items()} for row in newer}
    for cid in parts:
        rows = list(values(root, cid).values())
        for name in {name for row in rows for name in row}:
            kept.setdefault(name, []).append(cid)
        stale += sum(str(value) != want[str(row["id"])].get(name) for row in rows for name, value in row.items())
    return stale, sum(len(holders) > 1 for name, holders in kept.items() if name != "id")


@pytest.mark.parametrize("write,ending,columns,shared", SUBJECTS, ids=["plots", "trams", "stars"])
def test_fourth_the_narrow_list_leads_beside_the_whole_one(service, monkeypatch, write, ending, columns, shared):
    root = service.root
    path = saved(root, f"field.{ending}", write(sheet(columns, "e", range(1, 9), "", shared)))
    few = kept_narrow(root, preview(root, path)["draft"], 5)
    whole = list(keep_whole(root, send(root, preview(root, path)["draft"]["own_collection"])["draft"]))
    newer = sheet(columns, "e", range(1, 9), "+", shared)
    first(monkeypatch, few)
    reply = preview(root, saved(root, f"field-2.{ending}", write(newer)))
    draft = reply["draft"]
    agreement = {title: entry["agreement"] for entry in reply["collections"]["listed"] for title in [entry["title"]]}
    for call in named(draft):
        refresh(root, call)
    offered = draft.get("extension") or draft.get("further_collection")
    made = send(root, offered)["draft"] if offered else None
    tell(reached=titles(root, [target(call) for call in named(draft)]), few=titles(root, [few]), whole=titles(root, whole),
         offers=sorted({"extension", "further_collection"} & set(draft)), fields_drafted=len(made["fields"]) if made else 0,
         stale_cells_and_columns_kept_twice=state(root, whole, newer), next=draft["next"],
         rows_agreeing={title: one["agreeing"] for title, one in agreement.items()})


@pytest.mark.parametrize("write,ending,columns,shared", SUBJECTS, ids=["plots", "trams", "stars"])
def test_fourth_another_persons_list_that_shares_one_column_leads(service, monkeypatch, write, ending, columns, shared):
    root = service.root
    mine = list(keep_whole(root, preview(root, saved(root, f"mine.{ending}", write(
        sheet(columns, "m", range(1, 9), "", shared))), draft="create")["draft"]))
    theirs = list(keep_whole(root, preview(root, saved(root, f"theirs.{ending}", write(
        sheet(columns, "t", range(1, 9), "", shared))), draft="create")["draft"]))
    first(monkeypatch, theirs[0])
    draft = preview(root, saved(root, f"mine-2.{ending}", write(sheet(columns, "m", range(1, 9), "+", shared))))["draft"]
    tell(mine=titles(root, mine), theirs=titles(root, theirs),
         first_call=titles(root, [target(named(draft)[0])]), calls=len(named(draft)), next=draft["next"][:700])


@pytest.mark.parametrize("leader", [0, 1, 2])
def test_fourth_a_wrong_refresh_before_the_right_ones(service, monkeypatch, leader):
    """One part of the other list took this file by mistake, before the right parts did; it was then put right."""
    root = service.root
    one = list(keep_whole(root, preview(root, saved(root, "east.json", json.dumps(sheet(300, "e", range(1, 9), ""))), draft="create")["draft"]))
    two = list(keep_whole(root, preview(root, saved(root, "west.json", json.dumps(sheet(300, "w", range(1, 9), ""))), draft="create")["draft"]))
    first(monkeypatch, one[leader])
    east2 = saved(root, "east-2.json", json.dumps(sheet(300, "e", range(1, 10), "+")))
    calls = {target(call): call for call in named(preview(root, east2)["draft"])}
    assert set(calls) == set(one)
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        name, = {json.loads(row[0])["mapping"].get("saved") for row in reader.execute(
            "SELECT binding_json FROM import_jobs WHERE collection_id=?", (two[1],))}

    def take(path):
        finished(root, {"tool": "record_memory", "args": {"action": "import", "collection": two[1], "import_request": {
            "mode": "start", "source_ref": path, "mapping": name}}})

    take(east2)
    for cid in one:
        refresh(root, calls[cid])
    take(saved(root, "west-2.json", json.dumps(sheet(300, "w", range(1, 10), "+"))))
    draft = preview(root, saved(root, "east-3.json", json.dumps(sheet(300, "e", range(1, 11), "*"))))["draft"]
    reached = [target(call) for call in named(draft)]
    assert sorted(reached) == sorted(one), (titles(root, one), titles(root, two), titles(root, reached), draft["next"])

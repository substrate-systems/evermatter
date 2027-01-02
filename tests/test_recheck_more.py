"""Second set of independent probes. Each prints what it found; every name and value is invented."""

from __future__ import annotations

import json
from contextlib import closing

import pytest
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_recheck_parts import (  # noqa: F401 - the fixture, by name
    as_csv,
    confirmed,
    named,
    sheet,
    target,
    title_of,
    titles,
    values,
)
from test_records_preview_served import finished, keep_whole, kept_from, preview, refresh, saved, send

from evermatter import automatic_collection
from evermatter import vault as vault_module
from evermatter.collection_store import connection


def tell(**found):
    pytest.fail("MEASURED " + json.dumps(found), pytrace=False)


def kept_narrow(root, draft, fields):
    """Keep only the key and the first `fields` other columns, as an agent trims a draft or an older limit cuts it."""
    arguments = draft["create"]["args"].get("arguments") or draft["create"]["args"]
    front = vault_module.parse_frontmatter(arguments["manifest_text"], strict=True)[0]
    chosen = list(front["item_schema"]["fields"])[: fields + 1]
    front["item_schema"]["fields"] = {name: front["item_schema"]["fields"][name] for name in chosen}
    for spec in front[automatic_collection.IMPORTS_KEY].values():
        spec["mapping"]["fields"] = {name: entry for name, entry in spec["mapping"]["fields"].items() if name in chosen}
    arguments["manifest_text"] = automatic_collection.manifest_text(front)
    return kept_from(root, draft)


@pytest.mark.parametrize("write,ending,columns,narrow", [
    (json.dumps, "json", 300, 5), (as_csv, "csv", 300, 63), (json.dumps, "json", 200, 20)], ids=["survey", "sensors", "census"])
def test_more_a_few_columns_first_and_all_of_them_later(service, write, ending, columns, narrow):
    root = service.root
    table = sheet(columns, "e", range(1, 9), "")
    path = saved(root, f"field.{ending}", write(table))
    few = kept_narrow(root, preview(root, path)["draft"], narrow)
    whole = list(keep_whole(root, send(root, preview(root, path)["draft"]["own_collection"])["draft"]))
    newer = sheet(columns, "e", range(1, 10), "+")
    reply = preview(root, saved(root, f"field-2.{ending}", write(newer)))
    draft = reply["draft"]
    reached = [target(call) for call in named(draft)]
    for call in named(draft):
        refresh(root, call)
    added = []
    if "extension" in draft:
        revise = send(root, draft["extension"])["draft"]
        send(root, revise["revise"])
        finished(root, revise["start"])
        added.append(len(revise["added_fields"]))
        step = revise["left_out"].get("keep_the_rest")
    else:
        step = draft.get("further_collection")
    while step is not None:
        made = send(root, step)["draft"]
        kept_from(root, made)
        added.append(len(made["fields"]) - 1)
        step = made["left_out"].get("keep_the_rest")
    column = f"a{columns - columns % 5 - 5:03d}"
    held = {}
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        every = [cid for cid, in reader.execute("SELECT collection_id FROM collections")]
    for cid in every:
        try:
            row = next(row for row in values(root, cid).values() if row.get("id") == 1 and column in row)
        except StopIteration:
            continue
        held[title_of(root, cid)] = row[column]
    tell(few=title_of(root, few), whole=titles(root, whole), reached=titles(root, reached), columns_kept_again=added,
         one_cell_now={column: held}, says=draft["next"])


def test_more_the_other_copy_is_named_in_part(service):
    root, table = service.root, sheet(300, "e", range(1, 9), "")
    path = saved(root, "field.json", json.dumps(table))
    one = list(keep_whole(root, preview(root, path)["draft"]))
    two = list(keep_whole(root, send(root, preview(root, path)["draft"]["own_collection"])["draft"]))
    reply = preview(root, saved(root, "field-2.json", json.dumps(sheet(300, "e", range(1, 10), "+"))))
    draft, listed = reply["draft"], reply["collections"]["listed"]
    reached = {target(call) for call in named(draft)}
    other = two if reached == set(one) else one
    for entry in listed:
        if entry["collection_id"] in other:
            refresh(root, entry["refresh"][0]["preview"])
    tell(reached=titles(root, reached), other=titles(root, other), listed=[entry["title"] for entry in listed],
         more=reply["collections"]["more"], rows_after={title_of(root, cid): len(values(root, cid)) for cid in other},
         says=draft["next"])


def test_more_a_list_of_the_older_limit_is_extended_and_kept_once(service):
    root, table = service.root, sheet(300, "e", range(1, 9), "")
    path = saved(root, "field.json", json.dumps(table))
    first = kept_narrow(root, preview(root, path)["draft"], 63)
    revise = send(root, preview(root, path)["draft"]["extension"])["draft"]
    send(root, revise["revise"])
    finished(root, revise["start"])
    members, step = [first], revise["left_out"].get("keep_the_rest")
    while step is not None:
        made = send(root, step)["draft"]
        members.append(kept_from(root, made))
        step = made["left_out"].get("keep_the_rest")
    newer = sheet(300, "e", range(1, 10), "+")
    draft = preview(root, saved(root, "field-2.json", json.dumps(newer)))["draft"]
    for call in named(draft):
        refresh(root, call)
    joined = {}
    for cid in members:
        for row in values(root, cid).values():
            joined.setdefault(row["id"], {}).update(row)
    assert joined == {row["id"]: row for row in newer} and {target(call) for call in named(draft)} == set(members), draft["next"]


def test_more_what_a_draft_of_a_thousand_columns_says_of_the_limit(service):
    draft = preview(service.root, saved(service.root, "field.json", json.dumps(sheet(1500, "e", range(1, 4), ""))))["draft"]
    tell(says=draft["next"], beyond=draft["left_out"]["beyond_says"], offers="keep_the_rest" in draft["left_out"])

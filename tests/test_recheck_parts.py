"""Independent probes of previews of wide and shared lists. Every name and value here is invented."""

from __future__ import annotations

import csv
import io
import json
from contextlib import closing

import pytest
import test_records_preview_served as served
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_records_preview_served import finished, keep_whole, kept_from, preview, refresh, saved, send

from evermatter.collection_store import connection, import_draft, typed_storage


@pytest.fixture(autouse=True)
def confirmed(monkeypatch):
    """The person confirmed each create, so the day's bound on unasked creations does not apply."""
    real = served.served_call
    monkeypatch.setattr(served, "served_call", lambda root, tool, **arguments: real(
        root, tool, **{name: value for name, value in arguments.items() if name != "automatic"}))


def as_csv(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def values(root, cid):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return dict(typed_storage.collection_values(reader, cid))


def target(route):
    return (route["args"].get("arguments") or route["args"])["collection"]


def named(draft):
    return [draft["refresh"], *(one["preview"] for one in draft.get("further_refreshes", ()))] if "refresh" in draft else []


def titles(root, cids):
    return [title_of(root, cid) for cid in cids]


def title_of(root, cid):
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        text, = reader.execute("SELECT m.manifest_text FROM collections c JOIN collection_manifests m ON "
                               "m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version "
                               "WHERE c.collection_id=?", (cid,)).fetchone()
    return next(line.split(":", 1)[1].strip() for line in text.splitlines() if line.startswith("title:"))


def rings(numbers, measure, note):
    return [{"ring": n, "species": f"Species {n}", "wing": measure(n), "remark": note(n)} for n in numbers]


def engines(numbers, measure, note):
    return [{"engine": f"E-{n}", "class_name": f"Class {n} tank", "axles": measure(n), "livery": note(n)} for n in numbers]


def jars(numbers, measure, note):
    return [{"jar": n, "label": f"Jar {n} on the shelf", "grams": measure(n), "smell": note(n)} for n in numbers]


SUBJECTS = [(as_csv, rings, "csv", "remark"), (json.dumps, engines, "json", "livery"), (as_csv, jars, "csv", "smell")]
NAMES = ["rings", "engines", "jars"]


@pytest.mark.parametrize("write,rows,ending,extra", SUBJECTS, ids=NAMES)
def test_probe_two_people_one_kind(service, write, rows, ending, extra):
    """Every call that `next` names goes to the one person's list, and the other person's rows stay."""
    root = service.root
    empty = "" if write is as_csv else None
    one = rows(range(1, 15), lambda n: n + 2, lambda n: empty)
    two = rows(range(3, 15), lambda n: n + 40, lambda n: f"second person {n}")
    first = kept_from(root, preview(root, saved(root, f"north.{ending}", write(one)), draft="create")["draft"])
    second = kept_from(root, preview(root, saved(root, f"south.{ending}", write(two)), draft="create")["draft"])
    before = values(root, second)
    newer = rows(range(1, 16), lambda n: n + 3, lambda n: f"first person {n}")
    draft = preview(root, saved(root, f"north-2.{ending}", write(newer)))["draft"]
    for call in named(draft):
        refresh(root, call)
    offered = "extension" in draft
    if offered:
        revise = send(root, draft["extension"])["draft"]
        send(root, revise["revise"])
        finished(root, revise["start"])
    got = sorted(json.dumps(row, sort_keys=True) for row in values(root, first).values())
    want = sorted(json.dumps(row, sort_keys=True) for row in newer)
    assert (values(root, second) == before, got == want, offered) == (True, True, True), draft["next"]


@pytest.mark.parametrize("write,rows,ending,extra", SUBJECTS, ids=NAMES)
def test_probe_the_other_list_holds_more_of_the_ids(service, write, rows, ending, extra):
    """The other person's longer list leads the reply; `next` must then name the right list too."""
    root = service.root
    one = rows(range(1, 9), lambda n: n + 2, lambda n: f"a {n}")
    two = rows(range(1, 30), lambda n: n + 40, lambda n: f"b {n}")
    first = kept_from(root, preview(root, saved(root, f"north.{ending}", write(one)), draft="create")["draft"])
    second = kept_from(root, preview(root, saved(root, f"south.{ending}", write(two)), draft="create")["draft"])
    newer = rows(range(1, 16), lambda n: n + 3, lambda n: f"a {n}")
    draft = preview(root, saved(root, f"north-2.{ending}", write(newer)))["draft"]
    lead = title_of(root, target(named(draft)[0]))
    assert [target(call) for call in named(draft)] == [first] or "north holds such rows too" in draft["next"], (
        lead, second, draft["next"])


def sheet(columns, people, rows, mark, shared="s1"):
    """A wide table: an id, one column that both people share, and answers that differ by person and version."""
    return [{"id": n, shared: f"Plot {n}", **{f"a{i:03d}": f"{i}/{n}/{people}{mark if i % 5 == 0 else ''}"
                                             for i in range(2, columns)}} for n in rows]


def test_probe_two_people_wide_lists_of_one_kind(service):
    root = service.root
    one = keep_whole(root, preview(root, saved(root, "east.json", json.dumps(sheet(300, "e", range(1, 9), ""))), draft="create")["draft"])
    two = keep_whole(root, preview(root, saved(root, "west.json", json.dumps(sheet(300, "w", range(1, 9), ""))), draft="create")["draft"])
    before = {cid: values(root, cid) for cid in two}
    draft = preview(root, saved(root, "east-2.json", json.dumps(sheet(300, "e", range(1, 10), "+"))))["draft"]
    reached = {target(call) for call in named(draft)}
    for call in named(draft):
        refresh(root, call)
    assert (reached == set(one), {cid: values(root, cid) for cid in two} == before, "extension" in draft,
            "further_collection" in draft) == (True, True, False, False), (len(named(draft)), draft["next"])


def test_probe_the_parts_of_the_separate_set_are_all_named_or_listed(service):
    """Two whole copies of a wide file: whichever leads, the calls of every part of the other one must be in the reply."""
    root, table = service.root, sheet(300, "e", range(1, 9), "")
    path = saved(root, "east.json", json.dumps(table))
    one = keep_whole(root, preview(root, path)["draft"])
    two = keep_whole(root, send(root, preview(root, path)["draft"]["own_collection"])["draft"])
    assert len(one) == len(two) == 3
    reply = preview(root, saved(root, "east-2.json", json.dumps(sheet(300, "e", range(1, 10), "+"))))
    draft = reply["draft"]
    reached = {target(call) for call in named(draft)}
    other = set(two) if reached == set(one) else set(one)
    listed = {entry["collection_id"] for entry in reply["collections"]["listed"]}
    missing = other - listed
    unnamed = [title for title in titles(root, other) if title not in draft["next"]]
    assert (reached in (set(one), set(two)), len(missing), unnamed) == (True, 0, []), (
        titles(root, listed), reply["collections"]["more"], draft["next"])


@pytest.mark.parametrize("columns", [300, 200])
def test_probe_a_whole_copy_after_a_part_copy(service, columns):
    """Only the first part was kept at first; then a whole set on request. A newer export must reach the whole set."""
    root, table = service.root, sheet(columns, "e", range(1, 9), "")
    path = saved(root, "east.json", json.dumps(table))
    part = kept_from(root, preview(root, path)["draft"])
    whole = keep_whole(root, send(root, preview(root, path)["draft"]["own_collection"])["draft"])
    newer = sheet(columns, "e", range(1, 10), "+")
    draft = preview(root, saved(root, "east-2.json", json.dumps(newer)))["draft"]
    reached = [target(call) for call in named(draft)]
    for call in named(draft):
        refresh(root, call)
    again = []
    step = draft.get("further_collection") or draft.get("extension")
    if step is not None:
        made = send(root, step)["draft"]
        again = sorted(made.get("fields") or made.get("added_fields"))
    stale = [title_of(root, cid) for cid in whole if len(values(root, cid)) != len(newer)]
    assert (set(reached) == set(whole) or reached == [part], stale, len(again)) == (True, [], 0), (
        titles(root, [part]), titles(root, whole), titles(root, reached), "offered again:", len(again), draft["next"])


def test_probe_a_mixed_column_beside_a_full_collection(service):
    """A column of numbers and words fits no field, so no call may promise to keep it."""
    root = service.root
    table = [{**row, "mood": n if n % 2 else f"word {n}"} for n, row in enumerate(sheet(128, "e", range(1, 9), ""))]
    first = preview(root, saved(root, "east.json", json.dumps(table)))["draft"]
    assert len(first["fields"]) == 128 and first["left_out"]["mixed_types"] == ["mood"]
    kept_from(root, first)
    draft = preview(root, saved(root, "east-2.json", json.dumps(table + [{**table[0], "id": 99, "s1": "Plot 99"}])))["draft"]
    for call in named(draft):
        refresh(root, call)
    made = send(root, draft["further_collection"])["draft"] if "further_collection" in draft else None
    assert made is None or len(made["fields"]) > 1, (sorted(made["fields"]), made["left_out"], made["next"], draft["next"])


def test_probe_a_further_collection_sent_before_the_refresh(service):
    root, table = service.root, sheet(128, "e", range(1, 9), "")
    kept_from(root, preview(root, saved(root, "east.json", json.dumps(table)))["draft"])
    newer = [dict([*list(row.items())[:60], ("extra", f"x{row['id']}"), *list(row.items())[60:]]) for row in table]
    draft = preview(root, saved(root, "east-2.json", json.dumps(newer)))["draft"]
    made = send(root, draft["further_collection"])["draft"]
    assert sorted(made["fields"]) == ["extra", "id"], (len(made["fields"]), draft["next"])


def test_probe_a_wrong_refresh_that_was_put_right_joins_nobody(service, monkeypatch):
    """One part of the other person's list took this file once, by mistake. Later exports must not go there again."""
    root = service.root
    one = keep_whole(root, preview(root, saved(root, "east.json", json.dumps(sheet(300, "e", range(1, 9), ""))), draft="create")["draft"])
    two = keep_whole(root, preview(root, saved(root, "west.json", json.dumps(sheet(300, "w", range(1, 9), ""))), draft="create")["draft"])
    east2 = saved(root, "east-2.json", json.dumps(sheet(300, "e", range(1, 10), "+")))
    calls = named(preview(root, east2)["draft"])
    wrong = list(two)[1]
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        name, = {json.loads(row[0])["mapping"].get("saved") for row in reader.execute(
            "SELECT binding_json FROM import_jobs WHERE collection_id=?", (wrong,))}
    start = {"tool": "record_memory", "args": {"action": "import", "collection": wrong, "import_request": {
        "mode": "start", "source_ref": east2, "mapping": name}}}
    finished(root, start)
    for call in sorted(calls, key=lambda call: list(one).index(target(call))):
        refresh(root, call)
    # The other person's own file again, so the rows are right.
    west2 = saved(root, "west-2.json", json.dumps(sheet(300, "w", range(1, 10), "+")))
    finished(root, {**start, "args": {**start["args"], "import_request": {
        "mode": "start", "source_ref": west2, "mapping": name}}})
    found = {}
    real = import_draft._ImportJobs.siblings

    def every(self, cid):
        if not found:
            found.update({part: list(real(self, part)) for part in self._keyed})
        return real(self, cid)

    monkeypatch.setattr(import_draft._ImportJobs, "siblings", every)
    draft = preview(root, saved(root, "east-3.json", json.dumps(sheet(300, "e", range(1, 11), "*"))))["draft"]
    reached = {target(call) for call in named(draft)}
    wrongly = {title_of(root, part): titles(root, found[part]) for part in (*one, *two)
               if set(found[part]) - set(one if part in one else two)}
    assert reached == set(one) and not wrongly, ("joined wrongly:", wrongly, "named:", titles(root, reached), draft["next"])

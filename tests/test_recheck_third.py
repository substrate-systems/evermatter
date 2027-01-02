"""Third set of independent probes: lists in several parts, and the time of the search beside many jobs. All invented."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing

import pytest
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_recheck_more import kept_narrow, tell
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
from test_records_preview_served import keep_whole, kept_from, preview, refresh, saved, send

from evermatter.collection_store import connection, import_draft, schema


@pytest.mark.parametrize("write,ending,columns,shared", [
    (json.dumps, "json", 300, "plot_name"), (as_csv, "csv", 270, "tram_stop"), (json.dumps, "json", 560, "star_name"),
], ids=["plots", "trams", "stars"])
def test_third_the_other_persons_wide_list_leads_and_the_right_one_is_named_whole(service, write, ending, columns, shared):
    """The longer list of somebody else leads. The reply must hold the calls of every part of the right list."""
    root = service.root
    mine = list(keep_whole(root, preview(root, saved(root, f"mine.{ending}", write(
        sheet(columns, "m", range(1, 7), "", shared))), draft="create")["draft"]))
    theirs = list(keep_whole(root, preview(root, saved(root, f"theirs.{ending}", write(
        sheet(columns, "t", range(1, 25), "", shared))), draft="create")["draft"]))
    before = {cid: values(root, cid) for cid in theirs}
    newer = sheet(columns, "m", range(1, 13), "+", shared)
    reply = preview(root, saved(root, f"mine-2.{ending}", write(newer)))
    draft, listed = reply["draft"], {entry["collection_id"]: entry for entry in reply["collections"]["listed"]}
    reached = [target(call) for call in named(draft)]
    missing = [title_of(root, cid) for cid in mine if cid not in listed or not listed[cid]["refresh"]]
    unnamed = [title for title in titles(root, mine) if title not in draft["next"]]
    for cid in mine:
        if cid in listed and listed[cid]["refresh"]:
            refresh(root, listed[cid]["refresh"][0]["preview"])
    whole = {}
    for cid in mine:
        for row in values(root, cid).values():
            whole.setdefault(row["id"], {}).update(row)
    good = [str(whole.get(row["id"])) == str(row) or {k: str(v) for k, v in whole.get(row["id"], {}).items()}
            == {k: str(v) for k, v in row.items()} for row in newer]
    assert (missing, unnamed, all(good), {cid: values(root, cid) for cid in theirs} == before) == ([], [], True, True), (
        "led by", titles(root, reached), reply["collections"]["partial"], draft["next"])


@pytest.mark.parametrize("columns", [300, 200])
def test_third_a_narrow_list_between_two_parts_of_a_whole_copy(service, columns):
    """The day's limit stops a whole copy, a short list is made from the same file, and the whole copy goes on."""
    root = service.root
    path = saved(root, "field.json", json.dumps(sheet(columns, "e", range(1, 9), "")))
    first = preview(root, path)["draft"]
    whole = [kept_from(root, first)]
    few = kept_narrow(root, send(root, preview(root, path)["draft"]["own_collection"])["draft"], 5)
    step = first["left_out"]["keep_the_rest"]
    while step is not None:
        made = send(root, step)["draft"]
        whole.append(kept_from(root, made))
        step = made["left_out"].get("keep_the_rest")
    draft = preview(root, saved(root, "field-2.json", json.dumps(sheet(columns, "e", range(1, 10), "+"))))["draft"]
    reached = {target(call) for call in named(draft)}
    assert reached in (set(whole), {few}) and "further_collection" not in draft, (
        "whole", titles(root, whole), "few", title_of(root, few), "reached", titles(root, reached), draft["next"])


def test_third_a_part_whose_values_all_changed_still_has_its_call(service):
    """Two whole copies; in one part no shared value is the same any more, so its rows agree with nothing."""
    root = service.root
    path = saved(root, "field.json", json.dumps(sheet(300, "e", range(1, 9), "")))
    one = list(keep_whole(root, preview(root, path)["draft"]))
    two = list(keep_whole(root, send(root, preview(root, path)["draft"]["own_collection"])["draft"]))
    newer = [{name: f"{value} new" if name.startswith("a") and int(name[1:]) > 127 else value for name, value in row.items()}
             for row in sheet(300, "e", range(1, 10), "")]
    reply = preview(root, saved(root, "field-2.json", json.dumps(newer)))
    reached = {target(call) for call in named(reply["draft"])}
    other = two if reached == set(one) else one
    listed = {entry["collection_id"]: entry for entry in reply["collections"]["listed"]}
    without = {title_of(root, cid): listed[cid]["text"] if cid in listed else "not listed" for cid in other
               if cid not in listed or not listed[cid]["refresh"]}
    assert reached in (set(one), set(two)) and not without, (without, titles(root, reached), reply["draft"]["next"])


class Aside:
    """The real writer, but a statement on import jobs goes to the copy of the jobs."""

    def __init__(self, writer, jobs) -> None:
        self._real, self._jobs = writer, jobs

    @property
    def connection(self):
        return self

    def execute(self, statement, parameters=()):
        return (self._jobs if "import_jobs" in statement else self._real.connection).execute(statement, parameters)

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.mark.timeout(1500)
def test_third_time_of_a_served_preview_beside_many_jobs(service, tmp_path, monkeypatch):
    root = service.root

    def table(mark):
        return [{"id": n, "name": f"Station {n}", **{f"field_{i}": f"{i}/{n}{mark if i % 3 == 0 else ''}" for i in range(38)}}
                for n in range(1, 200)]

    path = saved(root, "stations.json", json.dumps(table("")))
    owner = kept_from(root, preview(root, path)["draft"])
    newer = saved(root, "stations-2.json", json.dumps(table("+")))
    store = connection.store_path(root)
    with closing(connection.open_reader(store)) as reader:
        ddl = [tuple(row) for row in reader.execute(
            "SELECT name, sql FROM sqlite_master WHERE tbl_name='import_jobs' AND type IN ('table', 'index') AND sql IS NOT NULL")]
        columns = [row[1] for row in reader.execute("PRAGMA table_info(import_jobs)")]
        rows = [tuple(row) for row in reader.execute("SELECT * FROM import_jobs")]
    new = {"import_jobs_by_collection", "import_jobs_by_file"}
    assert new <= {name for name, _sql in ddl}
    sample = dict(zip(columns, rows[0], strict=True))
    binding = json.loads(sample["binding_json"])
    real = import_draft._ImportJobs.__init__
    found = {}
    for label, total, own, one_file in (
            ("none", 0, 0, False), ("10,000, 2,000 own", 10_000, 2_000, False), ("30,000, 6,000 own", 30_000, 6_000, False),
            ("30,000, 10 lists of the same files", 30_000, 3_000, None), ("30,000 of one file", 30_000, 6_000, True)):
        db = sqlite3.connect(tmp_path / f"{len(found)}.db", check_same_thread=False)
        for name, statement in ddl:
            if name not in new:
                db.execute(statement)
        marks = ",".join("?" * len(columns))
        db.executemany(f"INSERT INTO import_jobs VALUES ({marks})", rows)

        def more():
            for number in range(total):
                file = 0 if one_file else number // 10 if one_file is None else number
                cid = owner if (number % 10 == 0 if one_file is None else number < own) else f"other-{number % (10 if one_file is None else 60)}"
                row = {**sample, "job_id": f"x{number:031x}", "identity": f"i{number}", "created_at": f"2030-01-01T{number:012d}",
                       "collection_id": cid,
                       "binding_json": json.dumps({**binding, "source": {**binding["source"], "sha256": f"{file:064x}"}})}
                yield tuple(row[name] for name in columns)

        db.executemany(f"INSERT INTO import_jobs VALUES ({marks})", more())
        db.commit()
        start = time.perf_counter()
        for statement in schema.IMPORT_JOB_INDEXES:
            db.execute(statement)
        db.commit()
        built = round(time.perf_counter() - start, 2)
        monkeypatch.setattr(import_draft._ImportJobs, "__init__", lambda self, writer, *rest, db=db: real(self, Aside(writer, db), *rest))
        taken = []
        for _ in range(3):
            start = time.perf_counter()
            reply = preview(root, newer)
            taken.append(round(time.perf_counter() - start, 2))
            assert [target(call) for call in named(reply["draft"])] == [owner]
        monkeypatch.setattr(import_draft._ImportJobs, "__init__", real)
        db.close()
        found[label] = {"preview_s": taken, "indexes_built_s": built}
    tell(**found)

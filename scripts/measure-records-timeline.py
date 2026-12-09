#!/usr/bin/env python3
"""Latency of Records timeline writes, reads, index builds and imports on an invented equipment collection.

Diagnosis harness for record-value-timeline 1.1, not a gate. Each run is a fresh child process with a temp
vault and state root. It creates an invented equipment collection in the store and writes ``--rows`` rows
through the real bulk upsert. The typed run uses a summary collection, which the store creates typed. The
JSON run uses a collection with one view file per row, which keeps the JSON encoding. Each run reports the
encoding the store holds.

Each row gets 5 to 20 versions, about 10 on average, each with a stated effective time. A 40-value
`location` field changes in about half the versions. A 4-value `status` field changes in about a third of
them and is skewed toward one value; the run reports the share of status spans that value holds.
About 1% of rows then gain a past point and 0.5% a correction, through the real edit.

Every case records wall time, the invoking thread's CPU time, the SQL statement count and the outcome:

1. Edits by row id through the governed Records route: a plain edit, then one with a stated
   `effective_at` that lands current, one that lands past, and one with `corrects`. No index exists yet.
2. Each timeline query before its field's index is built, then that field's build: the serving store
   thread's seed and its batches, each batch with its boundary hold, and the span tables' size in bytes.
   `location` builds first, so the size after its build is one field's size; `status` builds second.
   A query that reads the index records the TIMELINE_WARMING refusal as its outcome before the build.
3. Each timeline query again after both builds. A query sample names the path that answered it,
   `versions` (direct) or `index`, with the spans it matched.
   The direct bound's cases select the first rows by `asset_tag` until their versions reach each of
   ``--bound-versions``, and read their `location` timeline ``--bound-repeats`` times before the builds,
   from the versions, and after them, from the index as it ships. Before the builds the run raises the
   direct bound to the largest size for these cases alone, so a size past the shipped bound still takes the
   direct path.
4. Per repeat, a 5,000-row `records.import` job into a new collection with no index, then one into a new
   collection with an indexed `location`, each batch with its boundary hold. The difference between the two
   is the index's share of the hold. A third arm imports into a new collection that already keeps as many
   indexes as the tree allows (``timeline_index.FIELD_LIMIT``). A tree without a reachable limit skips
   the at-limit cases.
5. The edits of step 1 again, on the seeded collection once it holds that many indexes, so each edit
   maintains all of them. Its extra builds report as ``index_build/at_limit``.

The link case (``--cases link``) measures a guest's read of a link timeline, apart from the cases above. It
writes ``--link-pages`` invented manual pages, puts ``--link-withheld-share`` of them in a folder that a
governance rule withholds from guests, and publishes the corpus as a running service does. A typed collection
of ``--link-rows`` rows then links each row to a page in each of ``--link-versions`` rounds, so a window over
the rounds names every page. With the `manual` index built, the owner and the guest each read the whole
history, a window over every round and one instant. A guest's read decides which linked pages it may open,
so it shows what those decisions cost as the pages grow. Each size runs once per ``--link-forms`` entry,
with the links written as memory refs and as paths, which a reader decides as a batch, and as bare
titles, the control that it looks up page by page. The case needs only the store and the link timeline,
so it runs on the trees just before and at the batching merge (43c3af3ab6 and 930ad1a455), where the
pair differs only by batching.

The child imports `exomem` from the interpreter's environment, and each run record names the
``exomem_file`` it imported. To measure another tree, such as `main`, run this script with that tree's
interpreter, from its worktree. A tree without the timeline still runs the plain edit and the import: the
run seeds without effective times, writes no past points or corrections, imports with no index and lists
every timeline case under ``skipped``. That gives the edit and import bounds a before and after on one
instrument.

    uv run python scripts/measure-records-timeline.py --rows 5000,100000 --out records-timeline.json
    uv run python scripts/measure-records-timeline.py --cases link --link-pages 2000,7500 --out links.json
    cd ../exomem-batching && uv run python ../exomem-timeline/scripts/measure-records-timeline.py \\
        --cases link --link-forms memory_ref,path,title --out links-batched.json
    cd ../exomem-main && uv run python ../exomem-timeline/scripts/measure-records-timeline.py --out main.json

Nothing here touches a live service or a real state root.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import math
import os
import random
import resource
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

CID = "3c7e1d52-8a4b-4f6e-9d21-5b0a6c8e2f47"
TITLE = "Equipment"
EVIDENCE = "Knowledge Base/Sources/Invented/stock-counts.md"
BATCH = 500
FIRST_DAY = dt.date(2025, 1, 6)
ROUND_DAYS = 7  # each round of versions takes effect a week after the one before
#: Between the first round and the second, so an edit dated then lands past on every row that has moved.
PAST_DAYS = (dt.timedelta(days=3), dt.timedelta(days=4))
#: The load target's import bound is a 5,000-row import, whatever the size of the collection beside it.
IMPORT_ROWS = 5000
IMPORT_CASE = f"import_{IMPORT_ROWS}"
IMPORT_SOURCE = "Knowledge Base/Sources/Invented/arrivals.json"
IMPORT_MAPPING = {"fields": {"asset_tag": "asset_tag", "location": "location", "status": "status",
                             "checks": "checks"}}
#: The fields whose indexes the run builds, in build order; the import collection indexes the first.
INDEXED = ("location", "status")
#: The fields the at-limit cases index, in order, up to the tree's own limit on indexes per collection.
LIMIT_FIELDS = (*INDEXED, "checks", "asset_tag")
#: An instant and a day inside the seeded rounds, a month inside them, and a year that holds them all.
AT_INSTANT, AT_DATE = "2025-03-12T12:00:00Z", "2025-03-12"
MONTH, YEAR = ("2025-03-01", "2025-03-31"), ("2025-01-01", "2025-12-31")

MANIFEST = """---
type: collection
exomem_id: {cid}
title: {title}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
{storage}  source: Items
  format_version: 1
item_schema:
  natural_key: [asset_tag]
  fields:
    asset_tag: {{type: string, required: true}}
    location: {{type: string}}
    status: {{type: string}}
    checks: {{type: integer}}
---

Invented equipment for a timeline measurement.
"""

#: The typed run's summary collection; the JSON run keeps one view file per row.
STORAGE = {"typed": "view_mode: summary\nstorage:\n  strategy: sqlite\n",
           "json-v1": "storage:\n  strategy: markdown-items\n"}

LOCATIONS = [f"Room {number:02d}" for number in range(40)]
# Skewed toward one status, so a key-order read meets a low-cardinality, common value. A change never repeats
# the value it leaves, so that value's share of spans stays well under its 70% weight; the run reports it.
STATUSES, STATUS_WEIGHTS = ["in service", "lent", "in repair", "retired"], [70, 12, 12, 6]
COMMON_STATUS = STATUSES[0]  # the value the weights favour
ROOM = LOCATIONS[7]  # one location; any of the 40 holds about as many spans

#: The edits and the index build that need the timeline; a tree without it skips them by these names.
TIMELINE_EDITS = ("edit_by_id_effective_at_current", "edit_by_id_effective_at_past", "edit_by_id_corrects")
#: The same edits on the collection once it holds as many indexes as the tree allows.
AT_LIMIT_EDITS = tuple(f"at_limit/{name}" for name in ("edit_by_id", *TIMELINE_EDITS))


def _manifest(cid: str, title: str, encoding: str) -> str:
    return MANIFEST.format(cid=cid, title=title, storage=STORAGE[encoding])


def _queries(tag: str) -> dict[str, dict]:
    """The timeline queries of task 1.1, by case name; `tag` is the asset tag of the one-row case."""
    room = {"op": "eq", "value": ROOM}
    return {
        "one_row_timeline_by_natural_key": {"filters": [{"column": "asset_tag", "op": "eq", "value": tag}],
                                            "timeline": {"field": "location"}},
        "at_instant_eq": {"timeline": {"field": "location", "value": room, "at": AT_INSTANT}},
        "at_date": {"timeline": {"field": "location", "at": AT_DATE}},
        "range_eq": {"timeline": {"field": "location", "value": room, "from": MONTH[0], "to": MONTH[1]}},
        "at_instant_eq_common_status": {"timeline": {"field": "status", "value": {"op": "eq", "value": COMMON_STATUS},
                                                     "at": AT_INSTANT}},
        "at_instant_contains": {"timeline": {"field": "location", "value": {"op": "contains", "value": "7"},
                                             "at": AT_INSTANT}},
        "changes_one_month": {"timeline": {"field": "location", "from": MONTH[0], "to": MONTH[1], "changes": True}},
        "changes_one_year": {"timeline": {"field": "location", "from": YEAR[0], "to": YEAR[1], "changes": True}},
        "current_filter_with_timeline": {"filters": [{"column": "status", "op": "eq", "value": COMMON_STATUS}],
                                         "timeline": {"field": "location", "value": room, "at": AT_INSTANT}},
    }


def _day(round_number: int) -> str:
    return (FIRST_DAY + dt.timedelta(days=ROUND_DAYS * round_number)).isoformat()


def _other(rng: random.Random, values: list[str], *taken: str, weights: list[int] | None = None) -> str:
    while True:
        value = rng.choices(values, weights)[0]
        if value not in taken:
            return value


def _seed(store, rows: int, rng: random.Random, *, effective: bool) -> dict[str, object]:
    """Write every row's versions round by round, one bulk upsert per batch, and return what each row holds.

    Without `effective` the rounds carry no stated effective time, for a tree whose writes cannot state one.
    """
    versions = [max(5, min(20, round(rng.triangular(5, 20, 5.5)))) for _ in range(rows)]
    held = [{"asset_tag": f"EQ-{number:06d}", "location": rng.choice(LOCATIONS),
             "status": rng.choices(STATUSES, STATUS_WEIGHTS)[0], "checks": 0} for number in range(rows)]
    first = [item["location"] for item in held]
    status_spans = {status: 0 for status in STATUSES}
    for item in held:
        status_spans[item["status"]] += 1
    last_move: dict[int, str] = {}  # row -> the transition of its latest location change
    for round_number in range(max(versions)):
        due = [number for number in range(rows) if versions[number] > round_number]
        moved = set()
        if round_number:
            for number in due:
                item = held[number]
                item["checks"] = round_number
                if rng.random() < 0.5:
                    item["location"] = _other(rng, LOCATIONS, item["location"])
                    moved.add(number)
                if rng.random() < 1 / 3:
                    item["status"] = _other(rng, STATUSES, item["status"], weights=STATUS_WEIGHTS)
                    status_spans[item["status"]] += 1
        for start in range(0, len(due), BATCH):
            batch = due[start:start + BATCH]
            guard = store.inspect_collection(CID)["lifecycle_guards"]["expected_container_hash"]
            stated = {"effective_at": _day(round_number)} if effective else {}
            reply = store.bulk_upsert_records(
                CID, rows=[{"item": dict(held[number])} for number in batch],
                why="stock count", source=EVIDENCE, expected_container_hash=guard, **stated)
            for number in moved.intersection(batch):
                last_move[number] = reply["first_transition"]
    common = max(status_spans.values()) / sum(status_spans.values())
    return {"versions": sum(versions), "held": held, "first": first, "last_move": last_move,
            "common_status_span_share": round(common, 3)}


def _arrivals(seed: int) -> list[dict]:
    """The import's rows: new asset tags, so every row is an insert, as in the load target's import."""
    rng = random.Random(f"{seed}-arrivals")
    return [{"asset_tag": f"NEW-{number:06d}", "location": rng.choice(LOCATIONS),
             "status": rng.choices(STATUSES, STATUS_WEIGHTS)[0], "checks": 0} for number in range(IMPORT_ROWS)]


def _child(args: argparse.Namespace) -> dict[str, object]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _records_measurement_env import clear_inherited, isolate

    clear_inherited()
    tmp = Path(args.work_dir)
    vault = tmp / "vault"
    isolate(tmp, vault)
    (vault / "Knowledge Base").mkdir(parents=True)
    (vault / "Knowledge Base/log.md").write_text("# Activity\n", encoding="utf-8")
    (vault / EVIDENCE).parent.mkdir(parents=True)
    (vault / EVIDENCE).write_text("---\ntype: evidence\n---\n\nInvented stock counts.\n", encoding="utf-8")
    (vault / IMPORT_SOURCE).write_text(json.dumps(_arrivals(args.seed)), encoding="utf-8")

    import evermatter
    from evermatter import collection_refs, mutation_lock
    from evermatter import structured_collections as collections
    from evermatter.cli_ops import OpError
    from evermatter.collection_store import connection, importer, runtime
    from evermatter.collection_store.preview import _mutate, preview_store
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance.principal import library_scope, owner_principal, request_scope
    from evermatter.record_memory import record_memory

    # The timeline query's module is what a tree without the timeline lacks.
    timeline = importlib.util.find_spec("evermatter.collection_store.timeline_query") is not None
    if timeline:
        from evermatter.collection_store import timeline_index, timeline_query

    limit = getattr(timeline_index, "FIELD_LIMIT", None) if timeline else None
    limit_fields = LIMIT_FIELDS[:limit] if limit is not None and len(INDEXED) <= limit <= len(LIMIT_FIELDS) else ()
    rng = random.Random(args.seed)
    bound_sizes = [int(part) for part in args.bound_versions.split(",") if part]
    limit_cases = [*AT_LIMIT_EDITS, "index_build/at_limit",
                   *(f"{IMPORT_CASE}/limit_index/{number + 1}" for number in range(args.repeats))]
    timeline_cases = (*TIMELINE_EDITS, *(f"{query}/{phase}" for query in _queries("")
                                         for phase in ("before_build", "after_build")),
                      *(f"direct_bound/{size}/{phase}" for size in bound_sizes
                        for phase in ("before_build", "after_build")),
                      *limit_cases,
                      *(f"index_build/{field}" for field in INDEXED))
    skipped = {} if timeline else {name: "the source tree has no timeline" for name in timeline_cases}
    if timeline and not limit_fields:
        skipped.update(dict.fromkeys(limit_cases, f"the fixture cannot reach the source tree's index limit ({limit})"))
    result: dict[str, object] = {"rows": args.rows, "encoding": args.encoding, "seed": args.seed,
                                 "exomem_file": str(Path(evermatter.__file__).resolve()),
                                 "timeline": timeline, "cases": {}, "index_build": {}, "imports": [],
                                 "skipped": skipped}
    store_path = tmp / "collections.sqlite"
    with connection.open_writer(store_path, lease_check=lambda: True) as handle, library_scope():
        store = CollectionWriter(vault, handle)
        with request_scope(owner_principal()):
            store.create_collection(f"Knowledge Base/Records/{TITLE}/_collection.md",
                                    _manifest(CID, TITLE, args.encoding), why="measure", scaffold=False)
            started = time.perf_counter()
            seeded = _seed(store, args.rows, rng, effective=timeline)
            result["seed_s"] = round(time.perf_counter() - started, 1)
        result["stored_encoding"] = handle.connection.execute(
            "SELECT encoding FROM collections WHERE collection_id=?", (CID,)).fetchone()[0]
        held, first, last_move = seeded["held"], seeded["first"], seeded["last_move"]
        # Each row's item key through the natural-key index: an edit's setup must not scan every row to find
        # its id, which a filtered query does, and at 100,000 rows the 1,500 setup edits would spend their time
        # there and could pass the query's wall-clock bound.
        path, text = handle.connection.execute(
            "SELECT c.manifest_path,m.manifest_text FROM collections c JOIN collection_manifests m "
            "ON c.collection_id=m.collection_id AND c.manifest_version=m.manifest_version "
            "WHERE c.collection_id=?", (CID,)).fetchone()
        stored = collections.parse_manifest_bytes(vault, path, text.encode())
        by_natural_key = dict(handle.connection.execute(
            "SELECT natural_key,item_key FROM items WHERE collection_id=? AND natural_key IS NOT NULL", (CID,)))
        item_keys = [by_natural_key[collections.complete_natural_key(stored, {"asset_tag": item["asset_tag"]})]
                     for item in held]
        moved = sorted(last_move)
        rng.shuffle(moved)
        statements = [0]
        handle.connection.set_trace_callback(None)

        def count(_sql):
            statements[0] += 1

        def timed(call):
            """One call's wall time, thread CPU time and store statements, and its reply or refusal."""
            handle.connection.set_trace_callback(count)
            statements[0] = 0
            wall, cpu = time.perf_counter(), time.thread_time()
            reply = error = None
            try:
                reply = call()
            except (OpError, collections.CollectionError) as raised:
                error = raised
            finally:
                handle.connection.set_trace_callback(None)
            return {"wall_ms": round((time.perf_counter() - wall) * 1000, 1),
                    "thread_cpu_ms": round((time.thread_time() - cpu) * 1000, 1),
                    "statements": statements[0]}, reply, error

        def refusal(error) -> dict[str, object]:
            details = getattr(error, "details", None) or {}
            return {"outcome": error.code, "message": str(error)[:200],
                    **{key: details[key] for key in ("retry_after_ms", "progress") if key in details}}

        def bounded(call):
            """A timed call with its hold of the vault mutation boundary, as the serving store thread takes it."""
            before = mutation_lock.last_mutation_timing()
            sample, reply, error = timed(call)
            timing = mutation_lock.last_mutation_timing()
            # The same timing object means the call completed no hold: its wait and hold are unknown.
            known = timing is not None and timing is not before
            sample.update(refusal(error) if error is not None else {"outcome": "ok"},
                          boundary_wait_ms=round(timing["wait_ms"], 1) if known else None,
                          boundary_hold_ms=round(timing["hold_ms"], 1) if known else None)
            return sample, reply

        def edit(number, changes, **stated):
            with request_scope(owner_principal(surface="mcp")), preview_store(vault, handle):
                version = store.current_guards(CID, item_keys[number])[1]
                item_id = collection_refs.row_id("records", {"record_id": item_keys[number], "item_version": version})
                sample, reply, error = timed(lambda: record_memory(
                    vault, "update", collection=CID, item_id=item_id, changes=changes, why="measure", **stated))
            sample.update(refusal(error) if error is not None else
                          {"outcome": reply["outcome"], "timeline": reply.get("timeline")})
            return sample

        def new_location(number):
            """A location the row neither holds now nor held at first, so a past edit always records a point."""
            return _other(rng, LOCATIONS, held[number]["location"], first[number])

        def past(number, offset):
            return edit(number, {"location": new_location(number)}, effective_at=(FIRST_DAY + offset).isoformat())

        # About 1% of rows hold a past point and 0.5% a correction, written through the real edit. A tree
        # without the timeline writes neither, and still sets those rows aside, so each arm edits the same rows.
        pasts, corrections = max(1, args.rows // 100), max(1, args.rows // 200)
        if timeline:
            for number in moved[:pasts]:
                past(number, PAST_DAYS[0])
            for number in moved[pasts:pasts + corrections]:
                edit(number, {"location": new_location(number)}, corrects=last_move[number])
        spare = moved[pasts + corrections:]
        today = dt.datetime.now(dt.UTC).date().isoformat()
        edits = {"edit_by_id": lambda number: edit(number, {"location": new_location(number)})}
        if timeline:
            edits.update({
                "edit_by_id_effective_at_current": lambda number: edit(
                    number, {"location": new_location(number)}, effective_at=today),
                "edit_by_id_effective_at_past": lambda number: past(number, PAST_DAYS[1]),
                "edit_by_id_corrects": lambda number: edit(
                    number, {"location": new_location(number)}, corrects=last_move[number]),
            })
        for name, case in edits.items():
            case(spare.pop())  # warm imports and caches, as a running service has them
            result["cases"][name] = [case(spare.pop()) for _ in range(args.repeats)]

        def ask(arguments):
            with request_scope(owner_principal(surface="mcp")), preview_store(vault, handle):
                sample, reply, error = timed(lambda: record_memory(vault, "query", collection=CID, **arguments))
            if error is not None:
                return {**sample, **refusal(error)}
            return {**sample, "outcome": "ok", "source": reply["timeline"]["source"] if "timeline" in reply else None,
                    "total_matched": reply["total_matched"], "returned": reply["returned"]}

        def run(name, arguments, repeats=None):
            ask(arguments)  # warm imports and caches; before a build, this is the query that asks for the index
            result["cases"][name] = [ask(arguments) for _ in range(repeats or args.repeats)]

        def bound_selections() -> dict[int, dict[str, object]]:
            """For each size, the first rows by asset tag whose versions reach it, as a current filter selects them.

            A row's versions are its stored `row_version`, which the query sums, so they count the setup edits.
            """
            stored = dict(handle.connection.execute(
                "SELECT item_key,row_version FROM item_rows WHERE collection_id=?", (CID,)))
            found, total, size = {}, 0, iter(sorted(bound_sizes))
            wanted = next(size, None)
            for number, key in enumerate(item_keys):
                total += stored[key]
                while wanted is not None and total >= wanted:
                    following = f"EQ-{number + 1:06d}"
                    found[wanted] = {"rows": number + 1, "versions": total, "filters": [
                        {"column": "asset_tag", "op": "lt", "value": following}]}
                    wanted = next(size, None)
            return found

        def measure_bound(phase):
            """Each direct bound case; before the builds, the bound is raised to the largest size for them alone."""
            selections = bound_selections()
            shipped = timeline_query.DIRECT_BOUND
            if phase == "before_build":
                timeline_query.DIRECT_BOUND = max(selection["versions"] for selection in selections.values())
            try:
                for size, selection in selections.items():
                    run(f"direct_bound/{size}/{phase}", {"filters": selection["filters"],
                                                         "timeline": {"field": "location"}}, args.bound_repeats)
            finally:
                timeline_query.DIRECT_BOUND = shipped
            result["direct_bound"] = {"shipped": shipped, "selections": {
                size: {"rows": selection["rows"], "versions": selection["versions"]}
                for size, selection in selections.items()}}

        def span_bytes() -> dict[str, int]:
            """The bytes of the span table and its indexes, page by page, from SQLite's own page census."""
            return dict(handle.connection.execute(
                "SELECT name,SUM(pgsize) FROM dbstat WHERE name IN "
                "(SELECT name FROM sqlite_master WHERE tbl_name='field_spans') GROUP BY name ORDER BY name"))

        def build(cid, field, also=()):
            """Request `also`, seed the requested indexes and build them batch by batch, as the serving store thread does.

            The span count is `field`'s alone; the byte census is the whole span table.
            """
            for name in (field, *also):
                timeline_index.request(handle.path, cid, name)
            rows = handle.connection.execute("SELECT count(*) FROM items WHERE collection_id=?", (cid,)).fetchone()[0]
            batches = []
            started = time.perf_counter()
            with preview_store(vault, handle) as writer:
                seed, _ = bounded(lambda: _mutate(vault, writer.seed_timeline_indexes))
                # A batch builds one warming index, so allow every row's batches for each field; an index that
                # never readies still ends the loop unready.
                most = (rows // runtime.BACKFILL_BATCH_ROWS + 1) * (1 + len(also))
                while timeline_index.due(handle.connection, cid) and len(batches) < most:
                    batch, _ = bounded(lambda: _mutate(
                        vault, writer.backfill_derived, cid, limit=runtime.BACKFILL_BATCH_ROWS,
                        projection=False, rollup=False, references=False))
                    batches.append(batch)
            build_s = round(time.perf_counter() - started, 3)
            found = timeline_index.state(handle.connection, cid, field)
            spans = 0 if found is None else handle.connection.execute(
                "SELECT count(*) FROM field_spans WHERE field_key=?", (found[0],)).fetchone()[0]
            sizes = span_bytes()
            return {"field": field, "also": list(also), "rows": rows, "batch_rows": runtime.BACKFILL_BATCH_ROWS,
                    "ready": found is not None and found[3], "spans": spans, "build_s": build_s, "seed": seed,
                    "batches": batches, "span_bytes_after": sizes, "span_bytes_after_total": sum(sizes.values())}

        def ready_fields(cid, fields):
            return [name for name in fields if (state := timeline_index.state(
                handle.connection, cid, name)) is not None and state[3]]

        # The current-value filter that a timeline's own filter extends, which a tree without the timeline serves too.
        run("current_filter_by_natural_key",
            {"filters": [{"column": "asset_tag", "op": "eq", "value": held[rng.randrange(args.rows)]["asset_tag"]}]})
        if timeline:
            queries = _queries(held[rng.randrange(args.rows)]["asset_tag"])
            measure_bound("before_build")
            for field in INDEXED:  # each field's queries before its build, then its build alone
                for name, arguments in queries.items():
                    if arguments["timeline"]["field"] == field:
                        run(f"{name}/before_build", arguments)
                result["index_build"][field] = build(CID, field)
            for name, arguments in queries.items():
                run(f"{name}/after_build", arguments)
            measure_bound("after_build")
            if limit_fields:
                built = build(CID, limit_fields[-1], limit_fields[len(INDEXED):-1])
                built["indexed_fields"] = ready_fields(CID, limit_fields)
                built["ready"] = len(built["indexed_fields"]) == limit
                result["index_build"]["at_limit"] = built
                if built["ready"]:
                    for name, case in edits.items():
                        case(spare.pop())
                        result["cases"][f"at_limit/{name}"] = [case(spare.pop()) for _ in range(args.repeats)]
                else:
                    skipped.update(dict.fromkeys(AT_LIMIT_EDITS, "not all indexes reached ready"))

        # Each import arm's indexed fields: none, the first, or as many as the tree allows.
        arms = {"no_index": []}
        if timeline:
            arms["location_index"] = [INDEXED[0]]
        if limit_fields:
            arms["limit_index"] = list(limit_fields)
        for number, arm in ((number, arm) for number in range(args.repeats) for arm in arms):
            cid = str(uuid.uuid5(uuid.UUID(CID), f"arrivals-{arm}-{number}"))
            title = f"Arrivals {arm} {number + 1}"
            with request_scope(owner_principal()):
                store.create_collection(f"Knowledge Base/Records/{title}/_collection.md",
                                        _manifest(cid, title, args.encoding), why="measure", scaffold=False)
            entry: dict[str, object] = {"collection_id": cid, "arm": arm, "repeat": number + 1, "indexed_fields": [],
                                        "batches": []}
            if arms[arm]:
                build(cid, arms[arm][0], arms[arm][1:])  # the requests a large query on each field makes
                entry["indexed_fields"] = ready_fields(cid, arms[arm])
                if entry["indexed_fields"] != arms[arm]:
                    skipped[f"{IMPORT_CASE}/{arm}/{number + 1}"] = "not all indexes reached ready"
                    continue

            def job(body, cid=cid):
                with request_scope(owner_principal()), preview_store(vault, handle):
                    return record_memory(vault, action="import", collection=cid, import_request=body)

            started = job({"mode": "start", "source_ref": IMPORT_SOURCE, "format": "json-array",
                           "mapping": IMPORT_MAPPING})
            began = time.perf_counter()
            for _ in range(IMPORT_ROWS + 1):  # a batch takes at least one row, so this bounds a stuck job

                def one_batch():
                    with preview_store(vault, handle):
                        return importer.run_jobs(vault, max_batches=1)

                batch, ran = bounded(one_batch)
                if ran is None or not ran.get("batches"):
                    break
                entry["batches"].append(batch)
            entry["import_s"] = round(time.perf_counter() - began, 3)
            final = job({"mode": "status", "continuation": started["continuation"]})
            entry["final"] = {"state": final.get("state"), "rows": final.get("rows")}
            entry["stored_rows"] = handle.connection.execute(
                "SELECT count(*) FROM items WHERE collection_id=?", (cid,)).fetchone()[0]
            result["imports"].append(entry)
        result.update(seeded_versions=seeded["versions"], common_status_span_share=seeded["common_status_span_share"],
                      past_points=pasts if timeline else 0, corrections=corrections if timeline else 0,
                      store_bytes=store_path.stat().st_size)
    result["peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    return result


#: How the link case writes each row's link, in report order. The memory ref and the path name their page
#: exactly, so a reader decides them as a batch; a bare title is the control, which the reader looks up.
LINK_FORMS = ("memory_ref", "path", "title")
LINK_STATEMENT_COUNT = "records_connection_statements"

LINK_CID = "6a0f3e9b-2c41-4d7a-8e55-1b9c7d3f0a26"
LINK_TITLE = "Lent equipment"
LINK_MANIFEST = """---
type: collection
exomem_id: {cid}
title: {title}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
view_mode: summary
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [asset_tag]
  fields:
    asset_tag: {{type: string, required: true}}
    manual: {{type: link}}
---

Invented equipment, each row linking the manual it was lent with.
"""
#: The folder that the guest rule withholds, and the governance files that withhold it from the guest audience.
WITHHELD_FOLDER = "Manuals/Withheld"
GUEST_AUDIENCE = "external"
GUEST_SCOPE = """governance_version: 1
id: 01ARZ3NDEKTSV4RRFFQ69G5FAV
name: Withheld manuals
paths: ["{folder}/**"]
"""
GUEST_RULE = """governance_version: 1
id: 01ARZ3NDEKTSV4RRFFQ69G5FB0
scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]
audience: {audience}
ceiling: 0
"""


@contextmanager
def _link_coordinator(tmp: Path):
    """Run the link fixture's lease coordinator on a private loopback port."""
    import uvicorn

    from evermatter.lease_coordinator import create_app

    token = uuid.uuid4().hex
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        os.environ.update({
            "EVERMATTER_WRITER_LEASE_URL": f"http://127.0.0.1:{listener.getsockname()[1]}",
            "EVERMATTER_WRITER_LEASE_TOKEN": token,
            "EVERMATTER_WRITER_LEASE_VAULT_ID": "records-timeline-measurement",
            "EVERMATTER_WRITER_LEASE_REPLICA_ID": "measurement",
            "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host",
        })
        app = create_app(database=tmp / "coordinator.sqlite", bearer_token=token)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none", lifespan="off", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("the link benchmark's lease coordinator did not start")
                time.sleep(0.01)
            yield
        finally:
            server.should_exit = True
            thread.join(10)


def _link_child(args: argparse.Namespace) -> dict[str, object]:
    """A guest's and the owner's link timeline reads over `args.link_page_count` pages; see the module text."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _records_measurement_env import clear_inherited, isolate

    clear_inherited()
    tmp = Path(args.work_dir)
    vault = tmp / "vault"
    isolate(tmp, vault)
    base = vault / "Knowledge Base"
    base.mkdir(parents=True)
    (base / "log.md").write_text("# Activity\n", encoding="utf-8")
    (vault / EVIDENCE).parent.mkdir(parents=True)
    (vault / EVIDENCE).write_text("---\ntype: evidence\n---\n\nInvented stock counts.\n", encoding="utf-8")
    pages, rows, rounds = args.link_page_count, args.link_rows, args.link_versions
    # A page whose last digit falls in the first `share` tenths is withheld, so hidden pages spread through each window.
    withheld = [number % 10 < round(args.link_withheld_share * 10) for number in range(pages)]
    identities = [str(uuid.uuid5(uuid.UUID(LINK_CID), f"manual-{number}")) for number in range(pages)]
    links = []  # each page's link value, in the form this run writes
    page_paths = []
    for number, identity in enumerate(identities):
        folder = WITHHELD_FOLDER if withheld[number] else "Manuals/Open"
        page = base / folder / f"Manual {number:05d}.md"
        relative = page.relative_to(vault).as_posix()
        page_paths.append(relative)
        links.append({"memory_ref": "exomem://memory/" + identity, "path": relative,
                      "title": f"Manual {number:05d}"}[args.link_form])

    import evermatter
    from evermatter import (
        epistemic_graph,
        freshness,
        lexstore,
        memory_refs,
        semantic_contract,
        state_migration,
    )
    from evermatter import structured_collections as collections
    from evermatter.cli_ops import OpError
    from evermatter.collection_store import connection, runtime, timeline_index, typed_storage
    from evermatter.collection_store.preview import _mutate, preview_store
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance.principal import (
        RequestPrincipal,
        library_scope,
        owner_principal,
        request_scope,
    )
    from evermatter.record_memory import record_memory
    from evermatter.vault import walk_vault_md
    from evermatter.vault_store import migrate, mode, read, rederive

    governance = base / "_Governance"
    (governance / "scopes").mkdir(parents=True)
    (governance / "rules").mkdir(parents=True)
    (governance / "scopes" / "withheld.yaml").write_text(GUEST_SCOPE.format(folder=WITHHELD_FOLDER),
                                                          encoding="utf-8")
    (governance / "rules" / "withheld-guest.yaml").write_text(GUEST_RULE.format(audience=GUEST_AUDIENCE),
                                                              encoding="utf-8")

    authority = state_migration.assert_offline_migration_authority(source="disposable Records benchmark")
    state_migration.migrate_vault_state_offline(vault, authority=authority)
    result: dict[str, object] = {"pages": pages, "rows": rows, "rounds": rounds, "seed": args.seed,
                                 "link_form": args.link_form,
                                 "withheld_pages": sum(withheld), "exomem_file": str(Path(evermatter.__file__).resolve()),
                                 "cases": {}}
    store_path = connection.store_path(vault)
    with _link_coordinator(tmp), connection.open_writer(store_path, lease_check=lambda: True) as handle, library_scope():
        store = CollectionWriter(vault, handle)
        with request_scope(owner_principal()):
            store.create_collection(f"Knowledge Base/Records/{LINK_TITLE}/_collection.md",
                                    LINK_MANIFEST.format(cid=LINK_CID, title=LINK_TITLE), why="measure",
                                    scaffold=False)
            started = time.perf_counter()
            # Write the links before their targets exist. The writer would otherwise replace a
            # resolvable title or path with a memory ref, erasing the comparison between forms.
            for round_number in range(rounds):
                for start in range(0, rows, BATCH):
                    guard = store.current_guards(LINK_CID)[0]
                    batch = [{"item": {"asset_tag": f"EQ-{number:06d}",
                                       "manual": links[(number + round_number * rows) % pages]}}
                             for number in range(start, min(rows, start + BATCH))]
                    store.bulk_upsert_records(LINK_CID, rows=batch, why="lend", source=EVIDENCE,
                                              expected_container_hash=guard, effective_at=_day(round_number))
            result["seed_s"] = round(time.perf_counter() - started, 1)
        keys = [key for (key,) in handle.connection.execute(
            "SELECT item_key FROM items WHERE collection_id = ?", (LINK_CID,))]
        recorded = {row["asset_tag"]: row["manual"] for _, row in typed_storage.keyed_values(
            handle.connection, LINK_CID, keys)}
        expected = {f"EQ-{number:06d}": links[(number + (rounds - 1) * rows) % pages] for number in range(rows)}
        if recorded != expected:
            raise RuntimeError(f"the Records writer did not preserve the {args.link_form} links")

        # Stage a fresh fixture with the real page and admission row builders. Cutover and lease
        # recovery are separate workflows and do not belong in this read measurement.
        for number, (relative, identity) in enumerate(zip(page_paths, identities, strict=True)):
            page = vault / relative
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text(f"---\nexomem_id: {identity}\ntitle: Manual {number:05d}\n---\n# Manual {number:05d}\n",
                            encoding="utf-8")
        if not lexstore.get_store(vault).rebuild_atomic():
            raise RuntimeError("could not build the linked pages' catalogue")
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
        memory_refs.ReferenceIndex(vault).rebuild_all()
        migrate.stage(vault, handle.connection, tmp / "expected.sqlite")
        with handle.transaction() as tx:
            tx.execute("INSERT INTO store_mode(id, mode, revision, changed_at, release) VALUES (1, ?, 1, ?, ?)",
                       (mode.STORE_MODE, _day(0), evermatter.__version__))
            rederive.record_derived_from_files(tx, 1)
        state_migration.record_vault_store_compatibility(vault, authority_check=lambda: True, active=True)
        with read.snapshot(vault) as snapshot:
            if not mode.store_mode_for_reads(vault) or len(snapshot.page_metas(page_paths)) != pages:
                raise RuntimeError("the link benchmark requires all target pages in the canonical store")
        result["store_pages"] = pages
        # Reference links borrow the same published corpus as a serving reader.
        freshness.seed(vault, "vault", ((str(found), freshness.stat_signature(found)) for found in walk_vault_md(vault)))
        semantic_contract.build_corpus_context(vault)
        with preview_store(vault, handle) as writer:
            timeline_index.request(handle.path, LINK_CID, "manual")
            _mutate(vault, writer.seed_timeline_indexes)
            for _ in range(rows // runtime.BACKFILL_BATCH_ROWS + 1):
                if not timeline_index.due(handle.connection, LINK_CID):
                    break
                _mutate(vault, writer.backfill_derived, LINK_CID, limit=runtime.BACKFILL_BATCH_ROWS,
                        projection=False, rollup=False, references=False)
        found = timeline_index.state(handle.connection, LINK_CID, "manual")
        if found is None or not found[3]:
            raise RuntimeError("the link benchmark requires a ready timeline index")
        result["index_ready"] = True
        statements = [0]

        def count(_sql):
            statements[0] += 1

        readers = {"owner": owner_principal(surface="mcp"),
                   "guest": RequestPrincipal(audience_id=GUEST_AUDIENCE, surface="mcp")}
        window = {"from": _day(0), "to": _day(rounds - 1)}
        timelines = {"whole": {"field": "manual"}, "window": {"field": "manual", **window},
                     "at": {"field": "manual", "at": _day(min(1, rounds - 1))}}

        def ask(who, timeline):
            with request_scope(readers[who]), preview_store(vault, handle):
                handle.connection.set_trace_callback(count)
                statements[0] = 0
                wall, cpu = time.perf_counter(), time.thread_time()
                reply = error = None
                try:
                    with read.request_snapshot(vault, holder="query_records"):
                        reply = record_memory(vault, "query", collection=LINK_CID, timeline=timeline)
                except (OpError, collections.CollectionError) as raised:
                    error = raised
                finally:
                    handle.connection.set_trace_callback(None)
                sample = {"wall_ms": round((time.perf_counter() - wall) * 1000, 1),
                          "thread_cpu_ms": round((time.thread_time() - cpu) * 1000, 1),
                          LINK_STATEMENT_COUNT: statements[0]}
            if error is not None:
                return {**sample, "outcome": getattr(error, "code", type(error).__name__), "message": str(error)[:200]}
            return {**sample, "outcome": "ok", "source": reply["timeline"]["source"],
                    "total_matched": reply["total_matched"], "returned": reply["returned"],
                    "spans_with_value": sum(span.get("value") is not None for span in reply["spans"])}

        for who in readers:
            for name, timeline in timelines.items():
                ask(who, timeline)  # warm imports and caches, as a running service has them
                result["cases"][f"link/{name}/{who}"] = [ask(who, timeline) for _ in range(args.repeats)]
    result["peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    return result


def _nearest_rank(values: list[float], share: float) -> float | None:
    """The nearest-rank percentile at `share`, such as 0.99, or None for no values."""
    ordered = sorted(values)
    return ordered[math.ceil(share * len(ordered)) - 1] if ordered else None


def _holds(batches: list[dict]) -> dict[str, object]:
    holds = sorted(batch["boundary_hold_ms"] for batch in batches if batch["boundary_hold_ms"] is not None)
    walls = sorted(batch["wall_ms"] for batch in batches)
    return {"batches": len(batches), "batch_wall_ms_max": walls[-1] if walls else None,
            "boundary_hold_ms_median": holds[len(holds) // 2] if holds else None,
            "boundary_hold_ms_p99": _nearest_rank(holds, 0.99), "boundary_hold_ms_max": holds[-1] if holds else None,
            "untimed_holds": sum(batch["boundary_hold_ms"] is None for batch in batches),
            "statements_per_batch_max": max((batch["statements"] for batch in batches), default=None),
            "outcomes": sorted({batch["outcome"] for batch in batches})}


def _summary(result: dict) -> dict[str, object]:
    found = {}
    statement_count = LINK_STATEMENT_COUNT if "pages" in result else "statements"
    for name, samples in result["cases"].items():
        walls = sorted(sample["wall_ms"] for sample in samples)
        found[name] = {"wall_ms_median": walls[len(walls) // 2], "wall_ms_p95": _nearest_rank(walls, 0.95),
                       "wall_ms_max": walls[-1],
                       "thread_cpu_ms_max": max(sample["thread_cpu_ms"] for sample in samples),
                       f"{statement_count}_max": max(sample[statement_count] for sample in samples),
                       "outcomes": sorted({sample["outcome"] for sample in samples})}
        if any("timeline" in sample for sample in samples):
            found[name]["placements"] = sorted({json.dumps((sample.get("timeline") or {}).get("placements"))
                                                for sample in samples})
        if any("source" in sample for sample in samples):
            found[name]["sources"] = sorted({sample["source"] for sample in samples if "source" in sample})
            found[name]["total_matched"] = sorted({sample["total_matched"] for sample in samples
                                                   if "total_matched" in sample})
    for field, built in result.get("index_build", {}).items():
        found[f"index_build/{field}"] = {
            "build_s": built["build_s"], "ready": built["ready"], "spans": built["spans"],
            "span_bytes_after_total": built["span_bytes_after_total"],
            "seed_hold_ms": built["seed"]["boundary_hold_ms"],
            **_holds(built["batches"])}
    for entry in result.get("imports", ()):
        found[f"{IMPORT_CASE}/{entry['arm']}/{entry['repeat']}"] = {
            "indexed_fields": entry["indexed_fields"], "import_s": entry["import_s"], "final": entry["final"],
            "stored_rows": entry["stored_rows"], **_holds(entry["batches"])}
    return found


def _parent(args: argparse.Namespace) -> int:
    report: dict[str, object] = {"python": sys.executable, "repeats": args.repeats, "runs": {}}
    cases = args.cases.split(",")
    runs = [(f"{rows}/{encoding}", ["--row-count", str(rows), "--encoding", encoding])
            for rows in (int(part) for part in args.rows.split(",")) for encoding in args.encodings.split(",")
            if "main" in cases]
    runs += [(f"link/{pages}/{form}", ["--link-page-count", str(pages), "--link-rows", str(args.link_rows),
                                       "--link-versions", str(args.link_versions), "--link-form", form,
                                       "--link-withheld-share", str(args.link_withheld_share)])
             for pages in (int(part) for part in args.link_pages.split(",")) if "link" in cases
             for form in args.link_forms.split(",")]
    for name, arguments in runs:
        print(f"== {name} ==", file=sys.stderr, flush=True)
        with tempfile.TemporaryDirectory(prefix="exomem-timeline-measure-", ignore_cleanup_errors=True) as work:
            completed = subprocess.run(
                [sys.executable, __file__, "--child", "--work-dir", work, *arguments, "--repeats", str(args.repeats),
                 "--bound-versions", args.bound_versions, "--bound-repeats", str(args.bound_repeats),
                 "--seed", str(args.seed)],
                capture_output=True, text=True, check=False,
            )
        if completed.returncode:
            sys.stderr.write(completed.stderr)
            return completed.returncode
        line = next(row for row in reversed(completed.stdout.splitlines()) if row.startswith("RESULT-JSON:"))
        result = json.loads(line.removeprefix("RESULT-JSON:"))
        report["runs"][name] = {"summary": _summary(result), "run": result}
        Path(args.out).write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    for run, entry in report["runs"].items():
        print(f"{run} exomem_file={entry['run']['exomem_file']}", file=sys.stderr)
        if "pages" in entry["run"]:
            print(f"{run} form={entry['run']['link_form']} pages={entry['run']['pages']} withheld={entry['run']['withheld_pages']} "
                  f"rows={entry['run']['rows']} rounds={entry['run']['rounds']} seed_s={entry['run']['seed_s']} "
                  f"index_ready={entry['run']['index_ready']} peak_rss_mib={entry['run']['peak_rss_mib']}",
                  file=sys.stderr)
            for name, summary in entry["summary"].items():
                print(f"{run} {name} {json.dumps(summary)}", file=sys.stderr)
            continue
        print(f"{run} timeline={entry['run']['timeline']} stored_encoding={entry['run']['stored_encoding']} "
              f"seed_s={entry['run']['seed_s']} versions={entry['run']['seeded_versions']} "
              f"common_status_span_share={entry['run']['common_status_span_share']} "
              f"store_bytes={entry['run']['store_bytes']} peak_rss_mib={entry['run']['peak_rss_mib']} "
              f"skipped={len(entry['run']['skipped'])}", file=sys.stderr)
        if "direct_bound" in entry["run"]:
            print(f"{run} direct_bound={json.dumps(entry['run']['direct_bound'])}", file=sys.stderr)
        for name, summary in entry["summary"].items():
            print(f"{run} {name} {json.dumps(summary)}", file=sys.stderr)
    print(f"wrote {args.out}", file=sys.stderr)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rows", default="5000,100000", help="comma-separated collection sizes")
    parser.add_argument("--encodings", default="json-v1,typed", help="comma-separated: json-v1, typed")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--bound-versions", default="2500,5000,10000,20000,40000",
                        help="comma-separated selection sizes, in versions, for the direct bound's cases")
    parser.add_argument("--bound-repeats", type=int, default=20, help="samples per direct bound case")
    parser.add_argument("--seed", type=int, default=20260307, help="the fixture's random seed")
    parser.add_argument("--cases", default="main,link", help="comma-separated: main, link")
    parser.add_argument("--link-pages", default="2000,7500", help="comma-separated page counts for the link case")
    parser.add_argument("--link-forms", default=",".join(LINK_FORMS),
                        help=f"comma-separated forms of the link case's link values: {', '.join(LINK_FORMS)}")
    parser.add_argument("--link-rows", type=int, default=5000, help="rows of the link case's collection")
    parser.add_argument("--link-versions", type=int, default=3, help="versions per row in the link case")
    parser.add_argument("--link-withheld-share", type=float, default=0.5,
                        help="share of the link case's pages that the guest rule withholds, in tenths")
    parser.add_argument("--out", default="records-timeline.json")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--work-dir", help=argparse.SUPPRESS)
    parser.add_argument("--row-count", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--encoding", default="json-v1", help=argparse.SUPPRESS)
    parser.add_argument("--link-page-count", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--link-form", default=LINK_FORMS[0], choices=LINK_FORMS, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        args.rows = args.row_count
        print("RESULT-JSON:" + json.dumps(_link_child(args) if args.link_page_count else _child(args)))
        return 0
    return _parent(args)


if __name__ == "__main__":
    raise SystemExit(main())

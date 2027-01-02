"""Which collections a newer export of a saved file refreshes: the parts of one file together, and no separate list."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from contextlib import closing

import pytest
import test_records_preview_served as served
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_records_preview_served import (
    finished,
    joined,
    keep_whole,
    kept_from,
    preview,
    refresh,
    saved,
    send,
    wide,
)

from evermatter import automatic_collection, vault
from evermatter.collection_store import connection, import_draft, importer, typed_storage


@pytest.fixture(autouse=True)
def confirmed(monkeypatch, request):
    """The person confirmed each create, so the day's bound on unasked creations does not apply."""
    if request.node.name == "test_the_daily_limit_in_the_middle_of_a_wide_file_says_what_is_missing":
        return
    real = served.served_call
    monkeypatch.setattr(served, "served_call", lambda root, tool, **arguments: real(
        root, tool, **{name: value for name, value in arguments.items() if name != "automatic"}))


def as_csv(rows: list[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def as_json(rows: list[dict]) -> str:
    return json.dumps(rows)


def stored(root, cid: str) -> dict:
    """Every stored value of a collection, by row key."""
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return dict(typed_storage.collection_values(reader, cid))


def named(draft: dict) -> list[dict]:
    """The refresh calls that a preview's `next` names, in order."""
    return [draft["refresh"], *(one["preview"] for one in draft.get("further_refreshes", ()))] if "refresh" in draft else []


def extend(root, route: dict) -> dict:
    """Send an extension preview, then the revise and the start that it drafts; returns the draft."""
    draft = send(root, route)["draft"]
    send(root, draft["revise"])
    finished(root, draft["start"])
    return draft


def films(numbers, stars, note) -> list[dict]:
    return [{"film": n, "title": f"Film {n}", "stars": stars(n), "remark": note(n)} for n in numbers]


def plots(numbers, seeds, note) -> list[dict]:
    return [{"plot": f"P-{n}", "label": f"Plot {n} by the wall", "seeds": seeds(n), "pest": note(n)} for n in numbers]


@pytest.mark.parametrize("write,rows,extra", [(as_csv, films, "remark"), (as_json, plots, "pest")], ids=["films", "plots"])
@pytest.mark.parametrize("first", ["mine", "theirs"])
def test_a_separate_list_that_shares_the_ids_is_neither_refreshed_nor_counted_as_keeping_a_column(
        service, write, rows, extra, first):
    """Defect: two people's lists from one app differ by a column that was empty in one of them. The newer export of
    that one named both lists, so the other person's rows were written over and the column was offered to nobody."""
    root, ending = service.root, "csv" if write is as_csv else "json"
    exports = {"mine": rows(range(1, 13), lambda n: n % 5, lambda n: "" if write is as_csv else None),
               "theirs": rows(range(4, 20), lambda n: 5 - n % 4, lambda n: f"theirs {n}")}
    lists = {who: kept_from(root, preview(root, saved(root, f"{who}.{ending}", write(exports[who])), draft="create")["draft"])
             for who in sorted(exports, reverse=first == "theirs")}
    before = stored(root, lists["theirs"])

    newer = rows(range(1, 14), lambda n: n % 3, lambda n: f"mine {n}")
    reply = preview(root, saved(root, f"mine-newer.{ending}", write(newer)))
    draft = reply["draft"]

    assert len(named(draft)) == 1 and "Each keeps its own columns" not in draft["next"]
    assert "theirs holds such rows too, as a list of its own" in draft["next"]
    for call in named(draft):
        assert refresh(root, call) == lists["mine"]
    assert list(extend(root, draft["extension"])["added_fields"]) == [extra]
    assert stored(root, lists["theirs"]) == before
    key, title, count, note = newer[0]
    mine = {row[key]: row for row in stored(root, lists["mine"]).values()}
    assert mine == {row[key]: row for row in newer}


def test_the_parts_of_a_wide_file_refresh_together_also_after_different_exports(service):
    """One part was refreshed from the second export and the others from the third: the first file still joins them."""
    root, table = service.root, wide(300)
    drafts = keep_whole(root, preview(root, saved(root, "answers.json", json.dumps(table)))["draft"])
    exports = {}
    for number in (2, 3, 4):
        exports[number] = [{name: value if name == "id" else f"{value} v{number}" for name, value in row.items()}
                           | {"q001": row["q001"], "q140": row["q140"], "q280": row["q280"]} for row in wide(300, rows=2 + number)]

    second = preview(root, saved(root, "answers-2.json", json.dumps(exports[2])))["draft"]
    assert len(named(second)) == 3
    refresh(root, named(second)[0])
    third = preview(root, saved(root, "answers-3.json", json.dumps(exports[3])))["draft"]
    assert len(named(third)) == 3
    done = {call["args"].get("collection") or call["args"]["arguments"]["collection"]: call for call in named(third)}
    left = named(second)[0]["args"].get("collection") or named(second)[0]["args"]["arguments"]["collection"]
    for cid, call in done.items():
        if cid != left:
            refresh(root, call)
    fourth = preview(root, saved(root, "answers-4.json", json.dumps(exports[4])))["draft"]

    assert len(named(fourth)) == 3 and "extension" not in fourth
    for call in named(fourth):
        refresh(root, call)
    assert joined(root, drafts) == {row["id"]: row for row in exports[4]}


def test_a_moved_source_and_a_renamed_import_keep_the_parts_together(service):
    """The jobs name a collection by its id and the file by its bytes, and hold the mapping of their start."""
    root = service.root
    first = preview(root, saved(root, "answers.json", json.dumps(wide(200))))["draft"]
    members = [kept_from(root, first)]
    # The rest is drafted from the same bytes under another path.
    moved = saved(root, "moved-answers.json", json.dumps(wide(200)))
    call = first["left_out"]["keep_the_rest"]
    request = dict((call["args"].get("arguments") or call["args"])["import_request"], source_ref=moved)
    rest = served.served_call(root, "record_memory", action="import", import_request=request)["draft"]
    members.append(kept_from(root, rest))
    text = (rest["create"]["args"].get("arguments") or rest["create"]["args"])["manifest_text"]
    guards = served.served_call(root, "record_memory", action="inspect", collection=members[1])["lifecycle_guards"]
    served.served_call(root, "record_memory", action="revise", collection=members[1], why="rename", **guards,
                       manifest_text=text.replace("moved_answers:", "answers_part:").replace(
                           f"title: {rest['title']}", "title: The later questions"))

    draft = preview(root, saved(root, "answers-2.json", json.dumps(wide(200, rows=4))))["draft"]

    assert len(named(draft)) == 2 and "The later questions, through its saved import answers_part" in draft["next"]
    for one in named(draft):
        refresh(root, one)
    assert joined(root, members) == {row["id"]: row for row in wide(200, rows=4)}


def test_a_second_copy_of_a_file_holds_every_column_and_is_refreshed_apart(service):
    """Defect: the further collections of the second copy left out what the first copy keeps, so it never got them."""
    root, table = service.root, wide(300)
    path = saved(root, "answers.json", json.dumps(table))
    first = keep_whole(root, preview(root, path)["draft"])
    again = preview(root, path)["draft"]
    second = keep_whole(root, send(root, again["own_collection"])["draft"])

    assert len(second) == 3 and not set(first) & set(second)
    assert joined(root, second) == joined(root, first) == {row["id"]: row for row in table}

    newer = [{name: value if name in ("id", "q001", "q140", "q280") else f"{value} new" for name, value in row.items()}
             for row in table]
    draft = preview(root, saved(root, "answers-2.json", json.dumps(newer)))["draft"]
    assert len(named(draft)) == 3 and "extension" not in draft
    reached = {refresh(root, call) for call in named(draft)}
    assert reached in (set(first), set(second))
    other = set(second) if reached == set(first) else set(first)
    assert joined(root, other) == {row["id"]: row for row in table}


def collection_of(call: dict) -> str:
    return (call["args"].get("arguments") or call["args"])["collection"]


def keep_first(root, draft: dict, count: int) -> str:
    """Send a create whose manifest names the key and the first `count` other columns alone."""
    arguments = draft["create"]["args"].get("arguments") or draft["create"]["args"]
    front = vault.parse_frontmatter(arguments["manifest_text"], strict=True)[0]
    kept = list(front["item_schema"]["fields"])[:count + 1]
    front["item_schema"]["fields"] = {name: front["item_schema"]["fields"][name] for name in kept}
    for spec in front[automatic_collection.IMPORTS_KEY].values():
        spec["mapping"]["fields"] = {name: spec["mapping"]["fields"][name] for name in kept}
    arguments["manifest_text"] = automatic_collection.manifest_text(front)
    return kept_from(root, draft)


@pytest.mark.parametrize("columns,narrow", [(300, 5), (300, 63), (200, 20)])
def test_a_whole_copy_after_a_narrow_one_is_refreshed_as_one_list(service, columns, narrow):
    """Defect: the later parts of the whole copy went with the narrow one as well, so the jobs joined them to nobody. A
    newer export then reached one part, left the others with old values and kept their columns a second time."""
    root, table = service.root, wide(columns)
    path = saved(root, "answers.json", json.dumps(table))
    few = keep_first(root, preview(root, path)["draft"], narrow)
    whole = keep_whole(root, send(root, preview(root, path)["draft"]["own_collection"])["draft"])
    newer = [{name: value if name in ("id", "q001", "q140", "q190", "q280") else f"{value} new"
              for name, value in row.items()} for row in wide(columns, rows=4)]

    draft = preview(root, saved(root, "answers-2.json", json.dumps(newer)))["draft"]

    assert {collection_of(call) for call in named(draft)} == set(whole) and few not in whole
    assert "extension" not in draft and "further_collection" not in draft
    for call in named(draft):
        refresh(root, call)
    assert joined(root, whole) == {row["id"]: row for row in newer}


def test_another_list_in_several_parts_is_named_and_listed_whole(service):
    """Defect: `next` named two of the other copy's three parts, and the third kept old rows after those calls."""
    root, table = service.root, wide(300)
    path = saved(root, "answers.json", json.dumps(table))
    copies = [set(keep_whole(root, preview(root, path)["draft"])),
              set(keep_whole(root, send(root, preview(root, path)["draft"]["own_collection"])["draft"]))]

    reply = preview(root, saved(root, "answers-2.json", json.dumps(wide(300, rows=4))))

    draft, listed = reply["draft"], {entry["collection_id"]: entry for entry in reply["collections"]["listed"]}
    [other] = [copy for copy in copies if copy != {collection_of(call) for call in named(draft)}]
    assert other <= set(listed) and reply["collections"]["more"] == 0
    assert "hold such rows too, as one list of its own in 3 parts" in draft["next"]
    assert all(listed[cid]["title"] in draft["next"] for cid in other)
    for cid in other:
        refresh(root, listed[cid]["refresh"][0]["preview"])
    assert joined(root, other) == {row["id"]: row for row in wide(300, rows=4)}


def test_the_search_for_the_parts_reads_no_job_of_another_file(service, monkeypatch):
    """Defect: each preview read every import job that the store ever had."""
    root, table = service.root, wide(200)
    parts = keep_whole(root, preview(root, saved(root, "answers.json", json.dumps(table)))["draft"])
    plans = []
    real = import_draft._ImportJobs.__init__

    def traced(self, writer, *rest):
        real(self, writer, *rest)
        connection_ = writer.connection

        class Explained:
            def execute(self, statement, parameters=()):
                if "import_jobs" in statement:
                    plans.extend(row[3] for row in connection_.execute(f"EXPLAIN QUERY PLAN {statement}", parameters))
                return connection_.execute(statement, parameters)
        self._writer = Explaining(writer, Explained())
    monkeypatch.setattr(import_draft._ImportJobs, "__init__", traced)

    draft = preview(root, saved(root, "answers-2.json", json.dumps(wide(200, rows=4))))["draft"]

    assert len(named(draft)) == len(parts) == 2
    assert any("import_jobs_by_collection" in step for step in plans) and any("import_jobs_by_file" in step for step in plans)
    assert [step for step in plans if step.startswith("SCAN import_jobs")] == []


class Explaining:
    """A writer whose connection also explains each query; everything else is the real one's."""

    def __init__(self, writer, connection_) -> None:
        self._real, self.connection = writer, connection_

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_a_part_that_was_refreshed_very_often_still_finds_the_others(service, monkeypatch):
    """The search reads a bounded number of jobs at both ends, and the parts began with one file."""
    monkeypatch.setattr(import_draft, "JOBS_READ", 1)
    root = service.root
    parts = keep_whole(root, preview(root, saved(root, "answers.json", json.dumps(wide(200))))["draft"])
    for number in (2, 3, 4):
        draft = preview(root, saved(root, f"answers-{number}.json", json.dumps(wide(200, rows=2 + number))))["draft"]
        assert {collection_of(call) for call in named(draft)} == set(parts)
        refresh(root, named(draft)[0])


def test_a_part_whose_first_imports_were_cancelled_is_still_a_part(service):
    """Defect: the search stopped at the first jobs of a file, so a part whose early imports took no row was a stranger."""
    root = service.root
    parts = list(keep_whole(root, preview(root, saved(root, "answers.json", json.dumps(wide(200))))["draft"]))
    with closing(sqlite3.connect(connection.store_path(root))) as raw, raw:
        names = [row[1] for row in raw.execute("PRAGMA table_info(import_jobs)")]
        [row] = raw.execute("SELECT * FROM import_jobs WHERE collection_id=?", (parts[1],)).fetchall()
        for number in range(import_draft.JOBS_AT_ONCE + 1):
            job = dict(zip(names, row, strict=True))
            progress = json.loads(job["progress_json"])
            job |= {"job_id": f"{number:08d}{job['job_id'][8:]}", "state": "failed",
                    "created_at": "2000-01-01T00:00:00Z" if isinstance(job["created_at"], str) else number,
                    "progress_json": json.dumps({**progress, "imported": 0})}
            raw.execute(f"INSERT INTO import_jobs VALUES ({','.join('?' * len(names))})", [job[name] for name in names])

    draft = preview(root, saved(root, "answers-2.json", json.dumps(wide(200, rows=4))))["draft"]

    assert {collection_of(call) for call in named(draft)} == set(parts)


def test_a_column_of_mixed_types_beside_a_full_collection_is_named_and_not_offered(service):
    """Defect: `next` promised to keep the column, and the call drafted a collection with the key alone."""
    root = service.root
    table = [{**row, "mood": row["id"] if row["id"] % 2 else f"word {row['id']}"} for row in wide(128, rows=5)]
    kept_from(root, preview(root, saved(root, "answers.json", json.dumps(table)))["draft"])

    draft = preview(root, saved(root, "answers-2.json", json.dumps(table)))["draft"]

    assert "further_collection" not in draft and "extension" not in draft
    assert "No field can take mood, because the values have mixed types" in draft["next"]


@pytest.mark.parametrize("place", ["first", "last"])
def test_a_new_column_beside_a_full_collection_gets_a_further_collection(service, place):
    """Defect: the preview offered the extension of a full collection, a revise that adds nothing."""
    root, table = service.root, wide(128)
    drafts = keep_whole(root, preview(root, saved(root, "answers.json", json.dumps(table)))["draft"])
    assert len(drafts) == 1
    newer = [{"extra": f"e{row['id']}", **row} if place == "first" else {**row, "extra": f"e{row['id']}"} for row in table]

    draft = preview(root, saved(root, "answers-2.json", json.dumps(newer)))["draft"]

    assert "extension" not in draft and "send further_collection after the refresh" in draft["next"]
    [call] = named(draft)
    refresh(root, call)
    further = send(root, draft["further_collection"])["draft"]
    assert sorted(further["fields"]) == ["extra", "id"]
    members = [*drafts, kept_from(root, further)]
    assert joined(root, members) == {row["id"]: row for row in newer}
    # The next export refreshes both, and has nothing new.
    later = preview(root, saved(root, "answers-3.json", json.dumps(newer + [{**newer[0], "id": 90, "q001": "1/90"}])))["draft"]
    assert len(named(later)) == 2 and "further_collection" not in later and "extension" not in later


def test_collections_that_the_search_left_out_are_counted_and_no_extension_is_offered(service, monkeypatch):
    """Defect: the search compared a fixed number of collections and said nothing of the others, so the parts behind it
    were not refreshed, and their columns were offered as new ones."""
    monkeypatch.setattr(import_draft, "COMPARED_COLLECTIONS", 1)
    root, table = service.root, wide(300)
    keep_whole(root, preview(root, saved(root, "answers.json", json.dumps(table)))["draft"])
    newer = [{**row, "extra": f"e{row['id']}"} for row in table]
    path = saved(root, "answers-2.json", json.dumps(newer))
    # The parts of the file are known from their imports, so nothing is in doubt though one alone was compared.
    assert "extension" in preview(root, path)["draft"]
    for name in ("boats", "sheds"):
        kept_from(root, preview(root, saved(root, f"{name}.csv", f"id,name\n1,{name} 1\n2,{name} 2\n"), draft="create")["draft"])

    reply = preview(root, path)
    draft = reply["draft"]

    assert len(named(draft)) == 3 and reply["collections"]["partial"] is False
    assert "extension" not in draft and "further_collection" not in draft
    assert "2 more collections hold some of these ids and were not compared" in draft["next"]
    assert reply["collections"]["listed"][0]["extension"]["new_paths"] == ["extra"]  # the call that `next` points to


@pytest.mark.parametrize("columns,rows", [(300, 400), (1000, 60)])
def test_a_preview_within_its_real_time_limit_names_every_part_or_none(service, columns, rows):
    """Defect: on a file of ordinary size the time limit ended the search between the parts, and some were not named."""
    root, table = service.root, as_csv(wide(columns, rows))
    parts = len(keep_whole(root, preview(root, saved(root, "answers.csv", table), draft="create")["draft"]))
    path = saved(root, "answers-2.csv", table)

    drafts = [preview(root, path)["draft"] for _ in range(4)]

    assert {len(named(draft)) for draft in drafts if "retry" not in draft} == {parts}
    assert not any("extension" in draft for draft in drafts)


def test_a_named_column_is_kept_once_though_the_first_import_has_written_no_row(service, monkeypatch):
    """Defect: the preview for the rest, sent at once after the start, did not know the first collection yet."""
    root = service.root
    monkeypatch.setattr(importer, "run_jobs", lambda *_args, **_kwargs: {"batches": 0})  # the job waits for its turn
    path = saved(root, "answers.json", json.dumps(wide(200)))
    first = preview(root, path, mapping={"rows": "[]", "fields": {"verdict": "q190"}})["draft"]
    send(root, first["create"])
    send(root, first["start"])

    rest = send(root, first["left_out"]["keep_the_rest"])["draft"]

    assert rest["left_out"]["kept_elsewhere"] == ["q190"]


def test_the_daily_limit_in_the_middle_of_a_wide_file_says_what_is_missing(service, monkeypatch):
    monkeypatch.setattr(automatic_collection, "MAX_PER_WINDOW", 1)
    root, table = service.root, wide(300)
    # A file that the draft advises to reshape gets no count of collections beside that advice.
    assert "still missing" not in preview(root, saved(root, "days.json", json.dumps(wide(1500))))["draft"]["next"]
    first = preview(root, saved(root, "answers.json", json.dumps(table)))["draft"]
    assert "3 collections are still missing, this one included" in first["next"]
    members = [kept_from(root, first)]
    second = send(root, first["left_out"]["keep_the_rest"])["draft"]
    assert "2 collections are still missing, this one included" in second["next"]

    with pytest.raises(Exception, match="automatically in the last 24 hours"):
        send(root, second["create"])

    # After the person's yes, the same calls without `automatic` go on.
    arguments = second["create"]["args"].get("arguments") or second["create"]["args"]
    arguments.pop("automatic")
    members.append(kept_from(root, second))
    last = send(root, second["left_out"]["keep_the_rest"])["draft"]
    assert "1 collection is still missing, this one included" in last["next"]
    (last["create"]["args"].get("arguments") or last["create"]["args"]).pop("automatic")
    members.append(kept_from(root, last))
    assert joined(root, members) == {row["id"]: row for row in table}

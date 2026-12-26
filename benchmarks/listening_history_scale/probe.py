"""Query times and scheduled-run writes of a connected listening collection at 100,000 plays.

A manual instrument, not a CI test: README.md says how to run it. It drives the served tool path against the local
provider origin from the test suite, with the shipped query deadlines. Every artist, album, track and play is invented.
"""

# ruff: noqa: F811 - fixtures imported from other modules are redefined as test arguments
from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import io
import json
import os
import random
import statistics
import time
import zipfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import pytest
from test_collection_store_service import (  # noqa: F401 - the served vault fixture
    call,
    service,
    store_meta,
)
from test_connected_sources import (  # noqa: F401 - the provider origin and capture setting fixtures
    ACCOUNT,
    origin,
    silent,
)
from test_governance_egress import write_rule, write_scope
from test_source_schedule import due, scheduled

from evermatter import (
    archive_members,
    connected_sources,
    source_refresh,
    source_runs,
    source_schedule,
    state_paths,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, governance, schema, types
from evermatter.vocabulary import registry

OUT = Path(os.environ["LISTENING_SCALE_OUT"])
PLAYS = int(os.environ.get("LISTENING_SCALE_PLAYS", "100000"))
ARTISTS = int(os.environ.get("LISTENING_SCALE_ARTISTS", "300"))
CYCLES = int(os.environ.get("LISTENING_SCALE_CYCLES", "100"))
REPEATS = int(os.environ.get("LISTENING_SCALE_REPEATS", "5"))
#: The share of plays that a second app also reported, a few seconds apart, for the duplicate sweep to mark.
DUPLICATES = float(os.environ.get("LISTENING_SCALE_DUPLICATES", "0.05"))
CLIENTS = ("invented scrobbler", "invented importer")
#: The longest the export import of the whole history may take before the probe gives up.
IMPORT_SECONDS = float(os.environ.get("LISTENING_SCALE_IMPORT_SECONDS", "3600"))
SEED = 20261219
PROVIDER = "listenbrainz"
#: The pass bar of one question under a uniform release (design D8).
PASS_SECONDS = 1.0
#: The history ends this long before the probe runs, so the hourly cycles' new plays stay in the past.
END_BEFORE_NOW = 5 * 86_400
YEARS = 5
#: The provider holds this much of the newest history for the probe's refreshes; the overlap reads two days of it.
HELD_SECONDS = 3 * 86_400
GROUP_PAGE = 200


def history(end: int) -> list[tuple[int, int, int, int, int]]:
    """Invented reports as (listened_at, artist, album, track, client), oldest first.

    Plays come in album sessions of a few tracks, by artists of uneven popularity, each played across a span of its
    own, so an artist has eras and some albums go unplayed for a year.
    """
    rng = random.Random(SEED)
    start = end - YEARS * 365 * 86_400
    weights = [1 / (n + 1) ** 0.8 for n in range(ARTISTS)]
    spans = []
    for _ in range(ARTISTS):
        first = rng.randrange(start, end - 90 * 86_400)
        spans.append((first, rng.randrange(first + 30 * 86_400, end - 3600)))
    albums = [rng.randint(2, 6) for _ in range(ARTISTS)]
    plays: list[tuple[int, int, int, int, int]] = []
    while len(plays) < PLAYS:
        artist = rng.choices(range(ARTISTS), weights)[0]
        at, album, first_track = rng.randrange(*spans[artist]), rng.randrange(albums[artist]), rng.randrange(12)
        for n in range(min(rng.randint(3, 12), PLAYS - len(plays))):
            plays.append((at + 240 * n, artist, album, (first_track + n) % 12, 0))
    # A second app reported some plays too, up to a minute later: the duplicate sweep marks one of each pair.
    plays += [(at + rng.randrange(1, 60), artist, album, track, 1)
              for at, artist, album, track, _ in rng.sample(plays, int(len(plays) * DUPLICATES))]
    plays.sort()
    return plays


def listen(number: int, at: int, artist: int, album: int, track: int, client: int = 0) -> dict:
    # Album and track titles repeat across artists, so grouping by artist is what keeps them apart.
    return {
        "listened_at": at, "inserted_at": at + 5, "recording_msid": f"msid-{number:07d}", "user_name": ACCOUNT,
        "track_metadata": {
            "artist_name": f"Artist {artist:03d}", "track_name": f"Track {track:02d}", "release_name": f"Album {album}",
            "additional_info": {"submission_client": CLIENTS[client]},
            "mbid_mapping": {"recording_mbid": f"rec-{artist}-{album}-{track}", "release_mbid": f"rel-{artist}-{album}",
                             "artist_mbids": [f"art-{artist}"]},
        },
    }


def export_import(root: Path, collection: str, plays) -> dict:
    """Import the whole history through the export preset, one member per month, and wait for its end."""
    months: dict[str, list[str]] = defaultdict(list)
    for number, play in enumerate(plays):
        day = dt.datetime.fromtimestamp(play[0], dt.UTC)
        # The provider's export names a month file without padding and writes listened_at as a float.
        months[f"listens/{day.year}/{day.month}.jsonl"].append(
            json.dumps(listen(number, *play) | {"listened_at": float(play[0])}))
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("user.json", json.dumps({"user_name": ACCOUNT}))
        for member in sorted(months):
            zipped.writestr(member, "\n".join(months[member]) + "\n")
    del months
    receipt, stored = archive_members.preserve_members(
        root, guard=contextlib.nullcontext, scope="device", category="export", filename="listens-export.zip",
        stream=archive, max_bytes=archive.getbuffer().nbytes, verified="upload")
    assert stored
    request = {"mode": "start", "source_ref": receipt["path"], "mapping": "listenbrainz-export"}
    started, resumed = time.perf_counter(), 0
    job = call(root, "record_memory", action="import", collection=collection, import_request=request)
    while True:
        status = call(root, "record_memory", action="import", collection=collection,
                      import_request={"mode": "status", "continuation": job["continuation"]})
        if status["state"] == "partial" and status.get("reason") == "time_cap" and resumed < 3:
            resumed += 1  # an identical start resumes a job its run window paused
            job = call(root, "record_memory", action="import", collection=collection, import_request=request)
        elif status["state"] != "running" or time.perf_counter() - started > IMPORT_SECONDS:
            return {"state": status["state"], "reason": status.get("reason"), "rows": status.get("rows"),
                    "resumed": resumed, "seconds": time.perf_counter() - started}
        time.sleep(2)


def grouped(root: Path, collection: str, query: dict) -> tuple[list[dict], dict, int]:
    """Every group of a reduction, a page at a time: the groups, the first page's plan and the pages read."""
    groups, after, pages, plan = [], None, 0, None
    while True:
        page = {"limit": GROUP_PAGE, **({"after": after} if after else {})}
        reply = call(root, "record_memory", action="query", collection=collection, query={**query, "page": page})
        groups += reply["groups"]
        pages += 1
        plan = plan or reply.get("plan")
        after = reply.get("next_cursor")
        if not after:
            return groups, plan or {}, pages


def counted(group: dict) -> bool:
    return group.get("play_counted") is not False


def questions(root: Path, collection: str, end: int, artists: list[str]) -> dict:
    """The four questions of design D8, each a callable that answers it end to end and returns what it read."""
    last_day = dt.datetime.fromtimestamp(end, dt.UTC).date()
    year_ago = (last_day - dt.timedelta(days=365)).isoformat()
    plays = {"plays": {"op": "count"}}

    def latest(name: str, mode: str = "execute") -> dict:
        return call(root, "record_memory", action="query", collection=collection, query={
            "version": 1, "mode": mode, "where": {"field": "artist", "op": "eq", "value": name},
            "select": ["listened_at", "track", "release"],
            "order_by": [{"field": "listened_at", "direction": "desc"}], "page": {"limit": 1}})

    def last_played():
        return {"answers": [(reply["rows"] or [{}])[0].get("listened_at") for reply in map(latest, artists)]}

    # An execute reply names no plan; an explain of the same query does, outside the timed answer.
    last_played.plan = lambda: latest(artists[0], "explain")["plan"]

    def top_artists():
        window = {"field": "listened_at", "bucket": "day", "from": (last_day - dt.timedelta(days=29)).isoformat(),
                  "to": last_day.isoformat()}
        groups, plan, pages = grouped(root, collection, {
            "version": 1, "group_by": [window, {"field": "artist"}, {"field": "play_counted"}], "aggregates": plays})
        totals = Counter()
        for group in filter(counted, groups):
            totals[group["artist"]] += group["plays"]
        return {"top": totals.most_common(10), "groups": len(groups), "pages": pages, "plan": plan}

    def neglected_albums():
        groups, plan, pages = grouped(root, collection, {
            "version": 1, "group_by": [{"field": "listened_at", "bucket": "week"}, {"field": "artist"},
                                       {"field": "release"}, {"field": "play_counted"}], "aggregates": plays})
        lifetime, latest = Counter(), {}
        for group in filter(counted, groups):
            album = (group["artist"], group["release"])
            lifetime[album] += group["plays"]
            latest[album] = max(latest.get(album, ""), group["listened_at"])
        # Each week bucket is named by its first day, so a week that began a year ago or later counts as recent.
        neglected = [album for album, plays_ in lifetime.items() if plays_ >= 10 and latest[album] < year_ago]
        return {"neglected": len(neglected), "albums": len(lifetime), "groups": len(groups), "pages": pages,
                "plan": plan}

    def eras():
        groups, plan, pages = grouped(root, collection, {
            "version": 1, "group_by": [{"field": "listened_at", "bucket": "week"}, {"field": "artist"},
                                       {"field": "play_counted"}], "aggregates": plays})
        years = Counter()
        for group in filter(counted, groups):
            years[(group["listened_at"][:4], group["artist"])] += group["plays"]
        return {"artist_years": len(years), "groups": len(groups), "pages": pages, "plan": plan}

    return {"last_played": last_played, "top_10_artists_30_days": top_artists,
            "neglected_albums": neglected_albums, "eras": eras}


def timed(asked) -> dict:
    """Ask one question REPEATS times: its median and slowest seconds, or the refusal that stopped it."""
    seconds, answer = [], None
    for _ in range(REPEATS):
        started = time.perf_counter()
        try:
            answer = asked()
        except OpError as refusal:
            return {"refused": refusal.code, "message": refusal.message, "after": time.perf_counter() - started}
        seconds.append(time.perf_counter() - started)
    return {**spread(seconds), "answer": answer}


def plan_of(explain) -> dict:
    try:
        return explain()
    except OpError as refusal:
        return {"refused": refusal.code}


def tree(path: Path) -> dict[str, tuple[int, int]]:
    files = {}
    for found in path.rglob("*"):
        with contextlib.suppress(FileNotFoundError):
            if found.is_file():
                stat = found.stat()
                files[str(found)] = (stat.st_size, stat.st_mtime_ns)
    return files


def written_bytes() -> int:
    for line in Path("/proc/self/io").read_text().splitlines():
        if line.startswith("write_bytes:"):
            return int(line.split()[1])
    raise RuntimeError("no write_bytes in /proc/self/io")


def jobs(root: Path) -> int:
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return reader.execute("SELECT count(*) FROM import_jobs").fetchone()[0]


def footprint(root: Path) -> dict:
    return {"vault": tree(root), "state": tree(state_paths.vault_state_dir(root)), "written": written_bytes(),
            "jobs": jobs(root), "commits": int(store_meta(root)[schema.META_COMMIT_SEQ])}


def difference(before: dict, after: dict) -> dict:
    """Files created and changed, and the bytes they grew by, in the vault and in the external state; jobs, commits
    and the bytes this process wrote."""
    out = {}
    for area in ("vault", "state"):
        old, new = before[area], after[area]
        created = [path for path in new if path not in old]
        changed = [path for path in new if path in old and new[path] != old[path]]
        out[area] = {"created": len(created), "changed": len(changed),
                     "grown_bytes": sum(new[path][0] for path in created)
                     + sum(max(0, new[path][0] - old[path][0]) for path in changed),
                     "created_paths": sorted(created)[:20], "changed_paths": sorted(changed)[:20]}
    out.update(jobs=after["jobs"] - before["jobs"], commits=after["commits"] - before["commits"],
               process_written_bytes=after["written"] - before["written"])
    return out


def settle(root: Path, seconds: float = 600) -> dict:
    """Wait until no import job runs and no collection view waits to be installed, so a cycle's writes land inside
    its own count and a question does not queue behind them; the seconds waited, the seconds in which an import job
    still ran, and whether it settled."""
    started = time.monotonic()
    importing = 0.0
    while time.monotonic() - started < seconds:
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            running = reader.execute("SELECT 1 FROM import_jobs WHERE state='running' LIMIT 1").fetchone()
            views = reader.execute("SELECT 1 FROM projection_state WHERE state='pending' LIMIT 1").fetchone()
        if not running and not views:
            return {"seconds": time.monotonic() - started, "importing": importing, "settled": True}
        time.sleep(0.5)
        importing += 0.5 * bool(running)
    return {"seconds": time.monotonic() - started, "importing": importing, "settled": False}


def replica_behind(root: Path) -> bool:
    """Whether the vault's copy of the store lacks the store's last commit. The store publishes that copy at its own
    times, and a cycle that starts behind it pays for the copy."""
    meta = store_meta(root)
    head = json.loads(meta.get(schema.META_PUBLISHED_REPLICA_HEAD) or "null") or {}
    return head.get("commit_seq") != int(meta[schema.META_COMMIT_SEQ])


def caught_up(root: Path, seconds: float = 600) -> dict:
    """Wait until the vault's copy of the store holds its last commit; the seconds waited, and whether it did."""
    started = time.monotonic()
    while replica_behind(root) and time.monotonic() - started < seconds:
        time.sleep(1)
    return {"seconds": time.monotonic() - started, "caught_up": not replica_behind(root)}


def spread(values: list[float]) -> dict:
    return {"median": statistics.median(values), "slowest": max(values)} if values else {}


def stored(root: Path, collection: str) -> int:
    return call(root, "record_memory", action="query", collection=collection, query={
        "version": 1, "select": ["listened_at"], "page": {"limit": 1}})["coverage"]["rows_used"]


def cycles(root: Path, origin, collection: str, last: list, number: int, *, new_listen: bool) -> dict:
    """CYCLES scheduled runs an hour apart, each with one new play or none: what they wrote, the seconds each run
    took, and the seconds until the store was idle after it. The runs start once the vault's copy of the store is
    current, so a copy owed to earlier work is not counted against them; a run that starts behind it is counted.

    Each run's outcome, with its error code, and kept count come from the connection's run state, and so does the
    range still waiting for the duplicate sweep, which a run saves for the next one. The runs after the last one that
    began or ended with a range waiting are timed apart. `rows_added` is how many rows the collection gained.
    """
    settle(root)
    waited = caught_up(root)
    rows = stored(root, collection)
    before = footprint(root)
    runs, idle, importing, unsettled, behind = [], [], [], 0, 0
    outcomes, kept, sweep, failed = Counter(), Counter(), [], []
    for cycle in range(CYCLES):
        behind += replica_behind(root)
        if new_listen:
            last[0] += 3600
            number += 1
            origin.listens.append(listen(number, last[0], 0, 0, number % 12))
            origin.count += 1
        sweeping = source_runs.run_state(root, PROVIDER).get("sweep")
        due(root)
        started = time.perf_counter()
        assert source_schedule.tick(root) == PROVIDER
        runs.append(time.perf_counter() - started)
        state = source_runs.run_state(root, PROVIDER)
        attempt = state["last_attempt"]
        outcomes[":".join(filter(None, (attempt["outcome"], attempt.get("error"))))] += 1
        if attempt["outcome"] not in source_refresh.SUCCEEDED:
            failed.append(cycle)
        kept[state["last_attempt"].get("kept") or 0] += 1
        # The first run after an import widens the range from it, so a run that began with none can still sweep.
        if sweeping is not None or state.get("sweep") is not None:
            sweep.append({"cycle": cycle, "before": sweeping, "after": state.get("sweep")})
        settled = settle(root)
        idle.append(settled["seconds"])
        importing.append(settled["importing"])
        unsettled += not settled["settled"]
    added = stored(root, collection) - rows
    after_sweep = runs[sweep[-1]["cycle"] + 1:] if sweep else runs
    return difference(before, footprint(root)) | {
        "cycles": CYCLES, "rows_added": added, "outcomes": dict(outcomes),
        "failed_cycles": failed if len(failed) <= 10 else failed[:5] + failed[-5:],
        "kept_per_run": {str(n): c for n, c in sorted(kept.items())},
        "run_seconds": spread(runs), "run_seconds_after_sweep": spread(after_sweep) | {"runs": len(after_sweep)},
        "sweep": {"runs": len(sweep), "first": sweep[:3], "last": sweep[-2:]},
        "idle_after_seconds": spread(idle), "import_running_seconds": spread(importing), "unsettled": unsettled,
        "replica_wait_before": waited, "started_behind_replica": behind}


def mixed_release(root: Path, collection: str) -> None:
    """A policy that names one play, with a rule for the owner's own audience, so the owner's release varies by row.

    The collection keeps every row in the store under one summary page, so only a scope that names rows tells one
    row's release from another's (design D8).
    """
    cid = call(root, "record_memory", action="query", collection=collection, query={
        "version": 1, "select": ["listened_at"], "page": {"limit": 1}})["source"]["ref"]
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        declaration, builtin = reader.execute(
            "SELECT t.declaration_json, ct.builtin FROM collections c JOIN collection_type_versions t"
            " ON t.name=c.type_name AND t.version=c.type_version JOIN collection_types ct ON ct.name=c.type_name"
            " WHERE c.collection_id=?", (cid,)).fetchone()
        key = reader.execute("SELECT item_key FROM items WHERE collection_id=? LIMIT 1", (cid,)).fetchone()[0]
    item_type = types.parse_declaration(json.loads(declaration), builtin=bool(builtin)).item_type
    write_scope(root, paths="Notes/**")
    scope = root / "Knowledge Base" / "_Governance" / "scopes" / "patterns.yaml"
    scope.write_text(scope.read_text() + f"refs: [{governance.row_prefix(item_type, cid)}{key}]\n")
    write_rule(root, ceiling=3, audience="owner")


@pytest.mark.query_deadline
def test_listening_history_at_scale(service, origin, silent, monkeypatch):
    shipped = {row.key: row for row in connected_sources.parse(registry.pack_entries(connected_sources.PACK))}
    # The local origin's address, with the shipped paging and overlap, so each run reads what a real one reads.
    local = tuple(dataclasses.replace(row, page_size=shipped[row.key].page_size, max_pages=shipped[row.key].max_pages,
                                      overlap_seconds=shipped[row.key].overlap_seconds)
                  if row.role == "source" else row for row in connected_sources.rows())
    monkeypatch.setattr(connected_sources, "rows", lambda: local)
    root = service.root
    # Each marking step's tally, from the reply that a scheduled tick does not return.
    marking, mark = [], source_refresh._mark_duplicates

    def tallied(*args):
        mark(*args)
        if (tally := (args[3].get("diagnostics") or {}).get("duplicates")) is not None:
            marking.append(tally)

    monkeypatch.setattr(source_refresh, "_mark_duplicates", tallied)
    end = int(time.time()) - END_BEFORE_NOW
    plays = history(end)
    newest = plays[-1][0]
    origin.listens = [listen(number, *play) for number, play in enumerate(plays) if play[0] > newest - HELD_SECONDS]
    origin.count, origin.oldest = len(plays), plays[0][0]
    report: dict = {"config": {"plays": PLAYS, "artists": ARTISTS, "cycles": CYCLES, "repeats": REPEATS,
                               "years": YEARS, "pass_seconds": PASS_SECONDS}}

    try:
        created = scheduled(root, {"every": "1h"}, account=ACCOUNT)
        collection = created["collection"]
        report["import"] = export_import(root, collection, plays)
        report["import"]["idle_after"] = settle(root, IMPORT_SECONDS)
        report["rows_used"] = call(root, "record_memory", action="query", collection=collection, query={
            "version": 1, "select": ["listened_at"], "page": {"limit": 1}})["coverage"]["rows_used"]
        popular = Counter(play[1] for play in plays).most_common()
        artists = [f"Artist {popular[0][0]:03d}", f"Artist {popular[len(popular) // 2][0]:03d}",
                   f"Artist {popular[-1][0]:03d}"]
        asked = questions(root, collection, newest, artists)
        report["uniform"] = {name: timed(question) for name, question in asked.items()}
        report["uniform"]["last_played"]["plan"] = plan_of(asked["last_played"].plan)
        for result in report["uniform"].values():
            result["passes"] = "median" in result and result["median"] <= PASS_SECONDS
        last = [newest]
        report["quiet_cycles"] = cycles(root, origin, collection, last, len(plays), new_listen=False)
        report["one_listen_cycles"] = cycles(root, origin, collection, last, len(plays) + CYCLES, new_listen=True)
        # Counted through the week rollup: a filter on play_counted has no index and walks every row.
        weeks, _, _ = grouped(root, collection, {
            "version": 1, "group_by": [{"field": "listened_at", "bucket": "week"}, {"field": "artist"},
                                       {"field": "play_counted"}], "aggregates": {"plays": {"op": "count"}}})
        report["mark_runs"] = {"runs": len(marking), "marked": sum(t["marked"] for t in marking),
                               "failed": sum(t.get("failed", 0) for t in marking),
                               "refusals": sorted({t["first_refusal"] for t in marking if t.get("first_refusal")})}
        report["marked"] = sum(group["plays"] for group in weeks if group.get("play_counted") is False)
        try:  # the same count from the rows, which a large history refuses for its cost
            report["marked_rows"] = call(root, "record_memory", action="query", collection=collection, limit=1,
                                         filters=[{"column": "play_counted", "op": "eq", "value": False}])["total_matched"]
        except OpError as error:
            report["marked_rows"] = {"refused": error.code}
        report["config"]["duplicates"] = sum(play[4] for play in plays)
        mixed_release(root, collection)
        report["mixed"] = {name: timed(question) for name, question in asked.items()}
        report["mixed"]["last_played"]["plan"] = plan_of(asked["last_played"].plan)
    finally:
        # A part of the report survives a run that stops early.
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        # The fixture's stop publishes the store within this budget, which 100,000 rows outlast.
        monkeypatch.setattr(service.manager, "_mutation_timeout_seconds", 120.0)

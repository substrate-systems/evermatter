"""connected-sources: scheduled refreshes, keeping only new or changed listens, and the collection's coverage.

Every refresh runs through the served tool path against the local TLS origin of `test_connected_sources`, and every
scheduled run through `source_schedule.tick`, which sends the same call the worker sends. Every listen is invented.
"""

# ruff: noqa: F811 - fixtures imported from other modules are redefined as test arguments
from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import time
import zipfile

import pytest
from test_collection_store_s1_gate import _until
from test_collection_store_service import (  # noqa: F401 - the served vault fixture
    OWNER,
    call,
    service,
    store_meta,
)
from test_connected_sources import (  # noqa: F401 - the provider origin and capture setting fixtures
    ACCOUNT,
    T0,
    evidence,
    listen,
    origin,
    plays,
    refresh,
    refused,
    silent,
)

from evermatter import (
    archive_members,
    auth_sessions,
    commands,
    connected_sources,
    source_refresh,
    source_runs,
    source_schedule,
    writer_lease,
)
from evermatter.collection_store import connection, importer, schema
from evermatter.governance import egress
from evermatter.governance.principal import ClientBinding, OriginSessionBinding, request_scope
from evermatter.vocabulary import registry

PROVIDER = "listenbrainz"


def scheduled(root, schedule, principal=OWNER, **connection):
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")
    with request_scope(principal):
        return writer_lease.invoke_command(command, root, action="refresh_source",
                                           connection={"provider": PROVIDER, **connection}, schedule=schedule)


def due(root, seconds_ago=1):
    """Make the saved schedule due now, as the clock reaching its next run would."""
    source_runs.update(root, PROVIDER, source_schedule.KIND,
                       lambda record: record.update(next_due=time.time() - seconds_ago))


def mbids(root, collection):
    reply = call(root, "record_memory", action="query", collection=collection,
                 query={"version": 1, "select": ["recording_msid", "recording_mbid"], "page": {"limit": 100}})
    return {row["recording_msid"]: row.get("recording_mbid") for row in reply["rows"]}


def connected(root):
    """A connection holding two listens a minute apart."""
    return refresh(root, provider=PROVIDER, account=ACCOUNT)


# --- Keeping only new or changed listens ----------------------------------------------------------------------------


def test_a_late_mbid_fill_is_kept_and_an_unchanged_listen_is_not(service, origin, silent):
    unmatched = listen(T0 + 60, "late")
    unmatched["track_metadata"]["mbid_mapping"] = None
    origin.listens = [listen(T0 + 50, "steady"), unmatched]
    created = connected(service.root)
    assert mbids(service.root, created["collection"]) == {"steady": "rec-steady", "late": None}
    origin.listens = [listen(T0 + 50, "steady"), listen(T0 + 60, "late")]  # the provider matched it later
    before = set(evidence(service.root))

    reply = refresh(service.root, provider=PROVIDER)

    assert reply["outcome"] == "refreshed", reply
    assert (reply["diagnostics"]["kept"], reply["diagnostics"]["unchanged"]) == (1, 1)
    assert mbids(service.root, created["collection"]) == {"steady": "rec-steady", "late": "rec-late"}
    (kept,) = set(evidence(service.root)) - before
    assert [item["recording_msid"] for item in json.loads(kept.read_bytes())["items"]] == ["late"]


def test_a_quiet_refresh_leaves_the_vault_unchanged_and_moves_the_last_success(service, origin, silent):
    origin.listens = [listen(T0, "m0"), listen(T0 + 20, "m1")]
    first = connected(service.root)
    commits, kept = store_meta(service.root)[schema.META_COMMIT_SEQ], evidence(service.root)
    time.sleep(1.1)  # the run state names whole seconds

    again = refresh(service.root, provider=PROVIDER)

    assert again["outcome"] == "up_to_date" and again["saved_to_vault"] is False, again
    assert (store_meta(service.root)[schema.META_COMMIT_SEQ], evidence(service.root)) == (commits, kept)
    assert again["coverage"]["last_success"] > first["coverage"]["last_success"]


def test_an_invalid_listen_is_kept_once_and_counted_skipped_once(service, origin, silent):
    origin.listens = [listen(T0, "seed")]
    connected(service.root)
    odd = listen(T0 + 10, "odd")
    odd["recording_msid"] = ["not", "an", "id"]  # no text field holds a list: the import skips it
    origin.listens += [odd, listen(T0 + 20, "good")]

    kept = refresh(service.root, provider=PROVIDER)
    files = len(evidence(service.root))
    again = refresh(service.root, provider=PROVIDER)  # the overlap fetches the odd listen again

    assert kept["outcome"] == "refreshed" and kept["coverage"]["skipped"] == 1, kept
    assert again["outcome"] == "up_to_date", again
    assert len(evidence(service.root)) == files and again["coverage"]["skipped"] == 1
    # Three counted, two stored, one skipped: nothing is missing, so no bound is claimed.
    assert "missing_at_least" not in again["coverage"]


# --- Coverage ---------------------------------------------------------------------------------------------------------


def test_a_failed_count_read_stays_unknown_and_the_refresh_goes_on(service, origin, silent):
    origin.listens = [listen(T0, "m0")]
    origin.count_next = [(503, {}, b'{"error": "unavailable"}')]

    reply = connected(service.root)

    assert reply["outcome"] == "refreshed", reply
    assert reply["coverage"]["provider_count"] == "unknown"
    assert reply["coverage"]["missing_at_least"] == "unknown"
    assert reply["coverage"]["stored"] == 1


def test_a_gap_and_missing_older_history_are_reported_with_the_export_as_the_fix(service, origin, silent):
    origin.listens = [listen(T0, "m0"), listen(T0 + 60, "m1")]
    origin.count, origin.oldest = 5000, T0 - 365 * 86_400

    reply = connected(service.root)
    coverage = reply["coverage"]

    assert (coverage["provider_count"], coverage["stored"], coverage["skipped"]) == (5000, 2, 0)
    assert coverage["missing_at_least"] == 4998
    assert coverage["older_history_missing"] is True
    assert "export" in reply["message"] and reply["outcome"] == "refreshed"
    # A refresh never pages backwards to close the gap.
    assert not any("max_ts" in request for request in origin.requests)
    # The plain read, which agents use most, carries the same coverage and names the gap and its fix in one sentence.
    # Chosen columns take the store's sealed snapshot route, whose reply a coverage key added in the command refuses.
    plain = call(service.root, "record_memory", action="query", collection=reply["collection"],
                 sort_by="listened_at", descending=True, limit=1, columns=["listened_at", "artist", "track"])
    assert plain["coverage"]["missing_at_least"] == 4998 and "export" in plain["coverage"]["note"], plain


def test_a_query_of_the_connected_collection_carries_its_coverage(service, origin, silent):
    origin.listens = [listen(T0, "m0"), listen(T0 + 60, "m1")]
    created = connected(service.root)

    answer = call(service.root, "record_memory", action="query", collection=created["collection"],
                  query={"version": 1, "select": ["listened_at"], "page": {"limit": 10}})

    coverage = answer["coverage"]
    assert (coverage["stored"], coverage["provider_count"]) == (2, 2)
    assert (coverage["newest_stored"], coverage["oldest_stored"]) == ("2025-12-06T05:47:40Z", "2025-12-06T05:46:40Z")
    assert coverage["schedule"] == {"state": "off"} and coverage["stale"] is False
    # A connected collection lives in the store, in summary mode, which has no row limit.
    assert (coverage["rows_used"], coverage["row_limit"]) == (2, None)


def test_a_schedule_with_no_success_for_two_of_its_cadences_shows_stale(service, origin, silent, monkeypatch):
    monkeypatch.delenv(source_schedule.DEFAULT_ENV, raising=False)
    origin.listens = [listen(T0, "m0")]
    created = scheduled(service.root, {"every": "15m"}, account=ACCOUNT)
    assert created["coverage"]["stale"] is False
    # 31 minutes: past two 15-minute cadences, yet within two of the hourly service default.
    late = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 31 * 60))
    source_runs.update(service.root, PROVIDER, "run", lambda record: record.update(last_success=late))

    answer = call(service.root, "record_memory", action="query", collection=created["collection"],
                  query={"version": 1, "select": ["listened_at"], "page": {"limit": 10}})

    assert answer["coverage"]["stale"] is True and answer["coverage"]["last_success"] == late
    assert late in answer["coverage"]["note"], answer["coverage"]


# --- Turning a schedule on and off ----------------------------------------------------------------------------------


def test_turning_a_schedule_on_refreshes_now_and_names_the_next_run(service, origin, silent):
    origin.listens = [listen(T0, "m0")]
    connected(service.root)
    origin.listens.append(listen(T0 + 30, "m1"))

    reply = scheduled(service.root, {"every": "2h"})

    assert reply["outcome"] == "refreshed", reply
    shown = reply["coverage"]["schedule"]
    assert (shown["state"], shown["every"]) == ("on", "2h")
    # Beside zero skips, a "skipped since" date reads to a model as missing listens, so it is left out.
    assert reply["coverage"]["skipped"] == 0 and "skipped_since" not in reply["coverage"]
    assert shown["next_run"] in reply["message"]
    # Nothing in the reply names the owner it runs as.
    assert "audience" not in json.dumps(reply) and "owner" not in json.dumps(shown)
    # A process without the schedule worker, such as a stdio server, does not promise that it runs the schedule.
    assert "This server process runs no scheduled refreshes" in reply["message"]


def test_a_schedule_that_no_process_ran_shows_when_it_fell_due(service, origin, silent):
    origin.listens = [listen(T0, "m0")]
    scheduled(service.root, {"every": "1h"}, account=ACCOUNT)
    due(service.root, seconds_ago=3600)

    shown = source_schedule.status(service.root, PROVIDER)

    assert shown["overdue"] is True and shown["next_run"] < source_runs.now(), shown
    # A process that died mid-run leaves its running mark; a cadence later it no longer hides that the run is late.
    died = time.time() - 2 * 3600
    source_runs.update(service.root, PROVIDER, source_schedule.KIND,
                       lambda saved: saved.update(next_due=died, running=died))
    assert source_schedule.status(service.root, PROVIDER)["overdue"] is True


def test_a_cadence_below_the_least_is_refused_before_anything_is_sent(service, origin, silent):
    origin.listens = [listen(T0, "m0")]

    error = refused(scheduled, service.root, {"every": "5m"}, account=ACCOUNT)

    assert error.code == "CONNECTED_SOURCE_SCHEDULE_INVALID" and "15m" in error.message
    assert origin.requests == [] and origin.counts == [] and evidence(service.root) == []
    assert source_runs.read(service.root, PROVIDER, source_schedule.KIND) is None


def test_a_refresh_while_another_holds_the_connection_answers_retry_later(service, origin, silent):
    origin.listens = [listen(T0, "m0")]
    connected(service.root)
    sent = len(origin.requests)

    with source_runs.refreshing(service.root, PROVIDER) as held:
        assert held
        reply = refresh(service.root, provider=PROVIDER)

    assert reply["outcome"] == "retry_later" and len(origin.requests) == sent, reply
    # The reply that fetched nothing still states what the collection holds.
    assert reply["coverage"]["stored"] == 1 and reply["coverage"]["last_attempt"]["outcome"] == "refreshed"


# --- Scheduled runs ---------------------------------------------------------------------------------------------------


def test_scheduled_runs_land_rows_after_the_enabling_client_signs_out(service, origin, silent, monkeypatch):
    session = OriginSessionBinding(session_id="enabling-session", generation="1", audience=OWNER.audience_id)
    client = dataclasses.replace(OWNER, origin_session=session,
                                 client_binding=ClientBinding(issuer="https://issuer.example", client_id="desktop"))
    signed_in = {"value": True}

    def login(who, **_kwargs):
        if who.origin_session == session and not signed_in["value"]:
            return auth_sessions.OriginLogin.NOT_VALID
        return auth_sessions.OriginLogin.VALID

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", login)
    origin.listens = [listen(T0, "m0")]
    created = scheduled(service.root, {"every": "1h"}, principal=client, account=ACCOUNT)
    assert created["coverage"]["schedule"]["state"] == "on", created
    signed_in["value"] = False  # the client that turned the schedule on signs out
    origin.listens.append(listen(T0 + 30, "m1"))
    due(service.root)

    assert source_schedule.tick(service.root) == PROVIDER

    assert [msid for _at, msid, *_rest in plays(service.root, created["collection"])] == ["m0", "m1"]
    # Any client of the owner controls the schedule, not only the one that turned it on.
    stopped = scheduled(service.root, "off")
    assert stopped["outcome"] == "schedule_off" and stopped["coverage"]["schedule"] == {"state": "off"}


def test_missed_slots_after_a_restart_run_once_even_while_requests_keep_the_service_busy(
        service, origin, silent, monkeypatch):
    origin.listens = [listen(T0, "m0")]
    scheduled(service.root, {"every": "1h"}, account=ACCOUNT)
    sent = len(origin.requests)
    due(service.root, seconds_ago=3 * 3600 + 5)  # down through three slots
    monkeypatch.setattr(source_schedule.foreground_priority, "in_flight", lambda: 1)
    monkeypatch.setattr(source_schedule, "QUIET_WAIT_SECONDS", 0.2)

    ran = [source_schedule.tick(service.root), source_schedule.tick(service.root)]

    assert ran == [PROVIDER, None] and len(origin.requests) == sent + 1
    shown = source_schedule.status(service.root, PROVIDER)
    assert shown["state"] == "on" and shown["next_run"] > source_runs.now()


def test_an_owner_identity_change_pauses_the_schedule_until_the_owner_sends_it_again(
        service, origin, silent, monkeypatch):
    origin.listens = [listen(T0, "m0")]
    scheduled(service.root, {"every": "1h"}, account=ACCOUNT)
    sent = len(origin.requests)
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "4242")
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", "github:4242")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://memory.example")
    due(service.root)

    assert source_schedule.tick(service.root) is None

    assert len(origin.requests) == sent
    paused = refresh(service.root, provider=PROVIDER)["coverage"]["schedule"]
    assert paused == {"state": "paused", "reason": "owner_changed"}
    assert scheduled(service.root, {"every": "1h"})["coverage"]["schedule"]["state"] == "on"


def test_no_scheduled_run_where_the_provider_row_is_off(service, origin, silent, monkeypatch):
    origin.listens = [listen(T0, "m0")]
    scheduled(service.root, {"every": "1h"}, account=ACCOUNT)
    sent = len(origin.requests)
    due(service.root)
    monkeypatch.setattr(connected_sources, "on_here", lambda _row: False)

    assert source_schedule.tick(service.root) is None

    assert len(origin.requests) == sent


def test_a_failed_scheduled_run_backs_off_and_a_provider_wait_is_no_failure(service, origin, silent):
    origin.listens = [listen(T0, "m0")]
    scheduled(service.root, {"every": "15m"}, account=ACCOUNT)
    due(service.root)
    origin.next = [(500, {}, b'{"error": "down"}')]

    started = time.time()
    source_schedule.tick(service.root)

    record = source_runs.read(service.root, PROVIDER, source_schedule.KIND)
    assert record["failures"] == 1 and record["next_due"] >= started + 2 * 900
    due(service.root)
    origin.next = [(429, {"X-RateLimit-Reset-In": "2400"}, b'{"error": "slow down"}')]
    source_schedule.tick(service.root)
    record = source_runs.read(service.root, PROVIDER, source_schedule.KIND)
    # No sooner than the provider asked, and no failure added.
    assert record["failures"] == 1 and record["next_due"] >= started + 2400


def test_a_busy_store_after_a_finished_run_is_no_failure(service, origin, silent, monkeypatch):
    """The rows landed, and a check of the reply then met a busy store: the next run keeps its cadence."""
    origin.listens = [listen(T0, "m0")]
    scheduled(service.root, {"every": "15m"}, account=ACCOUNT)
    origin.listens.append(listen(T0 + 60, "m1"))
    due(service.root)
    refused_replies = []

    def busy(collector, result):
        if isinstance(result, dict) and result.get("outcome") in source_refresh.SUCCEEDED and "diagnostics" in result:
            refused_replies.append(result["outcome"])
            raise connection.busy("another program holds the store")

    monkeypatch.setattr(egress, "released_item_count", busy)
    started = time.time()
    source_schedule.tick(service.root)

    record = source_runs.read(service.root, PROVIDER, source_schedule.KIND)
    assert len(refused_replies) == 1
    assert record["failures"] == 0 and record["next_due"] < started + 2 * 900


# --- The export import and duplicate plays -------------------------------------------------------------------------


def reported(at, msid, client, recording):
    """A listen of `recording` that one submission client reported; None stands for a listen that names no client."""
    item = listen(at, msid)
    item["track_metadata"]["mbid_mapping"]["recording_mbid"] = recording
    if client is None:
        del item["track_metadata"]["additional_info"]
    else:
        item["track_metadata"]["additional_info"]["submission_client"] = client
    return item


def marks(root, collection):
    """Each play's `play_counted` and the play its `duplicate_of` names."""
    reply = call(root, "record_memory", action="query", collection=collection, query={
        "version": 1, "select": ["item_key", "recording_msid", "play_counted", "duplicate_of"], "page": {"limit": 100}})
    named = {row["item_key"]: row["recording_msid"] for row in reply["rows"]}
    return {row["recording_msid"]: (row.get("play_counted"), named.get(row.get("duplicate_of")))
            for row in reply["rows"]}


def export_import(root, collection, months, folder=""):
    """Preserve an invented export zip of `months` ({member: listens}), its files under `folder`, and import it with
    the preset; its last status."""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr(folder + "user.json", json.dumps({"user_name": ACCOUNT}))
        zipped.writestr(folder + "feedback.jsonl", json.dumps({"recording_msid": "liked", "score": 1}) + "\n")
        for member, listens in months.items():
            zipped.writestr(folder + member, "".join(json.dumps(item) + "\n" for item in listens))
    receipt, stored = archive_members.preserve_members(
        root, guard=contextlib.nullcontext, scope="device", category="export", filename="listens-export.zip",
        stream=archive, max_bytes=archive.getbuffer().nbytes, verified="upload")
    assert stored
    job = call(root, "record_memory", action="import", collection=collection, import_request={
        "mode": "start", "source_ref": receipt["path"], "mapping": "listenbrainz-export"})

    def status():
        return call(root, "record_memory", action="import", collection=collection,
                    import_request={"mode": "status", "continuation": job["continuation"]})

    _until(lambda: status()["state"] != "running", 30)
    return status()


@pytest.mark.parametrize("folder", ["", "listens-export/"], ids=["at-the-root", "in-one-folder"])
def test_an_export_fills_older_history_adds_no_stored_listen_and_its_second_reports_are_marked(
        service, origin, silent, folder, monkeypatch):
    unmatched = listen(T0 + 50, "late")
    unmatched["track_metadata"]["mbid_mapping"] = None
    origin.listens = [unmatched]
    created = connected(service.root)
    # An archived listen can lack both the mapping and the client.
    bare = {"listened_at": T0 - 86_400, "recording_msid": "bare",
            "track_metadata": {"artist_name": "The Tide Tables", "track_name": "Ebb"}}
    broken = listen(T0 - 600, "broken")
    broken["recording_msid"] = ["not", "an", "id"]

    # The provider's export names month files without padding and writes listened_at as a float; a float second
    # still matches the stored listen's natural key.
    status = export_import(service.root, created["collection"], {
        "listens/2025/9.jsonl": [bare],
        "listens/2025/12.jsonl": [listen(T0 - 3600, "older"), broken, listen(T0 + 50, "late") | {
            "listened_at": float(T0 + 50)}, reported(T0 + 80, "relay", "importer B", "rec-late")]}, folder)

    assert status["state"] == "complete", status
    # The stored listen is updated with the mapping the provider filled since, never added again.
    assert (status["rows"]["inserted"], status["rows"]["updated"], status["rows"]["rejected"]) == (3, 1, 1), status
    assert mbids(service.root, created["collection"]) == {
        "bare": None, "older": "rec-older", "late": "rec-late", "relay": "rec-late"}
    origin.listens = [listen(T0 + 50, "late")]
    # A refresh with no time left to mark leaves the pair counted twice, and a read says so.
    budget = source_refresh.ASKED_MARK_SECONDS
    monkeypatch.setattr(source_refresh, "ASKED_MARK_SECONDS", 0.0)
    assert refresh(service.root, provider=PROVIDER)["coverage"]["unmarked_duplicates_from"] <= "2025-12-06T05:48:00Z"
    read = call(service.root, "record_memory", action="query", collection=created["collection"],
                sort_by="listened_at", descending=True, limit=1, columns=["listened_at", "artist", "track"])
    assert "count twice" in read["coverage"]["note"], read["coverage"]
    monkeypatch.setattr(source_refresh, "ASKED_MARK_SECONDS", budget)

    reply = refresh(service.root, provider=PROVIDER)

    assert reply["outcome"] == "up_to_date" and reply["saved_to_vault"] is True, reply
    assert "unmarked_duplicates_from" not in reply["coverage"], reply["coverage"]
    assert "now count once (1 marked)" in reply["message"]
    assert reply["coverage"]["skipped"] == 1 and "skipped_since" in reply["coverage"]  # the export's rejected listen
    assert marks(service.root, created["collection"]) == {
        "bare": (None, None), "older": (None, None), "late": (None, None), "relay": (False, "late")}
    again = refresh(service.root, provider=PROVIDER)
    assert again["saved_to_vault"] is False and again["coverage"]["skipped"] == 1, again


def test_two_apps_reporting_one_play_are_marked_once_and_a_repeat_stays_a_play(service, origin, silent):
    origin.listens = [listen(T0, "seed")]
    created = connected(service.root)
    origin.listens += [
        reported(T0 + 100, "a1", "scrobbler A", "rec-x"),
        reported(T0 + 160, "b1", "importer B", "rec-x"),  # the same play through the second path
        reported(T0 + 250, "a2", "scrobbler A", "rec-x"),  # a real repeat, inside the window of b1 alone
        reported(T0 + 400, "n1", None, "rec-y"),
        reported(T0 + 430, "b2", "importer B", "rec-y"),  # its only match names no client
    ]

    replies = [refresh(service.root, provider=PROVIDER)]
    while replies[-1]["more_available"] and len(replies) < 4:  # a refresh fetches two pages of three here
        replies.append(refresh(service.root, provider=PROVIDER))

    assert [reply["outcome"] for reply in replies] == ["refreshed", "refreshed"], replies
    expected = {"seed": (None, None), "a1": (None, None), "b1": (False, "a1"), "a2": (None, None),
                "n1": (None, None), "b2": (None, None)}
    assert marks(service.root, created["collection"]) == expected
    # Counted as coverage tells an agent to count: six rows, one of them b1 reported again.
    grouped = call(service.root, "record_memory", action="query", collection=created["collection"], query={
        "version": 1, "group_by": [{"field": "listened_at", "bucket": "day"}, {"field": "artist"},
                                   {"field": "play_counted"}], "aggregates": {"plays": {"op": "count"}}})
    rule = grouped["coverage"]["count_plays"]
    assert "group by play_counted" in rule.lower()
    # A shape the rule names is answered from the stored totals, not by walking every play.
    assert "a day or week bucket of listened_at, then artist, play_counted;" in rule
    assert grouped["plan"]["strategy"] == "rollup", grouped["plan"]
    assert sum(group["plays"] for group in grouped["groups"] if group.get("play_counted") is not False) == 5
    # With no export, the job read still moves on: from the start of time it would walk every job on each refresh.
    assert source_runs.run_state(service.root, PROVIDER)["exports"]["since"] > "2000"
    again = refresh(service.root, provider=PROVIDER)  # the overlap fetches b2 again, unchanged
    assert again["outcome"] == "up_to_date" and again["saved_to_vault"] is False, again
    assert marks(service.root, created["collection"]) == expected


def test_a_paused_export_import_lets_the_job_read_move_on_and_is_settled_once_continued(
        service, origin, silent, monkeypatch):
    origin.listens = [listen(T0 + 50, "late")]
    created = connected(service.root)
    window = importer.JOB_WINDOW_SECONDS
    monkeypatch.setattr(importer, "JOB_WINDOW_SECONDS", 0)  # the job pauses before its first batch
    paused = export_import(service.root, created["collection"], {
        "listens/2025/12.jsonl": [listen(T0 + 50, "late"), reported(T0 + 80, "relay", "importer B", "rec-late")]})
    assert (paused["state"], paused["reason"]) == ("partial", "time_cap"), paused
    monkeypatch.setattr(importer, "JOB_WINDOW_SECONDS", window)
    later = export_import(service.root, created["collection"], {"listens/2025/11.jsonl": [listen(T0 - 3600, "older")]})
    assert later["state"] == "complete", later
    job, newer = importer.saved_import_jobs(service.root, source_runs.run_state(service.root, PROVIDER)["collection_id"],
                                            "listenbrainz-export", since=None)

    refresh(service.root, provider=PROVIDER)

    # The paused job is read again by its key, so the range read moves on to the newer job instead of starting at
    # the paused one on every later refresh.
    exports = source_runs.run_state(service.root, PROVIDER)["exports"]
    assert exports["open"] == [job["continuation"]] and exports["since"] >= newer["created_at"] > job["created_at"]
    call(service.root, "record_memory", action="import", collection=created["collection"],
         import_request={"mode": "start", "continuation": job["continuation"]})
    _until(lambda: call(service.root, "record_memory", action="import", collection=created["collection"],
                        import_request={"mode": "status", "continuation": job["continuation"]})["state"]
           == "complete", 30)

    reply = refresh(service.root, provider=PROVIDER)

    assert source_runs.run_state(service.root, PROVIDER)["exports"]["open"] == []
    assert marks(service.root, created["collection"])["relay"] == (False, "late"), reply


# --- The pack and the worker ----------------------------------------------------------------------------------------


def test_a_count_url_on_another_host_fails_the_pack_load():
    (entry,) = [entry for entry in registry.pack_entries(connected_sources.PACK) if entry.key == PROVIDER]
    attributes = {**entry.attributes,
                  "count": {"url": "https://counts.example/1/user/{account}/listen-count", "value": "payload.count"}}

    with pytest.raises(registry.RegistryError, match="count.url"):
        connected_sources.parse([dataclasses.replace(entry, attributes=attributes)])


def test_the_worker_stops_with_the_service_and_the_off_switch_holds_it(tmp_path, monkeypatch):
    thread = source_schedule.start(tmp_path)
    assert thread is not None and thread.is_alive()

    source_schedule.stop(tmp_path)

    assert not thread.is_alive()
    monkeypatch.setenv(source_schedule.DISABLE_ENV, "1")
    assert source_schedule.start(tmp_path) is None

"""The store-move mode's own decisions: what a wrong edit would otherwise show only after its long run on a cluster."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import httpx
import pytest
import yaml
from cellctl.manifests import (
    HOLD_ANNOTATION,
    STORE_MIGRATION_ANNOTATION,
    STORE_RESTORE_POINT_ANNOTATION,
    STORE_SERVED_ANNOTATION,
    TARGET_APPLIED_ANNOTATION,
    UPGRADE_TARGET_ANNOTATION,
)

from cloud_rehearsal import build, images, store_move
from cloud_rehearsal.__main__ import _parser, main
from cloud_rehearsal.report import StepFailure, StepRecord


def test_the_flag_runs_alone(capsys) -> None:
    assert _parser().parse_args(["run", "--store-move"]).store_move is True
    with pytest.raises(SystemExit):
        main(["run", "--store-move", "--release"])
    assert "runs alone; remove" in capsys.readouterr().err


def test_every_proof_needs_only_earlier_ones() -> None:
    seen: set[int] = set()
    for number, _proof, needs in store_move.PROOFS:
        assert set(needs) <= seen
        seen.add(number)


def test_the_settings_are_what_cellctl_parses() -> None:
    settings = dict(item.split("=", 1) for item in store_move.store_settings(named=["a", "b"], back=["c"], retry={"b": "f0"}))
    assert {name: json.loads(value) for name, value in settings.items()} == {
        "CELLCTL_STORE_MIGRATION_CELL_IDS": ["a", "b"], "CELLCTL_STORE_MIGRATION_ROLLBACK_CELL_IDS": ["c"],
        "CELLCTL_STORE_MIGRATION_RETRY_AFTER": {"b": "f0"}}


def row(kind: str | None, minute: int) -> dict:
    return {"hold_kind": kind, "hold_started_at": dt.datetime(2030, 1, 1, 0, minute, tzinfo=dt.UTC)}


def subject(*holds: store_move.Hold) -> store_move.StoreMove:
    async def wait_cell(*_args, **_kwargs) -> dict:
        return {}

    ctx = SimpleNamespace(wait_cell=wait_cell)
    return store_move.StoreMove(ctx, store_move.HoldWatch(ctx, holds=list(holds)))


def check(moves: store_move.StoreMove, **expected) -> StepRecord:
    record = StepRecord(14, "check")
    asyncio.run(moves.one_hold(record, SimpleNamespace(label="B", cell_id="b"), 0, **expected))
    return record


def test_the_watch_counts_a_hold_once_and_keeps_what_an_ending_hold_clears() -> None:
    watch = store_move.HoldWatch(SimpleNamespace())
    first = watch.note("B", row("upgrade", 1))
    assert first is not None and watch.note("B", row("upgrade", 1)) is first
    watch.read(first, {UPGRADE_TARGET_ANNOTATION: "v2", STORE_MIGRATION_ANNOTATION: "migrate:f0"})
    watch.read(first, {})
    assert (first.target, first.store_action) == ("v2", "migrate:f0")
    assert watch.note("B", row(None, 1)) is None
    assert watch.note("B", row("upgrade", 2)) is not first
    assert len(watch.of(SimpleNamespace(label="B"))) == 2


def test_a_hold_says_how_long_a_ready_cell_could_still_be_restored() -> None:
    def at(second: int) -> dt.datetime:
        return dt.datetime(2026, 1, 1, tzinfo=dt.UTC) + dt.timedelta(seconds=second)

    def cell(ready: int, **annotations: str) -> dict:
        return {"metadata": {"annotations": annotations}, "status": {"readyReplicas": ready}}

    watch = store_move.HoldWatch(SimpleNamespace())
    hold = watch.note("B", row("upgrade", 1))
    # The pod from before the hold is Ready first, and its time must not count.
    for second, ready in ((0, 1), (5, 0), (60, 1), (61, 1)):
        hold.saw(cell(ready), at(second))
    assert hold.seconds_from_ready_to_safe() is None and hold.summary()["marked_as_served"] is False
    hold.saw(cell(1, **{STORE_SERVED_ANNOTATION: "true"}), at(64))
    watch.end_others("B", watch.note("B", row(None, 1)), at(90))
    assert hold.summary()["seconds_from_ready_to_safe"] == 4.0 and hold.summary()["marked_as_served"] is True

    # A hold that ends without the mark is safe from its end on.
    later = watch.note("B", row("upgrade", 2))
    later.saw(cell(0), at(100))
    later.saw(cell(1), at(110))
    watch.end_others("B", later, at(111))
    assert later.ended_at is None
    watch.end_others("B", None, at(112))
    assert later.seconds_from_ready_to_safe() == 2.0


@pytest.mark.parametrize("line", ["the cell is ready", "WARNING vault_store_compaction_failed code=X"])
def test_a_way_back_that_was_not_compacted_fails(line) -> None:
    cluster = SimpleNamespace(
        runtime_pod=lambda _cell: {"metadata": {"name": "cell-0"}}, exec_in=lambda *_args: SimpleNamespace(stdout="0\n"),
        kubectl=lambda *_args: SimpleNamespace(stdout=f"started\n{line}\n"))
    moves, record = store_move.StoreMove(cluster, store_move.HoldWatch(cluster)), StepRecord(22, "check")
    failed = "compaction" in line
    with pytest.raises(StepFailure) if failed else contextlib.nullcontext():
        asyncio.run(moves.compacted(record, SimpleNamespace(label="C", cell_id="c")))
    assert record.evidence["after_the_way_back"] == {"free_pages": 0, "failed_compactions": int(failed)}


def test_the_free_pages_script_reads_the_store_and_changes_nothing(tmp_path, monkeypatch, capsys) -> None:
    store = tmp_path / "store.sqlite"
    with sqlite3.connect(store) as database:
        database.execute("CREATE TABLE pages (body TEXT)")
        database.executemany("INSERT INTO pages VALUES (?)", [("x" * 4000,)] * 50)
    with sqlite3.connect(store) as database:
        database.execute("DROP TABLE pages")
    package = ModuleType("evermatter.collection_store")
    package.connection = SimpleNamespace(store_path=lambda _vault: store)
    monkeypatch.setitem(sys.modules, "evermatter", ModuleType("evermatter"))
    monkeypatch.setitem(sys.modules, "evermatter.collection_store", package)
    before = store.read_bytes()
    exec(store_move.FREE_PAGES, {})  # noqa: S102 - the script that the rehearsal runs in the pod
    assert int(capsys.readouterr().out) > 0 and store.read_bytes() == before


@pytest.mark.parametrize(("env", "checked"), [
    ([{"name": "EVERMATTER_CLOUD_STORE_BACKUP_CHECKS", "value": "1"}], True), ([], False),
    ([{"name": "EXOMEM_CLOUD_STORE_BACKUP_CHECKS", "value": "0"}], False),
])
def test_a_backup_hold_says_whether_its_job_checks_the_store(env, checked) -> None:
    def job(name: str, env: list) -> dict:
        return {"metadata": {"name": name}, "spec": {"template": {"spec": {"containers": [{"name": "cell", "env": env}]}}}}

    assert store_move.store_check_of({"items": [job("cell-restore-1", []), job("cell-backup-1", env)]}) is checked
    assert store_move.store_check_of({"items": [job("cell-restore-1", env)]}) is None


def test_a_hold_that_moves_the_cell_on_its_own_image_passes() -> None:
    hold = store_move.Hold("B", "upgrade", "1", "v1", "v1", "migrate", True)
    assert check(subject(hold), image="v1", keeps_image=True, action="migrate").evidence["B_holds"][0]["keeps_image"] is True


@pytest.mark.parametrize("holds", [
    # A second attempt, an attempt on the old image, a move without a restore point, and a restored cell.
    [store_move.Hold("B", "upgrade", "1", "v2", "v1", "migrate", True), store_move.Hold("B", "upgrade", "2", "v2", "v2", "migrate", True)],
    [store_move.Hold("B", "upgrade", "1", "v1", "v1", "migrate", True)],
    [store_move.Hold("B", "upgrade", "1", "v2", "v1", "migrate", False)],
    [store_move.Hold("B", "upgrade", "1", "v2", "v1", "migrate", True), store_move.Hold("B", "restore", "2")],
    [store_move.Hold("B", "upgrade", "1", "v2", "v1", None, False)],
])
def test_a_hold_that_is_not_the_one_asked_for_fails(holds) -> None:
    with pytest.raises(StepFailure):
        check(subject(*holds), image="v2", keeps_image=False, action="migrate")


def test_the_cells_start_on_the_published_image_unchanged(monkeypatch) -> None:
    ran = []
    monkeypatch.setattr(build, "run", lambda command, **_kwargs: ran.append(command))
    tag = build.pull_published_cell("r1")
    assert ran == [["docker", "pull", "--quiet", images.PUBLISHED_CELL], ["docker", "tag", images.PUBLISHED_CELL, tag]]
    assert "@sha256:" in images.PUBLISHED_CELL and tag.startswith(f"{build.CELL_REPOSITORY}:")


def test_a_path_in_the_container_is_found_through_its_closest_mount() -> None:
    mounts = [{"Destination": "/var/lib", "Source": "/outer"}, {"Destination": "/var/lib/k3s", "Source": "/inner/_data"}]
    assert store_move.host_path(mounts, "/var/lib/k3s/storage/one") == "/inner/_data/storage/one"
    with pytest.raises(StepFailure):
        store_move.host_path(mounts, "/var/library/one")


def test_the_broken_header_does_not_parse() -> None:
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(store_move.BROKEN_HEADER.split("---\n")[1])


@pytest.fixture
def stopped_cell(tmp_path) -> dict:
    """A stopped cell's volume: one indexed page, both broken pages, and an index that is marked as repaired."""

    vault = tmp_path / "vault"
    old = "Knowledge Base/Notes/old.md"
    for name in (old, *store_move.BROKEN_PAGES):
        (vault / name).parent.mkdir(parents=True, exist_ok=True)
        (vault / name).write_bytes(store_move.BROKEN_HEADER.encode())
    db = sqlite3.connect(tmp_path / "index.sqlite")
    db.execute("CREATE TABLE pages(path TEXT PRIMARY KEY, title TEXT, structure_json TEXT)")
    db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
    db.execute("INSERT INTO pages VALUES (?, 'Old', ?)", (old, json.dumps({"source_body_start": 7, "kept": 1})))
    db.execute("INSERT INTO meta VALUES ('source_body_offset_repair_v1', '1')")
    db.commit()
    db.close()
    return {"volume": str(tmp_path), "index": "index.sqlite", "old_title": "Old", "late_name": "Late.md",
            "late_text": "late", "changed_title": "Old", "changed_text": "later", "broken": store_move.BROKEN_PAGES}


def leave_behind(asked: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", "-c", store_move.LEAVE_THE_INDEX_BEHIND, json.dumps(asked)],
                          capture_output=True, text=True, check=False)


def test_a_stopped_cell_is_left_with_a_missed_page_and_an_old_row(stopped_cell, tmp_path) -> None:
    ran = leave_behind(stopped_cell)
    assert ran.returncode == 0, ran.stderr
    assert store_move.left_behind(json.loads(ran.stdout)) == {
        "missed_page_on_disk": True, "missed_page_index_rows": 0, "changed_page_on_disk": True, "old_row_body_offset": None,
        "repair_marks_removed": 1, "broken_headers_as_written": 2}
    late = tmp_path / "vault/Knowledge Base/Notes/Late.md"
    assert late.read_text() == "late" and late.stat().st_uid == os.getuid()
    assert (tmp_path / "vault/Knowledge Base/Notes/old.md").read_text() == store_move.BROKEN_HEADER + "later"
    db = sqlite3.connect(tmp_path / "index.sqlite")
    assert [json.loads(shape) for (shape,) in db.execute("SELECT structure_json FROM pages")] == [
        {"source_body_start": None, "kept": 1}]
    assert db.execute("SELECT * FROM meta").fetchall() == []
    db.close()


def test_a_cell_without_the_page_to_age_is_not_prepared(stopped_cell) -> None:
    assert leave_behind({**stopped_cell, "old_title": "Absent"}).returncode != 0


@pytest.mark.parametrize("change", [
    {"missed_page_on_disk": False}, {"missed_page_index_rows": 1}, {"changed_page_on_disk": False}, {"old_row_body_offset": 7},
    {"broken_headers": {store_move.BROKEN_PAGES[0]: store_move.BROKEN_HEADER.encode().hex(), store_move.BROKEN_PAGES[1]: "00"}},
])
def test_a_state_that_was_repaired_before_the_attempt_fails(change) -> None:
    state = {"missed_page_on_disk": True, "missed_page_index_rows": 0, "changed_page_on_disk": True,
             "old_row_body_offset": None, "repair_marks_removed": 0,
             "broken_headers": dict.fromkeys(store_move.BROKEN_PAGES, store_move.BROKEN_HEADER.encode().hex())}
    store_move.left_behind(state)
    with pytest.raises(StepFailure):
        store_move.left_behind({**state, **change})


def prepare(monkeypatch, stopped_cell: dict, pods: list[list[str]]) -> tuple[store_move.StoreMove, StepRecord]:
    """Prepare a cell whose pod lists come in this order. The last list repeats."""

    def kube_json(*_args) -> dict:
        return {"items": pods.pop(0) if len(pods) > 1 else pods[0]}

    def run(command, **_kwargs) -> subprocess.CompletedProcess:
        assert not pods[0] or len(pods) == 1  # never while the server's own pod is still listed
        return leave_behind({**json.loads(command[-1]), "old_title": "Old", "changed_title": "Old"})

    monkeypatch.setattr(store_move, "run", run)
    moves = store_move.StoreMove(SimpleNamespace(kube_json=kube_json), store_move.HoldWatch(SimpleNamespace()))
    moves.pages["B"] = {}
    record = StepRecord(20, "prepare")
    place = {name: stopped_cell[name] for name in ("volume", "index")}
    asyncio.run(moves.leave_the_index_behind(record, SimpleNamespace(label="B", cell_id="b"), place))
    return moves, record


def test_the_cell_is_prepared_after_its_ending_pod_is_gone(monkeypatch, stopped_cell) -> None:
    moves, record = prepare(monkeypatch, stopped_cell, [["ending"], []])
    assert record.evidence["B_before_the_attempt"]["missed_page_index_rows"] == 0
    assert list(moves.pages["B"]) == ["Rehearsal late page B", "Store move B before 2"]


def test_a_cell_that_started_meanwhile_was_not_prepared(monkeypatch, stopped_cell) -> None:
    with pytest.raises(StepFailure, match="started again"):
        prepare(monkeypatch, stopped_cell, [[], ["next"]])


# Stands in for a cell's server: it publishes again and again, with the copy before it set aside for a moment.
PUBLISHER = """
import sqlite3, sys, time
from pathlib import Path
vault, store = Path.cwd(), Path(sys.argv[1])
db = sqlite3.connect(store)
db.execute("PRAGMA journal_mode=WAL")
db.execute("CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT)")
work = vault / "replicas/.exomem-collection-replica-work-1"
while True:
    with db:
        db.execute("INSERT OR REPLACE INTO store_meta VALUES ('pending', ?)", ('{"phase": "ready"}',))
    work.mkdir(parents=True)
    (work / ".exomem-collection-replica-aside-1").touch()
    print("published", flush=True)
    time.sleep(0.02)
    (work / ".exomem-collection-replica-aside-1").unlink()
    work.rmdir()
    with db:
        db.execute("DELETE FROM store_meta")
    time.sleep(0.02)
"""


def test_a_copy_from_the_middle_of_a_save_takes_the_place_of_a_stopped_cell(tmp_path) -> None:
    (tmp_path / "vault").mkdir()
    (tmp_path / "host").mkdir()
    asked = {"volume": str(tmp_path), "store": "host/store.sqlite", "replicas": "vault/replicas", "pending": "pending",
             "copy": ".copy", "roots": store_move.BACKED_UP_ROOTS, "seconds": 20}

    def script(text: str) -> list[str]:
        # The scripts know a server by the volume that its container mounts. This one has it as its working folder.
        return [sys.executable, "-I", "-c", text.replace("/root/data/vault", "/cwd"), json.dumps(asked)]

    server = subprocess.Popen([sys.executable, "-c", PUBLISHER, str(tmp_path / asked["store"])], cwd=tmp_path / "vault",
                              stdout=subprocess.PIPE, text=True)
    try:
        server.stdout.readline()
        copied = subprocess.run(script(store_move.COPY_DURING_A_SAVE), capture_output=True, text=True, check=False)
        assert copied.returncode == 0, copied.stderr
        assert json.loads(copied.stdout)["phase"] == "ready"
        assert server.stdout.readline(), "the server went on after the copy"
        before = (tmp_path / "vault").stat().st_ino
        placing = subprocess.Popen(script(store_move.PUT_THE_COPY_IN_PLACE), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        assert placing.stderr.readline() == "watching\n"
        with pytest.raises(subprocess.TimeoutExpired):
            placing.wait(1)
        assert (tmp_path / "vault").stat().st_ino == before
    finally:
        server.kill()
        server.wait()
    answer, _ = placing.communicate(timeout=20)
    assert json.loads(answer)["another_pod_was_there"] is False
    assert (tmp_path / "vault").stat().st_ino != before
    assert len(list((tmp_path / "vault").rglob("*replica-aside*"))) == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == ["host", "vault"]


def test_every_row_of_a_collection_is_read_when_one_answer_does_not_hold_them(monkeypatch) -> None:
    asked = []

    async def settled(_tenant, _session, tool, arguments):
        asked.append((tool, arguments))
        return {"rows": [{"marker": "b"}]} if "more" in arguments else {"rows": [{"marker": "a"}], "continuation": "next"}

    moves = subject()
    monkeypatch.setattr(moves, "settled", settled)
    rows = asyncio.run(moves.every_row(None, None, "query_records", "Rows"))
    assert [row["marker"] for row in rows] == ["a", "b"]
    assert asked == [("query_records", {"collection": "Rows", "limit": 100}),
                     ("query_records", {"collection": "Rows", "limit": 100, "more": "next"})]


@pytest.mark.parametrize(("mode", "refusal", "used"), [
    ("store", None, "sqlite"), ("file", None, "markdown-items"), ("file", "SQLITE_STORAGE_REQUIRED", "sqlite")])
def test_a_cell_is_asked_for_a_new_collection_of_each_type(monkeypatch, mode, refusal, used) -> None:
    asked, held, plans = [], {}, []

    async def settled(_tenant, _session, tool, arguments):
        asked.append(tool)
        if "item" in arguments:
            held[arguments["collection"]] = {"rows": [arguments["item"]]}
        if tool == "manage_memory":
            plans.append(arguments["arguments"]["manifest_text"])
        return held.get(arguments.get("collection"), {})

    async def call(_tool, arguments):
        plans.append(arguments["arguments"]["manifest_text"])
        return SimpleNamespace(error_code=refusal, is_error=refusal is not None)

    moves, record = subject(), SimpleNamespace(evidence={})
    monkeypatch.setattr(moves, "settled", settled)
    monkeypatch.setattr(moves, "session", lambda _tenant: contextlib.nullcontext(SimpleNamespace(call=call)))
    asyncio.run(moves.new_collections(record, SimpleNamespace(label="C"), "now", mode=mode))
    assert len(plans) == (2 if refusal else 1) and f"strategy: {used}\n" in plans[-1]
    assert store_move.PLAN_ID not in plans[-1] and "title: Store move new C now plan\n" in plans[-1]
    assert [tool for tool in asked if tool != "manage_memory"] == [
        "add_record", "add_plan_item", "query_records", "query_plan_items"]
    assert record.evidence == {"C_new_collections": {"stage": "now", "mode": mode, "plan_storage": used}}


# --- step 26: a moved cell loses its pod while the controller is away -------------------------


def test_the_step_without_cellctl_runs_last_and_the_earlier_proofs_keep_their_order() -> None:
    assert [(number, needs) for number, _proof, needs in store_move.PROOFS[:-1]] == [
        (13, ()), (14, (13,)), (15, (14,)), (16, (15,)), (17, (15,)), (18, (17,)), (19, (18,)), (20, (19,)), (21, (16,)),
        (22, (21,)), (23, (22,)), (24, (20, 23)), (25, (23,))]
    # A restore pauses the rollout and adds holds: the step may only run once step 24 has counted them, and it starts
    # from the serving cell that step 25 leaves.
    assert store_move.PROOFS[-1] == (
        26, store_move.StoreMove.a_moved_cell_that_loses_its_pod_without_cellctl_stays_whole, (24, 25))


def moving(replicas: int = 1, **annotations: str | None) -> dict:
    """The StatefulSet of a cell in a move, once the controller applied the target. A None removes an annotation."""

    held = {HOLD_ANNOTATION: "upgrade", STORE_MIGRATION_ANNOTATION: "migrate", STORE_RESTORE_POINT_ANNOTATION: "0f" * 32,
            TARGET_APPLIED_ANNOTATION: "2030-01-01T00:05:00+00:00"}
    names = {"hold": HOLD_ANNOTATION, "action": STORE_MIGRATION_ANNOTATION, "restore_point": STORE_RESTORE_POINT_ANNOTATION,
             "applied": TARGET_APPLIED_ANNOTATION}
    held.update({names[name]: value for name, value in annotations.items()})
    return {"metadata": {"annotations": {name: value for name, value in held.items() if value is not None}},
            "spec": {"replicas": replicas}}


def test_the_key_is_applied_when_the_move_has_its_restore_point_and_its_replica() -> None:
    at = dt.datetime(2030, 1, 1, 0, 5, tzinfo=dt.UTC)
    assert store_move.key_applied(moving()) == at
    # An attempt that the operator permitted carries its reference after the action.
    assert store_move.key_applied(moving(action="migrate:f0")) == at
    assert store_move.key_applied(moving(applied="2030-01-01T00:05:00")) == at


@pytest.mark.parametrize("statefulset", [
    # The restore point is recorded, so the Secret has the key, and no pod can read it yet.
    moving(0, applied=None),
    # A stamp without a replica, the way back, a hold without a restore point, a restore, and an update without a move.
    moving(0),
    moving(action="rollback"),
    moving(restore_point=None),
    moving(hold="restore"),
    moving(action=None),
    {"metadata": {}, "spec": {"replicas": 1}},
])
def test_the_key_is_not_applied_before_the_cell_can_read_it(statefulset) -> None:
    assert store_move.key_applied(statefulset) is None


def cellctl(replicas: int, ready: int | None = None) -> dict:
    return {"spec": {"replicas": replicas, "selector": {"matchLabels": {"app": "cellctl", "part": "controller"}},
                     "template": {"spec": {"containers": [{"env": [
                         {"name": "CELLCTL_STORE_MIGRATION_CELL_IDS", "value": "[]"},
                         {"name": "CELLCTL_UPGRADE_READY_DEADLINE_MINUTES", "value": "10"}]}]}}},
            "status": {"readyReplicas": replicas if ready is None else ready}}


def test_the_deadline_is_the_one_that_cellctl_runs_with() -> None:
    assert store_move.ready_deadline(cellctl(1)) == dt.timedelta(minutes=10)
    unnamed = cellctl(1)
    del unnamed["spec"]["template"]["spec"]["containers"][0]["env"][1]
    with pytest.raises(StepFailure, match="no readiness deadline"):
        store_move.ready_deadline(unnamed)


MADE = {"pages": 1, "rows": 1, "plan_items": 1}
NOTHING = dict.fromkeys(MADE, 0)


def test_a_restored_cell_and_a_kept_move_both_agree_with_themselves() -> None:
    judge = store_move.lone_hold_outcome
    assert judge("C", restores=1, mode="file", row="failed", made=MADE, found=NOTHING) == store_move.RESTORED
    assert judge("C", restores=0, mode="store", row="moved", made=MADE, found=MADE) == store_move.KEPT
    # A cell that took no save while the controller was away lost none: its mode and its row still name the outcome.
    assert judge("C", restores=1, mode="file", row="failed", made=NOTHING, found=NOTHING) == store_move.RESTORED
    assert judge("C", restores=0, mode="store", row="moved", made=NOTHING, found=NOTHING) == store_move.KEPT


@pytest.mark.parametrize("seen", [
    # A restored cell that holds a save from after its restore point, and a kept move that lacks one.
    {"restores": 1, "mode": "file", "row": "failed", "found": {**NOTHING, "rows": 1}},
    {"restores": 0, "mode": "store", "row": "moved", "found": {**MADE, "pages": 0}},
    # A restore that left the cell in the store, and files that no restore put back.
    {"restores": 1, "mode": "store", "row": "moved", "found": MADE},
    {"restores": 1, "mode": "store", "row": "failed", "found": NOTHING},
    {"restores": 0, "mode": "file", "row": "failed", "found": NOTHING},
    # A row that says the other thing, a second restore, and a cell that reports no mode.
    {"restores": 1, "mode": "file", "row": "moved", "found": NOTHING},
    {"restores": 0, "mode": "store", "row": "failed", "found": MADE},
    {"restores": 2, "mode": "file", "row": "failed", "found": NOTHING},
    {"restores": 0, "mode": None, "row": "moved", "found": MADE},
])
def test_a_cell_whose_mode_row_and_content_disagree_fails(seen) -> None:
    with pytest.raises(StepFailure, match="does not agree with itself"):
        store_move.lone_hold_outcome("C", made=MADE, **seen)


def test_the_step_asks_one_cell_for_two_holds_and_takes_its_restore_only_when_it_was_restored() -> None:
    quiet = {"upgrade": 0, "restore": 0}
    new = {"A": quiet, "B": quiet, "C": {"upgrade": 2, "restore": 1}}
    assert store_move.unasked_holds(new, "C", store_move.RESTORED) == {}
    assert store_move.unasked_holds({**new, "C": {"upgrade": 2, "restore": 0}}, "C", store_move.KEPT) == {}
    assert store_move.unasked_holds(new, "C", store_move.KEPT) == {"C": {"upgrade": 2, "restore": 1}}
    assert store_move.unasked_holds({**new, "C": {"upgrade": 3, "restore": 1}}, "C", store_move.RESTORED) == {
        "C": {"upgrade": 3, "restore": 1}}
    assert store_move.unasked_holds({**new, "B": {"upgrade": 1, "restore": 0}}, "C", store_move.RESTORED) == {
        "B": {"upgrade": 1, "restore": 0}}
    assert list(store_move.unasked_holds({**new, "A": {"upgrade": 0, "restore": 1}}, "C", store_move.RESTORED)) == ["A"]


def saving(monkeypatch, answers: list[Exception | None]) -> tuple[store_move.StoreMove, list[str]]:
    """A cell that has acknowledged one page and one item, and whose next saves end as `answers` say. Each save has
    its page acknowledged before it is refused."""

    moves, stages = subject(), []
    moves.pages["C"], moves.items["C"] = {"Before": "m0"}, ["before"]

    async def save(tenant, stage, count=1) -> None:
        stages.append(stage)
        moves.pages[tenant.label][f"Page {stage}"] = f"m{len(stages)}"
        if answers[len(stages) - 1] is not None:
            raise answers[len(stages) - 1]
        moves.items[tenant.label].append(f"item {stage}")

    monkeypatch.setattr(moves, "save", save)
    return moves, stages


def test_a_save_made_apart_stays_out_of_what_every_later_read_asks_for(monkeypatch) -> None:
    moves, stages = saving(monkeypatch, [StepFailure("cell C refused add_record: COLLECTION_STORE_BUSY"), None])
    apart = asyncio.run(moves.save_apart(SimpleNamespace(label="C"), "without cellctl", pause=0))
    assert stages == ["without cellctl try 1", "without cellctl try 2"]
    assert (moves.pages["C"], moves.items["C"]) == ({"Before": "m0"}, ["before"])
    assert apart.pages == {"Page without cellctl try 1": "m1", "Page without cellctl try 2": "m2"}
    assert apart.items == ["item without cellctl try 2"]
    assert apart.counts() == {"pages": 2, "rows": 1, "plan_items": 1}
    assert apart.refusals == ["cell C refused add_record: COLLECTION_STORE_BUSY"]


def test_a_cell_that_the_gateway_keeps_closed_gives_its_answer_and_no_failure(monkeypatch) -> None:
    request = httpx.Request("POST", "https://gateway.invalid/mcp")
    refused = httpx.HTTPStatusError("refused", request=request, response=httpx.Response(
        503, json={"error": {"code": "CELL_NOT_READY"}}, request=request))
    # The MCP client raises through a task group. The time for other tries is over after the first one.
    moves, stages = saving(monkeypatch, [ExceptionGroup("task group", [refused])])
    monkeypatch.setattr(store_move, "SETTLE_SECONDS", -1)
    apart = asyncio.run(moves.save_apart(SimpleNamespace(label="C"), "without cellctl", pause=0))
    assert len(stages) == 1 and apart.refusals == ["HTTP 503 CELL_NOT_READY"]
    assert apart.items == [] and moves.pages["C"] == {"Before": "m0"}
    assert apart.unclear is None


def test_a_cell_that_takes_nothing_and_refuses_nothing_leaves_the_loss_unknown(monkeypatch) -> None:
    moves, stages = subject(), []
    answers = [StepFailure("cell C refused a save (without cellctl try 1): CELL_NOT_READY"), ConnectionResetError("reset")]

    async def save(tenant, stage, count=1) -> None:
        stages.append(stage)
        raise ExceptionGroup("task group", [answers[len(stages) - 1]])

    monkeypatch.setattr(moves, "save", save)
    # The time for other tries ends during the pause after the first one.
    monkeypatch.setattr(store_move, "SETTLE_SECONDS", 0.5)
    apart = asyncio.run(moves.save_apart(SimpleNamespace(label="C"), "without cellctl", pause=0.6))
    # The answer that counts is the last one: an earlier refusal does not say that the cell stayed closed.
    assert len(stages) == 2 and apart.unclear == "ConnectionResetError: reset"
    assert not any(apart.counts().values())


class Cluster:
    """Stands in for kubectl on cellctl's Deployment. A pod that a scale-down ends stays until it is deleted, as
    cellctl's pod does for its grace period."""

    def __init__(self, replicas: int, *, comes_back: bool = True) -> None:
        self.replicas = self.pods = replicas
        self.comes_back = comes_back
        self.ran: list[tuple[str, ...]] = []

    def kubectl(self, *args: str, check: bool = True, input_text: str | None = None) -> SimpleNamespace:
        self.ran.append(args)
        if args[0] == "scale":
            self.replicas = int(args[-1].removeprefix("--replicas="))
            self.pods = max(self.pods, self.replicas if self.comes_back else 0)
        if args[:2] == ("delete", "pods"):
            assert args[args.index("--selector") + 1] == "app=cellctl,part=controller"
            self.pods = self.replicas if self.comes_back else 0
        return SimpleNamespace(returncode=0, stdout="")

    def kube_json(self, *args: str) -> dict:
        if args[1] == "pods":
            return {"items": [{"metadata": {"name": f"cellctl-{index}"}} for index in range(self.pods)]}
        return cellctl(self.replicas, min(self.pods, self.replicas))


def away(cluster: Cluster, record: StepRecord, body) -> None:
    moves = store_move.StoreMove(cluster, store_move.HoldWatch(cluster))

    async def step() -> None:
        async with moves.cellctl_away(record, cellctl(cluster.replicas)) as start:
            # The body runs only once no pod of the controller is left.
            assert (cluster.replicas, cluster.pods) == (0, 0)
            await body(start)

    asyncio.run(step())


def test_cellctl_is_started_by_the_body_and_checked_at_the_end() -> None:
    cluster, record = Cluster(2), StepRecord(26, "away")

    async def body(start) -> None:
        await start()
        assert (cluster.replicas, cluster.ran[-1][0]) == (2, "scale")  # started, and nothing waited for

    away(cluster, record, body)
    assert record.evidence["cellctl_at_the_end"] == {"wanted": 2, "replicas": 2, "ready": 2}


def test_cellctl_comes_back_when_the_step_fails_while_it_is_away() -> None:
    cluster, record = Cluster(2), StepRecord(26, "away")

    async def body(_start) -> None:
        raise StepFailure("the cell did not move")

    with pytest.raises(StepFailure, match="^the cell did not move$"):
        away(cluster, record, body)
    assert [args[-1] for args in cluster.ran if args[0] == "scale"] == ["--replicas=0", "--replicas=2"]
    assert record.evidence["cellctl_at_the_end"] == {"wanted": 2, "replicas": 2, "ready": 2}


def test_a_step_that_leaves_cellctl_stopped_fails_and_names_what_failed_before() -> None:
    async def passes(start) -> None:
        await start()

    async def fails(_start) -> None:
        raise StepFailure("the cell did not move")

    with pytest.raises(StepFailure, match="cellctl is not back at 1 replica.*'ready': 0"):
        away(Cluster(1, comes_back=False), StepRecord(26, "away"), passes)
    with pytest.raises(StepFailure, match="cellctl is not back at 1 replica.*had already failed: the cell did not move"):
        away(Cluster(1, comes_back=False), StepRecord(26, "away"), fails)

"""The store-move mode's own decisions: what a wrong edit would otherwise show only after its long run on a cluster."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml
from cellctl.manifests import STORE_MIGRATION_ANNOTATION, UPGRADE_TARGET_ANNOTATION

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

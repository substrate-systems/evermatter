"""The watcher reports retained versions through its ordinary HTTP boundaries."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from threading import Event
from typing import Any

import pytest
import yaml
from test_hosted_b2_key_watcher import (
    LOCK_NOW,
    FakeTransport,
    Platform,
    authorized,
    lock_platform,
    locked_until,
)

SCRIPTS = Path(__file__).resolve().parents[1] / "infra/scripts"
FIRST = "a" * 16
SECOND = "b" * 16
THIRD = "c" * 16


@pytest.fixture
def growth(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("b2_backup_growth")


def _environment() -> dict[str, str]:
    platform = Platform()
    platform.pinned["deletions"]["backup_growth_ceiling_bytes"] = 100
    return {**platform.env, "KEY_WATCHER_PINNED_SET": json.dumps(platform.pinned)}


def _folder(cell: str) -> dict[str, Any]:
    return {"fileName": f"cells/{cell}/", "action": "folder", "uploadTimestamp": 0}


def _page(*entries, next_name=None, next_id=None) -> dict[str, Any]:
    return {"files": entries, "nextFileName": next_name, "nextFileId": next_id}


def _version(cell: str, action: str, size: int, timestamp: int) -> dict[str, Any]:
    return {"fileName": f"cells/{cell}/pack", "action": action, "contentLength": size,
            "fileId": f"version-{timestamp}", "uploadTimestamp": timestamp}


def _transport(list_versions, *, active: tuple[str, ...] = (), resume_after: str | None = None, prior_gaps: bool = False):
    def receive(request):
        body = json.loads(request.data)
        if body["action"] == "open":
            return {"success": True, "resume_after": resume_after, "prior_gaps": prior_gaps}
        if body["action"] == "active":
            after = body["after"]
            return {"success": True, "cells": [cell for cell in active if after is None or cell > after],
                    "next_after": None}
        if body["action"] == "batch":
            return {"success": True}
        assert body["action"] == "accept"
        return {"success": True, "crossed_count": 0}

    return FakeTransport({"authorize": [authorized()], "b2_list_file_versions": [list_versions], "alert": [receive]})


def _reports(fake: FakeTransport, action: str) -> list[dict[str, Any]]:
    messages = [json.loads(body) for endpoint, _, body in fake.sent if endpoint == "alert"]
    return [message for message in messages if message["action"] == action]


def test_an_unconfigured_growth_watch_does_not_contact_storage_or_the_receiver(growth) -> None:
    platform = Platform()
    fake = FakeTransport({})
    assert growth.run({**platform.env, "KEY_WATCHER_PINNED_SET": json.dumps(platform.pinned)}, fake) == 0
    assert fake.sent == []


def test_growth_and_lock_watches_do_not_share_a_schedule_queue() -> None:
    workflows = SCRIPTS.parents[1] / ".github/workflows"
    lock_watch = yaml.load((workflows / "b2-key-watcher.yml").read_text(), Loader=yaml.BaseLoader)
    growth_watch = yaml.load((workflows / "b2-backup-growth.yml").read_text(), Loader=yaml.BaseLoader)
    for workflow, script, other in (
        (lock_watch, "b2_key_watcher.py", "b2_backup_growth.py"),
        (growth_watch, "b2_backup_growth.py", "b2_key_watcher.py"),
    ):
        scripts = [step["run"] for job in workflow["jobs"].values() for step in job["steps"] if "run" in step]
        assert any(script in command for command in scripts)
        assert all(other not in command for command in scripts)
        assert workflow["on"]["schedule"]
    assert lock_watch["concurrency"]["group"] != growth_watch["concurrency"]["group"]


def test_a_malformed_growth_ceiling_refuses_growth_and_preserves_the_lock_heartbeat(growth) -> None:
    platform = lock_platform(locked_until(5))
    platform.pinned["deletions"]["backup_growth_ceiling_bytes"] = "100"
    environment = {**platform.env, "KEY_WATCHER_PINNED_SET": json.dumps(platform.pinned)}
    growth_transport = FakeTransport({})

    with pytest.raises(growth.ConfigError, match="expected positive whole bytes"):
        growth.run(environment, growth_transport)
    assert growth_transport.sent == []

    lock_transport, code, _ = platform.run(LOCK_NOW)
    assert code == 1
    assert lock_transport.alerts()["BACKUP_LOCK_SHORT"] is True
    assert lock_transport.alerts()["KEY_WATCHER_RUN"] is False


def test_hidden_versions_cross_the_ceiling_and_an_explicit_empty_prefix_clears(growth, capsys) -> None:
    def provider(request):
        body = json.loads(request.data)
        if body["prefix"] == "cells/":
            assert body["delimiter"] == "/"
            return _page(_folder(FIRST))
        if body["prefix"] == f"cells/{FIRST}/":
            return _page(_version(FIRST, "start", 500, 4), _version(FIRST, "hide", 0, 3),
                         _version(FIRST, "upload", 60, 2), _version(FIRST, "upload", 55, 1))
        assert body["prefix"] == f"cells/{SECOND}/"
        return _page()

    fake = _transport(provider, active=(SECOND,))
    assert growth.run(_environment(), fake) == 1
    batch, = _reports(fake, "batch")
    assert batch["observations"] == [
        {"cell_id": FIRST, "retained_bytes": "115", "ceiling_bytes": "100"},
        {"cell_id": SECOND, "retained_bytes": "0", "ceiling_bytes": "100"},
    ]
    assert _reports(fake, "accept")[0]["complete"] is True
    log = capsys.readouterr().out
    assert "complete report accepted" in log
    assert FIRST not in log and SECOND not in log and "115" not in log


def test_repeated_discovery_cursor_retains_active_alerts(growth) -> None:
    def provider(request):
        body = json.loads(request.data)
        if body["prefix"] == "cells/":
            cursor = {"next_name": f"cells/{SECOND}/", "next_id": "page-token"}
            return _page(**cursor) if "startFileName" in body else _page(_folder(FIRST), **cursor)
        assert body["prefix"] in {f"cells/{FIRST}/", f"cells/{SECOND}/"}
        return _page()

    fake = _transport(provider, active=(SECOND,))
    assert growth.run(_environment(), fake) == 1
    assert _reports(fake, "batch") == []
    assert _reports(fake, "accept")[0]["complete"] is False


def test_a_bounded_window_resumes_from_its_last_processed_prefix(growth, monkeypatch) -> None:
    starts = []

    def provider(request):
        body = json.loads(request.data)
        if body["prefix"] == "cells/":
            start = body.get("startFileName", "")
            starts.append(start)
            return _page(*(_folder(cell) for cell in (FIRST, SECOND, THIRD) if f"cells/{cell}/" >= start))
        cell = body["prefix"].split("/")[1]
        return _page(_version(cell, "upload", 120, 1))

    monkeypatch.setattr(growth, "BATCH_SIZE", 2)
    monkeypatch.setattr(growth, "MAX_BATCHES", 1)
    first = _transport(provider)
    growth.run(_environment(), first)
    accepted = _reports(first, "accept")[0]
    assert (accepted["complete"], accepted["resume_after"], accepted["batch_count"]) == (False, SECOND, 1)

    next_window = _transport(provider, resume_after=accepted["resume_after"])
    growth.run(_environment(), next_window)
    assert [row["cell_id"] for row in _reports(next_window, "batch")[0]["observations"]] == [THIRD]
    accepted = _reports(next_window, "accept")[0]
    assert (accepted["complete"], accepted["resume_after"]) == (True, None)
    assert starts == ["", f"cells/{SECOND}/"]


def test_a_successful_suffix_keeps_an_earlier_failure_visible_at_the_wrap(growth, monkeypatch) -> None:
    def provider(request):
        body = json.loads(request.data)
        if body["prefix"] == "cells/":
            start = body.get("startFileName", "")
            return _page(*(_folder(cell) for cell in (FIRST, SECOND, THIRD) if f"cells/{cell}/" >= start))
        cell = body["prefix"].split("/")[1]
        if cell == FIRST:
            return _page({**_version(cell, "upload", 120, 1), "contentLength": None})
        return _page(_version(cell, "upload", 120, 1))

    monkeypatch.setattr(growth, "BATCH_SIZE", 2)
    monkeypatch.setattr(growth, "MAX_BATCHES", 1)
    first = _transport(provider)
    assert growth.run(_environment(), first) == 1
    accepted = _reports(first, "accept")[0]
    assert (accepted["has_gaps"], accepted["resume_after"]) == (True, SECOND)

    next_window = _transport(provider, resume_after=accepted["resume_after"], prior_gaps=accepted["has_gaps"])
    assert growth.run(_environment(), next_window) == 1
    accepted = _reports(next_window, "accept")[0]
    assert (accepted["complete"], accepted["has_gaps"], accepted["resume_after"]) == (False, True, None)


def test_a_failed_later_discovery_page_cannot_erase_progress_on_earlier_cells(growth) -> None:
    measured = []
    first_measurement_started = Event()
    initial_cursor = f"cells/{SECOND}/"

    def provider(request):
        body = json.loads(request.data)
        if body["prefix"] == "cells/":
            if body.get("startFileName"):
                assert first_measurement_started.wait(timeout=2)
                return _page(_folder(SECOND), next_name=initial_cursor, next_id="repeated-page")
            return _page(_folder(FIRST), next_name=initial_cursor, next_id="repeated-page")
        cell = body["prefix"].split("/")[1]
        measured.append(cell)
        if cell == FIRST:
            first_measurement_started.set()
        return _page(_version(cell, "upload", 120, 1))

    fake = _transport(provider)
    assert growth.run(_environment(), fake) == 1
    assert measured == [FIRST, SECOND]
    assert [row["cell_id"] for row in _reports(fake, "batch")[0]["observations"]] == [FIRST, SECOND]
    accepted = _reports(fake, "accept")[0]
    assert (accepted["has_gaps"], accepted["resume_after"]) == (True, SECOND)

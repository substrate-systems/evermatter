"""The watcher reports retained versions through its ordinary HTTP boundaries."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest
from test_hosted_b2_key_watcher import FakeTransport, Platform, authorized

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
            return {"success": True, "cells": list(active), "next_after": None}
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
    def provider(request):
        body = json.loads(request.data)
        if body["prefix"] == "cells/":
            return _page(*(_folder(cell) for cell in (FIRST, SECOND, THIRD)))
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


def test_a_successful_suffix_keeps_an_earlier_failure_visible_at_the_wrap(growth, monkeypatch) -> None:
    def provider(request):
        body = json.loads(request.data)
        if body["prefix"] == "cells/":
            return _page(*(_folder(cell) for cell in (FIRST, SECOND, THIRD)))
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

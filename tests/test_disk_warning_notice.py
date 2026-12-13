"""The owner hears that the disk is running low from `read_instructions` and `recall_context`, before a save fails."""

from __future__ import annotations

import asyncio

from _public_call import public_call
from test_cloud_service_notice import call, run_cell  # noqa: F401
from test_disk_report import GiB, personal_vault_with_floor

from evermatter import server


def owner_reply(monkeypatch, name, arguments) -> dict:
    """What the owner's own assistant reads back: an in-process call, which is the owner's like a stdio client's."""
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL", raising=False)
    mcp = server.build_server(require_auth=False)
    return asyncio.run(mcp.call_tool(*public_call(name, arguments), run_middleware=True)).structured_content


def test_the_owner_is_told_the_disk_is_near_the_floor_before_any_save_is_refused(vault, monkeypatch):
    """Catches a disk that reaches the floor with no word to the owner: saves then fail with nothing said before."""
    personal_vault_with_floor(vault, monkeypatch, free=25 * GiB)  # above the 10 GiB floor, below twice it

    for name, arguments in (("read_instructions", {}), ("recall_context", {"turn": "anything"})):
        reply = owner_reply(monkeypatch, name, arguments)
        assert reply["disk_warning"] == "Evermatter's disk has 25 GiB free; saves stop at 10 GiB.", name


def test_a_disk_with_room_adds_nothing_to_the_reply(vault, monkeypatch):
    """Catches a standing line that the owner learns to skip, and bytes added to every read_instructions reply."""
    personal_vault_with_floor(vault, monkeypatch, free=200 * GiB)

    for name, arguments in (("read_instructions", {}), ("recall_context", {"turn": "anything"})):
        assert "disk_warning" not in owner_reply(monkeypatch, name, arguments), name


def test_another_principal_is_not_told_about_the_owners_disk(run_cell, vault, monkeypatch):  # noqa: F811
    """Catches an app that holds only a narrow grant reading the owner's disk state."""
    personal_vault_with_floor(vault, monkeypatch, free=25 * GiB)

    async def scenario(client):
        return await call(client, "read_instructions", {})

    result = run_cell(scenario, cloud=False)

    assert "disk_warning" not in result["structuredContent"]

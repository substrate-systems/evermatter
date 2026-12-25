"""Through a real MCP client: every input whose reply said kept or held survives a kill of the service.

The server runs as its own process, another process holds the intake's write lock while the client saves, and the
server is killed right after its replies (OpenSpec keep-every-write-attempt, task 8b.5).
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from record_fixtures import setup_ledger_collection
from test_write_intake import _command, _pages_titled, _send

from evermatter import write_intake, write_intake_sweep, writer_lease

pytestmark = [
    pytest.mark.timeout(240),
    pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="the kill needs a POSIX signal"),
]

_SERVE = dedent("""
    import os, runpy, sys
    from pathlib import Path
    Path(sys.argv[1]).write_text(str(os.getpid()), encoding="utf-8")
    sys.argv = ["evermatter", "--transport", "stdio"]
    runpy.run_module("evermatter", run_name="__main__")
""")
_HOLD = dedent("""
    import sqlite3, sys
    conn = sqlite3.connect(sys.argv[1], timeout=30, isolation_level=None)
    conn.execute("BEGIN IMMEDIATE")
    print("held", flush=True)
    sys.stdin.read()
""")


def _note(title: str, **changes) -> dict:
    return {"title": title, "type": "insight", "content": (
        f"# {title}\n\n## Observations\n\n- [operating constraint] {title} keeps every word #reliability\n\n"
        "## Relations\n\n- refines [[Retry with exponential backoff and full jitter]]\n"), **changes}


_LANDS = [_note("Harbour log"), _note("Meadow log")]
_REFUSED = [
    ("schema", "add_plan_item", {"collection": "Planning/Roadmap", "item": "Ship the beta", "why": "agreed in review"}),
    ("vocabulary", "create_note", _note("Orchard log", type="no-such-type")),
    ("destination", "edit_note", {"note": "No page has this title", "why": "a correction", "action": "replace_text",
                                  "old_text": "the old line", "new_text": "the new line of the orchard"}),
]


async def _call(client: Client, tool: str, arguments: dict) -> dict:
    """One call, repeated while the server that just started still warms up."""
    for _ in range(90):
        result = await client.call_tool(tool, arguments, raise_on_error=False)
        body = result.structured_content or json.loads(result.content[0].text)
        body = body.get("result", body) if set(body) == {"result"} else body
        if (body.get("error") or {}).get("code") != "MUTATION_WARMING":
            return body
        await asyncio.sleep(1)
    raise AssertionError("the server did not finish its start")


def test_a_kill_after_the_replies_loses_no_input_that_a_reply_called_kept_or_held(vault: Path, tmp_path: Path) -> None:
    setup_ledger_collection(vault)
    with write_intake._write(vault, create=True):  # noqa: SLF001 - give the holder an existing store to lock
        pass
    pid = tmp_path / "server.pid"
    transport = StdioTransport(command=sys.executable, args=["-c", _SERVE, str(pid)], env=dict(os.environ),
                               keep_alive=False)
    replies: dict[str, dict] = {}

    async def save_then_kill() -> None:
        async with Client(transport) as client:
            landed = [await _call(client, "create_note", _LANDS[0])]
            holder = subprocess.Popen([sys.executable, "-c", _HOLD, str(write_intake.store_path(vault))],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            try:
                assert holder.stdout.readline().strip() == "held"
                landed.append(await _call(client, "create_note", _LANDS[1]))
                for reason, tool, sent in _REFUSED:
                    replies[reason] = (await _call(client, tool, sent))["error"]
                os.kill(int(pid.read_text(encoding="utf-8")), signal.SIGKILL)
            finally:
                holder.communicate("", timeout=30)
            assert not [reply for reply in landed if "error" in reply], landed

    try:
        asyncio.run(save_then_kill())
    except Exception:  # noqa: BLE001 - closing a session whose server was killed can fail; the replies are the proof
        if len(replies) != len(_REFUSED):
            raise

    for reason, error in replies.items():
        assert error["message"].startswith("Not saved: "), (reason, error)
        assert error["diagnostics"]["kept_state"] == "held", (reason, error)

    async def start_again() -> dict:
        async with Client(StdioTransport(command=sys.executable, args=["-m", "evermatter", "--transport", "stdio"],
                                         env=dict(os.environ), keep_alive=False)) as client:
            return await _call(client, "search_memory", {"query": "Harbour log"})

    assert "error" not in asyncio.run(start_again())
    write_intake_sweep.sweep(vault)

    for reason, _tool, sent in _REFUSED:
        ref = replies[reason]["kept"]["ref"]
        read = _send(_command("review_memory"), vault, {"mode": "queued-write", "ref": ref})["queued_write"]
        assert read["state"] == "kept", (reason, read)
        stored = json.dumps(read["arguments"], ensure_ascii=False)
        words = sent.get("content") or sent.get("new_text") or sent["item"]
        assert json.dumps(words, ensure_ascii=False)[1:-1] in stored, (reason, stored)
    for sent in _LANDS:
        assert len(_pages_titled(vault, sent["title"])) == 1
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        rows = conn.execute("SELECT state, arguments FROM intake").fetchall()
    assert [state for state, _arguments in rows] == ["kept"] * len(_REFUSED), rows
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        assert conn.execute("SELECT COUNT(*) FROM mutations WHERE state = 'held'").fetchone()[0] == 0

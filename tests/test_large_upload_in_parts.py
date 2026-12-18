"""A file larger than one request reaches the vault in parts, on every upload lane, from a plain shell.

An agent in a sandbox has a shell and curl, not the `evermatter` command. These tests follow the
`upload_files` reply's own `open`, `send` and `check` lines through a real shell and curl against a
real listener, so a line that a shell cannot run, or a session that a lane cannot finish, fails here.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastmcp import Client
from filelock import FileLock, Timeout
from test_agent_upload_handoff import (  # noqa: F401 - the fixture is used by name
    _replace_leaf,
    upload_env,
)
from test_upload_sessions import _listening

from evermatter import (
    client_artifacts,
    commands,
    duplicates,
    held_uploads,
    import_upload,
    preserve,
    private_state,
    public_tools,
    server,
    server_transfer,
    upload_handoff,
    upload_sessions,
)
from evermatter.__main__ import _attach_main
from evermatter.governance import principal, raw_protection
from evermatter.state_paths import vault_state_dir

needs_shell = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None or shutil.which("curl") is None,
    reason="the reply's steps are POSIX shell lines that run curl",
)

# Incompressible bytes, so the import archive that packs them is also larger than one request.
_DATA = b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(6400))


#: The open line's kept session file: its 16-hex key, beside the `.h` file that holds the secret's header.
_KEPT = ".evermatter-upload/" + "?" * 16


@pytest.fixture(autouse=True)
def _shell_directory(tmp_path, monkeypatch):
    """Run each test's shell lines in its own directory, where the open line keeps the upload's session file."""
    directory = tmp_path / "shell"
    directory.mkdir()
    monkeypatch.chdir(directory)
    return directory


def _shell(line: str, listener: tuple[str, int], **values: str) -> str:
    """Run one reply line with its `<placeholders>` filled in, as the step's text tells the agent to.

    The loopback listener stands in for the server's public address, which the session's login is bound to.
    """
    line = line.replace("https://capture.example", "http://{}:{}".format(*listener))
    for name, value in values.items():
        line = line.replace(f"<{name}>", value)
    return subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=120, check=True).stdout


def _small_requests(upload_env, monkeypatch):  # noqa: F811
    """Serve MCP as the fixture's login, where one request carries at most 64 KiB and a part is 48 KiB."""
    _, who, *_ = upload_env
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: who)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(64 * 1024))
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 48 * 1024)


def _ask(arguments: dict, data: bytes, filename: str = "recording.bin") -> dict:
    """The `upload_files` reply for `data`, asked over MCP as an agent asks."""
    async def ask():
        async with Client(server.build_server(require_auth=False)) as client:
            return (await client.call_tool("upload_files", {
                **arguments, "expected_sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data), "filename": filename})).structured_content

    return asyncio.run(ask())


def _ask_batch(files: list[Path], arguments: dict) -> dict:
    """The `upload_files` batch reply for local files, asked over MCP as an agent asks."""
    async def ask():
        async with Client(server.build_server(require_auth=False)) as client:
            return (await client.call_tool("upload_files", {
                **arguments,
                "uploads": [{"filename": path.name, "size_bytes": path.stat().st_size,
                             "expected_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                            for path in files],
            })).structured_content

    return asyncio.run(ask())


def _send_in_parts(upload_env, monkeypatch, path, arguments):  # noqa: F811
    """Ask `upload_files` for `path`, run the reply's open, send and check lines, and return the reply and receipt."""
    *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    data = path.read_bytes()
    with _listening(receiver) as listener:
        reply = _ask(arguments, data, path.name)
        steps = {step["step"]: step for step in reply["next"]}
        _shell(steps["open"]["shell"], listener, token=reply["token"])
        sent = _shell(steps["send"]["shell"], listener, file=str(path))
        assert sent.strip() == f"sent {len(data)} of {len(data)} bytes"
        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(steps["check"]["shell"], listener)))["state"] != "committed":
            assert state["state"] != "failed" and time.monotonic() < deadline, state
            time.sleep(0.05)
    # The check that reads `committed` deletes the files that kept the session's location and secret.
    assert [kept.name for kept in (Path.cwd() / ".evermatter-upload").iterdir()] == [".gitignore"]
    return reply, steps, state["receipt"]


@pytest.mark.parametrize(("arguments", "steps"), [
    ({"lane": "evidence"}, ["attachments", "open", "send", "check", "save"]),
    ({"lane": "evidence", "scope": "Case", "category": "Recordings"}, ["attachments", "open", "send", "check", "status"]),
    ({"lane": "import"}, ["open", "send", "check", "import"]),
    ({"lane": "source", "hold": True}, ["attachments", "open", "send", "check", "save"]),
], ids=["evidence", "evidence-saved-on-arrival", "import", "source-held"])
def test_a_file_past_the_old_100_mib_limit_is_ticketed_in_parts_not_refused(upload_env, arguments, steps):  # noqa: F811
    """Catches a lane that still refuses a file above one request instead of sending it in parts."""
    vault, who, *_ = upload_env
    size = 100 * 1024 * 1024 + 1
    wire = public_tools.UploadFiles(**arguments, expected_sha256="ab" * 32, size_bytes=size, filename="big.bin")
    _, request = public_tools._upload_files(wire.model_dump(exclude_none=True), None)

    with principal.request_scope(who):
        reply = commands.op_transfer_artifact(vault, **request)

    assert reply["size_bytes"] == size and reply["resumable"]["max_bytes"] >= size
    assert [step["step"] for step in reply["next"]] == steps


@pytest.mark.parametrize(("lane", "names"), [
    ("evidence", "evermatter attach"),
    ("import", "evermatter import"),
], ids=["attach-lane", "import"])
def test_a_session_open_step_names_a_command_that_takes_its_lane(upload_env, lane, names):  # noqa: F811
    """Catches an open step that offers `evermatter attach` for an import, which attach refuses, or hides a placeholder."""
    vault, who, *_ = upload_env
    wire = public_tools.UploadFiles(lane=lane, expected_sha256="ab" * 32, size_bytes=100 * 1024 * 1024 + 1)
    _, request = public_tools._upload_files(wire.model_dump(exclude_none=True), None)

    with principal.request_scope(who):
        reply = commands.op_transfer_artifact(vault, **request)

    [opening] = [step for step in reply["next"] if step["step"] == "open"]
    assert names in opening["text"] and ("evermatter attach" in opening["text"]) == (lane != "import")
    # Every placeholder that a session line holds is one that its text tells the reader to replace; the session's
    # location and secret are never placeholders.
    for step in reply["next"]:
        if step["step"] in ("open", "send", "check"):
            for placeholder in re.findall(r"<[a-z]+>", step["shell"]):
                assert placeholder in ("<token>", "<file>") and placeholder in step["text"], (step["step"], placeholder)


@needs_shell
def test_held_evidence_sent_in_parts_from_a_shell_is_saved_with_its_hash(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a held Evidence session that a shell cannot finish, or whose hold `save_evidence` cannot redeem."""
    vault, who, *_ = upload_env
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)

    reply, steps, receipt = _send_in_parts(upload_env, monkeypatch, original, {"lane": "evidence"})

    assert reply["hold"] is True and receipt["state"] == "held"
    assert receipt["hash"] == hashlib.sha256(_DATA).hexdigest() and receipt["size"] == len(_DATA)
    with principal.request_scope(who):
        saved = commands.op_preserve_artifacts(vault, scope="Case", category="Recordings", files=[receipt["file"]])
    [row] = saved["files"]
    assert row["outcome"] == "stored" and row["hash"] == hashlib.sha256(_DATA).hexdigest()
    assert (vault / row["stored_path"]).read_bytes() == _DATA


@needs_shell
def test_evidence_sent_in_parts_to_its_destination_is_saved_on_arrival(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a large file whose save waits for a later call, or whose `status` step never reads saved with its hash.

    The agent sends the parts and then reads only the reply's `status` step, never the session's `check`.
    """
    vault, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)

    with _listening(receiver) as listener:
        reply = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, _DATA)
        steps = {step["step"]: step for step in reply["next"]}
        _shell(steps["open"]["shell"], listener, token=reply["token"])
        _shell(steps["send"]["shell"], listener, file=str(original))

        async def read_status():
            async with Client(server.build_server(require_auth=False)) as client:
                deadline = time.monotonic() + 60
                while (status := (await client.call_tool(
                        steps["status"]["tool"], steps["status"]["arguments"])).structured_content)["state"] != "saved":
                    assert status["state"] == "arriving" and time.monotonic() < deadline, status
                    await asyncio.sleep(0.05)
                return status

        status = asyncio.run(read_status())

    assert status["receipt"]["hash"] == hashlib.sha256(_DATA).hexdigest()
    assert (vault / status["receipt"]["stored_path"]).read_bytes() == _DATA


@needs_shell
def test_a_repeated_save_on_arrival_finds_the_stored_file_without_the_duplicate_index(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a repeat of a landed save, as after a crash, that fails or stores a second copy when the index is down."""
    vault, *_ = upload_env
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    monkeypatch.setattr(duplicates, "find_duplicate", lambda *args, **kwargs: duplicates.DuplicateLookup(available=False))
    destination = {"lane": "evidence", "scope": "Case", "category": "Recordings"}

    _, _, first = _send_in_parts(upload_env, monkeypatch, original, destination)
    _, _, repeated = _send_in_parts(upload_env, monkeypatch, original, destination)

    assert first["state"] == "stored" and repeated["state"] == "already_stored"
    assert repeated["stored_path"] == first["stored_path"] and repeated["ref"] == first["ref"]
    assert repeated["cite"] == first["cite"]
    assert [path.name for path in (vault / first["stored_path"]).parent.iterdir() if path.suffix == ".bin"] == ["recording.bin"]


@needs_shell
def test_a_refused_destination_is_refused_when_its_upload_opens(upload_env, monkeypatch):  # noqa: F811
    """Catches a save on arrival whose refused destination surfaces only after every part has arrived."""
    vault, who, *_, receiver = upload_env
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: who)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(64 * 1024))
    scope = preserve.evidence_folder(vault, "Case", "Recordings").parent
    scope.parent.mkdir(parents=True, exist_ok=True)
    scope.write_text("a file where the scope folder would go", encoding="utf-8")

    with _listening(receiver) as listener:
        async def ask():
            async with Client(server.build_server(require_auth=False)) as client:
                return (await client.call_tool("upload_files", {
                    "lane": "evidence", "scope": "Case", "category": "Recordings",
                    "expected_sha256": hashlib.sha256(_DATA).hexdigest(), "size_bytes": len(_DATA),
                    "filename": "recording.bin"})).structured_content

        reply = asyncio.run(ask())
        [opening] = [step for step in reply["next"] if step["step"] == "open"]
        opened = _shell(opening["shell"], listener, token=reply["token"])

    assert opened.split(None, 2)[1] == "400" and "WRITE_REFUSED" in opened


@needs_shell
def test_a_save_on_arrival_whose_bytes_fail_their_digest_reads_refused(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a destination status left `arriving` after its session refused bytes that do not match the digest."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    altered = tmp_path / "recording.bin"
    altered.write_bytes(_DATA[:-1] + bytes([_DATA[-1] ^ 1]))

    with _listening(receiver) as listener:
        reply = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, _DATA)
        steps = {step["step"]: step for step in reply["next"]}
        _shell(steps["open"]["shell"], listener, token=reply["token"])
        _shell(steps["send"]["shell"], listener, file=str(altered))
        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(steps["check"]["shell"], listener)))["state"] != "failed":
            assert state["state"] != "committed" and time.monotonic() < deadline, state
            time.sleep(0.05)

    with principal.request_scope(who):
        status = commands.op_transfer_artifact(vault, operation="status", status=reply["status"])
    assert (status["state"], status["code"]) == ("refused", "UPLOAD_SHA256_MISMATCH") and status["reason"]


@needs_shell
def test_a_cancelled_save_on_arrival_reads_failed(upload_env, monkeypatch):  # noqa: F811
    """Catches a destination status left `arriving` after its session was deleted with nothing kept."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)

    with _listening(receiver) as listener:
        reply = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, _DATA)
        steps = {step["step"]: step for step in reply["next"]}
        _shell(steps["open"]["shell"], listener, token=reply["token"])
        _shell(steps["check"]["shell"].replace("curl -sS", "curl -sS -X DELETE", 1), listener)

    with principal.request_scope(who):
        status = commands.op_transfer_artifact(vault, operation="status", status=reply["status"])
    assert (status["state"], status["code"]) == ("failed", "UPLOAD_CANCELLED") and status["reason"]


def _park_save_on_arrival(upload_env, monkeypatch, listener, original):  # noqa: F811
    """Send `original` to a destination ticket while the hold store has no room; return the reply and its steps."""
    def no_space(*args, **kwargs):
        raise held_uploads.HeldUploadError("HELD_UPLOAD_NO_SPACE", "not enough free disk space to hold this upload")

    monkeypatch.setattr(held_uploads, "hold_verified_file", no_space)
    reply = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, original.read_bytes())
    steps = {step["step"]: step for step in reply["next"]}
    _shell(steps["open"]["shell"], listener, token=reply["token"])
    _shell(steps["send"]["shell"], listener, file=str(original))
    deadline = time.monotonic() + 60
    while (state := json.loads(_shell(steps["check"]["shell"], listener)))["state"] != "retryable":
        assert state["state"] not in ("committed", "failed") and time.monotonic() < deadline, state
        time.sleep(0.05)
    return reply, steps


@needs_shell
def test_a_batch_with_a_part_sent_file_sends_its_one_shot_file(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a mixed batch admitted under the session cap whose small send then refuses under the request cap."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    large = tmp_path / "large.bin"
    large.write_bytes(_DATA)
    small = tmp_path / "small.txt"
    small.write_bytes(b"small")
    reply = _ask_batch([large, small], {"lane": "evidence"})
    assert "tickets" in reply, reply

    with _listening(receiver) as listener:
        large_ticket, small_ticket = reply["tickets"]
        large_steps = {step["step"]: step for step in large_ticket["next"]}
        _shell(large_steps["open"]["shell"], listener, token=large_ticket["token"])
        _shell(large_steps["send"]["shell"], listener, file=str(large))
        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(large_steps["check"]["shell"], listener)))["state"] != "committed":
            assert state["state"] != "failed" and time.monotonic() < deadline, state
            time.sleep(0.05)
        large_receipt = state["receipt"]
        assert large_receipt["state"] == "held"

        small_steps = {step["step"]: step for step in small_ticket["next"]}
        sent = _shell(small_steps["send"]["shell"], listener, token=small_ticket["token"], file=str(small))
        small_receipt = json.loads(sent)

    assert small_receipt["state"] == "held"
    with principal.request_scope(who):
        saved = commands.op_preserve_artifacts(
            vault, scope="Case", category="Recordings",
            files=[large_receipt["file"], small_receipt["file"]])
    assert [row["outcome"] for row in saved["files"]] == ["stored", "stored"]
    assert {row["hash"] for row in saved["files"]} == {
        hashlib.sha256(_DATA).hexdigest(), hashlib.sha256(b"small").hexdigest()}


@needs_shell
def test_a_parked_save_on_arrival_reads_waiting_until_it_is_saved(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a destination status left `arriving` while every byte waits for room, or still waiting once saved."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    hold = held_uploads.hold_verified_file

    with _listening(receiver) as listener:
        reply, steps = _park_save_on_arrival(upload_env, monkeypatch, listener, original)
        with principal.request_scope(who):
            waiting = commands.op_transfer_artifact(vault, operation="status", status=reply["status"])
        monkeypatch.setattr(held_uploads, "hold_verified_file", hold)
        deadline = time.monotonic() + 60
        # Each read of the session retries the parked save.
        while (state := json.loads(_shell(steps["check"]["shell"], listener)))["state"] != "committed":
            assert state["state"] != "failed" and time.monotonic() < deadline, state
            time.sleep(0.05)

    with principal.request_scope(who):
        saved = commands.op_transfer_artifact(vault, operation="status", status=reply["status"])
    assert (waiting["state"], waiting["code"]) == ("waiting", "HELD_UPLOAD_NO_SPACE")
    assert waiting["reason"] and "`check`" in waiting["retry"]
    assert saved["state"] == "saved" and saved["receipt"]["hash"] == hashlib.sha256(_DATA).hexdigest()
    assert not {"code", "reason", "retry"} & saved.keys()


@needs_shell
def test_a_retryable_save_on_arrival_waits_then_reads_saved(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a transient save failure reported as saved, or left failed after the cause clears."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    monkeypatch.setattr(upload_sessions, "REATTEMPT_INITIAL_SECONDS", 3600.0)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    from evermatter.cli_ops import OpError

    preserve = commands.op_preserve_artifacts
    refused = []

    def busy_once(*args, **kwargs):
        if not refused:
            refused.append(True)
            raise OpError("COLLECTION_STORE_BUSY", "the collection store is busy")
        return preserve(*args, **kwargs)

    _replace_leaf(monkeypatch, "preserve_artifacts", busy_once)
    with _listening(receiver) as listener:
        reply = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, _DATA)
        steps = {step["step"]: step for step in reply["next"]}
        _shell(steps["open"]["shell"], listener, token=reply["token"])
        _shell(steps["send"]["shell"], listener, file=str(original))
        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(steps["check"]["shell"], listener)))["state"] != "retryable":
            assert state["state"] not in ("committed", "failed") and time.monotonic() < deadline, state
            time.sleep(0.05)

        with principal.request_scope(who):
            waiting = commands.op_transfer_artifact(vault, operation="status", status=reply["status"])
        assert (waiting["state"], waiting["code"]) == ("waiting", "COLLECTION_STORE_BUSY")
        assert "check" in waiting["retry"]

        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(steps["check"]["shell"], listener)))["state"] != "committed":
            assert state["state"] != "failed" and time.monotonic() < deadline, state
            time.sleep(0.05)

    with principal.request_scope(who):
        status = commands.op_transfer_artifact(vault, operation="status", status=reply["status"])
    assert status["state"] == "saved"
    assert status["receipt"]["hash"] == hashlib.sha256(_DATA).hexdigest()
    assert not {"code", "reason", "retry"} & status.keys()


@needs_shell
def test_a_parked_save_on_arrival_that_expires_reads_failed(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a waiting status that outlives its expired session instead of saying that nothing was kept."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)

    with _listening(receiver) as listener:
        reply, *_ = _park_save_on_arrival(upload_env, monkeypatch, listener, original)
    later = time.time() + upload_sessions.TTL_SECONDS + 1
    monkeypatch.setattr(upload_sessions, "_now", lambda: later)
    # The commit thread may still hold the session lock when `check` first reads `retryable`, and a sweep
    # skips a locked session, so sweep until the status settles, as the periodic sweep would.
    deadline = time.monotonic() + 10
    while True:
        upload_sessions.sweep(vault)
        with principal.request_scope(who):
            status = commands.op_transfer_artifact(vault, operation="status", status=reply["status"])
        if status["state"] != "waiting" or time.monotonic() > deadline:
            break
        time.sleep(0.1)
    assert (status["state"], status["code"]) == ("failed", "HELD_UPLOAD_NO_SPACE") and status["reason"]
    assert "retry" not in status


@needs_shell
def test_a_session_that_expires_while_committing_reads_saved_from_its_save_record(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches an interrupted commit's expiry saying nothing was kept when its save already landed.

    The session's own record can only say the save may have finished; the status read settles it from the save's
    replay record.
    """
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    entered = threading.Event()

    def stop_after_save(*args, **kwargs):
        entered.set()
        raise SystemExit("stop the commit after its save")

    monkeypatch.setattr(server_transfer, "_record_send_outcome", stop_after_save)
    with _listening(receiver) as listener:
        reply = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, _DATA)
        steps = {step["step"]: step for step in reply["next"]}
        _shell(steps["open"]["shell"], listener, token=reply["token"])
        _shell(steps["send"]["shell"], listener, file=str(original))
        assert entered.wait(30)

    later = time.time() + upload_sessions.TTL_SECONDS + 1
    monkeypatch.setattr(upload_sessions, "_now", lambda: later)
    deadline = time.monotonic() + 10
    while True:
        upload_sessions.sweep(vault)
        with principal.request_scope(who):
            status = commands.op_transfer_artifact(vault, operation="status", status=reply["status"])
        if status["state"] != "arriving" or time.monotonic() >= deadline:
            break
        time.sleep(0.05)

    assert status["state"] == "saved", status
    assert status["receipt"]["hash"] == hashlib.sha256(_DATA).hexdigest()
    assert "code" not in status and "reason" not in status
    assert preserve.stored_artifact(
        vault, scope="Case", category="Recordings", filename="recording.bin",
        sha256=hashlib.sha256(_DATA).hexdigest()) is not None


@needs_shell
def test_an_open_refused_before_any_session_record_restores_its_ticket(upload_env, monkeypatch):  # noqa: F811
    """Catches a quota refusal before any session record that spends a ticket which a later open can still use."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    monkeypatch.setattr(upload_sessions, "MAX_LIVE_PER_BINDING", 1)
    destination = {"lane": "evidence", "scope": "Case", "category": "Recordings"}

    with _listening(receiver) as listener:
        first = _ask(destination, _DATA)
        first_steps = {step["step"]: step for step in first["next"]}
        _shell(first_steps["open"]["shell"], listener, token=first["token"])
        second = _ask(destination, _DATA, "second.bin")
        second_steps = {step["step"]: step for step in second["next"]}
        refused = _shell(second_steps["open"]["shell"], listener, token=second["token"])

        assert refused.split(None, 2)[1] == "429" and '"handoff_spent":true' not in refused
        assert upload_handoff.RETRY_REMEDY in refused
        with principal.request_scope(who):
            status = commands.op_transfer_artifact(vault, operation="status", status=second["status"])
        assert (status["state"], status["last_refusal"]) == ("not_received", "UPLOAD_SESSION_QUOTA")

        _shell(first_steps["check"]["shell"].replace("curl -sS", "curl -sS -X DELETE", 1), listener)
        opened = _shell(second_steps["open"]["shell"], listener, token=second["token"])

    assert opened.split(None, 2)[1] == "201"


@needs_shell
def test_an_open_run_again_while_its_upload_is_open_spends_no_ticket_and_points_to_the_send_line(
        upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a rerun of the open line after an interruption that replaces or cancels the upload already open there."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    destination = {"lane": "evidence", "scope": "Case", "category": "Recordings"}

    with _listening(receiver) as listener:
        first = _ask(destination, _DATA)
        first_steps = {step["step"]: step for step in first["next"]}
        opened = _shell(first_steps["open"]["shell"], listener, token=first["token"])
        assert opened.split(None, 2)[1] == "201", opened

        # The agent asks again for the same file and runs the new reply's open line in the same directory.
        again = _ask(destination, _DATA)
        again_steps = {step["step"]: step for step in again["next"]}
        rerun = _shell(again_steps["open"]["shell"], listener, token=again["token"])
        assert rerun.strip() == upload_handoff.ALREADY_OPEN
        with principal.request_scope(who):
            status = commands.op_transfer_artifact(vault, operation="status", status=again["status"])
        assert status["state"] == "not_received", status

        sent = _shell(first_steps["send"]["shell"], listener, file=str(original))
        assert sent.strip() == f"sent {len(_DATA)} of {len(_DATA)} bytes"
        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(first_steps["check"]["shell"], listener)))["state"] != "committed":
            assert state["state"] != "failed" and time.monotonic() < deadline, state
            time.sleep(0.05)


@needs_shell
def test_an_open_run_again_after_its_upload_is_gone_opens_a_new_one(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a rerun of the open line that trusts a kept file whose upload no longer exists, and so never opens."""
    *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    destination = {"lane": "evidence", "scope": "Case", "category": "Recordings"}

    with _listening(receiver) as listener:
        first = _ask(destination, _DATA)
        first_steps = {step["step"]: step for step in first["next"]}
        _shell(first_steps["open"]["shell"], listener, token=first["token"])
        # The first upload is cancelled out of band; its kept file stays in the directory.
        _shell(first_steps["check"]["shell"].replace("curl -sS", "curl -sS -X DELETE", 1), listener)
        assert list(Path.cwd().glob(_KEPT))

        second = _ask(destination, _DATA)
        second_steps = {step["step"]: step for step in second["next"]}
        opened = _shell(second_steps["open"]["shell"], listener, token=second["token"])
        assert opened.split(None, 2)[1] == "201", opened

        sent = _shell(second_steps["send"]["shell"], listener, file=str(original))
        assert sent.strip() == f"sent {len(_DATA)} of {len(_DATA)} bytes"
        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(second_steps["check"]["shell"], listener)))["state"] != "committed":
            assert state["state"] != "failed" and time.monotonic() < deadline, state
            time.sleep(0.05)


@needs_shell
def test_an_open_run_again_after_every_byte_is_sent_points_to_the_check_line(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a rerun of the open line that sends the agent back to the send line when only the commit remains."""
    *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    destination = {"lane": "evidence", "scope": "Case", "category": "Recordings"}

    with _listening(receiver) as listener:
        first = _ask(destination, _DATA)
        first_steps = {step["step"]: step for step in first["next"]}
        _shell(first_steps["open"]["shell"], listener, token=first["token"])
        sent = _shell(first_steps["send"]["shell"], listener, file=str(original))
        assert sent.strip() == f"sent {len(_DATA)} of {len(_DATA)} bytes"

        again = _ask(destination, _DATA)
        again_steps = {step["step"]: step for step in again["next"]}
        rerun = _shell(again_steps["open"]["shell"], listener, token=again["token"])
        assert rerun.strip() == upload_handoff.ALL_SENT

        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(first_steps["check"]["shell"], listener)))["state"] != "committed":
            assert state["state"] != "failed" and time.monotonic() < deadline, state
            time.sleep(0.05)


@needs_shell
def test_an_open_for_the_same_file_to_another_destination_opens_its_own_upload(upload_env, monkeypatch):  # noqa: F811
    """Catches an open that resumes an upload of the same bytes bound for another destination, which saves it there."""
    *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)

    with _listening(receiver) as listener:
        first = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, _DATA)
        first_steps = {step["step"]: step for step in first["next"]}
        _shell(first_steps["open"]["shell"], listener, token=first["token"])

        other = _ask({"lane": "evidence", "scope": "Case", "category": "Exhibits"}, _DATA)
        other_steps = {step["step"]: step for step in other["next"]}
        opened = _shell(other_steps["open"]["shell"], listener, token=other["token"])

    assert opened.split(None, 2)[1] == "201", opened
    assert len(list(Path.cwd().glob(_KEPT))) == 2


@needs_shell
def test_an_open_run_again_while_the_server_is_busy_keeps_the_open_upload(upload_env, monkeypatch):  # noqa: F811
    """Catches a rerun of the open line that drops a live upload's only secret on a rate-limited answer."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    destination = {"lane": "evidence", "scope": "Case", "category": "Recordings"}

    def rate_limited(*args, **kwargs):
        raise upload_sessions.SessionError("UPLOAD_SESSION_BUSY", "too many requests for this upload", 429)

    with _listening(receiver) as listener:
        first = _ask(destination, _DATA)
        first_steps = {step["step"]: step for step in first["next"]}
        _shell(first_steps["open"]["shell"], listener, token=first["token"])
        kept = next(Path.cwd().glob(_KEPT))
        before = kept.read_bytes()

        again = _ask(destination, _DATA)
        again_steps = {step["step"]: step for step in again["next"]}
        monkeypatch.setattr(upload_sessions, "held_offset", rate_limited)
        with pytest.raises(subprocess.CalledProcessError) as refused:
            _shell(again_steps["open"]["shell"], listener, token=again["token"])

    assert "(HTTP 429)" in refused.value.stderr and "run this line again" in refused.value.stderr
    assert kept.read_bytes() == before
    with principal.request_scope(who):
        status = commands.op_transfer_artifact(vault, operation="status", status=again["status"])
    assert status["state"] == "not_received", status


@needs_shell
def test_an_open_run_again_on_a_refusal_that_waiting_never_lifts_names_a_new_handoff(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a rerun of the open line that answers a gateway's 403 with "run again in a minute", forever,
    or that drops the live upload's only secret on that answer."""
    vault, who, *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    destination = {"lane": "evidence", "scope": "Case", "category": "Recordings"}

    def forbidden(*args, **kwargs):
        raise upload_sessions.SessionError("UPLOAD_ORIGIN_FORBIDDEN", "this login may not use the upload", 403)

    with _listening(receiver) as listener:
        first = _ask(destination, _DATA)
        first_steps = {step["step"]: step for step in first["next"]}
        _shell(first_steps["open"]["shell"], listener, token=first["token"])
        kept = next(Path.cwd().glob(_KEPT))
        before = kept.read_bytes()

        again = _ask(destination, _DATA)
        again_steps = {step["step"]: step for step in again["next"]}
        monkeypatch.setattr(upload_sessions, "held_offset", forbidden)
        with pytest.raises(subprocess.CalledProcessError) as refused:
            _shell(again_steps["open"]["shell"], listener, token=again["token"])
        with principal.request_scope(who):
            status = commands.op_transfer_artifact(vault, operation="status", status=again["status"])

        # The answer's instruction, followed: the new handoff's open line, from another directory.
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        opened = _shell(again_steps["open"]["shell"], listener, token=again["token"])

    assert "(HTTP 403)" in refused.value.stderr and "in a minute" not in refused.value.stderr
    assert "ask upload_files for a new handoff" in refused.value.stderr
    assert kept.read_bytes() == before
    assert status["state"] == "not_received", status
    assert opened.split(None, 2)[1] == "201", opened


@needs_shell
def test_an_open_run_again_whose_kept_secret_is_refused_opens_a_new_one(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a rerun of the open line that keeps a secret the server refuses for good, and so says retry forever."""
    *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    destination = {"lane": "evidence", "scope": "Case", "category": "Recordings"}

    def refused(*args, **kwargs):
        raise upload_sessions.SessionError("UPLOAD_HANDOFF_UNAVAILABLE", "the stored secret is no longer accepted", 401)

    with _listening(receiver) as listener:
        first = _ask(destination, _DATA)
        first_steps = {step["step"]: step for step in first["next"]}
        _shell(first_steps["open"]["shell"], listener, token=first["token"])

        second = _ask(destination, _DATA)
        second_steps = {step["step"]: step for step in second["next"]}
        with monkeypatch.context() as patched:
            patched.setattr(upload_sessions, "held_offset", refused)
            opened = _shell(second_steps["open"]["shell"], listener, token=second["token"])
        assert opened.split(None, 2)[1] == "201", opened

        sent = _shell(second_steps["send"]["shell"], listener, file=str(original))
        assert sent.strip() == f"sent {len(_DATA)} of {len(_DATA)} bytes"
        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(second_steps["check"]["shell"], listener)))["state"] != "committed":
            assert state["state"] != "failed" and time.monotonic() < deadline, state
            time.sleep(0.05)


@needs_shell
@pytest.mark.skipif(shutil.which("git") is None, reason="stages the agent's directory with git")
def test_an_open_upload_keeps_its_secret_out_of_git_and_out_of_curls_arguments(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a session secret that a `git add .` commits, or that any local user reads from curl's command line."""
    *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    # A curl on PATH that records its arguments before it runs the real one.
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    arguments = tmp_path / "curl-arguments"
    (wrapper / "curl").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {arguments}\nexec {shutil.which("curl")} "$@"\n')
    (wrapper / "curl").chmod(0o755)
    monkeypatch.setenv("PATH", f"{wrapper}{os.pathsep}{os.environ['PATH']}")
    subprocess.run(["git", "init", "-q"], check=True)

    with _listening(receiver) as listener:
        reply = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, _DATA)
        steps = {step["step"]: step for step in reply["next"]}
        _shell(steps["open"]["shell"], listener, token=reply["token"])
        [header] = Path.cwd().glob(_KEPT + ".h")
        secret = header.read_text().split(": ", 1)[1].strip()
        sent = _shell(steps["send"]["shell"], listener, file=str(original))
        assert sent.strip() == f"sent {len(_DATA)} of {len(_DATA)} bytes"
        staged = subprocess.run(["git", "add", "--dry-run", "-A", "."], capture_output=True, text=True, check=True)

    assert secret and secret not in arguments.read_text()
    assert ".evermatter-upload" not in staged.stdout, staged.stdout
    assert (Path.cwd() / ".evermatter-upload").stat().st_mode & 0o777 == 0o700


@contextlib.contextmanager
def _connect_proxy():
    """A loopback egress proxy that answers CONNECT with its own 200 and then relays bytes both ways."""
    def relay(source, sink):
        with contextlib.suppress(OSError):
            while chunk := source.recv(65536):
                sink.sendall(chunk)
        with contextlib.suppress(OSError):
            sink.shutdown(socket.SHUT_WR)

    def tunnel(client):
        with client:
            request = b""
            while b"\r\n\r\n" not in request:
                request += client.recv(4096)
            host, port = request.split(b" ", 2)[1].decode().rsplit(":", 1)
            with socket.create_connection((host, int(port))) as upstream:
                client.sendall(b"HTTP/1.1 200 Connection established\r\nProxy-Agent: double\r\n\r\n")
                back = threading.Thread(target=relay, args=(upstream, client), daemon=True)
                back.start()
                relay(client, upstream)
                back.join(30)

    def serve(bound):
        with contextlib.suppress(OSError):
            while True:
                client, _ = bound.accept()
                threading.Thread(target=tunnel, args=(client,), daemon=True).start()

    bound = socket.socket()
    bound.bind(("127.0.0.1", 0))
    bound.listen()
    threading.Thread(target=serve, args=(bound,), daemon=True).start()
    try:
        yield bound.getsockname()
    finally:
        bound.close()


@needs_shell
def test_an_open_run_again_behind_an_egress_proxy_replaces_a_gone_upload(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a rerun that reads the proxy's `200 Connection established` as the gone upload's status."""
    *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    destination = {"lane": "evidence", "scope": "Case", "category": "Recordings"}

    with _listening(receiver) as listener, _connect_proxy() as proxy:
        # Every transfer the lines run tunnels through the proxy, as in a sandbox whose egress goes through one.
        curl_home = tmp_path / "curl-home"
        curl_home.mkdir()
        (curl_home / ".curlrc").write_text('proxy = "http://{}:{}"\nproxytunnel\n'.format(*proxy))
        monkeypatch.setenv("CURL_HOME", str(curl_home))
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)

        first = _ask(destination, _DATA)
        first_steps = {step["step"]: step for step in first["next"]}
        opened = _shell(first_steps["open"]["shell"], listener, token=first["token"])
        assert opened.split(None, 2)[1] == "201", opened
        # The first upload is cancelled out of band; its kept file stays in the directory.
        _shell(first_steps["check"]["shell"].replace("curl -sS", "curl -sS -X DELETE", 1), listener)

        again = _ask(destination, _DATA)
        again_steps = {step["step"]: step for step in again["next"]}
        reopened = _shell(again_steps["open"]["shell"], listener, token=again["token"])
        assert reopened.split(None, 2)[1] == "201", reopened

        sent = _shell(again_steps["send"]["shell"], listener, file=str(original))
        assert sent.strip() == f"sent {len(_DATA)} of {len(_DATA)} bytes"
        deadline = time.monotonic() + 60
        while (state := json.loads(_shell(again_steps["check"]["shell"], listener)))["state"] != "committed":
            assert state["state"] != "failed" and time.monotonic() < deadline, state
            time.sleep(0.05)


@needs_shell
def test_a_refused_part_stops_the_send_line_with_the_server_answer(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a send line that drops a refused part's status and reason, and exits as if the file were sent."""
    *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)

    def busy(*args, **kwargs):
        raise upload_sessions.SessionError("UPLOAD_SESSION_BUSY", "the part store is busy", 503)

    with _listening(receiver) as listener:
        reply = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, _DATA)
        steps = {step["step"]: step for step in reply["next"]}
        _shell(steps["open"]["shell"], listener, token=reply["token"])
        monkeypatch.setattr(upload_sessions, "Patch", busy)
        with pytest.raises(subprocess.CalledProcessError) as refused:
            _shell(steps["send"]["shell"], listener, file=str(original))

    assert " 503 " in refused.value.stderr
    assert "UPLOAD_SESSION_BUSY" in refused.value.stderr and "the part store is busy" in refused.value.stderr


@needs_shell
def test_a_send_line_run_before_its_open_says_to_open_first(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a send line that, with no session file here, sends to the bare base URL instead of saying what to do."""
    *_, receiver = upload_env
    _small_requests(upload_env, monkeypatch)
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)

    with _listening(receiver) as listener:
        reply = _ask({"lane": "evidence", "scope": "Case", "category": "Recordings"}, _DATA)
        steps = {step["step"]: step for step in reply["next"]}
        with pytest.raises(subprocess.CalledProcessError) as refused:
            _shell(steps["send"]["shell"], listener, file=str(original))

    assert refused.value.stderr.strip() == "No upload is open in this directory: run the open step first, here."


def test_a_redemption_reads_its_hold_without_the_store_lock(upload_env, monkeypatch):  # noqa: F811
    """Catches a redemption that hashes a whole held file under the hold store's lock, which every hold waits for."""
    vault, who, *_ = upload_env
    with principal.request_scope(who):
        handle = held_uploads.hold(vault, io.BytesIO(_DATA), lane="evidence", filename="recording.bin",
                                   content_type=None, max_bytes=len(_DATA))
    lock = held_uploads._store(vault) / ".lock"
    free_while_hashing: list[bool] = []

    def lock_is_free() -> None:
        try:
            with FileLock(lock, timeout=0):
                free_while_hashing.append(True)
        except Timeout:
            free_while_hashing.append(False)

    class Probe:
        def __init__(self, data: bytes = b"") -> None:
            self._digest = hashlib.sha256(data)

        def update(self, chunk: bytes) -> None:
            if not free_while_hashing:
                # Another thread asks, as another request would.
                probe = threading.Thread(target=lock_is_free)
                probe.start()
                probe.join()
            self._digest.update(chunk)

        def hexdigest(self) -> str:
            return self._digest.hexdigest()

    monkeypatch.setattr(held_uploads, "hashlib", SimpleNamespace(sha256=Probe))
    with principal.request_scope(who):
        redeemed = held_uploads.redeem(vault, handle["file"]["download_url"], lane="evidence")

    assert free_while_hashing == [True]
    assert redeemed.sha256 == hashlib.sha256(_DATA).hexdigest() and redeemed.path.read_bytes() == _DATA


@needs_shell
def test_a_source_sent_in_parts_keeps_its_import_identity(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a session hold that drops the import identity, so a replayed import stores the file twice."""
    original = tmp_path / "meeting.bin"
    original.write_bytes(_DATA)
    app = server.build_server(require_auth=False)

    def import_once():
        reply, steps, receipt = _send_in_parts(
            upload_env, monkeypatch, original, {"lane": "source", "import_identity": "meeting-42"})
        assert reply["hold"] is True and receipt["state"] == "held"

        async def save():
            async with Client(app) as client:
                return (await client.call_tool("save_source", {
                    "title": "Meeting", "source_kind": "session", "files": [receipt["file"]],
                    "detail": "full"})).structured_content

        [row] = asyncio.run(save())["files"]
        return row

    first = import_once()
    assert first["outcome"] == "stored" and first["hash"] == hashlib.sha256(_DATA).hexdigest()
    replayed = import_once()
    assert replayed["state"] == "already_stored" and replayed["ref"] == first["ref"]


@needs_shell
def test_an_import_archive_sent_in_parts_is_found_by_its_import_step(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches an import session whose hold `imports.file` cannot find from the ticket token alone."""
    vault, who, *_ = upload_env
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        member = tarfile.TarInfo("folder/recording.bin")
        member.size = len(_DATA)
        archive.addfile(member, io.BytesIO(_DATA))
    original = tmp_path / "folder.tgz"
    original.write_bytes(packed.getvalue())

    reply, steps, receipt = _send_in_parts(upload_env, monkeypatch, original, {"lane": "import"})

    assert receipt["hash"] == hashlib.sha256(packed.getvalue()).hexdigest()
    token = steps["import"]["arguments"]["arguments"]["upload"]
    with principal.request_scope(who):
        staged = import_upload.stage(vault, token)
    assert (vault / staged.path / "folder" / "recording.bin").read_bytes() == _DATA


def test_attach_streams_a_one_request_file_instead_of_reading_it_whole(upload_env, tmp_path):  # noqa: F811
    """Catches `evermatter attach` holding a one-request file in memory, which the single-request limit lets reach GiBs."""
    vault, who, *_ = upload_env
    data = _DATA * 80
    original = tmp_path / "recording.bin"
    original.write_bytes(data)
    expected, size = hashlib.sha256(data).hexdigest(), len(data)
    with principal.request_scope(who):
        descriptor = upload_handoff.prepare_upload(vault, lane="evidence", expected_sha256=expected)
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps(descriptor), encoding="utf-8")
    received = []

    class Server(httpx.BaseTransport):
        # httpx's MockTransport reads the whole body first, so this one takes it part by part, as a server does.
        def handle_request(self, request):
            received.append(sum(len(chunk) for chunk in request.stream))
            return httpx.Response(201, json={
                "lane": "evidence", "hash_algorithm": "sha256", "hash": expected, "size": size,
                "state": "held", "file": {"download_url": held_uploads.HELD_SCHEME + "held"}})

    del data
    tracemalloc.start()
    try:
        code = _attach_main(["--handoff-file", str(handoff), "--root", str(tmp_path), "recording.bin"],
                            transport=Server())
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert code == 0 and received[0] > size
    assert peak < size / 4


def test_one_setting_bounds_a_file_on_every_upload_route(upload_env, monkeypatch):  # noqa: F811
    """Catches a route that keeps its own copy of the per-file limit and refuses, or admits, what the setting does not."""
    cap = 4096
    monkeypatch.setenv(upload_sessions.MAX_BYTES_ENV, str(cap))
    monkeypatch.delenv("EVERMATTER_UPLOAD_MAX_BYTES", raising=False)
    monkeypatch.delenv("EVERMATTER_LOCAL_UPLOAD_MAX_BYTES", raising=False)
    vault, who, *_ = upload_env

    # One request never carries more than one file may hold, on the public and the loopback route.
    config = server_transfer.load_transfer_config()
    assert config.upload_max_bytes == cap and config.local_upload_max_bytes == cap
    assert client_artifacts.fetch_budget().max_file_bytes == cap
    with pytest.raises(preserve.PreserveError) as stopped:
        preserve.preserve_stream(vault, scope="Case", category="Recordings", filename="big.bin",
                                 stream=io.BytesIO(b"x" * (cap + 1)))
    assert stopped.value.code == "TOO_LARGE" and f"{cap:,}-byte limit" in stopped.value.reason
    with principal.request_scope(who):
        with pytest.raises(ValueError) as refused:
            upload_handoff.prepare_upload(vault, lane="evidence", expected_sha256="ab" * 32,
                                          size_bytes=cap + 1, filename="big.bin", held_only=True)
    assert str(refused.value) == (
        f"TOO_LARGE: this file is {cap + 1:,} bytes and this server keeps one file of at most {cap:,} bytes. "
        "The server's EVERMATTER_UPLOAD_SESSION_MAX_BYTES setting raises that limit")


def test_a_file_declared_above_the_old_2_gib_session_limit_gets_a_session(upload_env, monkeypatch):  # noqa: F811
    """Catches a session route that keeps a limit of its own below the per-file setting's 10 GiB default."""
    monkeypatch.delenv(upload_sessions.MAX_BYTES_ENV, raising=False)
    vault, who, *_, receiver = upload_env
    size, digest = 3 * 1024**3, "ab" * 32
    with principal.request_scope(who):
        reply = upload_handoff.prepare_upload(
            vault, lane="evidence", expected_sha256=digest, size_bytes=size, filename="recording.mp4")
    assert reply["resumable"]["max_bytes"] == 10 * 1024**3
    # Only the declared length travels, so the disk stands in as large enough for it.
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(total=2**45, used=0, free=2**45))

    def encoded(value: str) -> str:
        return base64.b64encode(value.encode()).decode()

    async def open_session():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver),
                                     base_url="https://capture.example") as client:
            return await client.post(upload_sessions.SESSIONS_PATH, headers={
                "Authorization": "Bearer " + reply["token"], "Tus-Resumable": upload_sessions.TUS_VERSION,
                "Upload-Length": str(size),
                "Upload-Metadata": f"filename {encoded('recording.mp4')},sha256 {encoded(digest)}"})

    opened = asyncio.run(open_session())
    assert opened.status_code == 201, opened.text
    assert opened.headers["location"].startswith(upload_sessions.SESSIONS_PATH + "/")


@needs_shell
def test_a_file_saved_on_arrival_keeps_one_copy_outside_the_vault(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a held commit that copies the session's part into the hold, so saving it needs three copies of the file."""
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    save, copies = server_transfer._save_on_arrival, []

    def counting(vault_root, held, destination, **keyed):
        # The session's part keeps its name until the session finishes, so the commit's peak is here.
        inodes = set()
        for entry in vault_state_dir(vault_root).rglob("*"):
            try:
                info = entry.stat()
            except FileNotFoundError:
                continue
            if entry.is_file() and info.st_size == len(_DATA):
                inodes.add((info.st_dev, info.st_ino))
        copies.append(len(inodes))
        return save(vault_root, held, destination, **keyed)

    monkeypatch.setattr(server_transfer, "_save_on_arrival", counting)
    _, _, receipt = _send_in_parts(
        upload_env, monkeypatch, original, {"lane": "evidence", "scope": "Case", "category": "Recordings"})

    assert receipt["state"] == "stored" and copies == [1]


@needs_shell
@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="reads this process's open files from /proc")
def test_a_held_commit_links_its_part_with_no_handle_open(upload_env, tmp_path, monkeypatch):  # noqa: F811
    """Catches a hold that keeps the session's part open while it links and renames it, which Windows refuses."""
    original = tmp_path / "recording.bin"
    original.write_bytes(_DATA)
    link, links = os.link, []

    def target(descriptor: Path) -> str:
        try:
            return os.readlink(descriptor)
        except OSError:
            return ""

    def checked(source, destination, *args, **kwargs):
        resolved = str(Path(source).resolve())
        links.append((Path(source).suffix, [fd.name for fd in Path("/proc/self/fd").iterdir() if target(fd) == resolved]))
        return link(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "link", checked)
    _, _, receipt = _send_in_parts(upload_env, monkeypatch, original, {"lane": "evidence"})

    assert receipt["state"] == "held" and (".part", []) in links
    assert all(open_handles == [] for _, open_handles in links)


def test_a_destination_status_lasts_while_its_parts_arrive(upload_env, monkeypatch):  # noqa: F811
    """Catches a status record that lapses at the ticket's window while its session still takes parts."""
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(64 * 1024))
    vault, who, *_, receiver = upload_env
    digest = hashlib.sha256(_DATA).hexdigest()
    clock = [time.time()]
    monkeypatch.setattr(upload_handoff, "_now", lambda: clock[0])
    monkeypatch.setattr(upload_sessions, "_now", lambda: clock[0])
    with principal.request_scope(who):
        reply = upload_handoff.prepare_upload(
            vault, lane="evidence", expected_sha256=digest, size_bytes=len(_DATA), filename="recording.bin",
            destination={"scope": "Case", "category": "Recordings"})
    [status] = [step["arguments"]["arguments"]["status"] for step in reply["next"] if step["step"] == "status"]

    def encoded(value: str) -> str:
        return base64.b64encode(value.encode()).decode()

    async def send(offset: int, part: bytes, **headers: str) -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver),
                                     base_url="https://capture.example") as client:
            return await client.patch(headers.pop("location"), content=part, headers={
                "Tus-Resumable": upload_sessions.TUS_VERSION, "Upload-Offset": str(offset),
                "Content-Type": "application/offset+octet-stream", **headers})

    async def open_session() -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver),
                                     base_url="https://capture.example") as client:
            return await client.post(upload_sessions.SESSIONS_PATH, headers={
                "Authorization": "Bearer " + reply["token"], "Tus-Resumable": upload_sessions.TUS_VERSION,
                "Upload-Length": str(len(_DATA)),
                "Upload-Metadata": f"filename {encoded('recording.bin')},sha256 {encoded(digest)}"})

    opened = asyncio.run(open_session())
    assert opened.status_code == 201, opened.text
    session = {"location": opened.headers["location"],
               upload_sessions.SECRET_HEADER: opened.headers[upload_sessions.SECRET_HEADER]}
    # Each part arrives within the session's life, but the last one comes after the ticket's window has passed.
    for offset in range(0, 3 * 48 * 1024, 48 * 1024):
        clock[0] += 3600
        assert asyncio.run(send(offset, _DATA[offset:offset + 48 * 1024], **session)).status_code == 204

    with principal.request_scope(who):
        assert upload_handoff.read_status(vault, status)["state"] == "arriving"


def test_a_part_extending_a_status_never_writes_back_over_its_saved_outcome(upload_env, monkeypatch):  # noqa: F811
    """Catches an expiry extension that rewrites a status record which a commit settled while the extension ran."""
    vault, *_ = upload_env
    key = "ab" * 32
    store = private_state.store(vault, upload_handoff.STATUS_STORE_DIRNAME)
    private_state.write_record(store, upload_handoff.status_name(key),
                               {"binding": "b", "expires": time.time() + 60, "state": "arriving"}, temp_suffix=".part")
    write, commits = private_state.write_record, []

    def commit_meanwhile(*args, **kwargs):
        # The extension has read the record; a commit settles it before the extension writes.
        if not commits:
            commits.append(threading.Thread(target=upload_handoff.update_status,
                                            args=(vault, upload_handoff.status_name(key)),
                                            kwargs={"state": "saved"}))
            commits[0].start()
            commits[0].join(0.5)
        return write(*args, **kwargs)

    monkeypatch.setattr(private_state, "write_record", commit_meanwhile)
    upload_handoff.extend_status(vault, upload_handoff.status_name(key), time.time() + 3600)
    commits[0].join()

    record = json.loads((store / f"{upload_handoff.status_name(key)}.json").read_text(encoding="utf-8"))
    assert record["state"] == "saved" and record["expires"] > time.time() + 3000


def test_an_import_archive_larger_than_an_import_unpacks_is_refused_at_its_ticket(upload_env, monkeypatch):  # noqa: F811
    """Catches an import ticket that takes an archive which imports.file must refuse after every byte is sent."""
    monkeypatch.delenv(import_upload.MAX_EXPANDED_ENV, raising=False)
    vault, who, *_ = upload_env
    with principal.request_scope(who), pytest.raises(ValueError) as refused:
        upload_handoff.prepare_upload(vault, lane="import", expected_sha256="ab" * 32,
                                      size_bytes=import_upload.DEFAULT_MAX_EXPANDED_BYTES + 1, filename="folder.tgz")

    assert str(refused.value).startswith("ARCHIVE_TOO_LARGE: ")
    assert "EVERMATTER_IMPORT_MAX_EXPANDED_BYTES" in str(refused.value)


def test_a_raised_single_request_setting_keeps_tickets_within_the_proxy_edge(upload_env, monkeypatch):  # noqa: F811
    """Catches a ticket that follows a raised single-request setting into one request that the proxy edge refuses."""
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(1024**3))
    monkeypatch.delenv(upload_sessions.EDGE_REQUEST_ENV, raising=False)
    vault, who, *_ = upload_env

    def ticket() -> dict:
        with principal.request_scope(who):
            return upload_handoff.prepare_upload(vault, lane="evidence", expected_sha256="ab" * 32,
                                                 size_bytes=200 * 1024**2, filename="recording.mp4")

    assert "resumable" in ticket()
    monkeypatch.setenv(upload_sessions.EDGE_REQUEST_ENV, str(1024**3))
    assert "resumable" not in ticket()


def test_a_login_that_cannot_send_in_parts_is_told_what_can(upload_env, monkeypatch):  # noqa: F811
    """Catches a restricted login's large file refused with only the opaque UPLOAD_HANDOFF_UNAVAILABLE."""
    monkeypatch.setattr(raw_protection, "has_unrestricted_access", lambda *args, **kwargs: False)
    vault, who, *_ = upload_env
    with principal.request_scope(who), pytest.raises(ValueError) as refused:
        upload_handoff.prepare_upload(vault, lane="evidence", expected_sha256="ab" * 32,
                                      size_bytes=200 * 1024**2, filename="recording.mp4")

    assert str(refused.value).startswith("UPLOAD_HANDOFF_UNAVAILABLE: this login cannot open an upload in parts")

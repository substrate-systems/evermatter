"""A stdio server takes a file from the client that started it, at a port that is open only while an upload is.

The client has no login and the server no address. So the upload is bound to the pipe, and its bytes go to a port of
the serving process. Nobody retries after the client closes, so each send is saved, not saved, or not known.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import socket
import time

import httpx
import pytest
from _local_install import call, environment, kept_bytes, stdio_client
from _upload_block import Sandbox, built
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from fastmcp.server.http import set_http_request
from starlette.responses import JSONResponse
from test_local_install_upload import PDF, PICTURE, needs_shell
from test_write_intake import _Hold, managers  # noqa: F401 - managers is a fixture

from evermatter import (
    commands,
    held_uploads,
    local_uploads,
    private_state,
    public_surface,
    server_transfer,
    stdio_uploads,
    upload_handoff,
    upload_sessions,
    write_intake_kept,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance import principal
from evermatter.governance.authorization_transport import (
    _StdioAuthorizationRequest,
    is_stdio_request,
)
from evermatter.vault_store import mode

OWNER = principal.owner_principal(surface="mcp")


def _wait(condition, seconds=20) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def _answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5):
            return True
    except OSError:
        return False


@pytest.fixture
def pipe(vault, monkeypatch):
    """This process as a stdio server: no base URL, no sign-in and no port."""
    for name in ("EVERMATTER_BASE_URL", "EVERMATTER_UPLOAD_TOKEN", "EVERMATTER_HOST", "EVERMATTER_REST_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    assert stdio_uploads.address() is None
    yield vault
    for upload in stdio_uploads._uploads.values():
        upload.expires = 0
    assert _wait(lambda: stdio_uploads.address() is None)
    stdio_uploads._uploads.clear()


def _save(vault, source_schema, *, proven=True, **arguments):
    """`save_source` as it runs over the pipe, or as the same principal without a transport."""
    request = _StdioAuthorizationRequest(None)
    with principal.request_scope(OWNER):
        if not proven:
            return _capture(vault, source_schema, **arguments)
        with set_http_request(request):
            return _capture(vault, source_schema, **arguments)


def _capture(vault, source_schema, **arguments):
    return commands.op_capture_source(
        vault, source_schema=source_schema, title="Invented voucher", source_kind="document", **arguments)


def _upload(vault, source_schema):
    return _save(vault, source_schema, upload={"path": "/work/voucher.pdf"})


def _post(reply, payload=PDF, *, url=None, token=None, **headers) -> httpx.Response:
    token = reply["send"]["ticket"] if token is None else token
    return httpx.post(url or reply["send"]["url"], headers={"Authorization": "Bearer " + token, **headers},
                      files={"file": ("voucher.pdf", payload, "application/pdf")}, timeout=60)


def _status(vault, reply) -> dict:
    with principal.request_scope(OWNER):
        return commands.op_transfer_artifact(vault, operation="status", status=reply["diagnostics"]["status"])


def _held(vault) -> list:
    return list(private_state.store(vault, held_uploads.STORE_DIRNAME).glob("*.bin"))


def _closed() -> bool:
    return stdio_uploads.address() is None


# --- a real process


def _port(reply) -> int:
    return httpx.URL(reply["send"]["url"]).port


async def _issue(client, tool, arguments) -> dict:
    """An upload of a server that may still be starting."""
    for _ in range(90):
        reply = await call(client, tool, arguments)
        if "MUTATION_WARMING" not in reply["text"]:
            break
        await asyncio.sleep(1)
    return reply


async def _save_two_files(env, shell, picture, document) -> None:
    async with stdio_client(env) as client:
        first = await _issue(client, "save_source", {
            "title": "Invented voucher", "source_kind": "document", "upload": {"path": str(document)}})
        assert not first["is_error"], first["text"]
        second = await _issue(client, "save_evidence", {
            "scope": "Test", "category": "Vouchers", "title": "Receipt photo", "upload": {"path": str(picture)}})
        assert not second["is_error"], second["text"]
        assert _port(first) == _port(second), "both uploads share the one port"

        rc, output = await asyncio.to_thread(shell.send, first, document)
        assert rc == 0, output
        assert json.loads(output)["outcome"] == "Saved Invented voucher."
        assert _answers(_port(second)), "the port is open while an upload is"
        rc, output = await asyncio.to_thread(shell.send, second, picture)
        assert rc == 0, output
        assert json.loads(output)["outcome"] == "Saved Receipt photo."
        assert await asyncio.to_thread(_wait, lambda: not _answers(_port(second))), "the last upload closes the port"


@needs_shell
@pytest.mark.timeout(600)
def test_a_real_stdio_server_keeps_a_pdf_and_a_picture(vault, tmp_path, caplog):
    picture, document = tmp_path / "receipt photo.png", tmp_path / "voucher.pdf"
    picture.write_bytes(PICTURE)
    document.write_bytes(PDF)

    with caplog.at_level(logging.WARNING):
        asyncio.run(_save_two_files(environment(tmp_path), Sandbox(tmp_path), picture, document))

    assert kept_bytes(vault, PICTURE) and kept_bytes(vault, PDF)
    assert "JSONRPC" not in caplog.text, "nothing but the protocol reaches standard output"


# --- the port


def test_the_port_is_open_only_while_an_upload_is(pipe, source_schema):
    first, second = _upload(pipe, source_schema), _upload(pipe, source_schema)
    assert first["send"]["url"] == second["send"]["url"] == stdio_uploads.address() + "/upload"
    assert first["send"]["url"].startswith("http://127.0.0.1:")

    assert _post(first).status_code == 201
    time.sleep(1.2)
    assert stdio_uploads.address() is not None, "the second upload is still open"
    assert _post(second, b"%PDF another").status_code == 201
    port = _port(second)
    assert _wait(_closed) and _wait(lambda: not _answers(port))

    later = _upload(pipe, source_schema)
    assert _post(later, b"%PDF a third").status_code == 201, "the next upload opens a port again"


def test_an_upload_that_ends_unused_closes_the_port(pipe, source_schema):
    _upload(pipe, source_schema)
    time.sleep(1.2)
    assert not _closed()
    for upload in stdio_uploads._uploads.values():
        upload.expires = time.time() - 1
    assert _wait(_closed)


def test_a_base_url_of_another_server_does_not_take_the_bytes(pipe, source_schema, monkeypatch):
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://memory.example.com")
    assert _upload(pipe, source_schema)["send"]["url"].startswith("http://127.0.0.1:")


def test_no_port_means_no_upload(pipe, source_schema, monkeypatch):
    def refused(*_args, **_kwargs):
        raise OSError("no address is free")

    monkeypatch.setattr(stdio_uploads.socket, "create_server", refused)
    with pytest.raises(ValueError, match="UPLOAD_NO_PORT: .*no address is free.*the file is not kept"):
        _upload(pipe, source_schema)
    assert _closed() and not stdio_uploads._uploads


def test_a_refused_call_leaves_no_port_open(pipe, source_schema, monkeypatch):
    def full(*_args, **_kwargs):
        raise ValueError("UPLOAD_HANDOFF_QUOTA: redeem or let previous handoffs expire")

    monkeypatch.setattr(upload_handoff, "_admit_issue", full)
    with pytest.raises(ValueError, match="QUOTA"):
        _upload(pipe, source_schema)
    assert _wait(_closed)


# --- who may send


def test_only_the_pipe_gets_an_upload(pipe, source_schema):
    """The owner without a transport has the same principal, and proves no client of this process."""
    with pytest.raises(ValueError, match="this connection cannot take a file by its path"):
        _save(pipe, source_schema, proven=False, upload={"path": "/work/voucher.pdf"})
    assert _closed()


@pytest.mark.parametrize("change, status", [
    ({"Host": "memory.example.com"}, 403),
    ({"Host": "localhost:{port}"}, 403),
    ({"Host": "127.0.0.1"}, 403),
    ({"Origin": "http://memory.example.com"}, 403),
    ({"Origin": "null"}, 403),
    ({"Origin": "http://localhost:{port}"}, 403),
    ({"Authorization": ""}, 401),
    ({"Authorization": "Bearer general-upload-key"}, 401),
    ({"Authorization": "Bearer exomem-upload:" + "0" * 64}, 401),
])
def test_a_request_that_is_not_its_own_senders_is_refused(pipe, source_schema, monkeypatch, change, status):
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", "general-upload-key")
    reply = _upload(pipe, source_schema)
    headers = {name: value.replace("{port}", str(_port(reply))) for name, value in change.items()}

    refused = _post(reply, **headers)

    assert refused.status_code == status, refused.text
    assert str(pipe) not in refused.text and "voucher" not in refused.text
    assert not kept_bytes(pipe, PDF) and not _held(pipe)
    own = {"Origin": reply["send"]["url"].removesuffix("/upload")}
    assert _post(reply, **own).status_code == 201, "the refusal leaves the upload usable, also for its own page"


def test_the_port_serves_the_send_and_nothing_else(pipe, source_schema):
    reply = _upload(pipe, source_schema)
    base = reply["send"]["url"].removesuffix("/upload")
    for path in ("/mcp", "/api", "/api/save_source", "/health", "/", "/upload/", "/upload/sessions", "/upload/send"):
        assert _post(reply, url=base + path).status_code == 404, path
    for method in ("GET", "HEAD", "OPTIONS", "PUT"):
        assert httpx.request(method, base + "/upload").status_code == 404, method


def test_a_request_to_the_port_is_no_stdio_request(pipe, source_schema, monkeypatch):
    """The listener starts inside a tool call, whose context would make any program the proven client."""
    seen = {}

    async def answer(_vault, _request, _ticket, **_kwargs):
        try:
            seen["stdio"] = is_stdio_request(get_http_request())
        except RuntimeError:
            seen["stdio"] = False
        with principal.request_scope(OWNER):
            seen["caller"] = local_uploads.caller(principal.effective_principal())
        return JSONResponse({})

    monkeypatch.setattr(server_transfer, "receive_ticket", answer)
    assert _post(_upload(pipe, source_schema)).status_code == 200
    assert seen == {"stdio": False, "caller": None}


def test_a_ticket_of_another_process_is_refused_and_stays_usable(pipe, source_schema):
    other, own = _upload(pipe, source_schema), _upload(pipe, source_schema)
    key = hashlib.sha256(upload_handoff.parse_ticket(other["send"]["ticket"]).encode()).hexdigest()
    record = stdio_uploads._uploads.pop(key)

    assert _post(other).status_code == 401
    assert upload_handoff.ticket_recorded(pipe, key) and not kept_bytes(pipe, PDF)
    stdio_uploads._uploads[key] = record
    assert _post(other).status_code == 201
    assert _post(own, b"%PDF another").status_code == 201


@pytest.mark.parametrize("base_url", ["https://memory.example.com", None])
def test_another_server_on_the_memory_refuses_the_ticket_of_a_stdio_server(
        pipe, source_schema, monkeypatch, base_url):
    """Only the port of the issuing process takes its tickets. Without a base URL, both servers also name the same
    deployment, so nothing but that rule refuses the ticket."""
    reply = _upload(pipe, source_schema)
    app = FastMCP("another-server")
    server_transfer.register_transfer_routes(app, vault_root=pipe, media_worker=None)

    async def send():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app.http_app()), base_url="https://memory.example.com") as client:
            return await client.post("/upload", headers={"Authorization": "Bearer " + reply["send"]["ticket"]},
                                     files={"file": ("voucher.pdf", b"%PDF another", "application/pdf")})

    with monkeypatch.context() as other_process:
        if base_url is not None:
            other_process.setenv("EVERMATTER_BASE_URL", base_url)
        refused = asyncio.run(send())

    assert refused.status_code == 401, refused.text
    assert not _held(pipe) and not kept_bytes(pipe, b"%PDF another")
    assert _post(reply).status_code == 201, "the refusal leaves the upload usable at its own port"
    assert kept_bytes(pipe, PDF)


@needs_shell
def test_a_used_ticket_whose_port_has_closed_shows_whose_file_was_kept(pipe, source_schema, tmp_path):
    """The own send cannot connect then, and the status says saved. Only its hash tells that this is another file."""
    own, other = tmp_path / "voucher.pdf", b"%PDF of another program"
    own.write_bytes(PDF)
    reply = _save(pipe, source_schema, upload={"path": str(own)})
    assert _post(reply, other).status_code == 201
    assert _wait(_closed) and _wait(lambda: not _answers(_port(reply)))

    rc, output = Sandbox(tmp_path).send(reply, own)

    assert rc == 3, output
    status = _status(pipe, reply)
    assert status["state"] == "saved"
    assert status["receipt"]["hash"] == hashlib.sha256(other).hexdigest() != hashlib.sha256(PDF).hexdigest()
    told = reply["diagnostics"]["if_transfer_fails"]
    assert "compare the `hash` there, or in its `receipt`, with your file's SHA-256" in told
    block = " ".join(built().split())
    assert "compare its `hash`, or the `hash` in its `receipt`, with your file's SHA-256" in block


# --- a server process that has ended


@pytest.mark.timeout(600)
def test_the_status_after_a_restart_says_to_call_the_save_again(vault, tmp_path):
    async def restarted():
        env = environment(tmp_path)
        arguments = {"title": "Invented voucher", "source_kind": "document", "upload": {"path": "/work/voucher.pdf"}}
        answers = []
        async with stdio_client(env) as client:
            reply = await _issue(client, "save_source", arguments)
            assert not reply["is_error"], reply["text"]
            read = {"operation": "uploads.status", "arguments": {"status": reply["diagnostics"]["status"]}}
            answers.append((await call(client, "inspect_memory", read))["text"])
        async with stdio_client(env) as client:
            answers.append((await call(client, "inspect_memory", read))["text"])
        return answers

    running, ended = asyncio.run(restarted())

    assert "Not kept yet: no file has arrived." in running
    assert "Not kept: the Evermatter that opened this upload has stopped." in ended
    assert "Call the same save again" in ended and "idempotency" not in ended


def _of_an_ended_server(vault, source_schema, tmp_path, monkeypatch, **fields) -> dict:
    """The status of an upload whose process is gone, after `fields` were written on it."""
    with monkeypatch.context() as patched:
        patched.setattr(local_uploads, "this_server", lambda: {"owner": "1:gone", "state_dir": str(tmp_path)})
        reply = _upload(vault, source_schema)
    if fields:
        upload_handoff.update_status(vault, reply["diagnostics"]["status"], **fields)
    return _status(vault, reply)


def test_a_send_that_was_cut_by_the_end_of_its_server_is_not_still_arriving(
        pipe, source_schema, tmp_path, monkeypatch):
    reply = _upload(pipe, source_schema)
    upload_handoff.update_status(pipe, reply["diagnostics"]["status"], state="arriving")
    assert _status(pipe, reply)["outcome"] == "Not kept yet: the file is still arriving."

    status = _of_an_ended_server(pipe, source_schema, tmp_path, monkeypatch, state="arriving")

    assert status["state"] == "expired" and "call the same save again" in status["next"].lower()
    assert status["outcome"] == "Not kept: the Evermatter that opened this upload has stopped."
    assert "server" not in status


@pytest.mark.parametrize("committed, uncertain, state", [
    (False, False, "expired"), (False, True, "unknown"), (True, False, "saved")])
def test_a_save_that_its_server_did_not_finish_is_told_by_its_own_record(
        pipe, source_schema, tmp_path, monkeypatch, committed, uncertain, state):
    monkeypatch.setattr(upload_handoff, "_replayed", lambda _record: (None, committed, uncertain, False))
    status = _of_an_ended_server(pipe, source_schema, tmp_path, monkeypatch, state="arriving",
                                 replay=[{"key": "arrival", "digest": "0" * 64, "until": time.time() + 600}])
    assert status["state"] == state
    assert "arriving" not in status["outcome"]
    if state == "unknown":
        assert status["next"] == upload_handoff._SAVE_AGAIN, "no save of it still runs, so reading again settles nothing"


# --- what a send answers


def test_a_busy_store_keeps_nothing_and_the_upload_works_again(pipe, source_schema, managers, monkeypatch):  # noqa: F811
    kept = []
    monkeypatch.setattr(write_intake_kept, "keep_with_files", lambda *args, **_kwargs: kept.append(args))
    monkeypatch.setattr(upload_sessions, "admit_arrival", lambda *args, **_kwargs: kept.append(args))
    reply = _upload(pipe, source_schema)
    with _Hold(managers[1], pipe):
        answer = _post(reply)

    assert answer.status_code == 409, answer.text
    body = answer.json()
    assert body["outcome"].startswith("Not saved: ") and "send the file again" in body["outcome"], body
    assert "held" not in body["outcome"] and "later" not in body["outcome"]
    assert not kept and not _held(pipe) and not kept_bytes(pipe, PDF)
    status = _status(pipe, reply)
    assert (status["state"], status["outcome"]) == (
        "not_received", "Not kept yet: the last send did not keep the file.")

    again = _post(reply)
    assert again.status_code == 201, again.text
    assert len(kept_bytes(pipe, PDF)) == 1
    saved = _status(pipe, reply)
    assert saved["state"] == "saved"
    assert hashlib.sha256(PDF).hexdigest() in json.dumps(saved["receipt"]), "a sender can compare its file"


def test_a_copy_that_cannot_be_deleted_is_named(pipe, source_schema, managers, monkeypatch):  # noqa: F811
    monkeypatch.setattr(held_uploads, "discard", lambda *_args: False)
    reply = _upload(pipe, source_schema)
    with _Hold(managers[1], pipe):
        answer = _post(reply)

    assert answer.status_code == 409 and len(_held(pipe)) == 1, answer.text
    body, status = answer.json(), _status(pipe, reply)
    assert "A copy of the file is still on this computer" in body["outcome"]
    assert "Nothing was kept" not in answer.text and "call the save again" in body["reason"]
    assert status["state"] == "refused" and "A copy of the file is still on this computer" in status["outcome"]


def test_the_sends_of_an_upload_end(pipe, source_schema, managers):  # noqa: F811
    reply = _upload(pipe, source_schema)
    with _Hold(managers[1], pipe):
        answers = [_post(reply) for _ in range(upload_handoff.MAX_SENDS)]

    assert {answer.status_code for answer in answers} == {409}
    assert "call the save again" in answers[-1].json()["reason"]
    assert _wait(_closed) and not _held(pipe)
    assert _status(pipe, reply)["state"] == "refused"


def test_an_outcome_that_is_not_known_holds_the_file_and_settles_later(pipe, source_schema, monkeypatch):
    def lost(*_args, **_kwargs):
        raise OpError("MUTATION_OUTCOME_UNKNOWN", "the outcome is not known")

    reply, other = _upload(pipe, source_schema), _upload(pipe, source_schema)
    with monkeypatch.context() as patched:
        patched.setattr(writer_lease, "invoke_command", lost)
        answer = _post(reply)

    assert answer.status_code == 202, answer.text
    assert answer.json()["outcome"] == upload_handoff.SENT_UNKNOWN
    assert len(_held(pipe)) == 1
    second = _post(reply)
    assert second.status_code == 401 and second.json()["outcome"] == upload_handoff.SENT_SPENT
    status = _status(pipe, reply)
    assert (status["hash"], status["size"]) == (hashlib.sha256(PDF).hexdigest(), len(PDF))
    assert status["state"] == "held" and status["next"] == upload_handoff.redeem_step("source"), status
    saved = _save(pipe, source_schema, files=[status["file"]])
    assert "error" not in saved and len(kept_bytes(pipe, PDF)) == 1, saved
    assert _post(other, b"%PDF another").status_code == 201


def _half_a_send(reply) -> bytes:
    """A send that stops in the middle of its file, and what the server answers."""
    url = httpx.URL(reply["send"]["url"])
    with socket.create_connection((url.host, url.port), timeout=30) as sender:
        sender.sendall((
            f"POST /upload HTTP/1.1\r\nHost: {url.host}:{url.port}\r\n"
            f"Authorization: Bearer {reply['send']['ticket']}\r\nContent-Length: 4000\r\n"
            "Content-Type: multipart/form-data; boundary=b\r\n\r\n"
            '--b\r\nContent-Disposition: form-data; name="file"; filename="voucher.pdf"\r\n\r\n%PDF half').encode())
        answer = b""
        while chunk := sender.recv(65536):
            answer += chunk
        return answer


def test_a_send_that_stands_still_ends_and_keeps_nothing(pipe, source_schema, monkeypatch):
    monkeypatch.setattr(stdio_uploads, "IDLE_SECONDS", 0.5)
    reply = _upload(pipe, source_schema)

    answer = _half_a_send(reply)

    assert answer.startswith(b"HTTP/1.1 400 "), answer
    assert b"UPLOAD_BROKEN_OFF" in answer and b"this upload still works" in answer
    assert _status(pipe, reply)["last_refusal"] == "UPLOAD_BROKEN_OFF" and not _held(pipe)
    monkeypatch.undo()
    assert _post(reply).status_code == 201


def test_a_connection_without_a_request_ends(pipe, source_schema, monkeypatch):
    monkeypatch.setattr(stdio_uploads, "IDLE_SECONDS", 0.5)
    reply = _upload(pipe, source_schema)
    with socket.create_connection(("127.0.0.1", _port(reply)), timeout=20) as silent:
        silent.sendall(b"POST /upload HTTP/1.1\r\n")
        with pytest.raises(ConnectionError):
            if silent.recv(1) == b"":
                raise ConnectionError("closed")


def test_too_many_sends_at_once_are_asked_to_come_again(pipe, source_schema, monkeypatch):
    reply = _upload(pipe, source_schema)
    with monkeypatch.context() as patched:
        patched.setattr(stdio_uploads, "SENDS", 0)
        busy = _post(reply)
    assert busy.status_code == 503 and "Send the file again in a moment" in busy.json()["outcome"]
    assert _post(reply).status_code == 201


def test_a_file_above_one_request_is_refused_with_its_limit(pipe, source_schema, monkeypatch):
    monkeypatch.setattr(upload_sessions, "ticket_request_max_bytes", lambda: 64)
    reply = _upload(pipe, source_schema)
    refused = _post(reply, b"%PDF" + b"x" * 200_000)
    assert refused.status_code == 413, refused.text
    assert "one request takes a file of at most 64 bytes" in refused.text and "in parts" not in refused.text


@needs_shell
def test_the_upload_block_sends_a_file_for_parts_in_one_request(pipe, source_schema, tmp_path):
    """Above its own size the block asks for a session first. Nothing is served there, so one request decides."""
    file = tmp_path / "voucher.pdf"
    file.write_bytes(PDF)
    shell = Sandbox(tmp_path)
    shell.markdown = built(("ONE=@@ONE_REQUEST_BYTES@@", "ONE=4"))

    rc, output = shell.send(_save(pipe, source_schema, upload={"path": str(file)}), file)

    assert rc == 0, output
    assert json.loads(output)["outcome"] == "Saved Invented voucher." and kept_bytes(pipe, PDF)


def test_no_step_of_the_reply_names_a_call_that_is_refused_here(pipe, source_schema):
    reply = _upload(pipe, source_schema)
    no_send = next(step["text"] for step in reply["next"] if step["step"] == "no_send")
    assert "upload_files" not in no_send and "say that it is not kept" in no_send
    with principal.request_scope(OWNER):
        guide = public_surface.help_for("upload-block", commands.PRODUCT_COMMANDS, vault_root=pipe)["guide"]
    assert "upload_files" not in guide and "say that it is not kept" in guide
    assert "outside the sandbox" in reply["diagnostics"]["if_transfer_fails"]


# --- a process that cannot commit


@pytest.mark.parametrize("held_elsewhere", [False, True])
def test_a_process_that_cannot_commit_issues_no_upload(pipe, source_schema, monkeypatch, held_elsewhere):
    from evermatter.collection_store import runtime

    class Beside:
        def await_open(self, *, until):
            return False

        def unserved(self):
            return OpError("COLLECTION_STORE_UNAVAILABLE", "another process holds the store")

    monkeypatch.setattr(mode, "store_mode_active", lambda _root: True)
    if held_elsewhere:
        monkeypatch.setattr(runtime, "_server", lambda _root: Beside())
    with pytest.raises(OpError) as refused:
        _upload(pipe, source_schema)
    assert refused.value.code == (
        "COLLECTION_STORE_UNAVAILABLE" if held_elsewhere else "VAULT_STORE_SERVICE_REQUIRED")
    assert _closed()
    assert not list(private_state.store(pipe, upload_handoff.STORE_DIRNAME).glob("*.json"))
